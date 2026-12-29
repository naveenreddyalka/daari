from __future__ import annotations

import hashlib
import json
import time
from typing import Any, Callable

from daari.gateway.internal import InternalRequest, InternalResponse


def normalize_messages(messages: list[dict[str, Any]]) -> str:
    normalized: list[dict[str, Any]] = []
    for message in messages:
        entry: dict[str, Any] = {"role": message.get("role", "")}
        if message.get("content") is not None:
            entry["content"] = message["content"]
        if message.get("tool_calls"):
            entry["tool_calls"] = message["tool_calls"]
        if message.get("images"):
            entry["images"] = message["images"]
        if message.get("audio"):
            entry["audio"] = message["audio"]
        normalized.append(entry)
    return json.dumps(normalized, sort_keys=True, separators=(",", ":"))


def tools_schema_hash(tools: list[Any] | None) -> str:
    if not tools:
        return ""
    return hashlib.sha256(
        json.dumps(tools, sort_keys=True, default=str).encode()
    ).hexdigest()


def _messages_for_cache(request: InternalRequest) -> list[dict[str, Any]]:
    """Dump messages without empty multimodal fields, so pre-#164 keys survive."""
    dumped: list[dict[str, Any]] = []
    for message in request.messages:
        exclude = {"images", "audio"}
        if not message.tool_call_id:
            exclude.add("tool_call_id")
        if not message.tool_name:
            exclude.add("tool_name")
        # Empty thinking_blocks omitted so pre-#431 keys stay reachable.
        if not message.thinking_blocks:
            exclude.add("thinking_blocks")
        # Empty interleaved replay omitted so prefix-thinking keys stay reachable.
        if not message.anthropic_replay_blocks:
            exclude.add("anthropic_replay_blocks")
        # Absent passthrough items omitted so pre-#2455 keys stay reachable.
        if not message.responses_passthrough_item:
            exclude.add("responses_passthrough_item")
        if not message.anthropic_system_extras:
            exclude.add("anthropic_system_extras")
        data = message.model_dump(exclude=exclude)
        if message.images:
            data["images"] = [image.cache_token() for image in message.images]
        if message.audio:
            data["audio"] = [clip.cache_token() for clip in message.audio]
        dumped.append(data)
    return dumped


def cache_scope_segment(request: InternalRequest) -> str:
    """Tenant fragment for L0 and L1 keys (#768).

    Empty for ``global`` (and for unauthenticated requests) so keys written
    before scope existed stay reachable — same idea as an empty sampling
    fingerprint (#161).
    """
    scope = (getattr(request.meta, "cache_scope", None) or "global").strip().lower()
    if scope == "team":
        return f"team:{getattr(request.meta, 'team_id', None) or ''}"
    if scope == "key":
        return f"key:{getattr(request.meta, 'key_id', None) or ''}"
    return ""


def cache_speed_segment(request: InternalRequest) -> str:
    """Anthropic speed fragment for L0 entry metadata (#1826).

    Empty when unset so pre-speed rows stay matchable by model/hash/all only.
    """
    speed = str(getattr(request.sampling, "speed", None) or "").strip().lower()
    if speed:
        return f"speed:{speed}"
    return ""


def cache_key(request: InternalRequest) -> str:
    parts = [
        normalize_messages(_messages_for_cache(request)),
        request.model,
        str(request.temperature),
        tools_schema_hash(request.tools),
        request.meta.tier_override or "",
        # Two requests asking for different max_tokens or seed are different
        # questions and must not share an entry (#161). Empty when the client
        # asked for nothing, so pre-#161 entries stay reachable.
        request.sampling.cache_fingerprint(),
    ]
    # Append only when scoped, so a trailing pipe does not move global hashes.
    segment = cache_scope_segment(request)
    if segment:
        parts.append(segment)
    # Message-threads create vs continue must not share L0 entries (#2093).
    from daari.router.anthropic_messages import thread_cache_token

    thread_tok = thread_cache_token(getattr(request.meta, "anthropic_thread", None))
    if thread_tok:
        parts.append(thread_tok)
    payload = "|".join(parts)
    return hashlib.sha256(payload.encode()).hexdigest()


