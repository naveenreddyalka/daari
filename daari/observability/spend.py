"""Per-request spend rows for chargeback export (#709).

Opt-in. When `usage.spend.enabled` is false the store is never opened, so the
day-aggregated usage ledger stays byte-identical. SQLite is the default;
Postgres is used when `observability.backend` is postgres.
"""

from __future__ import annotations

import sqlite3
import threading
import uuid
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from daari.pricing import batch_factor as _batch_factor
from daari.pricing import cost_usd, is_ollama_cloud_model

FRONTIER_TIER = "L6"

_COLUMNS = (
    "ts",
    "request_id",
    "key_id",
    "team_id",
    "client_id",
    "user_id",
    "model",
    "provider",
    "tier",
    "input_tokens",
    "output_tokens",
    "cached_tokens",
    "cache_write_tokens",
    "cost_usd",
    "cost_avoided_usd",
    "cache_hit",
    "usage_speed",
    "service_tier",
    "completion_window",
    "credential_source",
    "frontier_slot_id",
    "bill_to",
    "app_group_id",
    "batch_factor",
)

EXPORT_FIELDS = (
    "timestamp",
    "request_id",
    "key_id",
    "team_id",
    "client_id",
    "user_id",
    "model",
    "model_group",
    "provider",
    "tier",
    "input_tokens",
    "output_tokens",
    "cached_tokens",
    "cache_write_tokens",
    "cost_usd",
    "cost_avoided_usd",
    "cache_hit",
    "usage_speed",
    "service_tier",
    "completion_window",
    "credential_source",
    "frontier_slot_id",
    "bill_to",
    "app_group_id",
    "batch_factor",
)

GROUP_BY_DIMS = (
    "model",
    "team",
    "key",
    "user",
    "tier",
    "usage_speed",
    "service_tier",
    "completion_window",
    "credential_source",
    "frontier_slot_id",
    "bill_to",
    "app_group",
    "batch_factor",
)
_GROUP_BY_COLUMNS = {
    "model": "model",
    "team": "team_id",
    "key": "key_id",
    "user": "user_id",
    "tier": "tier",
    "usage_speed": "usage_speed",
    "service_tier": "service_tier",
    "completion_window": "completion_window",
    "credential_source": "credential_source",
    "frontier_slot_id": "frontier_slot_id",
    "bill_to": "bill_to",
    "app_group": "app_group_id",
    "batch_factor": "batch_factor",
}

_SQLITE_SCHEMA = """
CREATE TABLE IF NOT EXISTS spend_requests (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    request_id TEXT NOT NULL,
    key_id TEXT NOT NULL DEFAULT '',
    team_id TEXT NOT NULL DEFAULT '',
    client_id TEXT NOT NULL DEFAULT '',
    user_id TEXT NOT NULL DEFAULT '',
    model TEXT NOT NULL DEFAULT '',
    provider TEXT NOT NULL DEFAULT '',
    tier TEXT NOT NULL DEFAULT '',
    input_tokens INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0,
    cached_tokens INTEGER NOT NULL DEFAULT 0,
    cache_write_tokens INTEGER NOT NULL DEFAULT 0,
    cost_usd REAL NOT NULL DEFAULT 0,
    cost_avoided_usd REAL NOT NULL DEFAULT 0,
    cache_hit INTEGER NOT NULL DEFAULT 0,
    usage_speed TEXT NOT NULL DEFAULT '',
    service_tier TEXT NOT NULL DEFAULT '',
    completion_window TEXT NOT NULL DEFAULT '',
    credential_source TEXT NOT NULL DEFAULT '',
    frontier_slot_id TEXT NOT NULL DEFAULT '',
    bill_to TEXT NOT NULL DEFAULT '',
    app_group_id TEXT NOT NULL DEFAULT '',
    batch_factor REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_spend_requests_ts ON spend_requests (ts);
CREATE INDEX IF NOT EXISTS idx_spend_requests_key ON spend_requests (key_id);
CREATE INDEX IF NOT EXISTS idx_spend_requests_team ON spend_requests (team_id);
"""

_POSTGRES_SCHEMA = """
CREATE TABLE IF NOT EXISTS spend_requests (
    id BIGSERIAL PRIMARY KEY,
    ts TEXT NOT NULL,
    request_id TEXT NOT NULL,
    key_id TEXT NOT NULL DEFAULT '',
    team_id TEXT NOT NULL DEFAULT '',
    client_id TEXT NOT NULL DEFAULT '',
    user_id TEXT NOT NULL DEFAULT '',
    model TEXT NOT NULL DEFAULT '',
    provider TEXT NOT NULL DEFAULT '',
    tier TEXT NOT NULL DEFAULT '',
    input_tokens INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0,
    cached_tokens INTEGER NOT NULL DEFAULT 0,
    cache_write_tokens INTEGER NOT NULL DEFAULT 0,
    cost_usd DOUBLE PRECISION NOT NULL DEFAULT 0,
    cost_avoided_usd DOUBLE PRECISION NOT NULL DEFAULT 0,
    cache_hit INTEGER NOT NULL DEFAULT 0,
    usage_speed TEXT NOT NULL DEFAULT '',
    service_tier TEXT NOT NULL DEFAULT '',
    completion_window TEXT NOT NULL DEFAULT '',
    credential_source TEXT NOT NULL DEFAULT '',
    frontier_slot_id TEXT NOT NULL DEFAULT '',
    bill_to TEXT NOT NULL DEFAULT '',
    app_group_id TEXT NOT NULL DEFAULT '',
    batch_factor DOUBLE PRECISION NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_spend_requests_ts ON spend_requests (ts);
CREATE INDEX IF NOT EXISTS idx_spend_requests_key ON spend_requests (key_id);
CREATE INDEX IF NOT EXISTS idx_spend_requests_team ON spend_requests (team_id);
"""

