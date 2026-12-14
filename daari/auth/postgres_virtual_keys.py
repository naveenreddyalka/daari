"""Postgres-backed virtual keys / teams for cross-replica fleets (#544).

Duck-types ``VirtualKeyStore``. DSN is ``observability.postgres_url``.
``memory:<name>`` shares a SQLite file across instances for unit tests.

Per-pod ``key_hits`` RPM sampling stays local (in-process for the postgres
path; Redis rate-limit counters already cover distributed RPM).
"""

from __future__ import annotations

import json
import secrets
import tempfile
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from daari.auth.app_groups import (
    APP_GROUPS_PG_SCHEMA,
    AppGroup,
    app_group_from_row,
    coerce_budget_window,
    coerce_max_budget,
    coerce_max_requests,
    normalize_app_group_id,
    normalize_id_list,
    resolve_app_group_client_ids,
)
from daari.auth.end_users import (
    END_USER_OVERRIDES_PG_SCHEMA,
    EndUserOverride,
    coerce_user_usd_cap,
    normalize_end_user_id,
    override_from_row,
)
from daari.auth.virtual_keys import (
    BudgetWindow,
    CreatedKey,
    KEYS_EXPORT_SCHEMA,
    Team,
    VirtualKey,
    VirtualKeyStore,
    _UNSET,
    _max_in_flight_from_meta,
    _parse_metadata,
    coerce_cache_scope,
    coerce_priority,
    expiry_from,
    grace_from,
    normalize_cache_scope,
)
from daari.auth.model_access import coerce_names, decode_names, encode_names

_PG_SCHEMA = """
CREATE TABLE IF NOT EXISTS teams (
    team_id TEXT PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    budget_windows_json TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL,
    region_pin TEXT,
    rpm INTEGER NOT NULL DEFAULT 0,
    tpm INTEGER NOT NULL DEFAULT 0,
    rpd INTEGER NOT NULL DEFAULT 0,
    tpd INTEGER NOT NULL DEFAULT 0,
    allowed_models_json TEXT,
    model_groups_json TEXT,
    cache_scope TEXT NOT NULL DEFAULT 'global',
    priority TEXT NOT NULL DEFAULT 'normal'
);
CREATE TABLE IF NOT EXISTS virtual_keys (
    key_hash TEXT PRIMARY KEY,
    key_id TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    prefix TEXT NOT NULL,
    created_at TEXT NOT NULL,
    revoked_at TEXT,
    expires_at TEXT,
    daily_budget_usd DOUBLE PRECISION NOT NULL DEFAULT 0,
    monthly_budget_usd DOUBLE PRECISION NOT NULL DEFAULT 0,
    rpm INTEGER NOT NULL DEFAULT 0,
    tpm INTEGER NOT NULL DEFAULT 0,
    rpd INTEGER NOT NULL DEFAULT 0,
    tier_cap TEXT,
    client_id TEXT,
    team_id TEXT,
    budget_windows_json TEXT NOT NULL DEFAULT '[]',
    metadata_json TEXT NOT NULL DEFAULT '{}',
    user_daily_usd_cap DOUBLE PRECISION NOT NULL DEFAULT 0,
    user_rpd INTEGER NOT NULL DEFAULT 0,
    tpd INTEGER NOT NULL DEFAULT 0,
    user_tpd INTEGER NOT NULL DEFAULT 0,
    previous_key_hash TEXT,
    previous_prefix TEXT,
    previous_expires_at TEXT,
    region_pin TEXT,
    allowed_models_json TEXT,
    model_groups_json TEXT,
    cache_scope TEXT NOT NULL DEFAULT 'global',
    priority TEXT NOT NULL DEFAULT 'normal',
    last_used_at TEXT
);
CREATE TABLE IF NOT EXISTS team_members (
    subject TEXT NOT NULL,
    team_id TEXT NOT NULL,
    PRIMARY KEY (subject, team_id)
);
"""
# Per-end-user block / cap overrides (#1547); additive CREATE IF NOT EXISTS.
_PG_SCHEMA += END_USER_OVERRIDES_PG_SCHEMA
_PG_SCHEMA += APP_GROUPS_PG_SCHEMA

_PG_TEAM_MIGRATIONS = (
    "ALTER TABLE teams ADD COLUMN IF NOT EXISTS rpm INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE teams ADD COLUMN IF NOT EXISTS tpm INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE teams ADD COLUMN IF NOT EXISTS rpd INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE teams ADD COLUMN IF NOT EXISTS tpd INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE teams ADD COLUMN IF NOT EXISTS allowed_models_json TEXT",
    "ALTER TABLE teams ADD COLUMN IF NOT EXISTS model_groups_json TEXT",
    "ALTER TABLE teams ADD COLUMN IF NOT EXISTS cache_scope TEXT NOT NULL DEFAULT 'global'",
    "ALTER TABLE teams ADD COLUMN IF NOT EXISTS priority TEXT NOT NULL DEFAULT 'normal'",
    "ALTER TABLE teams ADD COLUMN IF NOT EXISTS metadata_json TEXT NOT NULL DEFAULT '{}'",
)
_PG_KEY_MIGRATIONS = (
    "ALTER TABLE virtual_keys ADD COLUMN IF NOT EXISTS allowed_models_json TEXT",
    "ALTER TABLE virtual_keys ADD COLUMN IF NOT EXISTS model_groups_json TEXT",
    "ALTER TABLE virtual_keys ADD COLUMN IF NOT EXISTS rpd INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE virtual_keys ADD COLUMN IF NOT EXISTS cache_scope TEXT NOT NULL DEFAULT 'global'",
    "ALTER TABLE virtual_keys ADD COLUMN IF NOT EXISTS priority TEXT NOT NULL DEFAULT 'normal'",
    "ALTER TABLE virtual_keys ADD COLUMN IF NOT EXISTS last_used_at TEXT",
    "ALTER TABLE virtual_keys ADD COLUMN IF NOT EXISTS user_rpd INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE virtual_keys ADD COLUMN IF NOT EXISTS tpd INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE virtual_keys ADD COLUMN IF NOT EXISTS user_tpd INTEGER NOT NULL DEFAULT 0",
)

_MEMORY_PATHS: dict[str, Path] = {}
_MEMORY_META = threading.Lock()


class PostgresBackendUnavailable(RuntimeError):
    """Postgres control-plane store is unreachable (fail-closed for auth, #1652)."""

    def __init__(self, store: str, detail: str = "") -> None:
        self.store = store
        self.detail = detail
        message = f"postgres backend unavailable ({store})"
        if detail:
            message = f"{message}: {detail}"
        super().__init__(message)


def _memory_sqlite_path(dsn: str) -> Path:
    with _MEMORY_META:
        if dsn not in _MEMORY_PATHS:
            handle = tempfile.NamedTemporaryFile(
                prefix="daari-vk-", suffix=".sqlite3", delete=False
            )
            handle.close()
            _MEMORY_PATHS[dsn] = Path(handle.name)
        return _MEMORY_PATHS[dsn]


