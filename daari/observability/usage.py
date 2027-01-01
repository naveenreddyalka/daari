"""Persistent per-day usage ledger with frontier-savings estimation.

Metrics (daari/observability/metrics.py) are in-memory and reset on restart;
this ledger survives restarts so `daari report` can show accumulated local
usage and the frontier spend it avoided. Recording is best-effort: failures
must never propagate into the request path.
"""

from __future__ import annotations

import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from daari.observability.ledger_queue import LedgerWriteQueue
from daari.observability.preauth_spend import is_preauth_refusal
from daari.pricing import cost_usd

FRONTIER_TIER = "L6"

# Bounded in-memory write queue drained off the serving path (#2833).
# Enforcement reads flush first, so a key cannot overspend by queued records.
LEDGER_WRITE_QUEUE_MAX = 1024
LEDGER_FLUSH_BOUND_RECORDS = 0

_SCHEMA = """
CREATE TABLE IF NOT EXISTS usage (
    day TEXT NOT NULL,
    tier TEXT NOT NULL,
    model TEXT NOT NULL DEFAULT '',
    provider TEXT NOT NULL DEFAULT '',
    requests INTEGER NOT NULL DEFAULT 0,
    cache_hits INTEGER NOT NULL DEFAULT 0,
    prompt_chars INTEGER NOT NULL DEFAULT 0,
    completion_chars INTEGER NOT NULL DEFAULT 0,
    input_tokens INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0,
    cached_tokens INTEGER NOT NULL DEFAULT 0,
    cache_write_tokens INTEGER NOT NULL DEFAULT 0,
    batch_discount_input_tokens REAL NOT NULL DEFAULT 0,
    batch_discount_output_tokens REAL NOT NULL DEFAULT 0,
    PRIMARY KEY (day, tier, model)
);
CREATE TABLE IF NOT EXISTS client_usage (
    day TEXT NOT NULL,
    client_id TEXT NOT NULL,
    tier TEXT NOT NULL,
    model TEXT NOT NULL DEFAULT '',
    requests INTEGER NOT NULL DEFAULT 0,
    cache_hits INTEGER NOT NULL DEFAULT 0,
    prompt_chars INTEGER NOT NULL DEFAULT 0,
    completion_chars INTEGER NOT NULL DEFAULT 0,
    input_tokens INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0,
    cached_tokens INTEGER NOT NULL DEFAULT 0,
    cache_write_tokens INTEGER NOT NULL DEFAULT 0,
    batch_discount_input_tokens REAL NOT NULL DEFAULT 0,
    batch_discount_output_tokens REAL NOT NULL DEFAULT 0,
    PRIMARY KEY (day, client_id, tier, model)
);
CREATE TABLE IF NOT EXISTS user_usage (
    day TEXT NOT NULL,
    client_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    tier TEXT NOT NULL,
    model TEXT NOT NULL DEFAULT '',
    requests INTEGER NOT NULL DEFAULT 0,
    cache_hits INTEGER NOT NULL DEFAULT 0,
    prompt_chars INTEGER NOT NULL DEFAULT 0,
    completion_chars INTEGER NOT NULL DEFAULT 0,
    input_tokens INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0,
    cached_tokens INTEGER NOT NULL DEFAULT 0,
    cache_write_tokens INTEGER NOT NULL DEFAULT 0,
    batch_discount_input_tokens REAL NOT NULL DEFAULT 0,
    batch_discount_output_tokens REAL NOT NULL DEFAULT 0,
    PRIMARY KEY (day, client_id, user_id, tier, model)
);
CREATE TABLE IF NOT EXISTS budget_window_state (
    scope TEXT NOT NULL,
    scope_id TEXT NOT NULL,
    duration TEXT NOT NULL,
    period_id TEXT NOT NULL,
    carry_usd REAL NOT NULL DEFAULT 0,
    PRIMARY KEY (scope, scope_id, duration)
);
"""

# Ledgers created before #156 lack the token and model columns, and their
# primary key omits `model`. ALTER TABLE ADD COLUMN cannot change a primary key,
# and the upsert needs (day, tier, model) as its conflict target, so migration
# rebuilds the table and copies the old rows across.
_MIGRATED_TABLES = ("usage", "client_usage")
_SPEND_TABLES = ("usage", "client_usage", "user_usage")
# Ollama cloud ids stay on local tiers but are not free (#1707).
_CLOUD_MODEL_LIKE = "%:cloud"


# Token-equivalents waived by the provider batch discount, so budget reads
# that reprice these aggregates see the discounted amount (#2771).
_BATCH_DISCOUNT_COLUMNS = ("batch_discount_input_tokens", "batch_discount_output_tokens")
_BILLABLE_INPUT_SQL = "COALESCE(SUM(input_tokens - batch_discount_input_tokens), 0)"
_BILLABLE_OUTPUT_SQL = "COALESCE(SUM(output_tokens - batch_discount_output_tokens), 0)"


def batch_discount_share(tier: str, batch_factor: float | None) -> float:
    """Share of an L6 serve waived by ``batch_factor``; 0 when none applies."""
    if (tier or "").upper() != FRONTIER_TIER or not batch_factor:
        return 0.0
    factor = float(batch_factor)
    return 1.0 - factor if 0.0 < factor < 1.0 else 0.0


