"""Resolve Bearer / x-api-key into master or virtual-key claims (issue #111)."""

from __future__ import annotations

import hashlib
import hmac
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from daari.auth.virtual_keys import VirtualKey, VirtualKeyStore, effective_cache_scope


def store_enforces_auth(store: VirtualKeyStore | None) -> bool:
    """True when the VK store must not leave the gateway open (#1652).

    An unreachable Postgres backend still enforces auth (fail-closed). An empty
    healthy store does not.
    """
    if store is None or not getattr(store, "enabled", False):
        return False
    if getattr(store, "unreachable", False):
        return True
    try:
        return bool(store.list())
    except Exception as exc:
        # Import locally to avoid a hard dependency cycle for sqlite-only paths.
        from daari.auth.postgres_virtual_keys import PostgresBackendUnavailable

        if isinstance(exc, PostgresBackendUnavailable):
            return True
        raise


@dataclass
class AuthClaims:
    kind: str  # master | virtual
    key_id: str | None = None
    client_id: str | None = None
    tier_cap: str | None = None
    daily_budget_usd: float = 0.0
    monthly_budget_usd: float = 0.0
    virtual_key: VirtualKey | None = None
    boundary_profile: str | None = None
    # Named guardrails.profiles binding, key metadata first then team (#1548).
    guardrail_profile: str | None = None
    # Key or team metadata zero_retention; either true enforces (#2347).
    zero_retention: bool = False
    # Key or team metadata Safety Retention dials; either false tightens (#2540, #2553).
    allow_safety_retention_openai: bool | None = None
    allow_safety_retention_google: bool | None = None
    allow_safety_retention_other: bool | None = None
    region_pin: str | None = None
    # Raw allowlist (#708). Expanded against settings.model_groups at request time.
    allowed_models: tuple[str, ...] | None = None
    model_groups: tuple[str, ...] | None = None
    team_allowed_models: tuple[str, ...] | None = None
    team_model_groups: tuple[str, ...] | None = None
    # Effective cache isolation for this token (#768). global | team | key.
    cache_scope: str = "global"
    # Request-time team selection (#1107). None = key-pinned / default.
    selected_team_id: str | None = None
    # Team-scoped signal_overrides stamped at resolve / team select (#2050).
    team_signal_overrides: list[Any] | None = None
    # Team BYOK frontier binding (#2216).
    team_frontier_api_key: str | None = None
    team_frontier_pool: str | None = None
    team_frontier_is_exclusive: bool = False
    team_frontier_is_byok_only: bool = False
    team_frontier_is_required: bool = False
    team_frontier_allowed_models: tuple[str, ...] | None = None
    # True when claims came from resolve-grace cache during a PG blip (#2163).
    grace_served: bool = False
    # First matching app group id stamped during auth/budget resolution (#2530).
    app_group_id: str | None = None


@dataclass
class _GraceEntry:
    key: VirtualKey
    resolved_at: float