_SPEND_CACHE_WRITE_MIGRATE = (
    "ALTER TABLE spend_requests ADD COLUMN cache_write_tokens INTEGER NOT NULL DEFAULT 0"
)
_PG_SPEND_CACHE_WRITE_MIGRATE = (
    "ALTER TABLE spend_requests ADD COLUMN IF NOT EXISTS "
    "cache_write_tokens INTEGER NOT NULL DEFAULT 0"
)
_SPEND_USER_ID_MIGRATE = "ALTER TABLE spend_requests ADD COLUMN user_id TEXT NOT NULL DEFAULT ''"
_PG_SPEND_USER_ID_MIGRATE = (
    "ALTER TABLE spend_requests ADD COLUMN IF NOT EXISTS user_id TEXT NOT NULL DEFAULT ''"
)
_SPEND_PROVIDER_MIGRATE = (
    "ALTER TABLE spend_requests ADD COLUMN provider TEXT NOT NULL DEFAULT ''"
)
_SPEND_USAGE_SPEED_MIGRATE = (
    "ALTER TABLE spend_requests ADD COLUMN usage_speed TEXT NOT NULL DEFAULT ''"
)
_PG_SPEND_USAGE_SPEED_MIGRATE = (
    "ALTER TABLE spend_requests ADD COLUMN IF NOT EXISTS usage_speed TEXT NOT NULL DEFAULT ''"
)
_PG_SPEND_PROVIDER_MIGRATE = (
    "ALTER TABLE spend_requests ADD COLUMN IF NOT EXISTS provider TEXT NOT NULL DEFAULT ''"
)
_SPEND_SERVICE_TIER_MIGRATE = (
    "ALTER TABLE spend_requests ADD COLUMN service_tier TEXT NOT NULL DEFAULT ''"
)
_PG_SPEND_SERVICE_TIER_MIGRATE = (
    "ALTER TABLE spend_requests ADD COLUMN IF NOT EXISTS "
    "service_tier TEXT NOT NULL DEFAULT ''"
)
# Which credential signed L6 (global | team | key) + winning slot id (#2314).
_SPEND_CREDENTIAL_SOURCE_MIGRATE = (
    "ALTER TABLE spend_requests ADD COLUMN credential_source TEXT NOT NULL DEFAULT ''"
)
_PG_SPEND_CREDENTIAL_SOURCE_MIGRATE = (
    "ALTER TABLE spend_requests ADD COLUMN IF NOT EXISTS "
    "credential_source TEXT NOT NULL DEFAULT ''"
)
_SPEND_FRONTIER_SLOT_MIGRATE = (
    "ALTER TABLE spend_requests ADD COLUMN frontier_slot_id TEXT NOT NULL DEFAULT ''"
)
_PG_SPEND_FRONTIER_SLOT_MIGRATE = (
    "ALTER TABLE spend_requests ADD COLUMN IF NOT EXISTS "
    "frontier_slot_id TEXT NOT NULL DEFAULT ''"
)
_SPEND_COMPLETION_WINDOW_MIGRATE = (
    "ALTER TABLE spend_requests ADD COLUMN completion_window TEXT NOT NULL DEFAULT ''"
)
_PG_SPEND_COMPLETION_WINDOW_MIGRATE = (
    "ALTER TABLE spend_requests ADD COLUMN IF NOT EXISTS "
    "completion_window TEXT NOT NULL DEFAULT ''"
)
# Who pays Anthropic: platform | user_profile (#2403). Empty on pre-column rows.
_SPEND_BILL_TO_MIGRATE = (
    "ALTER TABLE spend_requests ADD COLUMN bill_to TEXT NOT NULL DEFAULT ''"
)
_PG_SPEND_BILL_TO_MIGRATE = (
    "ALTER TABLE spend_requests ADD COLUMN IF NOT EXISTS bill_to TEXT NOT NULL DEFAULT ''"
)
_SPEND_APP_GROUP_MIGRATE = (
    "ALTER TABLE spend_requests ADD COLUMN app_group_id TEXT NOT NULL DEFAULT ''"
)
_PG_SPEND_APP_GROUP_MIGRATE = (
    "ALTER TABLE spend_requests ADD COLUMN IF NOT EXISTS app_group_id TEXT NOT NULL DEFAULT ''"
)


# Provider batch multiplier applied to the row; 0 when none applied (#2771).
_SPEND_BATCH_FACTOR_MIGRATE = (
    "ALTER TABLE spend_requests ADD COLUMN batch_factor REAL NOT NULL DEFAULT 0"
)
_PG_SPEND_BATCH_FACTOR_MIGRATE = (
    "ALTER TABLE spend_requests ADD COLUMN IF NOT EXISTS "
    "batch_factor DOUBLE PRECISION NOT NULL DEFAULT 0"
)


@dataclass
class SpendContext:
    key_id: str = ""
    team_id: str = ""
    app_group_id: str = ""
    client_id: str = ""
    user_id: str = ""
    request_id: str = ""
    requested_model: str = ""
    service_tier: str | None = None
    region_pin: str | None = None
    usage_speed: str | None = None
    # Background Responses completion_window (``2h`` / ``8h``) (#2377).
    completion_window: str | None = None
    # Frontier provider whose batch discount prices this request (#2771).
    batch_provider: str | None = None
    inference_geo: str | None = None
    pricing: Any = None
    fallback_per_1k: float = 0.002
    reported_cost: float | None = None
    tool_cost_usd: float = 0.0
    # Per-tool counts that produced tool_cost_usd (#2197).
    tool_usage: dict[str, int] | None = None
    cached_tokens: int = 0
    cache_write_tokens: int = 0
    cache_ttl: str | None = None
    # Signing credential (global | team | key) and frontier slot id, stamped
    # by the frontier pool when a slot wins (#2314). Empty off L6.
    credential_source: str = ""
    frontier_slot_id: str = ""
    # Linked billing who-pays (#2403). ``user_profile`` = customer-paid.
    bill_to: str = ""
    # Catalog tokens/cost when usage zeros them for budget exclusion (#2403).
    catalog_input_tokens: int = 0
    catalog_output_tokens: int = 0


_spend_ctx: ContextVar[SpendContext | None] = ContextVar("daari_spend_ctx", default=None)


def bind_spend_context(ctx: SpendContext) -> Any:
    return _spend_ctx.set(ctx)