def _metered_spend_sql(placeholder: str = "?") -> str:
    return f"(tier = {placeholder} OR model LIKE {placeholder})"


def _today() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def notify_recorded(ledger: Any, **payload: Any) -> None:
    """Best-effort side channel for the opt-in spend log (#709).

    Called even when the day ledger is disabled so chargeback rows still
    land. Absent hook means no extra writes.
    """
    hook = getattr(ledger, "on_recorded", None)
    if hook is None:
        return
    try:
        hook(**payload)
    except Exception:
        pass


def _empty_totals() -> dict[str, Any]:
    return {
        "requests": 0,
        "cache_hits": 0,
        "local_requests": 0,
        "frontier_requests": 0,
        "estimated_saved_usd": 0.0,
    }


# Report `clients` / `users` rollups are bounded (#1552). Same defaults as the
# keys/teams inventories so UIs page every admin list the same way.
DEFAULT_ROLLUP_LIMIT = 100
MAX_ROLLUP_LIMIT = 500


def _clamp_rollup_page(limit: int | None, offset: int | None) -> tuple[int, int]:
    try:
        lim = DEFAULT_ROLLUP_LIMIT if limit is None else int(limit)
    except (TypeError, ValueError):
        lim = DEFAULT_ROLLUP_LIMIT
    try:
        off = 0 if offset is None else int(offset)
    except (TypeError, ValueError):
        off = 0
    return max(1, min(lim, MAX_ROLLUP_LIMIT)), max(0, off)