class ResolveGraceCache:
    """In-process last-known-good VK cache for Postgres resolve blips (#2163)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._entries: dict[str, _GraceEntry] = {}

    @staticmethod
    def hash_key(plaintext: str) -> str:
        return hashlib.sha256(plaintext.encode("utf-8")).hexdigest()

    def remember(self, plaintext: str, key: VirtualKey) -> None:
        digest = self.hash_key(plaintext)
        with self._lock:
            self._entries[digest] = _GraceEntry(key=key, resolved_at=time.monotonic())

    def lookup(
        self,
        plaintext: str,
        *,
        ttl_s: float,
        now: float | None = None,
    ) -> VirtualKey | None:
        if ttl_s <= 0 or not plaintext:
            return None
        digest = self.hash_key(plaintext)
        clock = time.monotonic() if now is None else now
        with self._lock:
            entry = self._entries.get(digest)
            if entry is None:
                return None
            if clock - entry.resolved_at > ttl_s:
                return None
            return entry.key


def extract_api_key(headers: Any) -> str:
    supplied = headers.get("x-api-key", "") or ""
    if not supplied:
        authorization = headers.get("authorization", "") or ""
        if authorization.lower().startswith("bearer "):
            supplied = authorization[len("bearer ") :].strip()
    return supplied


def normalize_master_keys(master_key: str | list[str] | None) -> list[str]:
    """Accepted master secrets. A string stays one key; a list is an overlap set."""
    if master_key is None:
        return []
    items = [master_key] if isinstance(master_key, str) else list(master_key)
    keys: list[str] = []
    for item in items:
        text = str(item).strip()
        if text:
            keys.append(text)
    return keys


def _constant_time_equals(supplied: str, candidate: str) -> bool:
    left = supplied.encode("utf-8")
    right = candidate.encode("utf-8")
    if len(left) != len(right):
        hmac.compare_digest(left, left)
        return False
    return hmac.compare_digest(left, right)


def master_key_matches(supplied: str, master_key: str | list[str] | None) -> bool:
    """True if `supplied` equals any configured master key. Checks every key."""
    if not supplied:
        return False
    matched = False
    for key in normalize_master_keys(master_key):
        matched = _constant_time_equals(supplied, key) or matched
    return matched


def apply_auth_claims_to_meta(
    meta: Any,
    claims: AuthClaims | None,
    *,
    model_groups: dict | None = None,
) -> None:
    """Fill RequestMeta defaults from a virtual key; explicit headers win."""
    if claims is None or claims.kind != "virtual":
        return
    if not meta.client_id and claims.client_id:
        meta.client_id = claims.client_id
    if not meta.tier_cap and claims.tier_cap:
        meta.tier_cap = claims.tier_cap
    # Key metadata no_frontier fences L6; header True already set wins.
    if not getattr(meta, "no_frontier", False):
        vk_meta = getattr(getattr(claims, "virtual_key", None), "metadata", None) or {}
        if isinstance(vk_meta, dict) and vk_meta.get("no_frontier") is True:
            meta.no_frontier = True
    if not getattr(meta, "boundary_profile", None) and claims.boundary_profile:
        meta.boundary_profile = claims.boundary_profile
    if getattr(claims, "guardrail_profile", None):
        meta.guardrail_profile = claims.guardrail_profile
    if getattr(claims, "zero_retention", False):
        meta.zero_retention = True
    if getattr(claims, "allow_safety_retention_openai", None) is False:
        meta.allow_safety_retention_openai = False
    if getattr(claims, "allow_safety_retention_google", None) is False:
        meta.allow_safety_retention_google = False
    if getattr(claims, "allow_safety_retention_other", None) is False:
        meta.allow_safety_retention_other = False
    if not getattr(meta, "region_pin", None) and claims.region_pin:
        meta.region_pin = claims.region_pin
    from daari.auth.model_access import patterns_from_claims

    key_patterns, team_patterns = patterns_from_claims(claims, model_groups)
    meta.key_model_patterns = key_patterns
    meta.team_model_patterns = team_patterns
    if not getattr(meta, "key_id", None) and claims.key_id:
        meta.key_id = claims.key_id
    team_id = getattr(getattr(claims, "virtual_key", None), "team_id", None)
    selected = getattr(claims, "selected_team_id", None)
    if selected:
        team_id = selected
    if not getattr(meta, "team_id", None) and team_id:
        meta.team_id = team_id
    app_group_id = getattr(claims, "app_group_id", None)
    if not getattr(meta, "app_group_id", None) and app_group_id:
        meta.app_group_id = app_group_id
    # Key / team BYOK frontier binding (#2216). Key wins over team.
    if getattr(meta, "frontier_api_key", None) is None and getattr(meta, "frontier_pool", None) is None:
        from daari.auth.frontier_binding import (
            binding_credential_source,
            binding_source,
            effective_binding,
            effective_byok_only,
            effective_exclusive,
            effective_required,
            resolve_coverage_patterns,
        )

        vk = getattr(claims, "virtual_key", None)
        key_api = getattr(vk, "frontier_api_key", None) if vk is not None else None
        key_pool = getattr(vk, "frontier_pool", None) if vk is not None else None
        key_exclusive = bool(getattr(vk, "frontier_is_exclusive", False)) if vk is not None else False
        key_byok_only = bool(getattr(vk, "frontier_is_byok_only", False)) if vk is not None else False
        key_required = bool(getattr(vk, "frontier_is_required", False)) if vk is not None else False
        team_api = getattr(claims, "team_frontier_api_key", None)
        team_pool = getattr(claims, "team_frontier_pool", None)
        team_exclusive = bool(getattr(claims, "team_frontier_is_exclusive", False))
        team_byok_only = bool(getattr(claims, "team_frontier_is_byok_only", False))
        team_required = bool(getattr(claims, "team_frontier_is_required", False))
        bound_key, bound_pool = effective_binding(
            key_api_key=key_api,
            key_pool=key_pool,
            team_api_key=team_api,
            team_pool=team_pool,
        )
        if bound_key:
            meta.frontier_api_key = bound_key
            meta.frontier_api_key_source = binding_source(key_api, team_api)
            # Ledger attribution of the signing credential (#2314).
            meta.frontier_credential_source = binding_credential_source(
                key_api_key=key_api, team_api_key=team_api
            )
        if bound_pool:
            meta.frontier_pool = bound_pool
            meta.frontier_pool_source = binding_source(key_pool, team_pool)
        if bound_key or bound_pool:
            meta.frontier_is_exclusive = effective_exclusive(
                key_api_key=key_api,
                key_pool=key_pool,
                key_exclusive=key_exclusive,
                team_api_key=team_api,
                team_pool=team_pool,
                team_exclusive=team_exclusive,
            )
            meta.frontier_is_byok_only = effective_byok_only(
                key_api_key=key_api,
                key_pool=key_pool,
                key_byok_only=key_byok_only,
                team_api_key=team_api,
                team_pool=team_pool,
                team_byok_only=team_byok_only,
            )
            meta.frontier_is_required = effective_required(
                key_api_key=key_api,
                key_pool=key_pool,
                key_required=key_required,
                team_api_key=team_api,
                team_pool=team_pool,
                team_required=team_required,
            )
            if key_api or key_pool:
                explicit = getattr(vk, "frontier_allowed_models", None) if vk is not None else None
                access = getattr(vk, "allowed_models", None) if vk is not None else None
            else:
                explicit = getattr(claims, "team_frontier_allowed_models", None)
                access = getattr(claims, "team_allowed_models", None)
            meta.frontier_allowed_models = resolve_coverage_patterns(
                explicit=explicit,
                access=access,
            )
    # Key / team signal_overrides (#2050). Empty list is intentional clear.
    if getattr(meta, "key_signal_overrides", None) is None:
        vk = getattr(claims, "virtual_key", None)
        key_rules = list(getattr(vk, "signal_overrides", None) or ())
        if key_rules:
            meta.key_signal_overrides = key_rules
    if getattr(meta, "team_signal_overrides", None) is None:
        team_rules = list(getattr(claims, "team_signal_overrides", None) or ())
        if team_rules:
            meta.team_signal_overrides = team_rules
    scope = getattr(claims, "cache_scope", None) or "global"
    if scope in {"team", "key"}:
        meta.cache_scope = scope


TEAM_HEADER = "x-daari-team"


def membership_subject(key: VirtualKey) -> str:
    """Stable subject for team entitlements: SSO sub, else client_id, else key_id."""
    meta = key.metadata or {}
    for field in ("sso_sub", "sub", "subject"):
        raw = meta.get(field)
        if raw:
            return str(raw).strip()
    return (key.client_id or key.key_id or "").strip()


def key_allows_team_override(key: VirtualKey) -> bool:
    meta = key.metadata or {}
    return bool(meta.get("allow_team_override"))


def resolve_team_header(
    headers: Any,
    claims: AuthClaims,
    store: VirtualKeyStore | None,
) -> tuple[str | None, dict[str, Any] | None]:
    """Apply optional ``X-Daari-Team`` selection (#1107).

    Returns ``(selected_team_id, error_payload)``. ``error_payload`` is set on
    403 cases (non-member or pinned-team override refused).
    """
    if claims.kind != "virtual" or claims.virtual_key is None or store is None:
        return None, None
    raw = ""
    if headers is not None:
        raw = str(headers.get(TEAM_HEADER) or headers.get("X-Daari-Team") or "").strip()
    if not raw:
        return None, None
    key = claims.virtual_key
    pinned = (key.team_id or "").strip()
    # Resolve name or id.
    team = store.get_team(raw) or store.get_team(name=raw)
    if team is None:
        return None, {
            "type": "permission_error",
            "code": "team_not_found",
            "message": f"Unknown team {raw!r}.",
        }
    wanted = team.team_id
    if pinned and wanted != pinned and not key_allows_team_override(key):
        return None, {
            "type": "permission_error",
            "code": "team_override_denied",
            "message": (
                "Virtual key is pinned to a team; set metadata.allow_team_override "
                "to select another."
            ),
        }
    subject = membership_subject(key)
    if not store.is_team_member(subject, wanted):
        return None, {
            "type": "permission_error",
            "code": "team_membership_required",
            "message": "Authenticated identity is not a member of the requested team.",
        }
    return wanted, None


def apply_selected_team(
    claims: AuthClaims,
    team_id: str,
    store: VirtualKeyStore,
) -> None:
    """Stamp ``selected_team_id`` and refresh team allowlist fields on claims."""
    claims.selected_team_id = team_id
    team = store.get_team(team_id)
    if team is None:
        return
    claims.team_allowed_models = team.allowed_models
    claims.team_model_groups = team.model_groups
    claims.team_signal_overrides = list(team.signal_overrides or ())
    claims.team_frontier_api_key = getattr(team, "frontier_api_key", None)
    claims.team_frontier_pool = getattr(team, "frontier_pool", None)
    claims.team_frontier_is_exclusive = bool(getattr(team, "frontier_is_exclusive", False))
    claims.team_frontier_is_byok_only = bool(getattr(team, "frontier_is_byok_only", False))
    claims.team_frontier_is_required = bool(getattr(team, "frontier_is_required", False))
    claims.team_frontier_allowed_models = getattr(team, "frontier_allowed_models", None)
    from daari.gateway.guardrails import resolve_profile_name

    key_meta = getattr(claims.virtual_key, "metadata", None) if claims.virtual_key else None
    claims.guardrail_profile = resolve_profile_name(key_meta, getattr(team, "metadata", None))
    from daari.auth.virtual_keys import (
        allow_safety_retention_google_for,
        allow_safety_retention_openai_for,
        allow_safety_retention_other_for,
        zero_retention_enforced,
    )

    claims.zero_retention = zero_retention_enforced(getattr(claims, "virtual_key", None), team)
    key_row = getattr(claims, "virtual_key", None)
    claims.allow_safety_retention_openai = allow_safety_retention_openai_for(key_row, team)
    claims.allow_safety_retention_google = allow_safety_retention_google_for(key_row, team)
    claims.allow_safety_retention_other = allow_safety_retention_other_for(key_row, team)
    team_scope = team.cache_scope
    key_scope = getattr(claims.virtual_key, "cache_scope", "global") if claims.virtual_key else "global"
    claims.cache_scope = effective_cache_scope(key_scope, team_scope)
    if not claims.region_pin and team.region_pin:
        claims.region_pin = team.region_pin


def _claims_from_virtual_key(
    key: VirtualKey,
    store: VirtualKeyStore | None,
    *,
    grace_served: bool = False,
) -> AuthClaims:
    """Build AuthClaims from a VirtualKey; team lookup skipped when store is down."""
    from daari.auth.virtual_keys import (
        allow_safety_retention_google_for,
        allow_safety_retention_openai_for,
        allow_safety_retention_other_for,
        zero_retention_enforced,
    )
    from daari.gateway.guardrails import resolve_profile_name

    if key.is_expired():
        return AuthClaims(
            kind="expired",
            key_id=key.key_id,
            client_id=key.client_id or key.key_id,
            virtual_key=key,
            grace_served=grace_served,
        )
    region_pin = key.region_pin
    team_allowed = None
    team_groups = None
    team_signal_overrides = None
    team_frontier_api_key = None
    team_frontier_pool = None
    team_frontier_is_exclusive = False
    team_frontier_is_byok_only = False
    team_frontier_is_required = False
    team_frontier_allowed_models = None
    team_metadata = None
    team_scope = "global"
    team_row = None
    if key.team_id and store is not None:
        try:
            team = store.get_team(key.team_id)
        except Exception:
            team = None
        if team is not None:
            team_row = team
            team_metadata = getattr(team, "metadata", None)
            if not region_pin and team.region_pin:
                region_pin = team.region_pin
            team_allowed = team.allowed_models
            team_groups = team.model_groups
            team_scope = team.cache_scope
            team_signal_overrides = list(team.signal_overrides or ())
            team_frontier_api_key = getattr(team, "frontier_api_key", None)
            team_frontier_pool = getattr(team, "frontier_pool", None)
            team_frontier_is_exclusive = bool(getattr(team, "frontier_is_exclusive", False))
            team_frontier_is_byok_only = bool(getattr(team, "frontier_is_byok_only", False))
            team_frontier_is_required = bool(getattr(team, "frontier_is_required", False))
            team_frontier_allowed_models = getattr(team, "frontier_allowed_models", None)
    return AuthClaims(
        kind="virtual",
        key_id=key.key_id,
        client_id=key.client_id or key.key_id,
        tier_cap=key.tier_cap,
        daily_budget_usd=key.daily_budget_usd,
        monthly_budget_usd=key.monthly_budget_usd,
        virtual_key=key,
        boundary_profile=(key.metadata or {}).get("boundary_profile"),
        guardrail_profile=resolve_profile_name(key.metadata, team_metadata),
        zero_retention=zero_retention_enforced(key, team_row),
        allow_safety_retention_openai=allow_safety_retention_openai_for(key, team_row),
        allow_safety_retention_google=allow_safety_retention_google_for(key, team_row),
        allow_safety_retention_other=allow_safety_retention_other_for(key, team_row),
        region_pin=region_pin,
        allowed_models=key.allowed_models,
        model_groups=key.model_groups,
        team_allowed_models=team_allowed,
        team_model_groups=team_groups,
        cache_scope=effective_cache_scope(key.cache_scope, team_scope),
        team_signal_overrides=team_signal_overrides,
        team_frontier_api_key=team_frontier_api_key,
        team_frontier_pool=team_frontier_pool,
        team_frontier_is_exclusive=team_frontier_is_exclusive,
        team_frontier_is_byok_only=team_frontier_is_byok_only,
        team_frontier_is_required=team_frontier_is_required,
        team_frontier_allowed_models=team_frontier_allowed_models,
        grace_served=grace_served,
    )


def resolve_auth(
    supplied: str,
    *,
    master_key: str | list[str] | None,
    store: VirtualKeyStore | None,
    grace_cache: ResolveGraceCache | None = None,
    grace_ttl_s: float = 0.0,
) -> AuthClaims | None:
    """Return claims when the key is valid, else None.

    Raises ``PostgresBackendUnavailable`` when the Postgres VK store is down
    so the gateway can fail closed (#1652). With ``grace_ttl_s`` > 0 and a
    populated ``grace_cache``, an unexpired last-known-good key is served
    instead (#2163); never for unknown/expired keys. Master-key auth is
    unchanged.
    """
    if master_key_matches(supplied, master_key):
        return AuthClaims(kind="master")
    if store is not None and store.enabled and supplied:
        from daari.auth.postgres_virtual_keys import PostgresBackendUnavailable

        try:
            key = store.resolve(supplied)
        except PostgresBackendUnavailable:
            if grace_cache is not None and grace_ttl_s > 0:
                cached = grace_cache.lookup(supplied, ttl_s=grace_ttl_s)
                if cached is not None and not cached.is_expired():
                    return _claims_from_virtual_key(
                        cached, store=None, grace_served=True
                    )
            raise
        if key is not None:
            if grace_cache is not None and grace_ttl_s > 0:
                grace_cache.remember(supplied, key)
            return _claims_from_virtual_key(key, store)
    # Auth required but nothing matched.
    if normalize_master_keys(master_key) or store_enforces_auth(store):
        return None
    # No master key and no virtual keys configured → open.
    return AuthClaims(kind="master")


def _team_cache_scope(store: VirtualKeyStore | None, team_id: str | None) -> str:
    if store is None or not team_id or not store.enabled:
        return "global"
    team = store.get_team(team_id)
    if team is None:
        return "global"
    return team.cache_scope


def introspect_token(
    token: str,
    *,
    master_key: str | list[str] | None,
    store: VirtualKeyStore | None,
) -> dict[str, Any]:
    """RFC 7662 introspection payload for a token (#618). Never returns secrets."""
    supplied = (token or "").strip()
    if not supplied:
        return {"active": False}
    if master_key_matches(supplied, master_key):
        return {
            "active": True,
            "username": "master",
            "token_type": "master",
        }
    if store is None or not store.enabled:
        return {"active": False}
    key = store.resolve(supplied)
    if key is None:
        return {"active": False}
    if key.is_expired():
        return {"active": False}
    payload: dict[str, Any] = {
        "active": True,
        "client_id": key.client_id or key.key_id,
        "username": key.name,
        "token_type": "virtual",
    }
    if key.expires_at:
        try:
            exp = datetime.fromisoformat(key.expires_at.replace("Z", "+00:00"))
            if exp.tzinfo is None:
                exp = exp.replace(tzinfo=timezone.utc)
            payload["exp"] = int(exp.timestamp())
        except ValueError:
            pass
    if key.team_id:
        payload["team_id"] = key.team_id
    if key.team_name:
        payload["team_name"] = key.team_name
    if key.tier_cap:
        payload["tier_cap"] = key.tier_cap
    if int(key.rpm or 0) > 0:
        payload["rpm"] = int(key.rpm)
    if int(key.tpm or 0) > 0:
        payload["tpm"] = int(key.tpm)
    if int(key.rpd or 0) > 0:
        payload["rpd"] = int(key.rpd)
    if int(getattr(key, "tpd", 0) or 0) > 0:
        payload["tpd"] = int(key.tpd)
    if int(getattr(key, "user_tpd", 0) or 0) > 0:
        payload["user_tpd"] = int(key.user_tpd)
    payload["cache_scope"] = effective_cache_scope(
        key.cache_scope,
        _team_cache_scope(store, key.team_id),
    )
    return payload