def current_spend_context() -> SpendContext | None:
    return _spend_ctx.get()


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def compute_request_usd(
    *,
    tier: str,
    model: str | None,
    input_tokens: int,
    output_tokens: int,
    cached_tokens: int,
    pricing: object,
    fallback_per_1k: float,
    reported_cost: float | None = None,
    service_tier: str | None = None,
    region_pin: str | None = None,
    usage_speed: str | None = None,
    completion_window: str | None = None,
    avoided_model: str | None = None,
    cache_write_tokens: int = 0,
    cache_ttl: str | None = None,
    tool_cost_usd: float = 0.0,
    batch_provider: str | None = None,
    inference_geo: str | None = None,
) -> tuple[float, float]:
    """Return (cost_usd, cost_avoided_usd).

    Local tiers cost $0. Ollama ``:cloud`` ids are billed on ollama.com even
    when the executor records a local tier, so they are metered like L6.
    """
    if (tier or "").upper() == FRONTIER_TIER or is_ollama_cloud_model(model):
        if reported_cost is not None:
            spent = float(reported_cost)
        else:
            spent = cost_usd(
                model,
                int(input_tokens),
                int(output_tokens),
                pricing,
                fallback_per_1k=fallback_per_1k,
                cached_input_tokens=int(cached_tokens),
                cache_write_tokens=int(cache_write_tokens),
                cache_ttl=cache_ttl,
                service_tier=service_tier,
                region_pin=region_pin,
                usage_speed=usage_speed,
                completion_window=completion_window,
                batch_provider=batch_provider if (tier or "").upper() == FRONTIER_TIER else None,
                inference_geo=inference_geo,
            )
            spent += max(0.0, float(tool_cost_usd or 0.0))
        return round(max(0.0, spent), 8), 0.0
    avoided = cost_usd(
        avoided_model or model,
        int(input_tokens),
        int(output_tokens),
        pricing,
        fallback_per_1k=fallback_per_1k,
        cached_input_tokens=int(cached_tokens),
        cache_write_tokens=int(cache_write_tokens),
        cache_ttl=cache_ttl,
        service_tier=service_tier,
        region_pin=region_pin,
        completion_window=completion_window,
    )
    return 0.0, round(max(0.0, avoided), 8)


def export_dict(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "timestamp": row["ts"],
        "request_id": row["request_id"],
        "key_id": row["key_id"],
        "team_id": row["team_id"],
        "client_id": row["client_id"],
        "user_id": row.get("user_id") or "",
        "model": row["model"],
        "model_group": row.get("model_group") or "",
        "provider": row.get("provider") or "",
        "tier": row["tier"],
        "input_tokens": int(row["input_tokens"]),
        "output_tokens": int(row["output_tokens"]),
        "cached_tokens": int(row["cached_tokens"]),
        "cache_write_tokens": int(row.get("cache_write_tokens") or 0),
        "cost_usd": float(row["cost_usd"]),
        "cost_avoided_usd": float(row["cost_avoided_usd"]),
        "cache_hit": bool(row["cache_hit"]),
        "usage_speed": row.get("usage_speed") or "",
        "service_tier": row.get("service_tier") or "",
        "completion_window": row.get("completion_window") or "",
        "credential_source": row.get("credential_source") or "",
        "frontier_slot_id": row.get("frontier_slot_id") or "",
        "bill_to": row.get("bill_to") or "",
        "app_group_id": row.get("app_group_id") or "",
        "batch_factor": float(row.get("batch_factor") or 0.0),
    }


def parse_group_by(raw: str | list[str] | None) -> list[str]:
    """Normalize ``model,service_tier`` / list into validated dim names."""
    if raw is None:
        return []
    if isinstance(raw, str):
        parts = [p.strip() for p in raw.split(",") if p.strip()]
    else:
        parts = [str(p).strip() for p in raw if str(p).strip()]
    unknown = [p for p in parts if p not in _GROUP_BY_COLUMNS]
    if unknown:
        raise ValueError(
            "group_by dims must be in "
            + ", ".join(GROUP_BY_DIMS)
            + f"; unknown: {', '.join(unknown)}"
        )
    # Preserve order, drop dupes.
    seen: set[str] = set()
    out: list[str] = []
    for part in parts:
        if part not in seen:
            seen.add(part)
            out.append(part)
    return out


def _bucket_expr(bucket: str | None, *, dialect: str = "sqlite") -> str | None:
    """UTC bucket SQL over ISO-8601 ``ts`` text (sqlite + postgres) (#2030).

    ``hour`` yields ``YYYY-MM-DDTHH``. Minute grain is out of scope (row blowup).
    ``dialect`` is accepted so both ledger backends share one helper; expressions
    stay ``substr`` because spend ``ts`` is TEXT on both backends.
    """
    if not bucket:
        return None
    key = bucket.strip().lower()
    _ = dialect  # sqlite and postgres share TEXT ts + substr
    if key == "day":
        return "substr(ts, 1, 10)"
    if key == "month":
        return "substr(ts, 1, 7)"
    if key == "hour":
        return "substr(ts, 1, 13)"
    raise ValueError("bucket must be day, month, or hour")


def annotate_model_group(
    row: dict[str, Any],
    catalog: dict[str, list[str]] | None,
) -> dict[str, Any]:
    """Attach primary matching model_group name for chargeback export (#1109)."""
    if row.get("model_group"):
        return row
    from daari.auth.model_access import groups_for_model

    groups = groups_for_model(str(row.get("model") or ""), catalog)
    out = dict(row)
    out["model_group"] = groups[0] if groups else ""
    return out


def _where(
    since: str,
    key_id: str | None,
    team_id: str | None,
    ph: str,
    tier: str | None = None,
    user_id: str | None = None,
    model: str | None = None,
    usage_speed: str | None = None,
    until: str | None = None,
) -> tuple[str, list[Any]]:
    clauses = [f"ts >= {ph}"]
    params: list[Any] = [since]
    if until:
        clauses.append(f"ts < {ph}")
        params.append(until)
    if key_id:
        clauses.append(f"key_id = {ph}")
        params.append(key_id)
    if team_id:
        clauses.append(f"team_id = {ph}")
        params.append(team_id)
    if user_id:
        clauses.append(f"user_id = {ph}")
        params.append(user_id)
    if tier:
        clauses.append(f"tier = {ph}")
        params.append(tier)
    if model:
        clauses.append(f"model LIKE {ph}")
        params.append(model)
    if usage_speed:
        clauses.append(f"usage_speed = {ph}")
        params.append(usage_speed)
    return " AND ".join(clauses), params


def _tuple_to_row(values: tuple[Any, ...]) -> dict[str, Any]:
    row = dict(zip(_COLUMNS, values, strict=True))
    row["cache_hit"] = bool(row["cache_hit"])
    return row