def page_rollup(
    rows: list[dict[str, Any]], *, limit: int | None, offset: int | None
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Slice an already-sorted rollup; meta mirrors the keys/teams inventories."""
    lim, off = _clamp_rollup_page(limit, offset)
    page = rows[off : off + lim]
    return page, {
        "total": len(rows),
        "limit": lim,
        "offset": off,
        "has_more": (off + len(page)) < len(rows),
    }


def _bound_rollup(
    rows: list[dict[str, Any]], *, limit: int | None, offset: int
) -> list[dict[str, Any]]:
    """`limit=None` keeps every row for in-process rollups (team totals)."""
    if limit is None:
        return rows[max(0, int(offset or 0)) :]
    return page_rollup(rows, limit=limit, offset=offset)[0]


class UsageLedger(LedgerWriteQueue):
    def __init__(
        self,
        path: str | Path,
        enabled: bool = True,
        *,
        queue_max: int = LEDGER_WRITE_QUEUE_MAX,
    ) -> None:
        self.path = Path(path).expanduser()
        self.enabled = enabled
        self._lock = threading.Lock()
        if self.enabled:
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with self._connect() as conn:
                    conn.executescript(_SCHEMA)
                    self._migrate(conn)
            except Exception:
                self.enabled = False
        self._init_write_queue(enabled=self.enabled, queue_max=queue_max)

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self.path, timeout=5.0)

    @staticmethod
    def _migrate(conn: sqlite3.Connection) -> None:
        for table in _MIGRATED_TABLES:
            columns = [row[1] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()]
            if not columns or "model" in columns:
                continue
            carried = [name for name in columns if name != "model"]
            conn.execute(f"ALTER TABLE {table} RENAME TO {table}_pre_tokens")
            conn.executescript(_SCHEMA)
            conn.execute(
                f"INSERT INTO {table} ({', '.join(carried)}) "
                f"SELECT {', '.join(carried)} FROM {table}_pre_tokens"
            )
            conn.execute(f"DROP TABLE {table}_pre_tokens")
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS budget_window_state (
                scope TEXT NOT NULL,
                scope_id TEXT NOT NULL,
                duration TEXT NOT NULL,
                period_id TEXT NOT NULL,
                carry_usd REAL NOT NULL DEFAULT 0,
                PRIMARY KEY (scope, scope_id, duration)
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS user_usage (
                day TEXT NOT NULL,
                client_id TEXT NOT NULL,
                user_id TEXT NOT NULL,
                tier TEXT NOT NULL,
                model TEXT NOT NULL DEFAULT '',
                requests INTEGER NOT NULL DEFAULT 0,
                cache_hits INTEGER NOT NULL DEFAULT 0,
                prompt_chars INTEGER NOT NULL DEFAULT 0,
                completion_chars INTEGER NOT NULL DEFAULT 0,
                input_tokens INTEGER NOT NULL DEFAULT 0,
                output_tokens INTEGER NOT NULL DEFAULT 0,
                cached_tokens INTEGER NOT NULL DEFAULT 0,
                cache_write_tokens INTEGER NOT NULL DEFAULT 0,
    batch_discount_input_tokens REAL NOT NULL DEFAULT 0,
    batch_discount_output_tokens REAL NOT NULL DEFAULT 0,
                PRIMARY KEY (day, client_id, user_id, tier, model)
            )
            """
        )
        # Additive cache-token dims (#1105). Safe on existing DBs that already
        # have the post-#156 token/model columns.
        for table in _SPEND_TABLES:
            columns = {row[1] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
            if not columns:
                continue
            if "cached_tokens" not in columns:
                conn.execute(
                    f"ALTER TABLE {table} ADD COLUMN cached_tokens INTEGER NOT NULL DEFAULT 0"
                )
            if "cache_write_tokens" not in columns:
                conn.execute(
                    f"ALTER TABLE {table} ADD COLUMN cache_write_tokens INTEGER NOT NULL DEFAULT 0"
                )
            for column in _BATCH_DISCOUNT_COLUMNS:
                if column not in columns:
                    conn.execute(
                        f"ALTER TABLE {table} ADD COLUMN {column} REAL NOT NULL DEFAULT 0"
                    )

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
        usage_estimated: bool = False,
        batch_factor: float | None = None,
    ) -> None:
        if is_preauth_refusal():
            return
        # Fall back to the chars/4 estimate only when the provider reported
        # nothing, so old call sites keep working (#156).
        tokens_in = max(0, input_tokens if input_tokens is not None else prompt_chars // 4)
        tokens_out = max(0, output_tokens if output_tokens is not None else completion_chars // 4)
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
            usage_estimated=bool(usage_estimated),
        )
        if not self.enabled:
            return
        self._enqueue_or_write(
            {
                "day": day or _today(),
                "tier": tier,
                "cache_hit": cache_hit,
                "prompt_chars": max(0, prompt_chars),
                "completion_chars": max(0, completion_chars),
                "client_id": client_id or "unknown",
                "user_id": user_id or "unknown",
                "model": model or "",
                "provider": provider or "",
                "tokens_in": tokens_in,
                "tokens_out": tokens_out,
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
                for row in records:
                    self._persist_one(conn, row)
        except Exception:
            pass

    def _persist_one(self, conn: sqlite3.Connection, row: dict[str, Any]) -> None:
        day = row["day"]
        tier = row["tier"]
        model = row["model"]
        client_id = row["client_id"]
        user_id = row["user_id"]
        conn.execute(
            """
            INSERT INTO usage (day, tier, model, provider, requests, cache_hits,
                               prompt_chars, completion_chars, input_tokens, output_tokens,
                               cached_tokens, cache_write_tokens)
            VALUES (?, ?, ?, ?, 1, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(day, tier, model) DO UPDATE SET
                requests = requests + 1,
                cache_hits = cache_hits + excluded.cache_hits,
                prompt_chars = prompt_chars + excluded.prompt_chars,
                completion_chars = completion_chars + excluded.completion_chars,
                input_tokens = input_tokens + excluded.input_tokens,
                output_tokens = output_tokens + excluded.output_tokens,
                cached_tokens = cached_tokens + excluded.cached_tokens,
                cache_write_tokens = cache_write_tokens + excluded.cache_write_tokens,
                provider = excluded.provider
            """,
            (
                day,
                tier,
                model,
                row["provider"],
                1 if row["cache_hit"] else 0,
                row["prompt_chars"],
                row["completion_chars"],
                row["tokens_in"],
                row["tokens_out"],
                row["cached"],
                row["cache_write"],
            ),
        )
        conn.execute(
            """
            INSERT INTO client_usage (day, client_id, tier, model, requests, cache_hits,
                                      prompt_chars, completion_chars, input_tokens, output_tokens,
                                      cached_tokens, cache_write_tokens)
            VALUES (?, ?, ?, ?, 1, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(day, client_id, tier, model) DO UPDATE SET
                requests = requests + 1,
                cache_hits = cache_hits + excluded.cache_hits,
                prompt_chars = prompt_chars + excluded.prompt_chars,
                completion_chars = completion_chars + excluded.completion_chars,
                input_tokens = input_tokens + excluded.input_tokens,
                output_tokens = output_tokens + excluded.output_tokens,
                cached_tokens = cached_tokens + excluded.cached_tokens,
                cache_write_tokens = cache_write_tokens + excluded.cache_write_tokens
            """,
            (
                day,
                client_id,
                tier,
                model,
                1 if row["cache_hit"] else 0,
                row["prompt_chars"],
                row["completion_chars"],
                row["tokens_in"],
                row["tokens_out"],
                row["cached"],
                row["cache_write"],
            ),
        )
        conn.execute(
            """
            INSERT INTO user_usage (day, client_id, user_id, tier, model, requests, cache_hits,
                                    prompt_chars, completion_chars, input_tokens, output_tokens,
                                    cached_tokens, cache_write_tokens)
            VALUES (?, ?, ?, ?, ?, 1, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(day, client_id, user_id, tier, model) DO UPDATE SET
                requests = requests + 1,
                cache_hits = cache_hits + excluded.cache_hits,
                prompt_chars = prompt_chars + excluded.prompt_chars,
                completion_chars = completion_chars + excluded.completion_chars,
                input_tokens = input_tokens + excluded.input_tokens,
                output_tokens = output_tokens + excluded.output_tokens,
                cached_tokens = cached_tokens + excluded.cached_tokens,
                cache_write_tokens = cache_write_tokens + excluded.cache_write_tokens
            """,
            (
                day,
                client_id,
                user_id,
                tier,
                model,
                1 if row["cache_hit"] else 0,
                row["prompt_chars"],
                row["completion_chars"],
                row["tokens_in"],
                row["tokens_out"],
                row["cached"],
                row["cache_write"],
            ),
        )
        share = batch_discount_share(tier, row.get("batch_factor"))
        if share > 0.0:
            self._record_batch_discount(
                conn,
                day=day,
                tier=tier,
                model=model,
                client_id=client_id,
                user_id=user_id,
                input_tokens=row["tokens_in"] * share,
                output_tokens=row["tokens_out"] * share,
            )

    @staticmethod
    def _record_batch_discount(
        conn: sqlite3.Connection,
        *,
        day: str,
        tier: str,
        model: str,
        client_id: str,
        user_id: str,
        input_tokens: float,
        output_tokens: float,
    ) -> None:
        targets = (
            ("usage", "", ()),
            ("client_usage", " AND client_id = ?", (client_id,)),
            ("user_usage", " AND client_id = ? AND user_id = ?", (client_id, user_id)),
        )
        for table, scope, params in targets:
            conn.execute(
                f"UPDATE {table} SET"
                " batch_discount_input_tokens = batch_discount_input_tokens + ?,"
                " batch_discount_output_tokens = batch_discount_output_tokens + ?"
                f" WHERE day = ? AND tier = ? AND model = ?{scope}",
                (input_tokens, output_tokens, day, tier, model, *params),
            )

    def by_client(
        self,
        days: int = 7,
        *,
        frontier_price_per_1k_tokens: float = 0.002,
        limit: int | None = DEFAULT_ROLLUP_LIMIT,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        """Per-client usage and savings attribution (Trust PRD T5b).

        Rows sort by requests desc and are bounded to ``limit`` (default 100,
        max 500) from ``offset``; ``limit=None`` returns every row (#1552).
        """
        if not self.enabled:
            return []
        self.flush()
        cutoff = (datetime.now(timezone.utc) - timedelta(days=max(0, days - 1))).strftime(
            "%Y-%m-%d"
        )
        try:
            with self._lock, self._connect() as conn:
                rows = conn.execute(
                    "SELECT client_id, tier, SUM(requests), SUM(cache_hits),"
                    " SUM(prompt_chars), SUM(completion_chars)"
                    " FROM client_usage WHERE day >= ? GROUP BY client_id, tier",
                    (cutoff,),
                ).fetchall()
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
        """Per end-user usage on each virtual-key client id (issue #410).

        Bounded like :meth:`by_client` (#1552).
        """
        if not self.enabled:
            return []
        self.flush()
        cutoff = (datetime.now(timezone.utc) - timedelta(days=max(0, days - 1))).strftime(
            "%Y-%m-%d"
        )
        try:
            with self._lock, self._connect() as conn:
                rows = conn.execute(
                    "SELECT client_id, user_id, tier, SUM(requests), SUM(cache_hits),"
                    " SUM(prompt_chars), SUM(completion_chars)"
                    " FROM user_usage WHERE day >= ? GROUP BY client_id, user_id, tier",
                    (cutoff,),
                ).fetchall()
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

    def end_users(
        self,
        *,
        pricing: Any = None,
        fallback_per_1k: float = 0.002,
        day: str | None = None,
    ) -> list[dict[str, Any]]:
        """Every named end-user the ledger has seen, across keys (#1547).

        Unattributed ``unknown`` rows are not end-users and are skipped. Spend
        is priced per model like the budget pre-checks; ``today_usd`` uses the
        given UTC ``day``.
        """
        if not self.enabled:
            return []
        self.flush()
        today = day or _today()
        try:
            with self._lock, self._connect() as conn:
                base = conn.execute(
                    "SELECT user_id, MIN(day), MAX(day), SUM(requests), SUM(cache_hits),"
                    " SUM(CASE WHEN tier = ? THEN requests ELSE 0 END),"
                    " COUNT(DISTINCT client_id)"
                    " FROM user_usage WHERE user_id != 'unknown' GROUP BY user_id",
                    (FRONTIER_TIER,),
                ).fetchall()
                clients = conn.execute(
                    "SELECT DISTINCT user_id, client_id FROM user_usage"
                    " WHERE user_id != 'unknown'"
                ).fetchall()
                priced = conn.execute(
                    f"SELECT user_id, model, day = ?, {_BILLABLE_INPUT_SQL},"
                    f" {_BILLABLE_OUTPUT_SQL} FROM user_usage"
                    f" WHERE user_id != 'unknown' AND {_metered_spend_sql()}"
                    " GROUP BY user_id, model, day = ?",
                    (today, FRONTIER_TIER, _CLOUD_MODEL_LIKE, today),
                ).fetchall()
        except Exception:
            return []
        rows: dict[str, dict[str, Any]] = {}
        for user_id, first, last, requests, cache_hits, frontier, _n_clients in base:
            rows[str(user_id)] = {
                "user_id": str(user_id),
                "requests": int(requests or 0),
                "cache_hits": int(cache_hits or 0),
                "frontier_requests": int(frontier or 0),
                "local_requests": int(requests or 0) - int(frontier or 0),
                "client_ids": [],
                "first_seen": first,
                "last_seen": last,
                "spend": {"today_usd": 0.0, "lifetime_usd": 0.0},
            }
        for user_id, client_id in clients:
            entry = rows.get(str(user_id))
            if entry is not None:
                entry["client_ids"].append(str(client_id))
        for user_id, model, is_today, input_tokens, output_tokens in priced:
            entry = rows.get(str(user_id))
            if entry is None:
                continue
            usd = cost_usd(
                model or None,
                input_tokens,
                output_tokens,
                pricing,
                fallback_per_1k=fallback_per_1k,
            )
            entry["spend"]["lifetime_usd"] += usd
            if is_today:
                entry["spend"]["today_usd"] += usd
        for entry in rows.values():
            entry["client_ids"].sort()
            entry["spend"] = {k: round(v, 6) for k, v in entry["spend"].items()}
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
    ) -> float:
        """USD one end-user spent on L6 across every key (#1547 cap overrides)."""
        named = (user_id or "").strip()
        if not self.enabled or not named:
            return 0.0
        if window in {"lifetime", "total", "all"}:
            where, params = "user_id = ?", (named,)
        elif window == "month":
            where, params = "user_id = ? AND day LIKE ?", (named, (month or _today()[:7]) + "-%")
        elif window == "day":
            where, params = "user_id = ? AND day = ?", (named, day or _today())
        else:
            raise ValueError(f"window must be 'day', 'month', or 'lifetime', got {window!r}")
        return self._spend_for(
            where,
            params,
            pricing=pricing,
            fallback_per_1k=fallback_per_1k,
            table="user_usage",
        )

    def _spend_for(
        self,
        where: str,
        params: tuple[Any, ...],
        *,
        pricing: Any,
        fallback_per_1k: float,
        table: str = "usage",
    ) -> float:
        """Sum L6 spend, pricing each model at its own rate (#157).

        `table` selects the global ledger or the per-client one; both carry the
        model and token columns, so pricing works identically for either.
        """
        if table not in _SPEND_TABLES:
            raise ValueError(f"unknown usage table: {table}")
        self.flush()
        try:
            with self._lock, self._connect() as conn:
                rows = conn.execute(
                    f"SELECT model, {_BILLABLE_INPUT_SQL}, {_BILLABLE_OUTPUT_SQL}"
                    f" FROM {table} WHERE {where} AND {_metered_spend_sql()} GROUP BY model",
                    (*params, FRONTIER_TIER, _CLOUD_MODEL_LIKE),
                ).fetchall()
        except Exception:
            return 0.0
        total = 0.0
        for model, input_tokens, output_tokens in rows:
            total += cost_usd(
                model or None,
                input_tokens,
                output_tokens,
                pricing,
                fallback_per_1k=fallback_per_1k,
            )
        return total

    def frontier_spend_usd(
        self,
        *,
        pricing: Any = None,
        fallback_per_1k: float = 0.002,
        price_per_1k_tokens: float | None = None,
        day: str | None = None,
    ) -> float:
        """USD spent on the frontier tier for the given UTC day."""
        if not self.enabled:
            return 0.0
        if price_per_1k_tokens is not None:
            fallback_per_1k = price_per_1k_tokens
        return self._spend_for(
            "day = ?",
            (day or _today(),),
            pricing=pricing,
            fallback_per_1k=fallback_per_1k,
        )

    def frontier_spend_usd_month(
        self,
        *,
        pricing: Any = None,
        fallback_per_1k: float = 0.002,
        price_per_1k_tokens: float | None = None,
        month: str | None = None,
    ) -> float:
        """USD spent on L6 for the given UTC month (Trust PRD T5a)."""
        if not self.enabled:
            return 0.0
        if price_per_1k_tokens is not None:
            fallback_per_1k = price_per_1k_tokens
        return self._spend_for(
            "day LIKE ?",
            ((month or _today()[:7]) + "-%",),
            pricing=pricing,
            fallback_per_1k=fallback_per_1k,
        )

    def frontier_spend_usd_for_client(
        self,
        client_id: str,
        *,
        window: str = "day",
        pricing: Any = None,
        fallback_per_1k: float = 0.002,
        day: str | None = None,
        month: str | None = None,
    ) -> float:
        """USD one client spent on the frontier tier (#158).

        Virtual-key budgets must be charged to the key that caused the spend;
        billing them against global spend lets one key exhaust every other key.
        `window` is `day`, `month`, or `lifetime` (#936).
        """
        if not self.enabled or not client_id:
            return 0.0
        if window in {"lifetime", "total", "all"}:
            where, params = "client_id = ?", (client_id,)
        elif window == "month":
            where, params = (
                "client_id = ? AND day LIKE ?",
                (
                    client_id,
                    (month or _today()[:7]) + "-%",
                ),
            )
        elif window == "day":
            where, params = "client_id = ? AND day = ?", (client_id, day or _today())
        else:
            raise ValueError(f"window must be 'day', 'month', or 'lifetime', got {window!r}")
        return self._spend_for(
            where,
            params,
            pricing=pricing,
            fallback_per_1k=fallback_per_1k,
            table="client_usage",
        )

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
    ) -> float:
        """USD one end-user spent on L6 under a virtual-key client id (#410)."""
        if not self.enabled or not client_id or not user_id:
            return 0.0
        if window in {"lifetime", "total", "all"}:
            where, params = "client_id = ? AND user_id = ?", (client_id, user_id)
        elif window == "month":
            where, params = (
                "client_id = ? AND user_id = ? AND day LIKE ?",
                (
                    client_id,
                    user_id,
                    (month or _today()[:7]) + "-%",
                ),
            )
        elif window == "day":
            where, params = (
                "client_id = ? AND user_id = ? AND day = ?",
                (
                    client_id,
                    user_id,
                    day or _today(),
                ),
            )
        else:
            raise ValueError(f"window must be 'day', 'month', or 'lifetime', got {window!r}")
        return self._spend_for(
            where,
            params,
            pricing=pricing,
            fallback_per_1k=fallback_per_1k,
            table="user_usage",
        )

    def frontier_spend_usd_for_client_days(
        self,
        client_id: str,
        *,
        days: int,
        pricing: Any = None,
        fallback_per_1k: float = 0.002,
    ) -> float:
        """USD one client spent on L6 across the last `days` UTC calendar days."""
        if not self.enabled or not client_id or days <= 0:
            return 0.0
        cutoff = (datetime.now(timezone.utc) - timedelta(days=max(0, days - 1))).strftime(
            "%Y-%m-%d"
        )
        return self._spend_for(
            "client_id = ? AND day >= ?",
            (client_id, cutoff),
            pricing=pricing,
            fallback_per_1k=fallback_per_1k,
            table="client_usage",
        )

    def frontier_spend_usd_for_model_patterns(
        self,
        patterns: list[str] | tuple[str, ...],
        *,
        window: str = "day",
        days: int | None = None,
        pricing: Any = None,
        fallback_per_1k: float = 0.002,
        day: str | None = None,
        month: str | None = None,
        client_ids: list[str] | tuple[str, ...] | None = None,
    ) -> float:
        """L6 spend for models matching any ``fnmatch`` pattern (#1109, #1113).

        When ``client_ids`` is set, sums ``client_usage`` for those clients
        (team-scoped model_max_budget). Otherwise uses org-wide ``usage``.
        """
        import fnmatch

        exprs = [str(p).strip() for p in patterns if str(p).strip()]
        if not self.enabled or not exprs:
            return 0.0
        self.flush()
        ids = [str(c).strip() for c in (client_ids or ()) if str(c).strip()]
        table = "client_usage" if ids else "usage"
        if window in {"lifetime", "total", "all"}:
            where, params = "1 = 1", ()
        elif window == "month":
            where, params = "day LIKE ?", ((month or _today()[:7]) + "-%",)
        elif window == "days":
            n = int(days or 1)
            if n <= 0:
                return 0.0
            cutoff = (datetime.now(timezone.utc) - timedelta(days=max(0, n - 1))).strftime(
                "%Y-%m-%d"
            )
            where, params = "day >= ?", (cutoff,)
        elif window == "day":
            where, params = "day = ?", (day or _today(),)
        else:
            raise ValueError(
                f"window must be 'day', 'month', 'days', or 'lifetime', got {window!r}"
            )
        if ids:
            placeholders = ",".join("?" for _ in ids)
            where = f"({where}) AND client_id IN ({placeholders})"
            params = (*params, *ids)
        try:
            with self._lock, self._connect() as conn:
                rows = conn.execute(
                    f"SELECT model, {_BILLABLE_INPUT_SQL}, {_BILLABLE_OUTPUT_SQL}"
                    f" FROM {table} WHERE " + where + f" AND {_metered_spend_sql()} GROUP BY model",
                    (*params, FRONTIER_TIER, _CLOUD_MODEL_LIKE),
                ).fetchall()
        except Exception:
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
                fallback_per_1k=fallback_per_1k,
            )
        return total

    def model_client_counts(self, *, days: int) -> list[dict[str, Any]]:
        """Per-model request counts by client id for the deprecation report (#2346)."""
        if not self.enabled or days <= 0:
            return []
        self.flush()
        cutoff = (datetime.now(timezone.utc) - timedelta(days=max(0, days - 1))).strftime(
            "%Y-%m-%d"
        )
        try:
            with self._lock, self._connect() as conn:
                rows = conn.execute(
                    "SELECT model, client_id, SUM(requests) FROM client_usage"
                    " WHERE day >= ? GROUP BY model, client_id",
                    (cutoff,),
                ).fetchall()
        except Exception:
            return []
        return [
            {
                "model": str(model or ""),
                "key_id": str(client_id or ""),
                "team_id": "",
                "requests": int(count or 0),
            }
            for model, client_id, count in rows
            if int(count or 0) > 0
        ]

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
        if window in {"lifetime", "total", "all"}:
            where, params = "client_id = ?", (client_id,)
        elif window == "month":
            where, params = (
                "client_id = ? AND day LIKE ?",
                (
                    client_id,
                    (month or _today()[:7]) + "-%",
                ),
            )
        elif window == "day":
            where, params = "client_id = ? AND day = ?", (client_id, day or _today())
        else:
            raise ValueError(f"window must be 'day', 'month', or 'lifetime', got {window!r}")
        return self._request_count_for(where, params)

    def request_count_for_client_days(self, client_id: str, *, days: int) -> int:
        if not self.enabled or not client_id or days <= 0:
            return 0
        cutoff = (datetime.now(timezone.utc) - timedelta(days=max(0, days - 1))).strftime(
            "%Y-%m-%d"
        )
        return self._request_count_for("client_id = ? AND day >= ?", (client_id, cutoff))

    def _request_count_for(self, where: str, params: tuple[Any, ...]) -> int:
        self.flush()
        try:
            with self._lock, self._connect() as conn:
                row = conn.execute(
                    "SELECT COALESCE(SUM(requests), 0), COALESCE(SUM(cache_hits), 0)"
                    f" FROM client_usage WHERE {where}",
                    params,
                ).fetchone()
        except Exception:
            return 0
        if row is None:
            return 0
        requests = int(row[0] or 0)
        cache_hits = int(row[1] or 0)
        return max(0, requests - cache_hits)

    def get_budget_window_state(
        self, scope: str, scope_id: str, duration: str
    ) -> dict[str, Any] | None:
        if not self.enabled:
            return None
        try:
            with self._lock, self._connect() as conn:
                row = conn.execute(
                    "SELECT period_id, carry_usd FROM budget_window_state"
                    " WHERE scope = ? AND scope_id = ? AND duration = ?",
                    (scope, scope_id, duration),
                ).fetchone()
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
                conn.execute(
                    """
                    INSERT INTO budget_window_state (scope, scope_id, duration, period_id, carry_usd)
                    VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT(scope, scope_id, duration) DO UPDATE SET
                        period_id = excluded.period_id,
                        carry_usd = excluded.carry_usd
                    """,
                    (scope, scope_id, duration, period_id, float(carry_usd)),
                )
        except Exception:
            pass

    def prune_before_day(self, cutoff_day: str, *, dry_run: bool = False) -> int:
        if not self.enabled:
            return 0
        self.flush()
        try:
            with self._lock, self._connect() as conn:
                usage = conn.execute(
                    "SELECT COUNT(*) FROM usage WHERE day < ?", (cutoff_day,)
                ).fetchone()[0]
                clients = conn.execute(
                    "SELECT COUNT(*) FROM client_usage WHERE day < ?", (cutoff_day,)
                ).fetchone()[0]
                users = conn.execute(
                    "SELECT COUNT(*) FROM user_usage WHERE day < ?", (cutoff_day,)
                ).fetchone()[0]
                if not dry_run and (usage or clients or users):
                    conn.execute("DELETE FROM usage WHERE day < ?", (cutoff_day,))
                    conn.execute("DELETE FROM client_usage WHERE day < ?", (cutoff_day,))
                    conn.execute("DELETE FROM user_usage WHERE day < ?", (cutoff_day,))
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
        """Delete client_usage / user_usage rows for a subject (#1130).

        Aggregate ``usage`` has no tenant column and is left untouched.
        """
        if not self.enabled:
            return 0
        self.flush()
        ids = [str(c).strip() for c in (client_ids or ()) if str(c).strip()]
        uid = (user_id or "").strip() or None
        if not ids and not uid:
            return 0
        try:
            with self._lock, self._connect() as conn:
                total = 0
                if ids:
                    placeholders = ",".join("?" for _ in ids)
                    for table in ("client_usage", "user_usage"):
                        count = conn.execute(
                            f"SELECT COUNT(*) FROM {table} WHERE client_id IN ({placeholders})",
                            ids,
                        ).fetchone()[0]
                        total += int(count)
                        if not dry_run and count:
                            conn.execute(
                                f"DELETE FROM {table} WHERE client_id IN ({placeholders})",
                                ids,
                            )
                if uid:
                    count = conn.execute(
                        "SELECT COUNT(*) FROM user_usage WHERE user_id = ?",
                        (uid,),
                    ).fetchone()[0]
                    total += int(count)
                    if not dry_run and count:
                        conn.execute(
                            "DELETE FROM user_usage WHERE user_id = ?",
                            (uid,),
                        )
                return total
        except Exception:
            return 0

    def report(
        self, days: int = 7, *, frontier_price_per_1k_tokens: float = 0.002
    ) -> dict[str, Any]:
        if not self.enabled:
            return {"enabled": False, "days": [], "totals": _empty_totals()}
        self.flush()
        cutoff = (datetime.now(timezone.utc) - timedelta(days=max(0, days - 1))).strftime(
            "%Y-%m-%d"
        )
        try:
            with self._lock, self._connect() as conn:
                rows = conn.execute(
                    "SELECT day, tier, requests, cache_hits, prompt_chars, completion_chars"
                    " FROM usage WHERE day >= ? ORDER BY day",
                    (cutoff,),
                ).fetchall()
        except Exception:
            return {"enabled": False, "days": [], "totals": _empty_totals()}
        return _usage_rows_to_report(
            rows, frontier_price_per_1k_tokens=frontier_price_per_1k_tokens
        )

    def report_for_clients(
        self,
        client_ids: list[str] | tuple[str, ...],
        days: int = 7,
        *,
        frontier_price_per_1k_tokens: float = 0.002,
    ) -> dict[str, Any]:
        """Day totals from ``client_usage`` for one team's client ids (#1703)."""
        if not self.enabled:
            return {"enabled": False, "days": [], "totals": _empty_totals()}
        self.flush()
        ids = [str(client).strip() for client in client_ids if str(client).strip()]
        if not ids:
            return {"enabled": True, "days": [], "totals": _empty_totals()}
        cutoff = (datetime.now(timezone.utc) - timedelta(days=max(0, days - 1))).strftime(
            "%Y-%m-%d"
        )
        placeholders = ",".join("?" for _ in ids)
        try:
            with self._lock, self._connect() as conn:
                rows = conn.execute(
                    "SELECT day, tier, SUM(requests), SUM(cache_hits),"
                    " SUM(prompt_chars), SUM(completion_chars)"
                    " FROM client_usage WHERE day >= ?"
                    f" AND client_id IN ({placeholders})"
                    " GROUP BY day, tier ORDER BY day",
                    (cutoff, *ids),
                ).fetchall()
        except Exception:
            return {"enabled": False, "days": [], "totals": _empty_totals()}
        return _usage_rows_to_report(
            rows, frontier_price_per_1k_tokens=frontier_price_per_1k_tokens
        )


def _usage_rows_to_report(
    rows: list[Any], *, frontier_price_per_1k_tokens: float
) -> dict[str, Any]:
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
        # One tier can now have several rows, one per model, so accumulate
        # rather than assign (#156).
        tier_entry = entry["tiers"].setdefault(
            tier,
            {"requests": 0, "cache_hits": 0, "prompt_chars": 0, "completion_chars": 0},
        )
        tier_entry["requests"] += requests
        tier_entry["cache_hits"] += cache_hits
        tier_entry["prompt_chars"] += prompt_chars
        tier_entry["completion_chars"] += completion_chars
        totals["requests"] += requests
        totals["cache_hits"] += cache_hits
        if tier == FRONTIER_TIER:
            totals["frontier_requests"] += requests
        else:
            totals["local_requests"] += requests
            # chars/4 ~ tokens, priced as if a frontier model had served them.
            tokens = (prompt_chars + completion_chars) / 4
            totals["estimated_saved_usd"] += tokens / 1000 * frontier_price_per_1k_tokens
    totals["estimated_saved_usd"] = round(totals["estimated_saved_usd"], 4)
    return {"enabled": True, "days": list(per_day.values()), "totals": totals}


def build_deprecation_exposure(
    rows: list[dict[str, Any]],
    lifecycle: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    """Models with a lifecycle date that still have ledger traffic (#2346).

    ``rows`` are ``{model, key_id, team_id, requests}``. Models with no
    ``deprecated_at`` / ``retires_at`` are skipped. Reject/degrade is unchanged.
    """
    from daari.pricing import matching_model_key

    grouped: dict[str, dict[str, Any]] = {}
    for row in rows:
        model = str(row.get("model") or "")
        requests = int(row.get("requests") or 0)
        if not model or requests <= 0:
            continue
        key = matching_model_key(model, lifecycle) if lifecycle else None
        if key is None:
            continue
        entry = lifecycle.get(key) or {}
        if not isinstance(entry, dict):
            continue
        deprecated_at = entry.get("deprecated_at") or None
        retires_at = entry.get("retires_at") or None
        if not deprecated_at and not retires_at:
            continue
        bucket = grouped.get(key)
        if bucket is None:
            successor = str(entry.get("successor_model") or entry.get("migrate_to") or "").strip()
            source = str(entry.get("deprecation_source") or "").strip()
            bucket = {
                "model": key,
                "deprecated_at": deprecated_at,
                "retires_at": retires_at,
                "deprecation_source": source or None,
                "successor_model": successor or None,
                "requests": 0,
                "by_key": {},
                "by_team": {},
            }
            grouped[key] = bucket
        bucket["requests"] += requests
        key_id = str(row.get("key_id") or "")
        team_id = str(row.get("team_id") or "")
        if key_id:
            bucket["by_key"][key_id] = bucket["by_key"].get(key_id, 0) + requests
        if team_id:
            bucket["by_team"][team_id] = bucket["by_team"].get(team_id, 0) + requests
    out: list[dict[str, Any]] = []
    for bucket in grouped.values():
        out.append(
            {
                **{k: v for k, v in bucket.items() if k not in {"by_key", "by_team"}},
                "by_key": [
                    {"key_id": key_id, "requests": count}
                    for key_id, count in sorted(bucket["by_key"].items())
                ],
                "by_team": [
                    {"team_id": team_id, "requests": count}
                    for team_id, count in sorted(bucket["by_team"].items())
                ],
            }
        )
    out.sort(key=lambda item: (-int(item["requests"]), str(item["model"])))
    return out