class ExactCache:
    def __init__(
        self,
        path: str,
        enabled: bool = True,
        *,
        ttl_seconds: float = 0.0,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self.enabled = enabled
        self.ttl_seconds = ttl_seconds
        self._clock = clock or time.time
        self._path = path
        self._cache: Any = None

    def _store(self) -> Any:
        if self._cache is None:
            import diskcache

            self._cache = diskcache.Cache(self._path)
        return self._cache

    def _entry_expired(self, entry: Any, max_age: float | None) -> bool:
        ttl = max_age if max_age is not None else self.ttl_seconds
        if ttl <= 0:
            return False
        # Legacy entries (raw json string) carry no timestamp; treat as fresh.
        if not isinstance(entry, dict):
            return False
        stored_at = entry.get("t")
        if not isinstance(stored_at, (int, float)):
            return False
        return (self._clock() - stored_at) > ttl

    @staticmethod
    def _entry_value(entry: Any) -> str | None:
        if isinstance(entry, dict):
            value = entry.get("v")
            return value if isinstance(value, str) else None
        return entry if isinstance(entry, str) else None

    def get(self, request: InternalRequest, *, max_age: float | None = None) -> InternalResponse | None:
        if not self.enabled:
            return None
        key = cache_key(request)
        entry = self._store().get(key)
        if entry is None:
            return None
        if self._entry_expired(entry, max_age):
            self._store().delete(key)
            return None
        raw = self._entry_value(entry)
        if raw is None:
            return None
        from daari.security.at_rest import open_text

        return InternalResponse.model_validate_json(open_text(raw))

    def put(self, request: InternalRequest, response: InternalResponse) -> None:
        if not self.enabled:
            return
        from daari.security.at_rest import seal_text

        entry: dict[str, Any] = {
            "v": seal_text(response.model_dump_json()),
            "t": self._clock(),
        }
        segment = cache_scope_segment(request)
        if segment:
            entry["scope"] = segment
        speed = cache_speed_segment(request)
        if speed:
            entry["speed"] = speed
        self._store().set(cache_key(request), entry)

    def prune(self, *, dry_run: bool = False) -> int:
        """Remove expired entries; returns how many were removed."""
        if self.ttl_seconds <= 0:
            return 0
        store = self._store()
        removed = 0
        for key in list(store.iterkeys()):
            entry = store.get(key)
            if self._entry_expired(entry, None):
                if not dry_run:
                    store.delete(key)
                removed += 1
        return removed

    def invalidate(
        self,
        *,
        model: str | None = None,
        entry_hash: str | None = None,
        team_id: str | None = None,
        key_id: str | None = None,
        speed: str | None = None,
        dry_run: bool = False,
    ) -> int:
        """Drop entries by served model, cache key, tenant scope, speed, or everything."""
        if not self.enabled:
            return 0
        store = self._store()
        removed = 0
        for key in list(store.iterkeys()):
            key_s = key.decode() if isinstance(key, bytes) else str(key)
            entry = store.get(key)
            if entry_hash is not None and key_s != entry_hash:
                continue
            if model is not None and self._entry_model(entry) != model:
                continue
            if not self._entry_matches_scope(entry, team_id=team_id, key_id=key_id):
                continue
            if not self._entry_matches_speed(entry, speed=speed):
                continue
            if not dry_run:
                store.delete(key)
            removed += 1
        return removed

    @staticmethod
    def _entry_scope(entry: Any) -> str | None:
        if isinstance(entry, dict):
            scope = entry.get("scope")
            return scope if isinstance(scope, str) else None
        return None

    @staticmethod
    def _entry_speed(entry: Any) -> str | None:
        if isinstance(entry, dict):
            speed = entry.get("speed")
            return speed if isinstance(speed, str) else None
        return None

    def _entry_matches_scope(
        self,
        entry: Any,
        *,
        team_id: str | None,
        key_id: str | None,
    ) -> bool:
        if team_id is None and key_id is None:
            return True
        scope = self._entry_scope(entry)
        if team_id is not None and scope != f"team:{team_id}":
            return False
        if key_id is not None and scope != f"key:{key_id}":
            return False
        return True

    def _entry_matches_speed(self, entry: Any, *, speed: str | None) -> bool:
        if speed is None:
            return True
        wanted = str(speed).strip().lower()
        if not wanted:
            return True
        stored = self._entry_speed(entry)
        if stored is None:
            return False
        return stored == f"speed:{wanted}" or stored == wanted

    def _entry_model(self, entry: Any) -> str | None:
        raw = self._entry_value(entry)
        if not raw:
            return None
        try:
            from daari.security.at_rest import open_text

            data = json.loads(open_text(raw))
        except Exception:
            return None
        model = data.get("model") if isinstance(data, dict) else None
        return model if isinstance(model, str) else None