class SpendLedger:
    def __init__(self, path: str | Path, enabled: bool = True) -> None:
        self.path = Path(path).expanduser()
        self.enabled = enabled
        self._lock = threading.Lock()
        if not self.enabled:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self._connect() as conn:
                conn.executescript(_SQLITE_SCHEMA)
                self._migrate(conn)
        except Exception:
            self.enabled = False

    @staticmethod
    def _migrate(conn: sqlite3.Connection) -> None:
        columns = {row[1] for row in conn.execute("PRAGMA table_info(spend_requests)").fetchall()}
        if columns and "cache_write_tokens" not in columns:
            conn.execute(_SPEND_CACHE_WRITE_MIGRATE)
        if columns and "user_id" not in columns:
            conn.execute(_SPEND_USER_ID_MIGRATE)
        if columns and "provider" not in columns:
            conn.execute(_SPEND_PROVIDER_MIGRATE)
        if columns and "usage_speed" not in columns:
            conn.execute(_SPEND_USAGE_SPEED_MIGRATE)
        if columns and "service_tier" not in columns:
            conn.execute(_SPEND_SERVICE_TIER_MIGRATE)
        if columns and "credential_source" not in columns:
            conn.execute(_SPEND_CREDENTIAL_SOURCE_MIGRATE)
        if columns and "frontier_slot_id" not in columns:
            conn.execute(_SPEND_FRONTIER_SLOT_MIGRATE)
        if columns and "completion_window" not in columns:
            conn.execute(_SPEND_COMPLETION_WINDOW_MIGRATE)
        if columns and "bill_to" not in columns:
            conn.execute(_SPEND_BILL_TO_MIGRATE)
        if columns and "app_group_id" not in columns:
            conn.execute(_SPEND_APP_GROUP_MIGRATE)
        if columns and "batch_factor" not in columns:
            conn.execute(_SPEND_BATCH_FACTOR_MIGRATE)
        if columns:
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_spend_requests_user ON spend_requests (user_id)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_spend_requests_provider "
                "ON spend_requests (provider)"
            )

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self.path, timeout=5.0)

    def record(
        self,
        *,
        ts: str | None = None,
        request_id: str = "",
        key_id: str = "",
        team_id: str = "",
        client_id: str = "",
        user_id: str = "",
        model: str = "",
        provider: str = "",
        tier: str = "",
        input_tokens: int = 0,
        output_tokens: int = 0,
        cached_tokens: int = 0,
        cache_write_tokens: int = 0,
        cost_usd: float = 0.0,
        cost_avoided_usd: float = 0.0,
        cache_hit: bool = False,
        usage_speed: str = "",
        service_tier: str = "",
        completion_window: str = "",
        credential_source: str = "",
        frontier_slot_id: str = "",
        bill_to: str = "",
        app_group_id: str = "",
        batch_factor: float = 0.0,
    ) -> None:
        if not self.enabled:
            return
        from daari.observability.preauth_spend import is_preauth_refusal

        if is_preauth_refusal():
            return
        try:
            with self._lock, self._connect() as conn:
                conn.execute(
                    """
                    INSERT INTO spend_requests (
                        ts, request_id, key_id, team_id, client_id, user_id, model, provider, tier,
                        input_tokens, output_tokens, cached_tokens, cache_write_tokens,
                        cost_usd, cost_avoided_usd, cache_hit, usage_speed, service_tier,
                        completion_window, credential_source, frontier_slot_id, bill_to, app_group_id, batch_factor
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        ts or _now_iso(),
                        request_id or uuid.uuid4().hex[:16],
                        key_id or "",
                        team_id or "",
                        client_id or "",
                        user_id or "",
                        model or "",
                        provider or "",
                        tier or "",
                        max(0, int(input_tokens)),
                        max(0, int(output_tokens)),
                        max(0, int(cached_tokens)),
                        max(0, int(cache_write_tokens)),
                        float(cost_usd),
                        float(cost_avoided_usd),
                        1 if cache_hit else 0,
                        usage_speed or "",
                        service_tier or "",
                        completion_window or "",
                        credential_source or "",
                        frontier_slot_id or "",
                        bill_to or "",
                        app_group_id or "",
                        max(0.0, float(batch_factor or 0.0)),
                    ),
                )
        except Exception:
            pass

    def record_from_usage(self, ctx: SpendContext | None = None, **kwargs: Any) -> None:
        if not self.enabled:
            return
        from daari.observability.preauth_spend import is_preauth_refusal

        if is_preauth_refusal():
            return
        bound = ctx if ctx is not None else current_spend_context()
        bound = bound or SpendContext()
        served = kwargs.get("model") or bound.requested_model or ""
        price_model = bound.requested_model or served
        tokens_in = int(kwargs.get("input_tokens") or 0)
        tokens_out = int(kwargs.get("output_tokens") or 0)
        # Customer-paid: usage zeros tokens for budget exclusion; restore catalog (#2403).
        bill_to = str(
            kwargs.get("bill_to") or getattr(bound, "bill_to", "") or ""
        ).strip()
        if bill_to == "user_profile":
            catalog_in = int(getattr(bound, "catalog_input_tokens", 0) or 0)
            catalog_out = int(getattr(bound, "catalog_output_tokens", 0) or 0)
            if catalog_in or catalog_out:
                tokens_in = catalog_in
                tokens_out = catalog_out
            if bound.reported_cost is not None:
                kwargs = {**kwargs, "reported_cost": bound.reported_cost}
        cached = kwargs.get("cached_tokens")
        if cached is None:
            cached = bound.cached_tokens
        write = kwargs.get("cache_write_tokens")
        if write is None:
            write = bound.cache_write_tokens
        reported = kwargs.get("reported_cost")
        if reported is None:
            reported = bound.reported_cost
        batch_provider = getattr(bound, "batch_provider", None)
        factor = 0.0
        if batch_provider and str(kwargs.get("tier") or "").upper() == FRONTIER_TIER:
            applied = _batch_factor(batch_provider)
            factor = applied if applied != 1.0 else 0.0
        cost, avoided = compute_request_usd(
            tier=str(kwargs.get("tier") or ""),
            model=served,
            avoided_model=price_model,
            input_tokens=tokens_in,
            output_tokens=tokens_out,
            cached_tokens=int(cached or 0),
            cache_write_tokens=int(write or 0),
            cache_ttl=bound.cache_ttl,
            pricing=bound.pricing,
            fallback_per_1k=float(bound.fallback_per_1k or 0.002),
            reported_cost=reported,
            service_tier=bound.service_tier,
            region_pin=bound.region_pin,
            usage_speed=getattr(bound, "usage_speed", None),
            completion_window=getattr(bound, "completion_window", None),
            tool_cost_usd=float(getattr(bound, "tool_cost_usd", 0.0) or 0.0),
            batch_provider=batch_provider,
            inference_geo=getattr(bound, "inference_geo", None),
        )
        client = kwargs.get("client_id") or bound.client_id or ""
        user = kwargs.get("user_id")
        if user is None:
            user = bound.user_id
        self.record(
            ts=kwargs.get("ts"),
            request_id=bound.request_id or str(kwargs.get("request_id") or ""),
            key_id=bound.key_id or str(kwargs.get("key_id") or ""),
            team_id=bound.team_id or str(kwargs.get("team_id") or ""),
            client_id=str(client),
            user_id=str(user or ""),
            model=str(served),
            provider=str(kwargs.get("provider") or ""),
            tier=str(kwargs.get("tier") or ""),
            input_tokens=tokens_in,
            output_tokens=tokens_out,
            cached_tokens=int(cached or 0),
            cache_write_tokens=int(write or 0),
            cost_usd=cost,
            cost_avoided_usd=avoided,
            cache_hit=bool(kwargs.get("cache_hit")),
            usage_speed=str(getattr(bound, "usage_speed", None) or ""),
            service_tier=str(getattr(bound, "service_tier", None) or ""),
            completion_window=str(getattr(bound, "completion_window", None) or ""),
            credential_source=str(
                kwargs.get("credential_source") or getattr(bound, "credential_source", "") or ""
            ),
            frontier_slot_id=str(
                kwargs.get("frontier_slot_id") or getattr(bound, "frontier_slot_id", "") or ""
            ),
            bill_to=bill_to,
            app_group_id=str(
                kwargs.get("app_group_id") or getattr(bound, "app_group_id", "") or ""
            ),
            batch_factor=factor,
        )

    def count_rows(
        self,
        *,
        since: str,
        key_id: str | None = None,
        team_id: str | None = None,
        user_id: str | None = None,
        tier: str | None = None,
        model: str | None = None,
        usage_speed: str | None = None,
        until: str | None = None,
    ) -> int:
        if not self.enabled:
            return 0
        where, params = _where(
            since,
            key_id,
            team_id,
            "?",
            tier=tier,
            user_id=user_id,
            model=model,
            usage_speed=usage_speed,
            until=until,
        )
        sql = f"SELECT COUNT(*) FROM spend_requests WHERE {where}"
        try:
            with self._lock, self._connect() as conn:
                row = conn.execute(sql, params).fetchone()
            return int(row[0] or 0) if row else 0
        except Exception:
            return 0

    def iter_rows(
        self,
        *,
        since: str,
        key_id: str | None = None,
        team_id: str | None = None,
        user_id: str | None = None,
        tier: str | None = None,
        model: str | None = None,
        usage_speed: str | None = None,
        until: str | None = None,
        limit: int | None = None,
        offset: int | None = None,
    ) -> Iterator[dict[str, Any]]:
        if not self.enabled:
            return
        where, params = _where(
            since,
            key_id,
            team_id,
            "?",
            tier=tier,
            user_id=user_id,
            model=model,
            usage_speed=usage_speed,
            until=until,
        )
        sql = (
            "SELECT ts, request_id, key_id, team_id, client_id, user_id, model, provider, tier,"
            " input_tokens, output_tokens, cached_tokens, cache_write_tokens,"
            " cost_usd, cost_avoided_usd, cache_hit, usage_speed, service_tier,"
            " completion_window, credential_source, frontier_slot_id, bill_to, app_group_id, batch_factor"
            f" FROM spend_requests WHERE {where} ORDER BY ts, id"
        )
        if limit is not None:
            sql += " LIMIT ? OFFSET ?"
            params = [*params, max(0, int(limit)), max(0, int(offset or 0))]
        try:
            with self._lock, self._connect() as conn:
                cursor = conn.execute(sql, params)
                while True:
                    batch = cursor.fetchmany(200)
                    if not batch:
                        break
                    for values in batch:
                        yield _tuple_to_row(values)
        except Exception:
            return

    def grouped_report(
        self,
        *,
        since: str,
        group_by: list[str] | str,
        bucket: str | None = None,
        until: str | None = None,
        team_id: str | None = None,
        key_id: str | None = None,
        user_id: str | None = None,
        tier: str | None = None,
        model: str | None = None,
        usage_speed: str | None = None,
    ) -> list[dict[str, Any]]:
        """Multi-dimension spend rollup with optional day/month/hour UTC buckets (#1931, #2030)."""
        if not self.enabled:
            return []
        dims = parse_group_by(group_by)
        if not dims:
            raise ValueError("group_by requires at least one dimension")
        dialect = "postgres" if hasattr(self, "dsn") else "sqlite"
        bucket_sql = _bucket_expr(bucket, dialect=dialect)
        ph = "%s" if hasattr(self, "dsn") else "?"
        where, params = _where(
            since,
            key_id,
            team_id,
            ph,
            tier=tier,
            user_id=user_id,
            model=model,
            usage_speed=usage_speed,
            until=until,
        )
        select_cols: list[str] = []
        group_cols: list[str] = []
        out_keys: list[str] = []
        if bucket_sql:
            select_cols.append(f"{bucket_sql} AS bucket")
            group_cols.append(bucket_sql)
            out_keys.append("bucket")
        for dim in dims:
            col = _GROUP_BY_COLUMNS[dim]
            select_cols.append(col)
            group_cols.append(col)
            out_keys.append(dim)
        select_cols.extend(
            [
                "COUNT(*) AS requests",
                "SUM(input_tokens) AS input_tokens",
                "SUM(output_tokens) AS output_tokens",
                "SUM(cost_usd) AS cost_usd",
                "SUM(cost_avoided_usd) AS cost_avoided_usd",
            ]
        )
        sql = (
            f"SELECT {', '.join(select_cols)} FROM spend_requests WHERE {where}"
            f" GROUP BY {', '.join(group_cols)}"
            " ORDER BY SUM(cost_usd) DESC"
        )
        try:
            with self._lock, self._connect() as conn:
                if hasattr(self, "dsn"):
                    with conn.cursor() as cur:
                        cur.execute(sql, params)
                        rows = cur.fetchall()
                else:
                    rows = conn.execute(sql, params).fetchall()
        except Exception:
            return []
        results: list[dict[str, Any]] = []
        for values in rows:
            entry: dict[str, Any] = {}
            for idx, key in enumerate(out_keys):
                entry[key] = values[idx] or ""
            base = len(out_keys)
            entry["requests"] = int(values[base] or 0)
            entry["input_tokens"] = int(values[base + 1] or 0)
            entry["output_tokens"] = int(values[base + 2] or 0)
            entry["cost_usd"] = float(values[base + 3] or 0.0)
            entry["cost_avoided_usd"] = float(values[base + 4] or 0.0)
            results.append(entry)
        return results

    def by_user(
        self,
        *,
        since: str,
        team_id: str | None = None,
        key_id: str | None = None,
    ) -> list[dict[str, Any]]:
        """Member×spend rollup for a window (#1132)."""
        if not self.enabled:
            return []
        where, params = _where(since, key_id, team_id, "?")
        sql = (
            "SELECT user_id, team_id, COUNT(*), SUM(cost_usd), SUM(cost_avoided_usd)"
            f" FROM spend_requests WHERE {where}"
            " GROUP BY user_id, team_id ORDER BY SUM(cost_usd) DESC, user_id"
        )
        try:
            with self._lock, self._connect() as conn:
                rows = conn.execute(sql, params).fetchall()
        except Exception:
            return []
        return [
            {
                "user_id": user or "",
                "team_id": team or "",
                "requests": int(requests or 0),
                "cost_usd": float(cost or 0.0),
                "cost_avoided_usd": float(avoided or 0.0),
            }
            for user, team, requests, cost, avoided in rows
        ]

    def by_tool(
        self,
        *,
        since: str,
        team_id: str | None = None,
        key_id: str | None = None,
    ) -> list[dict[str, Any]]:
        """Tool/provider×spend rollup for a window (#1217).

        Groups by ``provider`` when set (MCP metering ids like ``mcp:weather``),
        otherwise by ``model`` so chat rows stay attributable.
        """
        if not self.enabled:
            return []
        where, params = _where(since, key_id, team_id, "?")
        tool_expr = "CASE WHEN provider != '' THEN provider ELSE model END"
        sql = (
            f"SELECT {tool_expr} AS tool, COUNT(*), SUM(cost_usd), SUM(cost_avoided_usd)"
            f" FROM spend_requests WHERE {where}"
            f" GROUP BY {tool_expr} ORDER BY SUM(cost_usd) DESC, tool"
        )
        try:
            with self._lock, self._connect() as conn:
                rows = conn.execute(sql, params).fetchall()
        except Exception:
            return []
        return [
            {
                "tool": tool or "",
                "requests": int(requests or 0),
                "cost_usd": float(cost or 0.0),
                "cost_avoided_usd": float(avoided or 0.0),
            }
            for tool, requests, cost, avoided in rows
        ]

    def by_credential(
        self,
        *,
        since: str,
        team_id: str | None = None,
        key_id: str | None = None,
        until: str | None = None,
    ) -> list[dict[str, Any]]:
        """Frontier spend split by signing credential × slot for invoice reconciliation (#2314).

        Rows written before the column existed show ``credential_source``
        ``""`` so operators can see what predates attribution.
        """
        if not self.enabled:
            return []
        ph = "%s" if hasattr(self, "dsn") else "?"
        where, params = _where(since, key_id, team_id, ph, until=until)
        sql = (
            "SELECT credential_source, frontier_slot_id, COUNT(*), SUM(cost_usd),"
            " SUM(cost_avoided_usd) FROM spend_requests"
            f" WHERE {where} AND (credential_source != '' OR tier = '{FRONTIER_TIER}')"
            " GROUP BY credential_source, frontier_slot_id"
            " ORDER BY SUM(cost_usd) DESC, credential_source, frontier_slot_id"
        )
        try:
            with self._lock, self._connect() as conn:
                if hasattr(self, "dsn"):
                    with conn.cursor() as cur:
                        cur.execute(sql, params)
                        rows = cur.fetchall()
                else:
                    rows = conn.execute(sql, params).fetchall()
        except Exception:
            return []
        return [
            {
                "credential_source": source or "",
                "frontier_slot_id": slot or "",
                "requests": int(requests or 0),
                "cost_usd": float(cost or 0.0),
                "cost_avoided_usd": float(avoided or 0.0),
            }
            for source, slot, requests, cost, avoided in rows
        ]

    def prune_before(self, cutoff_iso: str, *, dry_run: bool = False) -> int:
        if not self.enabled:
            return 0
        try:
            with self._lock, self._connect() as conn:
                count = conn.execute(
                    "SELECT COUNT(*) FROM spend_requests WHERE ts < ?",
                    (cutoff_iso,),
                ).fetchone()[0]
                if not dry_run and count:
                    conn.execute("DELETE FROM spend_requests WHERE ts < ?", (cutoff_iso,))
                return int(count)
        except Exception:
            return 0

    def model_key_team_counts(self, *, since_iso: str) -> list[dict[str, Any]]:
        """Request counts by model, key, and team since an ISO timestamp (#2346)."""
        if not self.enabled:
            return []
        try:
            with self._lock, self._connect() as conn:
                rows = conn.execute(
                    "SELECT model, key_id, team_id, COUNT(*) FROM spend_requests"
                    " WHERE ts >= ? GROUP BY model, key_id, team_id",
                    (since_iso,),
                ).fetchall()
        except Exception:
            return []
        return [
            {
                "model": str(model or ""),
                "key_id": str(key_id or ""),
                "team_id": str(team_id or ""),
                "requests": int(count or 0),
            }
            for model, key_id, team_id, count in rows
            if int(count or 0) > 0
        ]

    def erase_subject(
        self,
        *,
        key_id: str | None = None,
        team_id: str | None = None,
        client_id: str | None = None,
        user_id: str | None = None,
        dry_run: bool = False,
    ) -> int:
        """Delete spend rows for a subject (#1130, #1170).

        Prefer a single column when ``key_id`` / ``team_id`` is set. For
        ``--user``, pass ``user_id`` and optionally ``client_id`` so rows
        attributed either way are cleared (OR).
        """
        if not self.enabled:
            return 0
        clauses: list[str] = []
        params: list[str] = []
        if key_id:
            clauses.append("key_id = ?")
            params.append(key_id)
        elif team_id:
            clauses.append("team_id = ?")
            params.append(team_id)
        else:
            if user_id:
                clauses.append("user_id = ?")
                params.append(user_id)
            if client_id:
                clauses.append("client_id = ?")
                params.append(client_id)
        if not clauses:
            return 0
        where = " OR ".join(clauses)
        try:
            with self._lock, self._connect() as conn:
                count = conn.execute(
                    f"SELECT COUNT(*) FROM spend_requests WHERE {where}",
                    params,
                ).fetchone()[0]
                if not dry_run and count:
                    conn.execute(
                        f"DELETE FROM spend_requests WHERE {where}",
                        params,
                    )
                return int(count)
        except Exception:
            return 0


class PostgresSpendLedger(SpendLedger):
    """Duck-types SpendLedger against observability.postgres_url."""

    def __init__(self, dsn: str, enabled: bool = True) -> None:
        self.dsn = dsn
        self.path = dsn
        self.enabled = enabled
        self._lock = threading.Lock()
        if not self.enabled:
            return
        try:
            with self._connect() as conn:
                with conn.cursor() as cur:
                    for statement in _POSTGRES_SCHEMA.split(";"):
                        sql = statement.strip()
                        if sql:
                            cur.execute(sql)
                    cur.execute(_PG_SPEND_CACHE_WRITE_MIGRATE)
                    cur.execute(_PG_SPEND_USER_ID_MIGRATE)
                    cur.execute(_PG_SPEND_PROVIDER_MIGRATE)
                    cur.execute(_PG_SPEND_USAGE_SPEED_MIGRATE)
                    cur.execute(_PG_SPEND_SERVICE_TIER_MIGRATE)
                    cur.execute(_PG_SPEND_CREDENTIAL_SOURCE_MIGRATE)
                    cur.execute(_PG_SPEND_FRONTIER_SLOT_MIGRATE)
                    cur.execute(_PG_SPEND_COMPLETION_WINDOW_MIGRATE)
                    cur.execute(_PG_SPEND_BILL_TO_MIGRATE)
                    cur.execute(_PG_SPEND_APP_GROUP_MIGRATE)
                    cur.execute(_PG_SPEND_BATCH_FACTOR_MIGRATE)
                    cur.execute(
                        "CREATE INDEX IF NOT EXISTS idx_spend_requests_user "
                        "ON spend_requests (user_id)"
                    )
                    cur.execute(
                        "CREATE INDEX IF NOT EXISTS idx_spend_requests_provider "
                        "ON spend_requests (provider)"
                    )
                conn.commit()
        except Exception:
            self.enabled = False

    def _connect(self) -> Any:
        from daari.gateway.pg_pool import pooled_connection

        return pooled_connection(self.dsn)

    def record(
        self,
        *,
        ts: str | None = None,
        request_id: str = "",
        key_id: str = "",
        team_id: str = "",
        client_id: str = "",
        user_id: str = "",
        model: str = "",
        provider: str = "",
        tier: str = "",
        input_tokens: int = 0,
        output_tokens: int = 0,
        cached_tokens: int = 0,
        cache_write_tokens: int = 0,
        cost_usd: float = 0.0,
        cost_avoided_usd: float = 0.0,
        cache_hit: bool = False,
        usage_speed: str = "",
        service_tier: str = "",
        completion_window: str = "",
        credential_source: str = "",
        frontier_slot_id: str = "",
        bill_to: str = "",
        app_group_id: str = "",
        batch_factor: float = 0.0,
    ) -> None:
        if not self.enabled:
            return
        from daari.observability.preauth_spend import is_preauth_refusal

        if is_preauth_refusal():
            return
        try:
            with self._lock, self._connect() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        INSERT INTO spend_requests (
                            ts, request_id, key_id, team_id, client_id, user_id, model, provider, tier,
                            input_tokens, output_tokens, cached_tokens, cache_write_tokens,
                            cost_usd, cost_avoided_usd, cache_hit, usage_speed, service_tier,
                            completion_window, credential_source, frontier_slot_id, bill_to, app_group_id, batch_factor
                        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                                  %s, %s, %s, %s, %s, %s, %s)
                        """,
                        (
                            ts or _now_iso(),
                            request_id or uuid.uuid4().hex[:16],
                            key_id or "",
                            team_id or "",
                            client_id or "",
                            user_id or "",
                            model or "",
                            provider or "",
                            tier or "",
                            max(0, int(input_tokens)),
                            max(0, int(output_tokens)),
                            max(0, int(cached_tokens)),
                            max(0, int(cache_write_tokens)),
                            float(cost_usd),
                            float(cost_avoided_usd),
                            1 if cache_hit else 0,
                            usage_speed or "",
                            service_tier or "",
                            completion_window or "",
                            credential_source or "",
                            frontier_slot_id or "",
                            bill_to or "",
                            app_group_id or "",
                            max(0.0, float(batch_factor or 0.0)),
                        ),
                    )
                conn.commit()
        except Exception:
            pass

    def count_rows(
        self,
        *,
        since: str,
        key_id: str | None = None,
        team_id: str | None = None,
        user_id: str | None = None,
        tier: str | None = None,
        model: str | None = None,
        usage_speed: str | None = None,
        until: str | None = None,
    ) -> int:
        if not self.enabled:
            return 0
        where, params = _where(
            since,
            key_id,
            team_id,
            "%s",
            tier=tier,
            user_id=user_id,
            model=model,
            usage_speed=usage_speed,
            until=until,
        )
        sql = f"SELECT COUNT(*) FROM spend_requests WHERE {where}"
        try:
            with self._lock, self._connect() as conn:
                with conn.cursor() as cur:
                    cur.execute(sql, params)
                    row = cur.fetchone()
            return int(row[0] or 0) if row else 0
        except Exception:
            return 0

    def iter_rows(
        self,
        *,
        since: str,
        key_id: str | None = None,
        team_id: str | None = None,
        user_id: str | None = None,
        tier: str | None = None,
        model: str | None = None,
        usage_speed: str | None = None,
        until: str | None = None,
        limit: int | None = None,
        offset: int | None = None,
    ) -> Iterator[dict[str, Any]]:
        if not self.enabled:
            return
        where, params = _where(
            since,
            key_id,
            team_id,
            "%s",
            tier=tier,
            user_id=user_id,
            model=model,
            usage_speed=usage_speed,
            until=until,
        )
        sql = (
            "SELECT ts, request_id, key_id, team_id, client_id, user_id, model, provider, tier,"
            " input_tokens, output_tokens, cached_tokens, cache_write_tokens,"
            " cost_usd, cost_avoided_usd, cache_hit, usage_speed, service_tier,"
            " completion_window, credential_source, frontier_slot_id, bill_to, app_group_id, batch_factor"
            f" FROM spend_requests WHERE {where} ORDER BY ts, id"
        )
        if limit is not None:
            sql += " LIMIT %s OFFSET %s"
            params = [*params, max(0, int(limit)), max(0, int(offset or 0))]
        try:
            with self._lock, self._connect() as conn:
                with conn.cursor() as cur:
                    cur.execute(sql, params)
                    while True:
                        batch = cur.fetchmany(200)
                        if not batch:
                            break
                        for values in batch:
                            yield _tuple_to_row(values)
        except Exception:
            return

    def by_user(
        self,
        *,
        since: str,
        team_id: str | None = None,
        key_id: str | None = None,
    ) -> list[dict[str, Any]]:
        if not self.enabled:
            return []
        where, params = _where(since, key_id, team_id, "%s")
        sql = (
            "SELECT user_id, team_id, COUNT(*), SUM(cost_usd), SUM(cost_avoided_usd)"
            f" FROM spend_requests WHERE {where}"
            " GROUP BY user_id, team_id ORDER BY SUM(cost_usd) DESC, user_id"
        )
        try:
            with self._lock, self._connect() as conn:
                with conn.cursor() as cur:
                    cur.execute(sql, params)
                    rows = cur.fetchall()
        except Exception:
            return []
        return [
            {
                "user_id": user or "",
                "team_id": team or "",
                "requests": int(requests or 0),
                "cost_usd": float(cost or 0.0),
                "cost_avoided_usd": float(avoided or 0.0),
            }
            for user, team, requests, cost, avoided in rows
        ]

    def by_tool(
        self,
        *,
        since: str,
        team_id: str | None = None,
        key_id: str | None = None,
    ) -> list[dict[str, Any]]:
        if not self.enabled:
            return []
        where, params = _where(since, key_id, team_id, "%s")
        tool_expr = "CASE WHEN provider != '' THEN provider ELSE model END"
        sql = (
            f"SELECT {tool_expr} AS tool, COUNT(*), SUM(cost_usd), SUM(cost_avoided_usd)"
            f" FROM spend_requests WHERE {where}"
            f" GROUP BY {tool_expr} ORDER BY SUM(cost_usd) DESC, tool"
        )
        try:
            with self._lock, self._connect() as conn:
                with conn.cursor() as cur:
                    cur.execute(sql, params)
                    rows = cur.fetchall()
        except Exception:
            return []
        return [
            {
                "tool": tool or "",
                "requests": int(requests or 0),
                "cost_usd": float(cost or 0.0),
                "cost_avoided_usd": float(avoided or 0.0),
            }
            for tool, requests, cost, avoided in rows
        ]

    def prune_before(self, cutoff_iso: str, *, dry_run: bool = False) -> int:
        if not self.enabled:
            return 0
        try:
            with self._lock, self._connect() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "SELECT COUNT(*) FROM spend_requests WHERE ts < %s",
                        (cutoff_iso,),
                    )
                    count = int(cur.fetchone()[0])
                    if not dry_run and count:
                        cur.execute(
                            "DELETE FROM spend_requests WHERE ts < %s",
                            (cutoff_iso,),
                        )
                conn.commit()
                return count
        except Exception:
            return 0

    def model_key_team_counts(self, *, since_iso: str) -> list[dict[str, Any]]:
        """Request counts by model, key, and team since an ISO timestamp (#2346)."""
        if not self.enabled:
            return []
        try:
            with self._lock, self._connect() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "SELECT model, key_id, team_id, COUNT(*) FROM spend_requests"
                        " WHERE ts >= %s GROUP BY model, key_id, team_id",
                        (since_iso,),
                    )
                    rows = cur.fetchall()
        except Exception:
            return []
        return [
            {
                "model": str(model or ""),
                "key_id": str(key_id or ""),
                "team_id": str(team_id or ""),
                "requests": int(count or 0),
            }
            for model, key_id, team_id, count in rows
            if int(count or 0) > 0
        ]

    def erase_subject(
        self,
        *,
        key_id: str | None = None,
        team_id: str | None = None,
        client_id: str | None = None,
        user_id: str | None = None,
        dry_run: bool = False,
    ) -> int:
        if not self.enabled:
            return 0
        clauses: list[str] = []
        params: list[str] = []
        if key_id:
            clauses.append("key_id = %s")
            params.append(key_id)
        elif team_id:
            clauses.append("team_id = %s")
            params.append(team_id)
        else:
            if user_id:
                clauses.append("user_id = %s")
                params.append(user_id)
            if client_id:
                clauses.append("client_id = %s")
                params.append(client_id)
        if not clauses:
            return 0
        where = " OR ".join(clauses)
        try:
            with self._lock, self._connect() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        f"SELECT COUNT(*) FROM spend_requests WHERE {where}",
                        params,
                    )
                    count = int(cur.fetchone()[0])
                    if not dry_run and count:
                        cur.execute(
                            f"DELETE FROM spend_requests WHERE {where}",
                            params,
                        )
                conn.commit()
                return count
        except Exception:
            return 0


def install_spend_hook(usage_ledger: Any, spend_ledger: Any) -> None:
    """Attach a best-effort callback. No-op when the spend log is off."""
    if usage_ledger is None or spend_ledger is None or not getattr(spend_ledger, "enabled", False):
        return

    def _hook(**kwargs: Any) -> None:
        try:
            spend_ledger.record_from_usage(current_spend_context(), **kwargs)
        except Exception:
            pass

    usage_ledger.on_recorded = _hook


def spend_ledger_from_settings(settings: Any) -> SpendLedger:
    spend = settings.usage.spend
    enabled = bool(getattr(spend, "enabled", False))
    backend = getattr(settings.observability, "backend", "sqlite")
    url = (getattr(settings.observability, "postgres_url", "") or "").strip()
    if backend == "postgres" and url:
        return PostgresSpendLedger(url, enabled=enabled)
    return SpendLedger(Path(spend.path).expanduser(), enabled=enabled)