class PostgresVirtualKeyStore:
    """Fleet-shared virtual keys via Postgres (or shared memory: SQLite for tests)."""

    def __init__(self, dsn: str, enabled: bool = True) -> None:
        self.dsn = dsn
        self.path = dsn
        self.enabled = enabled
        self.backend_kind = "postgres"
        self.unreachable = False
        self._unreach_detail = ""
        self._lock = threading.Lock()
        self._memory = dsn.startswith("memory:")
        # Local RPM sampler — not fleet-shared (#544).
        self._local_hits: dict[str, list[float]] = {}
        self._inner: VirtualKeyStore | None = None
        if self._memory:
            self._inner = VirtualKeyStore(_memory_sqlite_path(dsn), enabled=enabled)
            self.enabled = self._inner.enabled
            return
        if self.enabled:
            try:
                with self._connect_raw() as conn:
                    with conn.cursor() as cur:
                        cur.execute(_PG_SCHEMA)
                        for stmt in _PG_TEAM_MIGRATIONS:
                            cur.execute(stmt)
                        for stmt in _PG_KEY_MIGRATIONS:
                            cur.execute(stmt)
                    conn.commit()
            except Exception as exc:
                # Keep enabled=True so auth stays required (fail-closed, #1652).
                self.unreachable = True
                self._unreach_detail = f"{type(exc).__name__}: {exc}"

    def _connect_raw(self) -> Any:
        try:
            import psycopg
        except ImportError as exc:
            raise RuntimeError(
                "server.virtual_keys.backend=postgres requires psycopg — "
                "pip install 'psycopg[binary]>=3' (or daari[postgres])"
            ) from exc
        return psycopg.connect(self.dsn)

    def _connect(self) -> Any:
        if self.unreachable:
            raise PostgresBackendUnavailable("virtual_keys", self._unreach_detail)
        try:
            return self._connect_raw()
        except PostgresBackendUnavailable:
            raise
        except RuntimeError:
            # Missing optional dependency — surface the install hint unchanged.
            raise
        except Exception as exc:
            self.unreachable = True
            self._unreach_detail = f"{type(exc).__name__}: {exc}"
            raise PostgresBackendUnavailable(
                "virtual_keys", self._unreach_detail
            ) from exc

    def probe(self) -> str:
        """Return ``ok`` or the exception type name for ``/ready`` / doctor (#1652)."""
        if self._memory or self._inner is not None:
            return "ok"
        try:
            with self._connect_raw() as conn:
                with conn.cursor() as cur:
                    cur.execute("SELECT 1")
            self.unreachable = False
            self._unreach_detail = ""
            return "ok"
        except Exception as exc:
            self.unreachable = True
            self._unreach_detail = f"{type(exc).__name__}: {exc}"
            return type(exc).__name__

    def _delegate(self) -> VirtualKeyStore | None:
        return self._inner

    # Reuse parsing helpers from the SQLite store.
    _windows_json = staticmethod(VirtualKeyStore._windows_json)
    _parse_windows = staticmethod(VirtualKeyStore._parse_windows)
    _hash = staticmethod(VirtualKeyStore._hash)

    def create_team(
        self,
        name: str,
        *,
        budget_windows: list[BudgetWindow] | None = None,
        daily_budget_usd: float = 0.0,
        monthly_budget_usd: float = 0.0,
        region_pin: str | None = None,
        rpm: int = 0,
        tpm: int = 0,
        rpd: int = 0,
        tpd: int = 0,
        allowed_models: list[str] | tuple[str, ...] | None = None,
        model_groups: list[str] | tuple[str, ...] | None = None,
        cache_scope: str = "global",
        priority: str = "normal",
        max_in_flight: int = 0,
        model_group_budgets: dict[str, list[BudgetWindow] | tuple[BudgetWindow, ...]] | None = None,
        model_max_budget: dict[str, Any] | None = None,
        metadata: dict[str, Any] | None = None,
        signal_overrides: list[Any] | tuple[Any, ...] | None = None,
        allowed_service_tiers: list[str] | tuple[str, ...] | None = None,
        degrade_disallowed_service_tier: bool = False,
        allowed_ips: list[str] | tuple[str, ...] | None = None,
        frontier_api_key: str | None = None,
        frontier_pool: str | None = None,
        frontier_is_exclusive: bool = False,
        frontier_is_byok_only: bool = False,
        frontier_is_required: bool = False,
        frontier_allowed_models: list[str] | tuple[str, ...] | None = None,
    ) -> Team:
        if self._inner is not None:
            return self._inner.create_team(
                name,
                budget_windows=budget_windows,
                daily_budget_usd=daily_budget_usd,
                monthly_budget_usd=monthly_budget_usd,
                region_pin=region_pin,
                rpm=rpm,
                tpm=tpm,
                rpd=rpd,
                tpd=tpd,
                allowed_models=allowed_models,
                model_groups=model_groups,
                cache_scope=cache_scope,
                priority=priority,
                max_in_flight=max_in_flight,
                model_group_budgets=model_group_budgets,
                model_max_budget=model_max_budget,
                metadata=metadata,
                signal_overrides=signal_overrides,
                allowed_service_tiers=allowed_service_tiers,
                degrade_disallowed_service_tier=degrade_disallowed_service_tier,
                allowed_ips=allowed_ips,
                frontier_api_key=frontier_api_key,
                frontier_pool=frontier_pool,
                frontier_is_exclusive=frontier_is_exclusive,
                frontier_is_byok_only=frontier_is_byok_only,
                frontier_is_required=frontier_is_required,
                frontier_allowed_models=frontier_allowed_models,
            )
        if not self.enabled:
            raise RuntimeError("virtual key store is disabled")
        from daari.auth.budgets import (
            coalesce_windows,
            encode_model_group_budgets,
            encode_model_max_budget,
            windows_from_flat,
        )
        from daari.auth.ip_access import coerce_ips, ips_from_meta, write_ips_to_meta
        from daari.auth.service_tier_access import (
            coerce_tiers,
            degrade_from_meta,
            tiers_from_meta,
            write_tiers_to_meta,
        )
        from daari.router.signals import encode_signal_overrides

        windows = coalesce_windows(
            list(budget_windows or ())
            or list(windows_from_flat(daily_usd=daily_budget_usd, monthly_usd=monthly_budget_usd))
        )
        pin = (region_pin or "").strip() or None
        team_rpm = max(0, int(rpm))
        team_tpm = max(0, int(tpm))
        team_rpd = max(0, int(rpd))
        team_mif = max(0, int(max_in_flight))
        models = coerce_names(allowed_models)
        groups = coerce_names(model_groups)
        scope = normalize_cache_scope(cache_scope)
        prio = coerce_priority(priority)
        meta = dict(metadata or {})
        if team_mif > 0:
            meta["max_in_flight"] = team_mif
        if model_group_budgets:
            meta["model_group_budgets"] = encode_model_group_budgets(model_group_budgets)
        if model_max_budget:
            meta["model_max_budget"] = encode_model_max_budget(model_max_budget)
        if signal_overrides is not None:
            encoded = encode_signal_overrides(signal_overrides)
            if encoded:
                meta["signal_overrides"] = encoded
            else:
                meta.pop("signal_overrides", None)
        tiers = coerce_tiers(allowed_service_tiers)
        meta = write_tiers_to_meta(
            meta,
            allowed_service_tiers=tiers,
            degrade_disallowed_service_tier=bool(degrade_disallowed_service_tier),
        )
        ips = coerce_ips(allowed_ips)
        meta = write_ips_to_meta(meta, allowed_ips=ips)
        from daari.auth.frontier_binding import (
            allowed_models_from_meta,
            binding_from_meta,
            byok_only_from_meta,
            exclusive_from_meta,
            required_from_meta,
            write_binding_to_meta,
        )

        if (
            frontier_api_key is not None
            or frontier_pool is not None
            or frontier_is_exclusive
            or frontier_is_byok_only
            or frontier_is_required
            or frontier_allowed_models is not None
        ):
            meta = write_binding_to_meta(
                meta,
                frontier_api_key=frontier_api_key,
                frontier_pool=frontier_pool,
                frontier_is_exclusive=frontier_is_exclusive,
                frontier_is_byok_only=frontier_is_byok_only,
                frontier_is_required=frontier_is_required,
                frontier_allowed_models=frontier_allowed_models,
            )
        bound_key, bound_pool = binding_from_meta(meta)
        bound_exclusive = exclusive_from_meta(meta)
        bound_byok_only = byok_only_from_meta(meta)
        bound_required = required_from_meta(meta)
        bound_coverage = allowed_models_from_meta(meta)
        team_id = secrets.token_hex(8)
        created = datetime.now(timezone.utc).isoformat()
        with self._lock, self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT team_id, budget_windows_json, region_pin, rpm, tpm,"
                    " allowed_models_json, model_groups_json, rpd, cache_scope, priority,"
                    " metadata_json"
                    " FROM teams WHERE name = %s",
                    (name,),
                )
                existing = cur.fetchone()
                if existing:
                    existing_meta = (
                        _parse_metadata(existing[10]) if len(existing) > 10 else {}
                    )
                    existing_key, existing_pool = binding_from_meta(existing_meta)
                    return Team(
                        team_id=existing[0],
                        name=name,
                        budget_windows=self._parse_windows(existing[1]),
                        region_pin=existing[2],
                        rpm=int(existing[3] or 0),
                        tpm=int(existing[4] or 0),
                        allowed_models=decode_names(existing[5]) if len(existing) > 5 else None,
                        model_groups=decode_names(existing[6]) if len(existing) > 6 else None,
                        rpd=int(existing[7] or 0) if len(existing) > 7 else 0,
                        cache_scope=coerce_cache_scope(existing[8])
                        if len(existing) > 8
                        else "global",
                        priority=coerce_priority(existing[9]) if len(existing) > 9 else "normal",
                        max_in_flight=_max_in_flight_from_meta(existing_meta),
                        allowed_service_tiers=tiers_from_meta(existing_meta),
                        degrade_disallowed_service_tier=degrade_from_meta(existing_meta),
                        allowed_ips=ips_from_meta(existing_meta),
                        frontier_api_key=existing_key,
                        frontier_pool=existing_pool,
                        frontier_is_exclusive=exclusive_from_meta(existing_meta),
                        frontier_is_byok_only=byok_only_from_meta(existing_meta),
                        frontier_is_required=required_from_meta(existing_meta),
                        frontier_allowed_models=allowed_models_from_meta(existing_meta),
                        metadata=existing_meta,
                    )
                cur.execute(
                    "INSERT INTO teams (team_id, name, budget_windows_json, created_at,"
                    " region_pin, rpm, tpm, allowed_models_json, model_groups_json, rpd,"
                    " cache_scope, priority, metadata_json)"
                    " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                    (
                        team_id,
                        name,
                        self._windows_json(windows),
                        created,
                        pin,
                        team_rpm,
                        team_tpm,
                        encode_names(models),
                        encode_names(groups),
                        team_rpd,
                        scope,
                        prio,
                        json.dumps(meta),
                    ),
                )
            conn.commit()
        return Team(
            team_id=team_id,
            name=name,
            budget_windows=windows,
            region_pin=pin,
            rpm=team_rpm,
            tpm=team_tpm,
            allowed_models=models,
            model_groups=groups,
            rpd=team_rpd,
            cache_scope=scope,
            priority=prio,
            max_in_flight=team_mif,
            allowed_service_tiers=tiers,
            degrade_disallowed_service_tier=bool(degrade_disallowed_service_tier),
            allowed_ips=ips,
            frontier_api_key=bound_key,
            frontier_pool=bound_pool,
            frontier_is_exclusive=bound_exclusive,
            frontier_is_byok_only=bound_byok_only,
            frontier_is_required=bound_required,
            frontier_allowed_models=bound_coverage,
            metadata=meta,
        )

    def update_team(
        self,
        team_id: str,
        *,
        budget_windows: list[BudgetWindow] | None = None,
        daily_budget_usd: float = 0.0,
        monthly_budget_usd: float = 0.0,
        region_pin: str | None = None,
        rpm: int | None = None,
        tpm: int | None = None,
        rpd: int | None = None,
        tpd: int | None = None,
        allowed_models: list[str] | tuple[str, ...] | None | object = _UNSET,
        model_groups: list[str] | tuple[str, ...] | None | object = _UNSET,
        signal_overrides: list[Any] | tuple[Any, ...] | None | object = _UNSET,
    ) -> Team:
        if self._inner is not None:
            return self._inner.update_team(
                team_id,
                budget_windows=budget_windows,
                daily_budget_usd=daily_budget_usd,
                monthly_budget_usd=monthly_budget_usd,
                region_pin=region_pin,
                rpm=rpm,
                tpm=tpm,
                rpd=rpd,
                tpd=tpd,
                allowed_models=allowed_models,
                model_groups=model_groups,
                signal_overrides=signal_overrides,
            )
        if not self.enabled:
            raise RuntimeError("virtual key store is disabled")
        from daari.auth.budgets import coalesce_windows, windows_from_flat
        from daari.router.signals import encode_signal_overrides

        windows = coalesce_windows(
            list(budget_windows or ())
            or list(windows_from_flat(daily_usd=daily_budget_usd, monthly_usd=monthly_budget_usd))
        )
        pin = (region_pin or "").strip() or None
        with self._lock, self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT name, region_pin, rpm, tpm, allowed_models_json, model_groups_json, rpd,"
                    " metadata_json"
                    " FROM teams WHERE team_id = %s",
                    (team_id,),
                )
                row = cur.fetchone()
                if row is None:
                    raise KeyError(team_id)
                if region_pin is None:
                    pin = row[1]
                team_rpm = max(0, int(rpm)) if rpm is not None else int(row[2] or 0)
                team_tpm = max(0, int(tpm)) if tpm is not None else int(row[3] or 0)
                team_rpd = (
                    max(0, int(rpd)) if rpd is not None else int(row[6] or 0) if len(row) > 6 else 0
                )
                models = (
                    decode_names(row[4])
                    if allowed_models is _UNSET
                    else coerce_names(allowed_models)  # type: ignore[arg-type]
                )
                groups = (
                    decode_names(row[5]) if model_groups is _UNSET else coerce_names(model_groups)  # type: ignore[arg-type]
                )
                meta = _parse_metadata(row[7]) if len(row) > 7 else {}
                if signal_overrides is not _UNSET:
                    encoded = encode_signal_overrides(signal_overrides)
                    if encoded:
                        meta["signal_overrides"] = encoded
                    else:
                        meta.pop("signal_overrides", None)
                cur.execute(
                    "UPDATE teams SET budget_windows_json = %s, region_pin = %s,"
                    " rpm = %s, tpm = %s, allowed_models_json = %s, model_groups_json = %s,"
                    " rpd = %s, metadata_json = %s"
                    " WHERE team_id = %s",
                    (
                        self._windows_json(windows),
                        pin,
                        team_rpm,
                        team_tpm,
                        encode_names(models),
                        encode_names(groups),
                        team_rpd,
                        json.dumps(meta),
                        team_id,
                    ),
                )
            conn.commit()
        return Team(
            team_id=team_id,
            name=row[0],
            budget_windows=windows,
            region_pin=pin,
            rpm=team_rpm,
            tpm=team_tpm,
            allowed_models=models,
            model_groups=groups,
            rpd=team_rpd,
            metadata=meta,
        )

    def get_team(self, team_id: str | None = None, *, name: str | None = None) -> Team | None:
        if self._inner is not None:
            return self._inner.get_team(team_id, name=name)
        if not self.enabled or (not team_id and not name):
            return None
        with self._lock, self._connect() as conn:
            with conn.cursor() as cur:
                if team_id:
                    cur.execute(
                        "SELECT team_id, name, budget_windows_json, region_pin, rpm, tpm,"
                        " allowed_models_json, model_groups_json, rpd, cache_scope, priority, metadata_json"
                        " FROM teams WHERE team_id = %s",
                        (team_id,),
                    )
                else:
                    cur.execute(
                        "SELECT team_id, name, budget_windows_json, region_pin, rpm, tpm,"
                        " allowed_models_json, model_groups_json, rpd, cache_scope, priority, metadata_json"
                        " FROM teams WHERE name = %s",
                        (name,),
                    )
                row = cur.fetchone()
        if row is None:
            return None
        from daari.auth.frontier_binding import (
            allowed_models_from_meta,
            binding_from_meta,
            byok_only_from_meta,
            exclusive_from_meta,
            required_from_meta,
        )
        from daari.auth.ip_access import ips_from_meta
        from daari.auth.service_tier_access import degrade_from_meta, tiers_from_meta

        team_meta = _parse_metadata(row[11]) if len(row) > 11 else {}
        bound_key, bound_pool = binding_from_meta(team_meta)
        return Team(
            team_id=row[0],
            name=row[1],
            budget_windows=self._parse_windows(row[2]),
            region_pin=row[3],
            rpm=int(row[4] or 0),
            tpm=int(row[5] or 0),
            allowed_models=decode_names(row[6]) if len(row) > 6 else None,
            model_groups=decode_names(row[7]) if len(row) > 7 else None,
            rpd=int(row[8] or 0) if len(row) > 8 else 0,
            cache_scope=coerce_cache_scope(row[9]) if len(row) > 9 else "global",
            priority=coerce_priority(row[10]) if len(row) > 10 else "normal",
            max_in_flight=_max_in_flight_from_meta(team_meta),
            allowed_service_tiers=tiers_from_meta(team_meta),
            degrade_disallowed_service_tier=degrade_from_meta(team_meta),
            allowed_ips=ips_from_meta(team_meta),
            frontier_api_key=bound_key,
            frontier_pool=bound_pool,
            frontier_is_exclusive=exclusive_from_meta(team_meta),
            frontier_is_byok_only=byok_only_from_meta(team_meta),
            frontier_is_required=required_from_meta(team_meta),
            frontier_allowed_models=allowed_models_from_meta(team_meta),
            metadata=team_meta,
        )

    def list_teams(self) -> list[Team]:
        if self._inner is not None:
            return self._inner.list_teams()
        if not self.enabled:
            return []
        from daari.auth.frontier_binding import (
            allowed_models_from_meta,
            binding_from_meta,
            byok_only_from_meta,
            exclusive_from_meta,
            required_from_meta,
        )
        from daari.auth.ip_access import ips_from_meta
        from daari.auth.service_tier_access import degrade_from_meta, tiers_from_meta

        with self._lock, self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT team_id, name, budget_windows_json, region_pin, rpm, tpm,"
                    " allowed_models_json, model_groups_json, rpd, cache_scope, priority, metadata_json"
                    " FROM teams ORDER BY created_at ASC, team_id ASC"
                )
                rows = cur.fetchall()
        out: list[Team] = []
        for row in rows:
            team_meta = _parse_metadata(row[11]) if len(row) > 11 else {}
            bound_key, bound_pool = binding_from_meta(team_meta)
            out.append(
                Team(
                    team_id=row[0],
                    name=row[1],
                    budget_windows=self._parse_windows(row[2]),
                    region_pin=row[3],
                    rpm=int(row[4] or 0),
                    tpm=int(row[5] or 0),
                    allowed_models=decode_names(row[6]) if len(row) > 6 else None,
                    model_groups=decode_names(row[7]) if len(row) > 7 else None,
                    rpd=int(row[8] or 0) if len(row) > 8 else 0,
                    cache_scope=coerce_cache_scope(row[9]) if len(row) > 9 else "global",
                    priority=coerce_priority(row[10]) if len(row) > 10 else "normal",
                    max_in_flight=_max_in_flight_from_meta(team_meta),
                    allowed_service_tiers=tiers_from_meta(team_meta),
                    degrade_disallowed_service_tier=degrade_from_meta(team_meta),
                    allowed_ips=ips_from_meta(team_meta),
                    frontier_api_key=bound_key,
                    frontier_pool=bound_pool,
                    frontier_is_exclusive=exclusive_from_meta(team_meta),
            frontier_is_byok_only=byok_only_from_meta(team_meta),
            frontier_is_required=required_from_meta(team_meta),
            frontier_allowed_models=allowed_models_from_meta(team_meta),
                    metadata=team_meta,
                )
            )
        return out

    def team_client_ids(self, team_id: str) -> list[str]:
        if self._inner is not None:
            return self._inner.team_client_ids(team_id)
        if not self.enabled:
            return []
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT key_id, client_id FROM virtual_keys"
                    " WHERE team_id = %s AND revoked_at IS NULL",
                    (team_id,),
                )
                rows = cur.fetchall()
        return [row[1] or row[0] for row in rows]

    def set_team_memberships(self, subject: str, team_ids: list[str] | tuple[str, ...]) -> None:
        if self._inner is not None:
            return self._inner.set_team_memberships(subject, team_ids)
        if not self.enabled:
            return
        sub = (subject or "").strip()
        if not sub:
            return
        wanted = [str(t).strip() for t in team_ids if str(t).strip()]
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute("DELETE FROM team_members WHERE subject = %s", (sub,))
                for team_id in wanted:
                    cur.execute(
                        "INSERT INTO team_members (subject, team_id) VALUES (%s, %s)"
                        " ON CONFLICT DO NOTHING",
                        (sub, team_id),
                    )
            conn.commit()

    def add_team_membership(self, subject: str, team_id: str) -> None:
        if self._inner is not None:
            return self._inner.add_team_membership(subject, team_id)
        if not self.enabled:
            return
        sub = (subject or "").strip()
        tid = (team_id or "").strip()
        if not sub or not tid:
            return
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO team_members (subject, team_id) VALUES (%s, %s)"
                    " ON CONFLICT DO NOTHING",
                    (sub, tid),
                )
            conn.commit()

    def list_team_memberships(self, subject: str) -> list[str]:
        if self._inner is not None:
            return self._inner.list_team_memberships(subject)
        if not self.enabled:
            return []
        sub = (subject or "").strip()
        if not sub:
            return []
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT team_id FROM team_members WHERE subject = %s ORDER BY team_id",
                    (sub,),
                )
                rows = cur.fetchall()
        return [row[0] for row in rows]

    def is_team_member(self, subject: str, team_id: str) -> bool:
        if self._inner is not None:
            return self._inner.is_team_member(subject, team_id)
        if not self.enabled:
            return False
        sub = (subject or "").strip()
        tid = (team_id or "").strip()
        if not sub or not tid:
            return False
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT 1 FROM team_members WHERE subject = %s AND team_id = %s",
                    (sub, tid),
                )
                row = cur.fetchone()
        return row is not None

    def create(
        self,
        name: str,
        *,
        daily_budget_usd: float = 0.0,
        monthly_budget_usd: float = 0.0,
        rpm: int = 0,
        tpm: int = 0,
        rpd: int = 0,
        tpd: int = 0,
        tier_cap: str | None = None,
        client_id: str | None = None,
        team: str | None = None,
        budget_windows: list[BudgetWindow] | None = None,
        metadata: dict[str, Any] | None = None,
        expires_at: str | None = None,
        user_daily_usd_cap: float = 0.0,
        user_rpd: int = 0,
        user_tpd: int = 0,
        region_pin: str | None = None,
        allowed_models: list[str] | tuple[str, ...] | None = None,
        model_groups: list[str] | tuple[str, ...] | None = None,
        cache_scope: str = "global",
        priority: str = "normal",
        model_group_budgets: dict[str, list[BudgetWindow] | tuple[BudgetWindow, ...]] | None = None,
        model_max_budget: dict[str, Any] | None = None,
        signal_overrides: list[Any] | tuple[Any, ...] | None = None,
        max_in_flight: int = 0,
        allowed_service_tiers: list[str] | tuple[str, ...] | None = None,
        degrade_disallowed_service_tier: bool = False,
        allowed_ips: list[str] | tuple[str, ...] | None = None,
        frontier_api_key: str | None = None,
        frontier_pool: str | None = None,
        creator_user_id: str | None = None,
    ) -> CreatedKey:
        if self._inner is not None:
            return self._inner.create(
                name,
                daily_budget_usd=daily_budget_usd,
                monthly_budget_usd=monthly_budget_usd,
                rpm=rpm,
                tpm=tpm,
                rpd=rpd,
                tpd=tpd,
                tier_cap=tier_cap,
                client_id=client_id,
                team=team,
                budget_windows=budget_windows,
                metadata=metadata,
                expires_at=expires_at,
                user_daily_usd_cap=user_daily_usd_cap,
                user_rpd=user_rpd,
                user_tpd=user_tpd,
                region_pin=region_pin,
                allowed_models=allowed_models,
                model_groups=model_groups,
                cache_scope=cache_scope,
                priority=priority,
                model_group_budgets=model_group_budgets,
                model_max_budget=model_max_budget,
                signal_overrides=signal_overrides,
                max_in_flight=max_in_flight,
                allowed_service_tiers=allowed_service_tiers,
                degrade_disallowed_service_tier=degrade_disallowed_service_tier,
                allowed_ips=allowed_ips,
                frontier_api_key=frontier_api_key,
                frontier_pool=frontier_pool,
                creator_user_id=creator_user_id,
            )
        if not self.enabled:
            raise RuntimeError("virtual key store is disabled")
        from daari.auth.budgets import (
            coalesce_windows,
            encode_model_group_budgets,
            encode_model_max_budget,
            windows_from_flat,
        )
        from daari.auth.ip_access import coerce_ips, write_ips_to_meta
        from daari.auth.service_tier_access import coerce_tiers, write_tiers_to_meta
        from daari.router.signals import encode_signal_overrides

        expires_at = expiry_from(expires_at)
        plaintext = f"dk_{secrets.token_urlsafe(32)}"
        key_id = secrets.token_hex(8)
        prefix = plaintext[:10]
        created = datetime.now(timezone.utc).isoformat()
        team_row = self.create_team(team) if team else None
        windows = coalesce_windows(
            list(budget_windows or ())
            + list(windows_from_flat(daily_usd=daily_budget_usd, monthly_usd=monthly_budget_usd))
        )
        meta = dict(metadata or {})
        from daari.auth.virtual_keys import _creator_user_id_from_meta

        creator = (
            str(creator_user_id).strip() or None
            if creator_user_id is not None
            else _creator_user_id_from_meta(meta)
        )
        if creator:
            meta["creator_user_id"] = creator
        else:
            meta.pop("creator_user_id", None)
        key_mif = max(0, int(max_in_flight))
        if key_mif > 0:
            meta["max_in_flight"] = key_mif
        if model_group_budgets:
            meta["model_group_budgets"] = encode_model_group_budgets(model_group_budgets)
        if model_max_budget:
            meta["model_max_budget"] = encode_model_max_budget(model_max_budget)
        pin = (region_pin or "").strip() or None
        if pin:
            meta["region_pin"] = pin
        prio = coerce_priority(priority)
        if "priority" in meta or priority != "normal":
            meta["priority"] = prio
        if signal_overrides is not None:
            encoded = encode_signal_overrides(signal_overrides)
            if encoded:
                meta["signal_overrides"] = encoded
            else:
                meta.pop("signal_overrides", None)
        tiers = coerce_tiers(allowed_service_tiers)
        meta = write_tiers_to_meta(
            meta,
            allowed_service_tiers=tiers,
            degrade_disallowed_service_tier=bool(degrade_disallowed_service_tier),
        )
        ips = coerce_ips(allowed_ips)
        meta = write_ips_to_meta(meta, allowed_ips=ips)
        models = coerce_names(allowed_models)
        groups = coerce_names(model_groups)
        scope = normalize_cache_scope(cache_scope)
        with self._lock, self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO virtual_keys (key_hash, key_id, name, prefix, created_at,"
                    " daily_budget_usd, monthly_budget_usd, rpm, tpm, tier_cap, client_id,"
                    " team_id, budget_windows_json, metadata_json, expires_at, user_daily_usd_cap,"
                    " region_pin, allowed_models_json, model_groups_json, rpd, cache_scope,"
                    " priority, user_rpd)"
                    " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                    (
                        self._hash(plaintext),
                        key_id,
                        name,
                        prefix,
                        created,
                        float(daily_budget_usd),
                        float(monthly_budget_usd),
                        int(rpm),
                        int(tpm),
                        tier_cap,
                        client_id,
                        team_row.team_id if team_row else None,
                        self._windows_json(windows),
                        json.dumps(meta),
                        expires_at,
                        float(user_daily_usd_cap),
                        pin,
                        encode_names(models),
                        encode_names(groups),
                        max(0, int(rpd)),
                        scope,
                        prio,
                        max(0, int(user_rpd)),
                    ),
                )
            conn.commit()
        return CreatedKey(
            key=VirtualKey(
                key_id=key_id,
                name=name,
                prefix=prefix,
                daily_budget_usd=daily_budget_usd,
                monthly_budget_usd=monthly_budget_usd,
                rpm=rpm,
                tpm=tpm,
                rpd=max(0, int(rpd)),
                tier_cap=tier_cap,
                client_id=client_id,
                team_id=team_row.team_id if team_row else None,
                team_name=team_row.name if team_row else None,
                budget_windows=windows,
                metadata=meta,
                expires_at=expires_at,
                user_daily_usd_cap=float(user_daily_usd_cap),
                user_rpd=max(0, int(user_rpd)),
                region_pin=pin,
                allowed_models=models,
                model_groups=groups,
                cache_scope=scope,
                priority=prio,
                max_in_flight=key_mif,
                allowed_service_tiers=tiers,
                degrade_disallowed_service_tier=bool(degrade_disallowed_service_tier),
                allowed_ips=ips,
                creator_user_id=creator,
            ),
            plaintext=plaintext,
        )

    def update_limits(
        self,
        key_id: str,
        *,
        daily_budget_usd: float = 0.0,
        monthly_budget_usd: float = 0.0,
        rpm: int = 0,
        tpm: int = 0,
        tier_cap: str | None = None,
        team: str | None = None,
        budget_windows: list[BudgetWindow] | None = None,
        metadata: dict[str, Any] | None = None,
        user_daily_usd_cap: float | None = None,
    ) -> bool:
        if self._inner is not None:
            return self._inner.update_limits(
                key_id,
                daily_budget_usd=daily_budget_usd,
                monthly_budget_usd=monthly_budget_usd,
                rpm=rpm,
                tpm=tpm,
                tier_cap=tier_cap,
                team=team,
                budget_windows=budget_windows,
                metadata=metadata,
                user_daily_usd_cap=user_daily_usd_cap,
            )
        if not self.enabled:
            return False
        from daari.auth.budgets import coalesce_windows, windows_from_flat

        team_row = self.create_team(team) if team else None
        windows = coalesce_windows(
            list(budget_windows or ())
            + list(windows_from_flat(daily_usd=daily_budget_usd, monthly_usd=monthly_budget_usd))
        )
        with self._lock, self._connect() as conn:
            with conn.cursor() as cur:
                if user_daily_usd_cap is None:
                    cur.execute(
                        "UPDATE virtual_keys SET daily_budget_usd = %s, monthly_budget_usd = %s,"
                        " rpm = %s, tpm = %s, tier_cap = %s, team_id = %s, budget_windows_json = %s,"
                        " metadata_json = %s WHERE key_id = %s AND revoked_at IS NULL",
                        (
                            float(daily_budget_usd),
                            float(monthly_budget_usd),
                            int(rpm),
                            int(tpm),
                            tier_cap,
                            team_row.team_id if team_row else None,
                            self._windows_json(windows),
                            json.dumps(metadata or {}),
                            key_id,
                        ),
                    )
                else:
                    cur.execute(
                        "UPDATE virtual_keys SET daily_budget_usd = %s, monthly_budget_usd = %s,"
                        " rpm = %s, tpm = %s, tier_cap = %s, team_id = %s, budget_windows_json = %s,"
                        " metadata_json = %s, user_daily_usd_cap = %s"
                        " WHERE key_id = %s AND revoked_at IS NULL",
                        (
                            float(daily_budget_usd),
                            float(monthly_budget_usd),
                            int(rpm),
                            int(tpm),
                            tier_cap,
                            team_row.team_id if team_row else None,
                            self._windows_json(windows),
                            json.dumps(metadata or {}),
                            float(user_daily_usd_cap),
                            key_id,
                        ),
                    )
                updated = cur.rowcount > 0
            conn.commit()
        return updated

    def update_rpd(self, key_id: str, rpd: int) -> bool:
        if self._inner is not None:
            return self._inner.update_rpd(key_id, rpd)
        if not self.enabled:
            return False
        with self._lock, self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE virtual_keys SET rpd = %s WHERE key_id = %s AND revoked_at IS NULL",
                    (max(0, int(rpd)), key_id),
                )
                updated = cur.rowcount > 0
            conn.commit()
        return updated

    def update_user_rpd(self, key_id: str, user_rpd: int) -> bool:
        if self._inner is not None:
            return self._inner.update_user_rpd(key_id, user_rpd)
        if not self.enabled:
            return False
        with self._lock, self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE virtual_keys SET user_rpd = %s WHERE key_id = %s AND revoked_at IS NULL",
                    (max(0, int(user_rpd)), key_id),
                )
                updated = cur.rowcount > 0
            conn.commit()
        return updated

    def update_tpd(self, key_id: str, tpd: int) -> bool:
        if self._inner is not None:
            return self._inner.update_tpd(key_id, tpd)
        if not self.enabled:
            return False
        with self._lock, self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE virtual_keys SET tpd = %s WHERE key_id = %s AND revoked_at IS NULL",
                    (max(0, int(tpd)), key_id),
                )
                updated = cur.rowcount > 0
            conn.commit()
        return updated

    def update_user_tpd(self, key_id: str, user_tpd: int) -> bool:
        if self._inner is not None:
            return self._inner.update_user_tpd(key_id, user_tpd)
        if not self.enabled:
            return False
        with self._lock, self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE virtual_keys SET user_tpd = %s WHERE key_id = %s AND revoked_at IS NULL",
                    (max(0, int(user_tpd)), key_id),
                )
                updated = cur.rowcount > 0
            conn.commit()
        return updated

    def get_key(self, key_id: str) -> VirtualKey | None:
        if self._inner is not None:
            return self._inner.get_key(key_id)
        if not self.enabled or not key_id:
            return None
        for key in self.list():
            if key.key_id == key_id:
                return key
        return None

    def update_signal_overrides(
        self,
        key_id: str,
        rules: list[Any] | tuple[Any, ...] | None,
    ) -> bool:
        if self._inner is not None:
            return self._inner.update_signal_overrides(key_id, rules)
        if not self.enabled:
            return False
        from daari.router.signals import encode_signal_overrides

        encoded = encode_signal_overrides(rules)
        with self._lock, self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT metadata_json FROM virtual_keys"
                    " WHERE key_id = %s AND revoked_at IS NULL",
                    (key_id,),
                )
                row = cur.fetchone()
                if row is None:
                    return False
                meta = _parse_metadata(row[0])
                if encoded:
                    meta["signal_overrides"] = encoded
                else:
                    meta.pop("signal_overrides", None)
                cur.execute(
                    "UPDATE virtual_keys SET metadata_json = %s"
                    " WHERE key_id = %s AND revoked_at IS NULL",
                    (json.dumps(meta), key_id),
                )
            conn.commit()
        return True

    def update_team_signal_overrides(
        self,
        team_id: str,
        rules: list[Any] | tuple[Any, ...] | None,
    ) -> bool:
        if self._inner is not None:
            return self._inner.update_team_signal_overrides(team_id, rules)
        if not self.enabled:
            return False
        from daari.router.signals import encode_signal_overrides

        encoded = encode_signal_overrides(rules)
        with self._lock, self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT metadata_json FROM teams WHERE team_id = %s",
                    (team_id,),
                )
                row = cur.fetchone()
                if row is None:
                    return False
                meta = _parse_metadata(row[0] if len(row) else None)
                if encoded:
                    meta["signal_overrides"] = encoded
                else:
                    meta.pop("signal_overrides", None)
                cur.execute(
                    "UPDATE teams SET metadata_json = %s WHERE team_id = %s",
                    (json.dumps(meta), team_id),
                )
            conn.commit()
        return True

    def update_guardrail_profile(self, key_id: str, profile: str | None) -> bool:
        """Bind (or clear) a key's guardrails.profiles name (#1548)."""
        if self._inner is not None:
            return self._inner.update_guardrail_profile(key_id, profile)
        if not self.enabled:
            return False
        from daari.auth.virtual_keys import _write_guardrail_profile

        name = str(profile or "").strip()
        with self._lock, self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT metadata_json FROM virtual_keys"
                    " WHERE key_id = %s AND revoked_at IS NULL",
                    (key_id,),
                )
                row = cur.fetchone()
                if row is None:
                    return False
                meta = _write_guardrail_profile(_parse_metadata(row[0]), name)
                cur.execute(
                    "UPDATE virtual_keys SET metadata_json = %s"
                    " WHERE key_id = %s AND revoked_at IS NULL",
                    (json.dumps(meta), key_id),
                )
            conn.commit()
        return True

    def update_team_guardrail_profile(self, team_id: str, profile: str | None) -> bool:
        """Bind (or clear) a team's guardrails.profiles name (#1548)."""
        if self._inner is not None:
            return self._inner.update_team_guardrail_profile(team_id, profile)
        if not self.enabled:
            return False
        from daari.auth.virtual_keys import _write_guardrail_profile

        name = str(profile or "").strip()
        with self._lock, self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT metadata_json FROM teams WHERE team_id = %s",
                    (team_id,),
                )
                row = cur.fetchone()
                if row is None:
                    return False
                meta = _write_guardrail_profile(_parse_metadata(row[0] if len(row) else None), name)
                cur.execute(
                    "UPDATE teams SET metadata_json = %s WHERE team_id = %s",
                    (json.dumps(meta), team_id),
                )
            conn.commit()
        return True

    def grant_budget_boost(
        self,
        key_id: str,
        *,
        usd: float = 0.0,
        requests: int = 0,
        until: str,
    ) -> dict[str, Any] | None:
        if self._inner is not None:
            return self._inner.grant_budget_boost(key_id, usd=usd, requests=requests, until=until)
        if not self.enabled:
            return None
        from daari.auth.budgets import make_budget_boost

        boost = make_budget_boost(usd=usd, requests=requests, until=until)
        with self._lock, self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT metadata_json FROM virtual_keys"
                    " WHERE key_id = %s AND revoked_at IS NULL",
                    (key_id,),
                )
                row = cur.fetchone()
                if row is None:
                    return None
                meta = _parse_metadata(row[0])
                boosts = list(meta.get("budget_boosts") or [])
                boosts.append(boost)
                meta["budget_boosts"] = boosts
                cur.execute(
                    "UPDATE virtual_keys SET metadata_json = %s"
                    " WHERE key_id = %s AND revoked_at IS NULL",
                    (json.dumps(meta), key_id),
                )
            conn.commit()
        return boost

    def grant_team_budget_boost(
        self,
        team_id: str,
        *,
        usd: float = 0.0,
        requests: int = 0,
        until: str,
    ) -> dict[str, Any] | None:
        if self._inner is not None:
            return self._inner.grant_team_budget_boost(
                team_id, usd=usd, requests=requests, until=until
            )
        if not self.enabled:
            return None
        from daari.auth.budgets import make_budget_boost

        boost = make_budget_boost(usd=usd, requests=requests, until=until)
        with self._lock, self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT metadata_json FROM teams WHERE team_id = %s",
                    (team_id,),
                )
                row = cur.fetchone()
                if row is None:
                    return None
                meta = _parse_metadata(row[0])
                boosts = list(meta.get("budget_boosts") or [])
                boosts.append(boost)
                meta["budget_boosts"] = boosts
                cur.execute(
                    "UPDATE teams SET metadata_json = %s WHERE team_id = %s",
                    (json.dumps(meta), team_id),
                )
            conn.commit()
        return boost

    def prune_key_budget_boosts(
        self, key_id: str, *, now: datetime | None = None
    ) -> list[dict[str, Any]]:
        if self._inner is not None:
            return self._inner.prune_key_budget_boosts(key_id, now=now)
        if not self.enabled:
            return []
        from daari.auth.budgets import prune_expired_boosts

        with self._lock, self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT metadata_json FROM virtual_keys"
                    " WHERE key_id = %s AND revoked_at IS NULL",
                    (key_id,),
                )
                row = cur.fetchone()
                if row is None:
                    return []
                meta, expired = prune_expired_boosts(_parse_metadata(row[0]), now=now)
                if not expired:
                    return []
                cur.execute(
                    "UPDATE virtual_keys SET metadata_json = %s"
                    " WHERE key_id = %s AND revoked_at IS NULL",
                    (json.dumps(meta), key_id),
                )
            conn.commit()
        return expired

    def update_model_access(
        self,
        key_id: str,
        *,
        allowed_models: list[str] | tuple[str, ...] | None | object = _UNSET,
        model_groups: list[str] | tuple[str, ...] | None | object = _UNSET,
    ) -> bool:
        if self._inner is not None:
            return self._inner.update_model_access(
                key_id,
                allowed_models=allowed_models,
                model_groups=model_groups,
            )
        if not self.enabled:
            return False
        with self._lock, self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT allowed_models_json, model_groups_json FROM virtual_keys"
                    " WHERE key_id = %s AND revoked_at IS NULL",
                    (key_id,),
                )
                row = cur.fetchone()
                if row is None:
                    return False
                models = (
                    decode_names(row[0])
                    if allowed_models is _UNSET
                    else coerce_names(allowed_models)  # type: ignore[arg-type]
                )
                groups = (
                    decode_names(row[1]) if model_groups is _UNSET else coerce_names(model_groups)  # type: ignore[arg-type]
                )
                cur.execute(
                    "UPDATE virtual_keys SET allowed_models_json = %s, model_groups_json = %s"
                    " WHERE key_id = %s AND revoked_at IS NULL",
                    (encode_names(models), encode_names(groups), key_id),
                )
                updated = cur.rowcount > 0
            conn.commit()
        return updated

    def update_service_tier_access(
        self,
        key_id: str,
        *,
        allowed_service_tiers: list[str] | tuple[str, ...] | None | object = _UNSET,
        degrade_disallowed_service_tier: bool | None = None,
    ) -> bool:
        if self._inner is not None:
            return self._inner.update_service_tier_access(
                key_id,
                allowed_service_tiers=allowed_service_tiers,
                degrade_disallowed_service_tier=degrade_disallowed_service_tier,
            )
        if not self.enabled:
            return False
        from daari.auth.service_tier_access import write_tiers_to_meta

        with self._lock, self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT metadata_json FROM virtual_keys"
                    " WHERE key_id = %s AND revoked_at IS NULL",
                    (key_id,),
                )
                row = cur.fetchone()
                if row is None:
                    return False
                meta = write_tiers_to_meta(
                    _parse_metadata(row[0]),
                    allowed_service_tiers=allowed_service_tiers,
                    degrade_disallowed_service_tier=degrade_disallowed_service_tier,
                    unset_sentinel=_UNSET,
                )
                cur.execute(
                    "UPDATE virtual_keys SET metadata_json = %s"
                    " WHERE key_id = %s AND revoked_at IS NULL",
                    (json.dumps(meta), key_id),
                )
                updated = cur.rowcount > 0
            conn.commit()
        return updated

    def update_ip_access(
        self,
        key_id: str,
        *,
        allowed_ips: list[str] | tuple[str, ...] | None | object = _UNSET,
    ) -> bool:
        if self._inner is not None:
            return self._inner.update_ip_access(key_id, allowed_ips=allowed_ips)
        if not self.enabled:
            return False
        from daari.auth.ip_access import write_ips_to_meta

        with self._lock, self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT metadata_json FROM virtual_keys"
                    " WHERE key_id = %s AND revoked_at IS NULL",
                    (key_id,),
                )
                row = cur.fetchone()
                if row is None:
                    return False
                meta = write_ips_to_meta(
                    _parse_metadata(row[0]),
                    allowed_ips=allowed_ips,
                    unset_sentinel=_UNSET,
                )
                cur.execute(
                    "UPDATE virtual_keys SET metadata_json = %s"
                    " WHERE key_id = %s AND revoked_at IS NULL",
                    (json.dumps(meta), key_id),
                )
                updated = cur.rowcount > 0
            conn.commit()
        return updated

    def update_frontier_binding(
        self,
        key_id: str,
        *,
        frontier_api_key: str | None | object = _UNSET,
        frontier_pool: str | None | object = _UNSET,
        frontier_is_exclusive: bool | object = _UNSET,
        frontier_is_byok_only: bool | object = _UNSET,
        frontier_is_required: bool | object = _UNSET,
        frontier_allowed_models: Any = _UNSET,
    ) -> bool:
        if self._inner is not None:
            return self._inner.update_frontier_binding(
                key_id,
                frontier_api_key=frontier_api_key,
                frontier_pool=frontier_pool,
                frontier_is_exclusive=frontier_is_exclusive,
                frontier_is_byok_only=frontier_is_byok_only,
                frontier_is_required=frontier_is_required,
                frontier_allowed_models=frontier_allowed_models,
            )
        if not self.enabled:
            return False
        from daari.auth.frontier_binding import write_binding_to_meta

        with self._lock, self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT metadata_json FROM virtual_keys"
                    " WHERE key_id = %s AND revoked_at IS NULL",
                    (key_id,),
                )
                row = cur.fetchone()
                if row is None:
                    return False
                meta = write_binding_to_meta(
                    _parse_metadata(row[0]),
                    frontier_api_key=frontier_api_key,
                    frontier_pool=frontier_pool,
                    frontier_is_exclusive=frontier_is_exclusive,
                    frontier_is_byok_only=frontier_is_byok_only,
                    frontier_is_required=frontier_is_required,
                    frontier_allowed_models=frontier_allowed_models,
                    unset_sentinel=_UNSET,
                )
                cur.execute(
                    "UPDATE virtual_keys SET metadata_json = %s"
                    " WHERE key_id = %s AND revoked_at IS NULL",
                    (json.dumps(meta), key_id),
                )
                updated = cur.rowcount > 0
            conn.commit()
        return updated

    def update_team_frontier_binding(
        self,
        team_id: str,
        *,
        frontier_api_key: str | None | object = _UNSET,
        frontier_pool: str | None | object = _UNSET,
        frontier_is_exclusive: bool | object = _UNSET,
        frontier_is_byok_only: bool | object = _UNSET,
        frontier_is_required: bool | object = _UNSET,
        frontier_allowed_models: Any = _UNSET,
    ) -> bool:
        if self._inner is not None:
            return self._inner.update_team_frontier_binding(
                team_id,
                frontier_api_key=frontier_api_key,
                frontier_pool=frontier_pool,
                frontier_is_exclusive=frontier_is_exclusive,
                frontier_is_byok_only=frontier_is_byok_only,
                frontier_is_required=frontier_is_required,
                frontier_allowed_models=frontier_allowed_models,
            )
        if not self.enabled:
            return False
        from daari.auth.frontier_binding import write_binding_to_meta

        with self._lock, self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT metadata_json FROM teams WHERE team_id = %s",
                    (team_id,),
                )
                row = cur.fetchone()
                if row is None:
                    return False
                meta = write_binding_to_meta(
                    _parse_metadata(row[0] if len(row) else None),
                    frontier_api_key=frontier_api_key,
                    frontier_pool=frontier_pool,
                    frontier_is_exclusive=frontier_is_exclusive,
                    frontier_is_byok_only=frontier_is_byok_only,
                    frontier_is_required=frontier_is_required,
                    frontier_allowed_models=frontier_allowed_models,
                    unset_sentinel=_UNSET,
                )
                cur.execute(
                    "UPDATE teams SET metadata_json = %s WHERE team_id = %s",
                    (json.dumps(meta), team_id),
                )
                updated = cur.rowcount > 0
            conn.commit()
        return updated

    def update_team_ip_access(
        self,
        team_id: str,
        *,
        allowed_ips: list[str] | tuple[str, ...] | None | object = _UNSET,
    ) -> bool:
        if self._inner is not None:
            return self._inner.update_team_ip_access(team_id, allowed_ips=allowed_ips)
        if not self.enabled:
            return False
        from daari.auth.ip_access import write_ips_to_meta

        with self._lock, self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT metadata_json FROM teams WHERE team_id = %s",
                    (team_id,),
                )
                row = cur.fetchone()
                if row is None:
                    return False
                meta = write_ips_to_meta(
                    _parse_metadata(row[0] if len(row) else None),
                    allowed_ips=allowed_ips,
                    unset_sentinel=_UNSET,
                )
                cur.execute(
                    "UPDATE teams SET metadata_json = %s WHERE team_id = %s",
                    (json.dumps(meta), team_id),
                )
                updated = cur.rowcount > 0
            conn.commit()
        return updated

    def revoke(self, key_id: str) -> bool:
        if self._inner is not None:
            return self._inner.revoke(key_id)
        if not self.enabled:
            return False
        with self._lock, self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE virtual_keys SET revoked_at = %s"
                    " WHERE key_id = %s AND revoked_at IS NULL",
                    (datetime.now(timezone.utc).isoformat(), key_id),
                )
                updated = cur.rowcount > 0
            conn.commit()
        return updated

    def rotate(
        self,
        key_id: str,
        *,
        grace: str | None = "24h",
        now: datetime | None = None,
    ) -> CreatedKey:
        if self._inner is not None:
            return self._inner.rotate(key_id, grace=grace, now=now)
        if not self.enabled:
            raise RuntimeError("virtual key store is disabled")
        current = now if now is not None else datetime.now(timezone.utc)
        grace_until = grace_from(grace, now=current)
        plaintext = f"dk_{secrets.token_urlsafe(32)}"
        new_hash = self._hash(plaintext)
        new_prefix = plaintext[:10]
        with self._lock, self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT key_hash, prefix, name, daily_budget_usd, monthly_budget_usd,"
                    " rpm, tpm, tier_cap, client_id, team_id, budget_windows_json,"
                    " metadata_json, expires_at, user_daily_usd_cap"
                    " FROM virtual_keys WHERE key_id = %s AND revoked_at IS NULL",
                    (key_id,),
                )
                row = cur.fetchone()
                if row is None:
                    raise KeyError(key_id)
                (
                    old_hash,
                    old_prefix,
                    name,
                    daily,
                    monthly,
                    rpm,
                    tpm,
                    tier_cap,
                    client_id,
                    team_id,
                    windows_json,
                    metadata_json,
                    expires_at,
                    user_daily_usd_cap,
                ) = row
                cur.execute(
                    "UPDATE virtual_keys SET key_hash = %s, prefix = %s,"
                    " previous_key_hash = %s, previous_prefix = %s, previous_expires_at = %s"
                    " WHERE key_id = %s",
                    (new_hash, new_prefix, old_hash, old_prefix, grace_until, key_id),
                )
                team_name = None
                if team_id:
                    cur.execute("SELECT name FROM teams WHERE team_id = %s", (team_id,))
                    trow = cur.fetchone()
                    team_name = trow[0] if trow else None
            conn.commit()
        windows = self._parse_windows(windows_json)
        if not windows:
            from daari.auth.budgets import windows_from_flat

            windows = windows_from_flat(
                daily_usd=float(daily or 0), monthly_usd=float(monthly or 0)
            )
        return CreatedKey(
            key=VirtualKey(
                key_id=key_id,
                name=name,
                prefix=new_prefix,
                daily_budget_usd=float(daily or 0),
                monthly_budget_usd=float(monthly or 0),
                rpm=int(rpm or 0),
                tpm=int(tpm or 0),
                tier_cap=tier_cap,
                client_id=client_id,
                team_id=team_id,
                team_name=team_name,
                budget_windows=windows,
                metadata=_parse_metadata(metadata_json),
                expires_at=expires_at,
                previous_expires_at=grace_until,
                user_daily_usd_cap=float(user_daily_usd_cap or 0),
            ),
            plaintext=plaintext,
        )

    def _key_from_row(
        self,
        row: tuple[Any, ...],
        *,
        team_name: str | None = None,
        metadata: dict[str, Any] | None = None,
        expires_at: str | None = None,
        previous_expires_at: str | None = None,
        user_daily_usd_cap: float = 0.0,
        user_rpd: int = 0,
        allowed_models: tuple[str, ...] | None = None,
        model_groups: tuple[str, ...] | None = None,
        rpd: int = 0,
        cache_scope: str = "global",
        priority: str | None = None,
        last_used_at: str | None = None,
    ) -> VirtualKey:
        return VirtualKeyStore._key_from_row(
            self,  # type: ignore[arg-type]
            row,
            team_name=team_name,
            metadata=metadata,
            expires_at=expires_at,
            previous_expires_at=previous_expires_at,
            user_daily_usd_cap=user_daily_usd_cap,
            user_rpd=user_rpd,
            allowed_models=allowed_models,
            model_groups=model_groups,
            rpd=rpd,
            cache_scope=cache_scope,
            priority=priority,
            last_used_at=last_used_at,
        )

    def list(self) -> list[VirtualKey]:
        if self._inner is not None:
            return self._inner.list()
        if not self.enabled:
            return []
        with self._lock, self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT v.key_id, v.name, v.prefix, v.daily_budget_usd, v.monthly_budget_usd,"
                    " v.rpm, v.tpm, v.tier_cap, v.client_id, v.revoked_at, v.team_id,"
                    " v.budget_windows_json, v.metadata_json, t.name, v.expires_at,"
                    " v.previous_expires_at, v.user_daily_usd_cap,"
                    " v.allowed_models_json, v.model_groups_json, v.rpd, v.cache_scope,"
                    " v.priority, v.last_used_at, v.user_rpd"
                    " FROM virtual_keys v"
                    " LEFT JOIN teams t ON t.team_id = v.team_id"
                    " ORDER BY v.created_at DESC"
                )
                rows = cur.fetchall()
        return [
            self._key_from_row(
                r[:12],
                team_name=r[13],
                metadata=_parse_metadata(r[12]),
                expires_at=r[14],
                previous_expires_at=r[15],
                user_daily_usd_cap=float(r[16] or 0),
                allowed_models=decode_names(r[17]) if len(r) > 17 else None,
                model_groups=decode_names(r[18]) if len(r) > 18 else None,
                rpd=int(r[19] or 0) if len(r) > 19 else 0,
                cache_scope=coerce_cache_scope(r[20]) if len(r) > 20 else "global",
                priority=coerce_priority(r[21]) if len(r) > 21 else None,
                last_used_at=r[22] if len(r) > 22 else None,
                user_rpd=int(r[23] or 0) if len(r) > 23 else 0,
            )
            for r in rows
        ]

    def resolve(self, plaintext: str, *, now: datetime | None = None) -> VirtualKey | None:
        if self._inner is not None:
            return self._inner.resolve(plaintext, now=now)
        if not self.enabled or not plaintext:
            return None
        digest = self._hash(plaintext)
        with self._lock, self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT v.key_id, v.name, v.prefix, v.daily_budget_usd, v.monthly_budget_usd,"
                    " v.rpm, v.tpm, v.tier_cap, v.client_id, v.revoked_at, v.team_id,"
                    " v.budget_windows_json, v.metadata_json, t.name, v.expires_at,"
                    " v.previous_expires_at, v.user_daily_usd_cap, v.key_hash, v.previous_key_hash,"
                    " v.allowed_models_json, v.model_groups_json, v.rpd, v.cache_scope,"
                    " v.priority, v.last_used_at, v.user_rpd"
                    " FROM virtual_keys v"
                    " LEFT JOIN teams t ON t.team_id = v.team_id"
                    " WHERE v.key_hash = %s OR v.previous_key_hash = %s",
                    (digest, digest),
                )
                row = cur.fetchone()
        if row is None or row[9] is not None:
            return None
        current_hash, previous_hash = row[17], row[18]
        expires_at = row[14]
        previous_expires_at = row[15]
        if previous_hash and digest == previous_hash:
            expires_at = previous_expires_at
        return self._key_from_row(
            row[:12],
            team_name=row[13],
            metadata=_parse_metadata(row[12]),
            expires_at=expires_at,
            previous_expires_at=previous_expires_at if digest == current_hash else None,
            user_daily_usd_cap=float(row[16] or 0),
            allowed_models=decode_names(row[19]) if len(row) > 19 else None,
            model_groups=decode_names(row[20]) if len(row) > 20 else None,
            rpd=int(row[21] or 0) if len(row) > 21 else 0,
            cache_scope=coerce_cache_scope(row[22]) if len(row) > 22 else "global",
            priority=coerce_priority(row[23]) if len(row) > 23 else None,
            last_used_at=row[24] if len(row) > 24 else None,
            user_rpd=int(row[25] or 0) if len(row) > 25 else 0,
        )

    def touch_last_used(
        self,
        key_id: str,
        *,
        now: datetime | None = None,
        min_interval_s: float = 60.0,
    ) -> bool:
        if self._inner is not None:
            return self._inner.touch_last_used(key_id, now=now, min_interval_s=min_interval_s)
        if not self.enabled or not key_id:
            return False
        current = now or datetime.now(timezone.utc)
        if current.tzinfo is None:
            current = current.replace(tzinfo=timezone.utc)
        current = current.astimezone(timezone.utc)
        stamp = current.isoformat()
        with self._lock:
            last_at = getattr(self, "_last_used_touch_at", None)
            if last_at is None:
                self._last_used_touch_at = {}
                last_at = self._last_used_touch_at
            prev = last_at.get(key_id)
            if prev is not None and (current - prev).total_seconds() < float(min_interval_s):
                return False
            with self._connect() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "UPDATE virtual_keys SET last_used_at = %s"
                        " WHERE key_id = %s AND revoked_at IS NULL",
                        (stamp, key_id),
                    )
                    updated = cur.rowcount > 0
                conn.commit()
            if not updated:
                return False
            last_at[key_id] = current
            return True

    # -- end-user overrides (#1547) ------------------------------------------

    _END_USER_SELECT = (
        "SELECT user_id, blocked, user_usd_cap, reason, created_at, updated_at"
        " FROM end_user_overrides"
    )

    def get_end_user(self, user_id: str) -> EndUserOverride | None:
        if self._inner is not None:
            return self._inner.get_end_user(user_id)
        named = str(user_id or "").strip()
        if not self.enabled or not named:
            return None
        with self._lock, self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(f"{self._END_USER_SELECT} WHERE user_id = %s", (named,))
                row = cur.fetchone()
        return override_from_row(row) if row else None

    def list_end_users(self) -> list[EndUserOverride]:
        if self._inner is not None:
            return self._inner.list_end_users()
        if not self.enabled:
            return []
        with self._lock, self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(f"{self._END_USER_SELECT} ORDER BY user_id")
                rows = cur.fetchall()
        return [override_from_row(row) for row in rows]

    def _upsert_end_user(
        self,
        user_id: str,
        *,
        blocked: bool | None = None,
        user_usd_cap: float | None = None,
        reason: str | None = None,
        clear_reason: bool = False,
    ) -> EndUserOverride:
        named = normalize_end_user_id(user_id)
        now = datetime.now(timezone.utc).isoformat()
        with self._lock, self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(f"{self._END_USER_SELECT} WHERE user_id = %s", (named,))
                current = cur.fetchone()
                existing = override_from_row(current) if current else None
                next_blocked = existing.blocked if existing else False
                next_cap = existing.user_usd_cap if existing else 0.0
                next_reason = existing.reason if existing else None
                if blocked is not None:
                    next_blocked = bool(blocked)
                if user_usd_cap is not None:
                    next_cap = float(user_usd_cap)
                if clear_reason:
                    next_reason = None
                if reason is not None:
                    next_reason = str(reason).strip() or None
                created = existing.created_at if existing else now
                cur.execute(
                    "INSERT INTO end_user_overrides"
                    " (user_id, blocked, user_usd_cap, reason, created_at, updated_at)"
                    " VALUES (%s, %s, %s, %s, %s, %s)"
                    " ON CONFLICT (user_id) DO UPDATE SET"
                    " blocked = EXCLUDED.blocked, user_usd_cap = EXCLUDED.user_usd_cap,"
                    " reason = EXCLUDED.reason, updated_at = EXCLUDED.updated_at",
                    (named, bool(next_blocked), next_cap, next_reason, created, now),
                )
            conn.commit()
        return EndUserOverride(
            user_id=named,
            blocked=next_blocked,
            user_usd_cap=next_cap,
            reason=next_reason,
            created_at=created,
            updated_at=now,
        )

    def set_end_user_blocked(
        self, user_id: str, blocked: bool, *, reason: str | None = None
    ) -> EndUserOverride:
        if self._inner is not None:
            return self._inner.set_end_user_blocked(user_id, blocked, reason=reason)
        if not self.enabled:
            raise RuntimeError("virtual key store is disabled")
        return self._upsert_end_user(
            user_id,
            blocked=bool(blocked),
            reason=reason if blocked else None,
            clear_reason=not blocked,
        )

    def set_end_user_cap(self, user_id: str, daily_usd: float) -> EndUserOverride:
        if self._inner is not None:
            return self._inner.set_end_user_cap(user_id, daily_usd)
        if not self.enabled:
            raise RuntimeError("virtual key store is disabled")
        return self._upsert_end_user(user_id, user_usd_cap=coerce_user_usd_cap(daily_usd))

    def delete_end_user(self, user_id: str) -> bool:
        if self._inner is not None:
            return self._inner.delete_end_user(user_id)
        named = str(user_id or "").strip()
        if not self.enabled or not named:
            return False
        with self._lock, self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute("DELETE FROM end_user_overrides WHERE user_id = %s", (named,))
                deleted = cur.rowcount > 0
            conn.commit()
        return deleted

    # -- app groups (#2530) --------------------------------------------------

    _APP_GROUP_SELECT = (
        "SELECT app_group_id, name, max_budget, max_requests, budget_window,"
        " key_ids_json, team_ids_json, metadata_json, created_at, updated_at"
        " FROM app_groups"
    )

    def create_app_group(
        self,
        app_group_id: str,
        *,
        name: str | None = None,
        max_budget: float = 0.0,
        max_requests: int = 0,
        budget_window: str = "day",
        key_ids: Any = None,
        team_ids: Any = None,
        metadata: dict[str, Any] | None = None,
    ) -> AppGroup:
        if self._inner is not None:
            return self._inner.create_app_group(
                app_group_id,
                name=name,
                max_budget=max_budget,
                max_requests=max_requests,
                budget_window=budget_window,
                key_ids=key_ids,
                team_ids=team_ids,
                metadata=metadata,
            )
        if not self.enabled:
            raise RuntimeError("virtual key store is disabled")
        gid = normalize_app_group_id(app_group_id)
        display_name = str(name or "").strip() or gid
        budget = coerce_max_budget(max_budget)
        reqs = coerce_max_requests(max_requests)
        window = coerce_budget_window(budget_window)
        keys = normalize_id_list(key_ids)
        teams = normalize_id_list(team_ids)
        meta = dict(metadata) if isinstance(metadata, dict) else {}
        now = datetime.now(timezone.utc).isoformat()
        with self._lock, self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT 1 FROM app_groups WHERE app_group_id = %s", (gid,))
                if cur.fetchone() is not None:
                    raise ValueError(f"app_group {gid!r} already exists")
                cur.execute(
                    "INSERT INTO app_groups"
                    " (app_group_id, name, max_budget, max_requests, budget_window,"
                    "  key_ids_json, team_ids_json, metadata_json, created_at, updated_at)"
                    " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                    (
                        gid,
                        display_name,
                        budget,
                        reqs,
                        window,
                        json.dumps(list(keys)),
                        json.dumps(list(teams)),
                        json.dumps(meta),
                        now,
                        now,
                    ),
                )
            conn.commit()
        return AppGroup(
            app_group_id=gid,
            name=display_name,
            max_budget=budget,
            max_requests=reqs,
            budget_window=window,
            key_ids=keys,
            team_ids=teams,
            metadata=meta,
            created_at=now,
            updated_at=now,
        )

    def get_app_group(self, app_group_id: str) -> AppGroup | None:
        if self._inner is not None:
            return self._inner.get_app_group(app_group_id)
        gid = str(app_group_id or "").strip()
        if not self.enabled or not gid:
            return None
        with self._lock, self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(f"{self._APP_GROUP_SELECT} WHERE app_group_id = %s", (gid,))
                row = cur.fetchone()
        return app_group_from_row(row) if row else None

    def list_app_groups(self) -> list[AppGroup]:
        if self._inner is not None:
            return self._inner.list_app_groups()
        if not self.enabled:
            return []
        with self._lock, self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(f"{self._APP_GROUP_SELECT} ORDER BY app_group_id")
                rows = cur.fetchall()
        return [app_group_from_row(row) for row in rows]

    def update_app_group(
        self,
        app_group_id: str,
        *,
        name: str | None = None,
        max_budget: float | None = None,
        max_requests: int | None = None,
        budget_window: str | None = None,
        key_ids: Any = None,
        team_ids: Any = None,
        add_key_ids: Any = None,
        remove_key_ids: Any = None,
        add_team_ids: Any = None,
        remove_team_ids: Any = None,
        metadata: dict[str, Any] | None = None,
    ) -> AppGroup | None:
        if self._inner is not None:
            return self._inner.update_app_group(
                app_group_id,
                name=name,
                max_budget=max_budget,
                max_requests=max_requests,
                budget_window=budget_window,
                key_ids=key_ids,
                team_ids=team_ids,
                add_key_ids=add_key_ids,
                remove_key_ids=remove_key_ids,
                add_team_ids=add_team_ids,
                remove_team_ids=remove_team_ids,
                metadata=metadata,
            )
        if not self.enabled:
            raise RuntimeError("virtual key store is disabled")
        gid = str(app_group_id or "").strip()
        if not gid:
            return None
        now = datetime.now(timezone.utc).isoformat()
        with self._lock, self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(f"{self._APP_GROUP_SELECT} WHERE app_group_id = %s", (gid,))
                row = cur.fetchone()
                if row is None:
                    return None
                existing = app_group_from_row(row)
                next_name = str(name).strip() if name is not None and str(name).strip() else existing.name
                next_budget = coerce_max_budget(max_budget) if max_budget is not None else existing.max_budget
                next_reqs = coerce_max_requests(max_requests) if max_requests is not None else existing.max_requests
                next_window = coerce_budget_window(budget_window) if budget_window is not None else existing.budget_window
                next_keys = list(normalize_id_list(key_ids)) if key_ids is not None else list(existing.key_ids)
                if add_key_ids is not None:
                    for kid in normalize_id_list(add_key_ids):
                        if kid not in next_keys:
                            next_keys.append(kid)
                if remove_key_ids is not None:
                    drop = set(normalize_id_list(remove_key_ids))
                    next_keys = [kid for kid in next_keys if kid not in drop]
                next_teams = list(normalize_id_list(team_ids)) if team_ids is not None else list(existing.team_ids)
                if add_team_ids is not None:
                    for tid in normalize_id_list(add_team_ids):
                        if tid not in next_teams:
                            next_teams.append(tid)
                if remove_team_ids is not None:
                    drop_t = set(normalize_id_list(remove_team_ids))
                    next_teams = [tid for tid in next_teams if tid not in drop_t]
                next_meta = dict(metadata) if isinstance(metadata, dict) else dict(existing.metadata)
                cur.execute(
                    "UPDATE app_groups SET"
                    " name = %s, max_budget = %s, max_requests = %s, budget_window = %s,"
                    " key_ids_json = %s, team_ids_json = %s, metadata_json = %s, updated_at = %s"
                    " WHERE app_group_id = %s",
                    (
                        next_name,
                        next_budget,
                        next_reqs,
                        next_window,
                        json.dumps(next_keys),
                        json.dumps(next_teams),
                        json.dumps(next_meta),
                        now,
                        gid,
                    ),
                )
            conn.commit()
        return AppGroup(
            app_group_id=gid,
            name=next_name,
            max_budget=next_budget,
            max_requests=next_reqs,
            budget_window=next_window,
            key_ids=tuple(next_keys),
            team_ids=tuple(next_teams),
            metadata=next_meta,
            created_at=existing.created_at,
            updated_at=now,
        )

    def delete_app_group(self, app_group_id: str) -> bool:
        if self._inner is not None:
            return self._inner.delete_app_group(app_group_id)
        gid = str(app_group_id or "").strip()
        if not self.enabled or not gid:
            return False
        with self._lock, self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute("DELETE FROM app_groups WHERE app_group_id = %s", (gid,))
                deleted = cur.rowcount > 0
            conn.commit()
        return deleted

    def app_groups_for_member(
        self, *, key_id: str | None = None, team_id: str | None = None
    ) -> list[AppGroup]:
        if self._inner is not None:
            return self._inner.app_groups_for_member(key_id=key_id, team_id=team_id)
        kid = str(key_id or "").strip()
        tid = str(team_id or "").strip()
        if not self.enabled or (not kid and not tid):
            return []
        return [
            g
            for g in self.list_app_groups()
            if (kid and kid in g.key_ids) or (tid and tid in g.team_ids)
        ]

    def app_group_client_ids(self, app_group_id: str) -> list[str]:
        if self._inner is not None:
            return self._inner.app_group_client_ids(app_group_id)
        group = self.get_app_group(app_group_id)
        if group is None:
            return []
        return resolve_app_group_client_ids(self, group)

    def report_by_app_group(self, clients: list[dict[str, Any]]) -> list[dict[str, Any]]:
        if self._inner is not None:
            return self._inner.report_by_app_group(clients)
        if not self.enabled:
            return []
        groups = self.list_app_groups()
        if not groups:
            return []
        results: list[dict[str, Any]] = []
        for group in groups:
            cids = set(resolve_app_group_client_ids(self, group))
            bucket: dict[str, Any] = {
                "app_group_id": group.app_group_id,
                "name": group.name,
                "max_budget": float(group.max_budget or 0.0),
                "max_requests": int(group.max_requests or 0),
                "budget_window": group.budget_window,
                "requests": 0,
                "cache_hits": 0,
                "local_requests": 0,
                "frontier_requests": 0,
                "estimated_saved_usd": 0.0,
            }
            for entry in clients:
                if str(entry.get("client_id") or "") not in cids:
                    continue
                for field_name in (
                    "requests",
                    "cache_hits",
                    "local_requests",
                    "frontier_requests",
                    "estimated_saved_usd",
                ):
                    bucket[field_name] += entry.get(field_name, 0)
            bucket["estimated_saved_usd"] = round(float(bucket["estimated_saved_usd"]), 4)
            if bucket["requests"] > 0:
                results.append(bucket)
        return sorted(results, key=lambda item: (-item["requests"], item["app_group_id"]))

    def check_rpm(self, key: VirtualKey) -> bool:
        """Local RPM sampler — not fleet-shared; use Redis rate limits for fleets."""
        if self._inner is not None:
            return self._inner.check_rpm(key)
        if not self.enabled or key.rpm <= 0:
            return True
        now = time.time()
        window_start = now - 60.0
        with self._lock:
            hits = [ts for ts in self._local_hits.get(key.key_id, []) if ts >= window_start]
            if len(hits) >= key.rpm:
                self._local_hits[key.key_id] = hits
                return False
            hits.append(now)
            self._local_hits[key.key_id] = hits
            return True

    def to_dict(self, key: VirtualKey) -> dict[str, Any]:
        if self._inner is not None:
            return self._inner.to_dict(key)
        return VirtualKeyStore.to_dict(self, key)  # type: ignore[arg-type]

    def report_by_team(self, clients: list[dict[str, Any]]) -> list[dict[str, Any]]:
        if self._inner is not None:
            return self._inner.report_by_team(clients)
        if not self.enabled:
            return []
        with self._lock, self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT v.key_id, v.client_id, t.name, t.rpm, t.tpm FROM virtual_keys v"
                    " JOIN teams t ON t.team_id = v.team_id"
                )
                rows = cur.fetchall()
        owner: dict[str, tuple[str, int, int]] = {}
        for key_id, client_id, team_name, team_rpm, team_tpm in rows:
            meta = (team_name, int(team_rpm or 0), int(team_tpm or 0))
            owner[key_id] = meta
            if client_id:
                owner[client_id] = meta
        teams: dict[str, dict[str, Any]] = {}
        for entry in clients:
            meta = owner.get(entry.get("client_id") or "")
            if not meta:
                continue
            team_name, team_rpm, team_tpm = meta
            bucket = teams.setdefault(
                team_name,
                {
                    "team": team_name,
                    "requests": 0,
                    "cache_hits": 0,
                    "local_requests": 0,
                    "frontier_requests": 0,
                    "estimated_saved_usd": 0.0,
                    "rpm": team_rpm,
                    "tpm": team_tpm,
                },
            )
            for field_name in (
                "requests",
                "cache_hits",
                "local_requests",
                "frontier_requests",
                "estimated_saved_usd",
            ):
                bucket[field_name] += entry.get(field_name, 0)
        for bucket in teams.values():
            bucket["estimated_saved_usd"] = round(float(bucket["estimated_saved_usd"]), 4)
        return sorted(teams.values(), key=lambda item: -item["requests"])

    def export_document(self) -> dict[str, Any]:
        if self._inner is not None:
            return self._inner.export_document()
        if not self.enabled:
            raise RuntimeError("virtual key store is disabled")
        with self._lock, self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT team_id, name, budget_windows_json, created_at, region_pin, rpm, tpm,"
                    " allowed_models_json, model_groups_json, rpd, cache_scope, priority,"
                    " metadata_json"
                    " FROM teams ORDER BY created_at ASC, team_id ASC"
                )
                team_rows = cur.fetchall()
                cur.execute(
                    "SELECT key_hash, key_id, name, prefix, created_at, revoked_at, expires_at,"
                    " daily_budget_usd, monthly_budget_usd, rpm, tpm, tier_cap, client_id,"
                    " team_id, budget_windows_json, metadata_json, user_daily_usd_cap,"
                    " previous_key_hash, previous_prefix, previous_expires_at, region_pin,"
                    " allowed_models_json, model_groups_json, rpd, cache_scope, priority,"
                    " last_used_at"
                    " FROM virtual_keys ORDER BY created_at ASC, key_id ASC"
                )
                key_rows = cur.fetchall()
        # Reuse SQLite assembler via a throwaway store disabled for I/O — build inline.
        teams = [
            {
                "team_id": row[0],
                "name": row[1],
                "budget_windows": [w.as_dict() for w in self._parse_windows(row[2])],
                "created_at": row[3],
                "region_pin": row[4],
                "rpm": int(row[5] or 0),
                "tpm": int(row[6] or 0),
                "allowed_models": list(decode_names(row[7]) or ())
                if len(row) > 7 and row[7] is not None
                else None,
                "model_groups": list(decode_names(row[8]) or ())
                if len(row) > 8 and row[8] is not None
                else None,
                "rpd": int(row[9] or 0) if len(row) > 9 else 0,
                "cache_scope": coerce_cache_scope(row[10])
                if len(row) > 10 and row[10] is not None
                else "global",
                "priority": coerce_priority(row[11])
                if len(row) > 11 and row[11] is not None
                else "normal",
                "metadata": _parse_metadata(row[12]) if len(row) > 12 else {},
            }
            for row in team_rows
        ]
        keys = [
            {
                "key_hash": row[0],
                "key_id": row[1],
                "name": row[2],
                "prefix": row[3],
                "created_at": row[4],
                "revoked_at": row[5],
                "expires_at": row[6],
                "daily_budget_usd": float(row[7] or 0),
                "monthly_budget_usd": float(row[8] or 0),
                "rpm": int(row[9] or 0),
                "tpm": int(row[10] or 0),
                "tier_cap": row[11],
                "client_id": row[12],
                "team_id": row[13],
                "budget_windows": [w.as_dict() for w in self._parse_windows(row[14])],
                "metadata": _parse_metadata(row[15]),
                "user_daily_usd_cap": float(row[16] or 0),
                "previous_key_hash": row[17],
                "previous_prefix": row[18],
                "previous_expires_at": row[19],
                "region_pin": row[20],
                "allowed_models": list(decode_names(row[21]) or ())
                if len(row) > 21 and row[21] is not None
                else None,
                "model_groups": list(decode_names(row[22]) or ())
                if len(row) > 22 and row[22] is not None
                else None,
                "rpd": int(row[23] or 0) if len(row) > 23 else 0,
                "cache_scope": coerce_cache_scope(row[24])
                if len(row) > 24 and row[24] is not None
                else "global",
                "priority": coerce_priority(row[25])
                if len(row) > 25 and row[25] is not None
                else "normal",
                "last_used_at": row[26] if len(row) > 26 else None,
            }
            for row in key_rows
        ]
        return {
            "schema": KEYS_EXPORT_SCHEMA,
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "teams": teams,
            "keys": keys,
        }

    def import_document(
        self,
        document: dict[str, Any],
        *,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        if self._inner is not None:
            return self._inner.import_document(document, dry_run=dry_run)
        if not self.enabled:
            raise RuntimeError("virtual key store is disabled")
        if not isinstance(document, dict):
            raise ValueError("export document must be a JSON object")
        schema = document.get("schema")
        if schema != KEYS_EXPORT_SCHEMA:
            raise ValueError(
                f"unsupported keys export schema {schema!r}; expected {KEYS_EXPORT_SCHEMA}"
            )
        # Validate + count via SQLite bridge, then upsert into Postgres.
        handle = tempfile.NamedTemporaryFile(
            prefix="daari-vk-import-", suffix=".sqlite3", delete=False
        )
        handle.close()
        path = Path(handle.name)
        try:
            bridge = VirtualKeyStore(path, enabled=True)
            summary = bridge.import_document(document, dry_run=dry_run)
            if dry_run:
                return summary
            doc = bridge.export_document()
            with self._lock, self._connect() as conn:
                with conn.cursor() as cur:
                    for team in doc["teams"]:
                        windows = self._windows_json(
                            self._parse_windows(json.dumps(team.get("budget_windows") or []))
                        )
                        team_scope = normalize_cache_scope(team.get("cache_scope") or "global")
                        team_prio = coerce_priority(team.get("priority") or "normal")
                        team_meta = (
                            dict(team.get("metadata"))
                            if isinstance(team.get("metadata"), dict)
                            else {}
                        )
                        cur.execute(
                            "INSERT INTO teams (team_id, name, budget_windows_json, created_at,"
                            " region_pin, rpm, tpm, allowed_models_json, model_groups_json, rpd,"
                            " cache_scope, priority, metadata_json)"
                            " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
                            " ON CONFLICT (team_id) DO UPDATE SET"
                            " name = EXCLUDED.name,"
                            " budget_windows_json = EXCLUDED.budget_windows_json,"
                            " region_pin = EXCLUDED.region_pin,"
                            " rpm = EXCLUDED.rpm,"
                            " tpm = EXCLUDED.tpm,"
                            " allowed_models_json = EXCLUDED.allowed_models_json,"
                            " model_groups_json = EXCLUDED.model_groups_json,"
                            " rpd = EXCLUDED.rpd,"
                            " cache_scope = EXCLUDED.cache_scope,"
                            " priority = EXCLUDED.priority,"
                            " metadata_json = EXCLUDED.metadata_json",
                            (
                                team["team_id"],
                                team["name"],
                                windows,
                                team.get("created_at") or datetime.now(timezone.utc).isoformat(),
                                team.get("region_pin"),
                                int(team.get("rpm") or 0),
                                int(team.get("tpm") or 0),
                                encode_names(decode_names(team.get("allowed_models"))),
                                encode_names(decode_names(team.get("model_groups"))),
                                int(team.get("rpd") or 0),
                                team_scope,
                                team_prio,
                                json.dumps(team_meta),
                            ),
                        )
                    for key in doc["keys"]:
                        windows = self._windows_json(
                            self._parse_windows(json.dumps(key.get("budget_windows") or []))
                        )
                        scope = normalize_cache_scope(key.get("cache_scope") or "global")
                        prio = coerce_priority(key.get("priority") or "normal")
                        last_used = key.get("last_used_at")
                        if last_used is not None:
                            last_used = str(last_used).strip() or None
                        cur.execute(
                            "INSERT INTO virtual_keys (key_hash, key_id, name, prefix,"
                            " created_at, revoked_at, expires_at, daily_budget_usd,"
                            " monthly_budget_usd, rpm, tpm, tier_cap, client_id, team_id,"
                            " budget_windows_json, metadata_json, user_daily_usd_cap,"
                            " previous_key_hash, previous_prefix, previous_expires_at,"
                            " region_pin, allowed_models_json, model_groups_json, rpd,"
                            " cache_scope, priority, last_used_at)"
                            " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s,"
                            " %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,"
                            " %s, %s, %s)"
                            " ON CONFLICT (key_id) DO UPDATE SET"
                            " key_hash = EXCLUDED.key_hash,"
                            " name = EXCLUDED.name,"
                            " prefix = EXCLUDED.prefix,"
                            " revoked_at = EXCLUDED.revoked_at,"
                            " expires_at = EXCLUDED.expires_at,"
                            " daily_budget_usd = EXCLUDED.daily_budget_usd,"
                            " monthly_budget_usd = EXCLUDED.monthly_budget_usd,"
                            " rpm = EXCLUDED.rpm,"
                            " tpm = EXCLUDED.tpm,"
                            " tier_cap = EXCLUDED.tier_cap,"
                            " client_id = EXCLUDED.client_id,"
                            " team_id = EXCLUDED.team_id,"
                            " budget_windows_json = EXCLUDED.budget_windows_json,"
                            " metadata_json = EXCLUDED.metadata_json,"
                            " user_daily_usd_cap = EXCLUDED.user_daily_usd_cap,"
                            " previous_key_hash = EXCLUDED.previous_key_hash,"
                            " previous_prefix = EXCLUDED.previous_prefix,"
                            " previous_expires_at = EXCLUDED.previous_expires_at,"
                            " region_pin = EXCLUDED.region_pin,"
                            " allowed_models_json = EXCLUDED.allowed_models_json,"
                            " model_groups_json = EXCLUDED.model_groups_json,"
                            " rpd = EXCLUDED.rpd,"
                            " cache_scope = EXCLUDED.cache_scope,"
                            " priority = EXCLUDED.priority,"
                            " last_used_at = EXCLUDED.last_used_at",
                            (
                                key["key_hash"],
                                key["key_id"],
                                key["name"],
                                key["prefix"],
                                key.get("created_at") or datetime.now(timezone.utc).isoformat(),
                                key.get("revoked_at"),
                                key.get("expires_at"),
                                float(key.get("daily_budget_usd") or 0),
                                float(key.get("monthly_budget_usd") or 0),
                                int(key.get("rpm") or 0),
                                int(key.get("tpm") or 0),
                                key.get("tier_cap"),
                                key.get("client_id"),
                                key.get("team_id"),
                                windows,
                                json.dumps(key.get("metadata") or {}),
                                float(key.get("user_daily_usd_cap") or 0),
                                key.get("previous_key_hash"),
                                key.get("previous_prefix"),
                                key.get("previous_expires_at"),
                                key.get("region_pin"),
                                encode_names(decode_names(key.get("allowed_models"))),
                                encode_names(decode_names(key.get("model_groups"))),
                                int(key.get("rpd") or 0),
                                scope,
                                prio,
                                last_used,
                            ),
                        )
                conn.commit()
            return summary
        finally:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass


def virtual_key_store_from_settings(settings: Any) -> VirtualKeyStore | PostgresVirtualKeyStore:
    """Construct SQLite or Postgres VirtualKeyStore from settings (#544)."""
    vk = getattr(getattr(settings, "server", None), "virtual_keys", None)
    enabled = bool(getattr(vk, "enabled", True))
    backend = getattr(vk, "backend", "sqlite") or "sqlite"
    pg_url = (getattr(getattr(settings, "observability", None), "postgres_url", "") or "").strip()
    if backend == "postgres" and pg_url:
        return PostgresVirtualKeyStore(pg_url, enabled=enabled)
    path = getattr(settings, "virtual_keys_path", None) or getattr(
        vk, "path", "~/.daari/auth/virtual-keys.sqlite3"
    )
    return VirtualKeyStore(path, enabled=enabled)
