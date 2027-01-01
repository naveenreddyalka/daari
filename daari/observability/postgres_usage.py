"""Postgres-backed usage ledger for stateless gateway replicas (issue #116).

Duck-types UsageLedger. Requires optional `psycopg[binary]` (daari[postgres]).
"""

from __future__ import annotations

import threading
from datetime import datetime, timedelta, timezone
from typing import Any

from daari.observability.ledger_queue import LedgerWriteQueue
from daari.observability.preauth_spend import is_preauth_refusal
from daari.observability.usage import (
    DEFAULT_ROLLUP_LIMIT,
    FRONTIER_TIER,
    LEDGER_WRITE_QUEUE_MAX,
    _bound_rollup,
    _empty_totals,
    batch_discount_share,
    notify_recorded,
)

_BILLABLE_CHARS_SQL = "prompt_chars + completion_chars - batch_discount_chars"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS usage (
    day TEXT NOT NULL,
    tier TEXT NOT NULL,
    requests INTEGER NOT NULL DEFAULT 0,
    cache_hits INTEGER NOT NULL DEFAULT 0,
    prompt_chars INTEGER NOT NULL DEFAULT 0,
    completion_chars INTEGER NOT NULL DEFAULT 0,
    cached_tokens INTEGER NOT NULL DEFAULT 0,
    cache_write_tokens INTEGER NOT NULL DEFAULT 0,
    batch_discount_chars DOUBLE PRECISION NOT NULL DEFAULT 0,
    PRIMARY KEY (day, tier)
);
CREATE TABLE IF NOT EXISTS client_usage (
    day TEXT NOT NULL,
    client_id TEXT NOT NULL,
    tier TEXT NOT NULL,
    requests INTEGER NOT NULL DEFAULT 0,
    cache_hits INTEGER NOT NULL DEFAULT 0,
    prompt_chars INTEGER NOT NULL DEFAULT 0,
    completion_chars INTEGER NOT NULL DEFAULT 0,
    cached_tokens INTEGER NOT NULL DEFAULT 0,
    cache_write_tokens INTEGER NOT NULL DEFAULT 0,
    batch_discount_chars DOUBLE PRECISION NOT NULL DEFAULT 0,
    PRIMARY KEY (day, client_id, tier)
);
CREATE TABLE IF NOT EXISTS user_usage (
    day TEXT NOT NULL,
    client_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    tier TEXT NOT NULL,
    requests INTEGER NOT NULL DEFAULT 0,
    cache_hits INTEGER NOT NULL DEFAULT 0,
    prompt_chars INTEGER NOT NULL DEFAULT 0,
    completion_chars INTEGER NOT NULL DEFAULT 0,
    cached_tokens INTEGER NOT NULL DEFAULT 0,
    cache_write_tokens INTEGER NOT NULL DEFAULT 0,
    batch_discount_chars DOUBLE PRECISION NOT NULL DEFAULT 0,
    PRIMARY KEY (day, client_id, user_id, tier)
);
CREATE TABLE IF NOT EXISTS budget_window_state (
    scope TEXT NOT NULL,
    scope_id TEXT NOT NULL,
    duration TEXT NOT NULL,
    period_id TEXT NOT NULL,
    carry_usd DOUBLE PRECISION NOT NULL DEFAULT 0,
    PRIMARY KEY (scope, scope_id, duration)
);
"""

_CACHE_COLUMN_MIGRATIONS = (
    "ALTER TABLE usage ADD COLUMN IF NOT EXISTS cached_tokens INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE usage ADD COLUMN IF NOT EXISTS cache_write_tokens INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE client_usage ADD COLUMN IF NOT EXISTS cached_tokens INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE client_usage ADD COLUMN IF NOT EXISTS cache_write_tokens INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE user_usage ADD COLUMN IF NOT EXISTS cached_tokens INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE user_usage ADD COLUMN IF NOT EXISTS cache_write_tokens INTEGER NOT NULL DEFAULT 0",
    *(
        f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS"
        " batch_discount_chars DOUBLE PRECISION NOT NULL DEFAULT 0"
        for table in ("usage", "client_usage", "user_usage")
    ),
)


def _today() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


class PostgresUsageLedger(LedgerWriteQueue):
    def __init__(
        self, dsn: str, enabled: bool = True, *, queue_max: int = LEDGER_WRITE_QUEUE_MAX
    ) -> None:
        self.dsn = dsn
        self.enabled = enabled
        self.path = dsn  # Compatibility with code that logs ledger.path
        self.unreachable = False
        self._budget_degraded = False
        self._budget_degrade_mode: str | None = None
        self._lock = threading.Lock()
        if self.enabled:
            try:
                with self._connect() as conn:
                    with conn.cursor() as cur:
                        cur.execute(_SCHEMA)
                        for statement in _CACHE_COLUMN_MIGRATIONS:
                            cur.execute(statement)
                    conn.commit()
            except Exception:
                # Spend reads soft-allow with a signal; keep enabled so pre-checks run (#1652).
                self.unreachable = True
                self.enabled = True
                self._mark_budget_degraded()
        self._init_write_queue(enabled=self.enabled, queue_max=queue_max)

    def _connect(self) -> Any:
        try:
            import psycopg
        except ImportError as exc:
            raise RuntimeError(
                "observability.backend=postgres requires psycopg — "
                "pip install 'psycopg[binary]>=3' (or daari[postgres])"
            ) from exc
        return psycopg.connect(self.dsn)

    def _mark_budget_degraded(self) -> None:
        self._budget_degraded = True
        self._budget_degrade_mode = "soft_allow"
        self.unreachable = True

    def budget_degrade_snapshot(self) -> dict[str, Any]:
        return {
            "degraded": bool(self._budget_degraded),
            "degrade_mode": self._budget_degrade_mode,
        }

    def probe(self) -> str:
        """Return ``ok`` or the exception type name for ``/ready`` / doctor (#1652)."""
        try:
            with self._connect() as conn:
                with conn.cursor() as cur:
                    cur.execute("SELECT 1")
            self.unreachable = False
            return "ok"
        except Exception as exc:
            self.unreachable = True
            return type(exc).__name__

    def record(
        self,
        *,
        tier: str,
        cache_hit: bool = False,
        prompt_chars: int = 0,
        completion_chars: int = 0,
        day: str | None = None,
        client_id: str | None = None,
        user_id: str | None = None,
        model: str | None = None,
        provider: str | None = None,
        input_tokens: int | None = None,
        output_tokens: int | None = None,
        cached_tokens: int | None = None,
        cache_write_tokens: int | None = None,
        reported_cost: float | None = None,
        batch_factor: float | None = None,
    ) -> None:
        if is_preauth_refusal():
            return
        tokens_in = max(0, input_tokens if input_tokens is not None else prompt_chars // 4)
        tokens_out = max(
            0, output_tokens if output_tokens is not None else completion_chars // 4
        )
        cached = max(0, int(cached_tokens or 0))
        cache_write = max(0, int(cache_write_tokens or 0))
        notify_recorded(
            self,
            tier=tier,
            cache_hit=cache_hit,
            prompt_chars=max(0, prompt_chars),
            completion_chars=max(0, completion_chars),
            client_id=client_id,
            user_id=user_id,
            model=model,
            provider=provider,
            input_tokens=tokens_in,
            output_tokens=tokens_out,
            cached_tokens=cached,
            cache_write_tokens=cache_write,
            reported_cost=reported_cost,
        )
        if not self.enabled:
            return
        del model, provider, input_tokens, output_tokens  # SQLite ledger owns token pricing
        self._enqueue_or_write(
            {
                "day": day or _today(),
                "tier": tier,
                "cache_hit": cache_hit,
                "prompt_chars": max(0, prompt_chars),
                "completion_chars": max(0, completion_chars),
                "client_id": client_id or "unknown",
                "user_id": user_id or "unknown",
                "cached": cached,
                "cache_write": cache_write,
                "batch_factor": batch_factor,
            }
        )

    def _persist_records(self, records: list[dict[str, Any]]) -> None:
        if not records:
            return
        try:
            with self._lock, self._connect() as conn:
                with conn.cursor() as cur:
                    for row in records:
                        self._persist_one(cur, row)
                conn.commit()
        except Exception:
            pass

    def _persist_one(self, cur: Any, row: dict[str, Any]) -> None:
        day = row["day"]
        tier = row["tier"]
        client_id = row["client_id"]
        user_id = row["user_id"]
        cache_hits = 1 if row["cache_hit"] else 0
        cur.execute(
            """
            INSERT INTO usage (day, tier, requests, cache_hits, prompt_chars,
                               completion_chars, cached_tokens, cache_write_tokens)
            VALUES (%s, %s, 1, %s, %s, %s, %s, %s)
            ON CONFLICT (day, tier) DO UPDATE SET
                requests = usage.requests + 1,
                cache_hits = usage.cache_hits + EXCLUDED.cache_hits,
                prompt_chars = usage.prompt_chars + EXCLUDED.prompt_chars,
                completion_chars = usage.completion_chars + EXCLUDED.completion_chars,
                cached_tokens = usage.cached_tokens + EXCLUDED.cached_tokens,
                cache_write_tokens = usage.cache_write_tokens
                  + EXCLUDED.cache_write_tokens
            """,
            (
                day,
                tier,
                cache_hits,
                row["prompt_chars"],
                row["completion_chars"],
                row["cached"],
                row["cache_write"],
            ),
        )
        cur.execute(
            """
            INSERT INTO client_usage
              (day, client_id, tier, requests, cache_hits, prompt_chars,
               completion_chars, cached_tokens, cache_write_tokens)
            VALUES (%s, %s, %s, 1, %s, %s, %s, %s, %s)
            ON CONFLICT (day, client_id, tier) DO UPDATE SET
                requests = client_usage.requests + 1,
                cache_hits = client_usage.cache_hits + EXCLUDED.cache_hits,
                prompt_chars = client_usage.prompt_chars + EXCLUDED.prompt_chars,
                completion_chars = client_usage.completion_chars
                  + EXCLUDED.completion_chars,
                cached_tokens = client_usage.cached_tokens + EXCLUDED.cached_tokens,
                cache_write_tokens = client_usage.cache_write_tokens
                  + EXCLUDED.cache_write_tokens
            """,
            (
                day,
                client_id,
                tier,
                cache_hits,
                row["prompt_chars"],
                row["completion_chars"],
                row["cached"],
                row["cache_write"],
            ),
        )
        cur.execute(
            """
            INSERT INTO user_usage
              (day, client_id, user_id, tier, requests, cache_hits,
               prompt_chars, completion_chars, cached_tokens, cache_write_tokens)
            VALUES (%s, %s, %s, %s, 1, %s, %s, %s, %s, %s)
            ON CONFLICT (day, client_id, user_id, tier) DO UPDATE SET
                requests = user_usage.requests + 1,
                cache_hits = user_usage.cache_hits + EXCLUDED.cache_hits,
                prompt_chars = user_usage.prompt_chars + EXCLUDED.prompt_chars,
                completion_chars = user_usage.completion_chars
                  + EXCLUDED.completion_chars,
                cached_tokens = user_usage.cached_tokens + EXCLUDED.cached_tokens,
                cache_write_tokens = user_usage.cache_write_tokens
                  + EXCLUDED.cache_write_tokens
            """,
            (
                day,
                client_id,
                user_id,
                tier,
                cache_hits,
                row["prompt_chars"],
                row["completion_chars"],
                row["cached"],
                row["cache_write"],
            ),
        )
        share = batch_discount_share(tier, row.get("batch_factor"))
        if share > 0.0:
            waived = (row["prompt_chars"] + row["completion_chars"]) * share
            for table, scope, ids in (
                ("usage", "", ()),
                ("client_usage", " AND client_id = %s", (client_id,)),
                (
                    "user_usage",
                    " AND client_id = %s AND user_id = %s",
                    (client_id, user_id),
                ),
            ):
                cur.execute(
                    f"UPDATE {table} SET"
                    " batch_discount_chars = batch_discount_chars + %s"
                    f" WHERE day = %s AND tier = %s{scope}",
                    (waived, day, tier, *ids),
                )

    def by_client(
        self,
        days: int = 7,
        *,
        frontier_price_per_1k_tokens: float = 0.002,
        limit: int | None = DEFAULT_ROLLUP_LIMIT,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        if not self.enabled:
            return []
        self.flush()
        cutoff = (datetime.now(timezone.utc) - timedelta(days=max(0, days - 1))).strftime(
            "%Y-%m-%d"
        )
        try:
            with self._lock, self._connect() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "SELECT client_id, tier, SUM(requests), SUM(cache_hits),"
                        " SUM(prompt_chars), SUM(completion_chars)"
                        " FROM client_usage WHERE day >= %s GROUP BY client_id, tier",
                        (cutoff,),
                    )
                    rows = cur.fetchall()
        except Exception:
            return []
        clients: dict[str, dict[str, Any]] = {}
        for client_id, tier, requests, cache_hits, prompt_chars, completion_chars in rows:
            entry = clients.setdefault(
                client_id,
                {
                    "client_id": client_id,
                    "requests": 0,
                    "cache_hits": 0,
                    "local_requests": 0,
                    "frontier_requests": 0,
                    "estimated_saved_usd": 0.0,
                },
            )
            entry["requests"] += requests
            entry["cache_hits"] += cache_hits
            if tier == FRONTIER_TIER:
                entry["frontier_requests"] += requests
            else:
                entry["local_requests"] += requests
                tokens = (prompt_chars + completion_chars) / 4
                entry["estimated_saved_usd"] += tokens / 1000 * frontier_price_per_1k_tokens
        for entry in clients.values():
            entry["estimated_saved_usd"] = round(entry["estimated_saved_usd"], 4)
        ordered = sorted(clients.values(), key=lambda entry: -entry["requests"])
        return _bound_rollup(ordered, limit=limit, offset=offset)

    def by_user(
        self,
        days: int = 7,
        *,
        frontier_price_per_1k_tokens: float = 0.002,
        limit: int | None = DEFAULT_ROLLUP_LIMIT,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        if not self.enabled:
            return []
        self.flush()
        cutoff = (datetime.now(timezone.utc) - timedelta(days=max(0, days - 1))).strftime(
            "%Y-%m-%d"
        )
        try:
            with self._lock, self._connect() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "SELECT client_id, user_id, tier, SUM(requests), SUM(cache_hits),"
                        " SUM(prompt_chars), SUM(completion_chars)"
                        " FROM user_usage WHERE day >= %s GROUP BY client_id, user_id, tier",
                        (cutoff,),
                    )
                    rows = cur.fetchall()
        except Exception:
            return []
        users: dict[tuple[str, str], dict[str, Any]] = {}
        for client_id, user_id, tier, requests, cache_hits, prompt_chars, completion_chars in rows:
            key = (client_id, user_id)
            entry = users.setdefault(
                key,
                {
                    "client_id": client_id,
                    "user_id": user_id,
                    "requests": 0,
                    "cache_hits": 0,
                    "local_requests": 0,
                    "frontier_requests": 0,
                    "estimated_saved_usd": 0.0,
                },
            )
            entry["requests"] += requests
            entry["cache_hits"] += cache_hits
            if tier == FRONTIER_TIER:
                entry["frontier_requests"] += requests
            else:
                entry["local_requests"] += requests
                tokens = (prompt_chars + completion_chars) / 4
                entry["estimated_saved_usd"] += tokens / 1000 * frontier_price_per_1k_tokens
        for entry in users.values():
            entry["estimated_saved_usd"] = round(entry["estimated_saved_usd"], 4)
        ordered = sorted(users.values(), key=lambda entry: -entry["requests"])
        return _bound_rollup(ordered, limit=limit, offset=offset)

    def frontier_spend_usd_for_user(
        self,
        client_id: str,
        user_id: str,
        *,
        window: str = "day",
        pricing: Any = None,
        fallback_per_1k: float = 0.002,
        day: str | None = None,
        month: str | None = None,
        price_per_1k_tokens: float | None = None,
    ) -> float:
        del pricing  # Postgres ledger prices by chars/4 only
        if not self.enabled or not client_id or not user_id:
            return 0.0
        self.flush()
        rate = fallback_per_1k if price_per_1k_tokens is None else price_per_1k_tokens
        if window in {"lifetime", "total", "all"}:
            where, params = "client_id = %s AND user_id = %s AND tier = %s", (
                client_id,
                user_id,
                FRONTIER_TIER,
            )
        elif window == "month":
            where, params = "client_id = %s AND user_id = %s AND day LIKE %s AND tier = %s", (
                client_id,
                user_id,
                (month or _today()[:7]) + "-%",
                FRONTIER_TIER,
            )
        elif window == "day":
            where, params = "client_id = %s AND user_id = %s AND day = %s AND tier = %s", (
                client_id,
                user_id,
                day or _today(),
                FRONTIER_TIER,
            )
        else:
            raise ValueError(f"window must be 'day', 'month', or 'lifetime', got {window!r}")
        try:
            with self._lock, self._connect() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        f"SELECT COALESCE(SUM({_BILLABLE_CHARS_SQL}), 0)"
                        f" FROM user_usage WHERE {where}",
                        params,
                    )
                    row = cur.fetchone()
        except Exception:
            self._mark_budget_degraded()
            return 0.0
        chars = row[0] if row else 0
        return (chars / 4) / 1000 * rate

    def end_users(
        self,
        *,
        pricing: Any = None,
        fallback_per_1k: float = 0.002,
        day: str | None = None,
        price_per_1k_tokens: float | None = None,
    ) -> list[dict[str, Any]]:
        """Named end-users across keys with first/last seen and L6 spend (#1547)."""
        del pricing  # Postgres ledger prices by chars/4 only
        if not self.enabled:
            return []
        self.flush()
        rate = fallback_per_1k if price_per_1k_tokens is None else price_per_1k_tokens
        today = day or _today()
        try:
            with self._lock, self._connect() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "SELECT user_id, MIN(day), MAX(day), SUM(requests), SUM(cache_hits),"
                        " SUM(CASE WHEN tier = %s THEN requests ELSE 0 END),"
                        f" COALESCE(SUM(CASE WHEN tier = %s THEN {_BILLABLE_CHARS_SQL}"
                        " ELSE 0 END), 0),"
                        " COALESCE(SUM(CASE WHEN tier = %s AND day = %s"
                        f" THEN {_BILLABLE_CHARS_SQL} ELSE 0 END), 0)"
                        " FROM user_usage WHERE user_id <> 'unknown' GROUP BY user_id",
                        (FRONTIER_TIER, FRONTIER_TIER, FRONTIER_TIER, today),
                    )
                    base = cur.fetchall()
                    cur.execute(
                        "SELECT DISTINCT user_id, client_id FROM user_usage"
                        " WHERE user_id <> 'unknown'"
                    )
                    clients = cur.fetchall()
        except Exception:
            return []
        rows: dict[str, dict[str, Any]] = {}
        for user_id, first, last, requests, cache_hits, frontier, chars, chars_today in base:
            rows[str(user_id)] = {
                "user_id": str(user_id),
                "requests": int(requests or 0),
                "cache_hits": int(cache_hits or 0),
                "frontier_requests": int(frontier or 0),
                "local_requests": int(requests or 0) - int(frontier or 0),
                "client_ids": [],
                "first_seen": first,
                "last_seen": last,
                "spend": {
                    "today_usd": round((float(chars_today or 0) / 4) / 1000 * rate, 6),
                    "lifetime_usd": round((float(chars or 0) / 4) / 1000 * rate, 6),
                },
            }
        for user_id, client_id in clients:
            entry = rows.get(str(user_id))
            if entry is not None:
                entry["client_ids"].append(str(client_id))
        for entry in rows.values():
            entry["client_ids"].sort()
        return sorted(rows.values(), key=lambda entry: entry["user_id"])

    def frontier_spend_usd_for_end_user(
        self,
        user_id: str,
        *,
        window: str = "day",
        pricing: Any = None,
        fallback_per_1k: float = 0.002,
        day: str | None = None,
        month: str | None = None,
        price_per_1k_tokens: float | None = None,
    ) -> float:
        """USD one end-user spent on L6 across every key (#1547 cap overrides)."""
        del pricing
        named = (user_id or "").strip()
        if not self.enabled or not named:
            return 0.0
        self.flush()
        rate = fallback_per_1k if price_per_1k_tokens is None else price_per_1k_tokens
        if window in {"lifetime", "total", "all"}:
            where, params = "user_id = %s AND tier = %s", (named, FRONTIER_TIER)
        elif window == "month":
            where, params = "user_id = %s AND day LIKE %s AND tier = %s", (
                named,
                (month or _today()[:7]) + "-%",
                FRONTIER_TIER,
            )
        elif window == "day":
            where, params = "user_id = %s AND day = %s AND tier = %s", (
                named,
                day or _today(),
                FRONTIER_TIER,
            )
        else:
            raise ValueError(f"window must be 'day', 'month', or 'lifetime', got {window!r}")
        try:
            with self._lock, self._connect() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        f"SELECT COALESCE(SUM({_BILLABLE_CHARS_SQL}), 0)"
                        f" FROM user_usage WHERE {where}",
                        params,
                    )
                    row = cur.fetchone()
        except Exception:
            self._mark_budget_degraded()
            return 0.0
        chars = row[0] if row else 0
        return (chars / 4) / 1000 * rate

    def frontier_spend_usd_for_client(
        self,
        client_id: str,
        *,
        window: str = "day",
        pricing: Any = None,
        fallback_per_1k: float = 0.002,
        day: str | None = None,
        month: str | None = None,
        price_per_1k_tokens: float | None = None,
    ) -> float:
        """USD one client spent on L6 — day / month / lifetime (#936)."""
        del pricing
        if not self.enabled or not client_id:
            return 0.0
        self.flush()
        rate = fallback_per_1k if price_per_1k_tokens is None else price_per_1k_tokens
        if window in {"lifetime", "total", "all"}:
            where, params = "client_id = %s AND tier = %s", (client_id, FRONTIER_TIER)
        elif window == "month":
            where, params = "client_id = %s AND day LIKE %s AND tier = %s", (
                client_id,
                (month or _today()[:7]) + "-%",
                FRONTIER_TIER,
            )
        elif window == "day":
            where, params = "client_id = %s AND day = %s AND tier = %s", (
                client_id,
                day or _today(),
                FRONTIER_TIER,
            )
        else:
            raise ValueError(f"window must be 'day', 'month', or 'lifetime', got {window!r}")
        try:
            with self._lock, self._connect() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        f"SELECT COALESCE(SUM({_BILLABLE_CHARS_SQL}), 0)"
                        f" FROM client_usage WHERE {where}",
                        params,
                    )
                    row = cur.fetchone()
        except Exception:
            self._mark_budget_degraded()
            return 0.0
        chars = row[0] if row else 0
        return (chars / 4) / 1000 * rate

    def frontier_spend_usd_for_client_days(
        self,
        client_id: str,
        *,
        days: int,
        pricing: Any = None,
        fallback_per_1k: float = 0.002,
        price_per_1k_tokens: float | None = None,
    ) -> float:
        del pricing
        if not self.enabled or not client_id or days <= 0:
            return 0.0
        self.flush()
        rate = fallback_per_1k if price_per_1k_tokens is None else price_per_1k_tokens
        cutoff = (datetime.now(timezone.utc) - timedelta(days=max(0, days - 1))).strftime(
            "%Y-%m-%d"
        )
        try:
            with self._lock, self._connect() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        f"SELECT COALESCE(SUM({_BILLABLE_CHARS_SQL}), 0)"
                        " FROM client_usage WHERE client_id = %s AND day >= %s AND tier = %s",
                        (client_id, cutoff, FRONTIER_TIER),
                    )
                    row = cur.fetchone()
        except Exception:
            self._mark_budget_degraded()
            return 0.0
        chars = row[0] if row else 0
        return (chars / 4) / 1000 * rate

    def frontier_spend_usd_for_model_patterns(
        self,
        patterns: list[str] | tuple[str, ...],
        *,
        window: str = "day",
        days: int | None = None,
        pricing: Any = None,
        fallback_per_1k: float = 0.002,
        price_per_1k_tokens: float | None = None,
        day: str | None = None,
        month: str | None = None,
    ) -> float:
        """Org-wide L6 spend for models matching any pattern (#1109)."""
        import fnmatch

        from daari.pricing import cost_usd

        exprs = [str(p).strip() for p in patterns if str(p).strip()]
        if not self.enabled or not exprs:
            return 0.0
        self.flush()
        rate = fallback_per_1k if price_per_1k_tokens is None else price_per_1k_tokens
        if window in {"lifetime", "total", "all"}:
            where, params = "1 = 1", ()
        elif window == "month":
            where, params = "day LIKE %s", ((month or _today()[:7]) + "-%",)
        elif window == "days":
            n = int(days or 1)
            if n <= 0:
                return 0.0
            cutoff = (datetime.now(timezone.utc) - timedelta(days=max(0, n - 1))).strftime(
                "%Y-%m-%d"
            )
            where, params = "day >= %s", (cutoff,)
        elif window == "day":
            where, params = "day = %s", (day or _today(),)
        else:
            raise ValueError(
                f"window must be 'day', 'month', 'days', or 'lifetime', got {window!r}"
            )
        try:
            with self._lock, self._connect() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "SELECT model, COALESCE(SUM(input_tokens), 0),"
                        " COALESCE(SUM(output_tokens), 0)"
                        " FROM usage WHERE "
                        + where
                        + " AND tier = %s GROUP BY model",
                        (*params, FRONTIER_TIER),
                    )
                    rows = cur.fetchall()
        except Exception:
            self._mark_budget_degraded()
            return 0.0
        total = 0.0
        for model, input_tokens, output_tokens in rows:
            name = model or ""
            if not any(fnmatch.fnmatchcase(name, expr) for expr in exprs):
                continue
            total += cost_usd(
                name or None,
                input_tokens,
                output_tokens,
                pricing,
                fallback_per_1k=rate,
            )
        return total

    def request_count_for_client(
        self,
        client_id: str,
        *,
        window: str = "day",
        day: str | None = None,
        month: str | None = None,
    ) -> int:
        """Billable requests for one client (``requests - cache_hits``) (#467)."""
        if not self.enabled or not client_id:
            return 0
        self.flush()
        if window in {"lifetime", "total", "all"}:
            where, params = "client_id = %s", (client_id,)
        elif window == "month":
            where, params = "client_id = %s AND day LIKE %s", (
                client_id,
                (month or _today()[:7]) + "-%",
            )
        elif window == "day":
            where, params = "client_id = %s AND day = %s", (client_id, day or _today())
        else:
            raise ValueError(f"window must be 'day', 'month', or 'lifetime', got {window!r}")
        return self._request_count_for(where, params)

    def request_count_for_client_days(self, client_id: str, *, days: int) -> int:
        if not self.enabled or not client_id or days <= 0:
            return 0
        self.flush()
        cutoff = (datetime.now(timezone.utc) - timedelta(days=max(0, days - 1))).strftime(
            "%Y-%m-%d"
        )
        return self._request_count_for("client_id = %s AND day >= %s", (client_id, cutoff))

    def _request_count_for(self, where: str, params: tuple[Any, ...]) -> int:
        self.flush()
        try:
            with self._lock, self._connect() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "SELECT COALESCE(SUM(requests), 0), COALESCE(SUM(cache_hits), 0)"
                        f" FROM client_usage WHERE {where}",
                        params,
                    )
                    row = cur.fetchone()
        except Exception:
            self._mark_budget_degraded()
            return 0
        if row is None:
            return 0
        return max(0, int(row[0] or 0) - int(row[1] or 0))

    def frontier_spend_usd(
        self,
        *,
        price_per_1k_tokens: float,
        day: str | None = None,
        pricing: Any = None,
        fallback_per_1k: float | None = None,
    ) -> float:
        del pricing, fallback_per_1k
        if not self.enabled:
            return 0.0
        self.flush()
        try:
            with self._lock, self._connect() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        f"SELECT COALESCE(SUM({_BILLABLE_CHARS_SQL}), 0)"
                        " FROM usage WHERE day = %s AND tier = %s",
                        (day or _today(), FRONTIER_TIER),
                    )
                    row = cur.fetchone()
        except Exception:
            self._mark_budget_degraded()
            return 0.0
        chars = row[0] if row else 0
        return (chars / 4) / 1000 * price_per_1k_tokens

    def frontier_spend_usd_month(
        self,
        *,
        price_per_1k_tokens: float,
        month: str | None = None,
        pricing: Any = None,
        fallback_per_1k: float | None = None,
    ) -> float:
        del pricing, fallback_per_1k
        if not self.enabled:
            return 0.0
        self.flush()
        prefix = (month or _today()[:7]) + "-%"
        try:
            with self._lock, self._connect() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        f"SELECT COALESCE(SUM({_BILLABLE_CHARS_SQL}), 0)"
                        " FROM usage WHERE day LIKE %s AND tier = %s",
                        (prefix, FRONTIER_TIER),
                    )
                    row = cur.fetchone()
        except Exception:
            self._mark_budget_degraded()
            return 0.0
        chars = row[0] if row else 0
        return (chars / 4) / 1000 * price_per_1k_tokens

    def report(self, days: int = 7, *, frontier_price_per_1k_tokens: float = 0.002) -> dict[str, Any]:
        if not self.enabled:
            return {"enabled": False, "days": [], "totals": _empty_totals()}
        self.flush()
        cutoff = (datetime.now(timezone.utc) - timedelta(days=max(0, days - 1))).strftime("%Y-%m-%d")
        try:
            with self._lock, self._connect() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "SELECT day, tier, requests, cache_hits, prompt_chars, completion_chars"
                        " FROM usage WHERE day >= %s ORDER BY day",
                        (cutoff,),
                    )
                    rows = cur.fetchall()
        except Exception:
            return {"enabled": False, "days": [], "totals": _empty_totals()}

        per_day: dict[str, dict[str, Any]] = {}
        totals = _empty_totals()
        for day, tier, requests, cache_hits, prompt_chars, completion_chars in rows:
            entry = per_day.setdefault(
                day,
                {
                    "day": day,
                    "requests": 0,
                    "cache_hits": 0,
                    "prompt_chars": 0,
                    "completion_chars": 0,
                    "tiers": {},
                },
            )
            entry["requests"] += requests
            entry["cache_hits"] += cache_hits
            entry["prompt_chars"] += prompt_chars
            entry["completion_chars"] += completion_chars
            entry["tiers"][tier] = {
                "requests": requests,
                "cache_hits": cache_hits,
                "prompt_chars": prompt_chars,
                "completion_chars": completion_chars,
            }
            totals["requests"] += requests
            totals["cache_hits"] += cache_hits
            if tier == FRONTIER_TIER:
                totals["frontier_requests"] += requests
            else:
                totals["local_requests"] += requests
                tokens = (prompt_chars + completion_chars) / 4
                totals["estimated_saved_usd"] += tokens / 1000 * frontier_price_per_1k_tokens
        totals["estimated_saved_usd"] = round(totals["estimated_saved_usd"], 4)
        return {"enabled": True, "days": list(per_day.values()), "totals": totals}

    def get_budget_window_state(
        self, scope: str, scope_id: str, duration: str
    ) -> dict[str, Any] | None:
        if not self.enabled:
            return None
        try:
            with self._lock, self._connect() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "SELECT period_id, carry_usd FROM budget_window_state"
                        " WHERE scope = %s AND scope_id = %s AND duration = %s",
                        (scope, scope_id, duration),
                    )
                    row = cur.fetchone()
        except Exception:
            return None
        if row is None:
            return None
        return {"period_id": row[0], "carry_usd": float(row[1] or 0.0)}

    def put_budget_window_state(
        self,
        scope: str,
        scope_id: str,
        duration: str,
        *,
        period_id: str,
        carry_usd: float,
    ) -> None:
        if not self.enabled:
            return
        try:
            with self._lock, self._connect() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        INSERT INTO budget_window_state
                            (scope, scope_id, duration, period_id, carry_usd)
                        VALUES (%s, %s, %s, %s, %s)
                        ON CONFLICT (scope, scope_id, duration) DO UPDATE SET
                            period_id = EXCLUDED.period_id,
                            carry_usd = EXCLUDED.carry_usd
                        """,
                        (scope, scope_id, duration, period_id, float(carry_usd)),
                    )
                conn.commit()
        except Exception:
            pass

    def prune_before_day(self, cutoff_day: str, *, dry_run: bool = False) -> int:
        if not self.enabled:
            return 0
        self.flush()
        try:
            with self._lock, self._connect() as conn:
                with conn.cursor() as cur:
                    cur.execute("SELECT COUNT(*) FROM usage WHERE day < %s", (cutoff_day,))
                    usage = cur.fetchone()[0]
                    cur.execute(
                        "SELECT COUNT(*) FROM client_usage WHERE day < %s", (cutoff_day,)
                    )
                    clients = cur.fetchone()[0]
                    cur.execute(
                        "SELECT COUNT(*) FROM user_usage WHERE day < %s", (cutoff_day,)
                    )
                    users = cur.fetchone()[0]
                    if not dry_run and (usage or clients or users):
                        cur.execute("DELETE FROM usage WHERE day < %s", (cutoff_day,))
                        cur.execute("DELETE FROM client_usage WHERE day < %s", (cutoff_day,))
                        cur.execute("DELETE FROM user_usage WHERE day < %s", (cutoff_day,))
                conn.commit()
                return int(usage) + int(clients) + int(users)
        except Exception:
            return 0

    def erase_subject(
        self,
        *,
        client_ids: list[str] | None = None,
        user_id: str | None = None,
        dry_run: bool = False,
    ) -> int:
        if not self.enabled:
            return 0
        self.flush()
        ids = [str(c).strip() for c in (client_ids or ()) if str(c).strip()]
        uid = (user_id or "").strip() or None
        if not ids and not uid:
            return 0
        try:
            with self._lock, self._connect() as conn:
                with conn.cursor() as cur:
                    total = 0
                    if ids:
                        placeholders = ",".join("%s" for _ in ids)
                        for table in ("client_usage", "user_usage"):
                            cur.execute(
                                f"SELECT COUNT(*) FROM {table} WHERE client_id IN ({placeholders})",
                                ids,
                            )
                            count = int(cur.fetchone()[0])
                            total += count
                            if not dry_run and count:
                                cur.execute(
                                    f"DELETE FROM {table} WHERE client_id IN ({placeholders})",
                                    ids,
                                )
                    if uid:
                        cur.execute(
                            "SELECT COUNT(*) FROM user_usage WHERE user_id = %s",
                            (uid,),
                        )
                        count = int(cur.fetchone()[0])
                        total += count
                        if not dry_run and count:
                            cur.execute(
                                "DELETE FROM user_usage WHERE user_id = %s",
                                (uid,),
                            )
                conn.commit()
                return total
        except Exception:
            return 0
