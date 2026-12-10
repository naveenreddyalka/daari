"""App groups with shared budgets and usage attribution (#2530).

An app group binds multiple virtual keys and/or teams to one shared USD (or
request) budget window and usage rollup — distinct from per-``model_group``
budgets. Rows live alongside virtual keys so both SQLite and Postgres stores
carry them without extra infrastructure.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Iterable

APP_GROUPS_SQLITE_SCHEMA = """
CREATE TABLE IF NOT EXISTS app_groups (
    app_group_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    max_budget REAL NOT NULL DEFAULT 0,
    max_requests INTEGER NOT NULL DEFAULT 0,
    budget_window TEXT NOT NULL DEFAULT 'day',
    key_ids_json TEXT NOT NULL DEFAULT '[]',
    team_ids_json TEXT NOT NULL DEFAULT '[]',
    metadata_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
"""

APP_GROUPS_PG_SCHEMA = """
CREATE TABLE IF NOT EXISTS app_groups (
    app_group_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    max_budget DOUBLE PRECISION NOT NULL DEFAULT 0,
    max_requests INTEGER NOT NULL DEFAULT 0,
    budget_window TEXT NOT NULL DEFAULT 'day',
    key_ids_json TEXT NOT NULL DEFAULT '[]',
    team_ids_json TEXT NOT NULL DEFAULT '[]',
    metadata_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def normalize_app_group_id(app_group_id: Any) -> str:
    named = str(app_group_id or "").strip()
    if not named:
        raise ValueError("app_group_id is required")
    if len(named) > 128:
        raise ValueError("app_group_id must be at most 128 characters")
    return named


def coerce_max_budget(value: Any) -> float:
    try:
        cap = float(value if value is not None else 0.0)
    except (TypeError, ValueError) as exc:
        raise ValueError("max_budget must be a non-negative finite number") from exc
    if not math.isfinite(cap) or cap < 0:
        raise ValueError("max_budget must be a non-negative finite number")
    return cap


def coerce_max_requests(value: Any) -> int:
    try:
        cap = int(value if value is not None else 0)
    except (TypeError, ValueError) as exc:
        raise ValueError("max_requests must be a non-negative integer") from exc
    if cap < 0:
        raise ValueError("max_requests must be a non-negative integer")
    return cap


def coerce_budget_window(value: Any) -> str:
    from daari.auth.budgets import normalize_duration

    raw = str(value if value is not None else "day").strip() or "day"
    return normalize_duration(raw)


def normalize_id_list(values: Iterable[Any] | None) -> tuple[str, ...]:
    if values is None:
        return ()
    seen: set[str] = set()
    ordered: list[str] = []
    for item in values:
        cleaned = str(item or "").strip()
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            ordered.append(cleaned)
    return tuple(ordered)


def _decode_str_tuple(raw: Any) -> tuple[str, ...]:
    if not raw:
        return ()
    if isinstance(raw, (list, tuple)):
        return normalize_id_list(raw)
    try:
        parsed = json.loads(str(raw))
    except Exception:
        return ()
    if not isinstance(parsed, list):
        return ()
    return normalize_id_list(parsed)


def _decode_metadata(raw: Any) -> dict[str, Any]:
    if not raw:
        return {}
    if isinstance(raw, dict):
        return dict(raw)
    try:
        parsed = json.loads(str(raw))
    except Exception:
        return {}
    return dict(parsed) if isinstance(parsed, dict) else {}


@dataclass(frozen=True)
class AppGroup:
    app_group_id: str
    name: str
    max_budget: float = 0.0
    max_requests: int = 0
    budget_window: str = "day"
    key_ids: tuple[str, ...] = ()
    team_ids: tuple[str, ...] = ()
    metadata: dict[str, Any] = field(default_factory=dict)
    created_at: str = ""
    updated_at: str = ""

    @property
    def has_members(self) -> bool:
        return bool(self.key_ids or self.team_ids)

    @property
    def has_valid_budget(self) -> bool:
        try:
            coerce_budget_window(self.budget_window)
        except ValueError:
            return False
        usd = float(self.max_budget or 0.0)
        reqs = int(self.max_requests or 0)
        return (math.isfinite(usd) and usd > 0.0) or reqs > 0

    def as_dict(self) -> dict[str, Any]:
        return {
            "app_group_id": self.app_group_id,
            "name": self.name,
            "max_budget": float(self.max_budget or 0.0),
            "max_requests": int(self.max_requests or 0),
            "budget_window": self.budget_window,
            "key_ids": list(self.key_ids),
            "team_ids": list(self.team_ids),
            "metadata": dict(self.metadata or {}),
            "created_at": self.created_at or None,
            "updated_at": self.updated_at or None,
        }


def app_group_from_row(row: Any) -> AppGroup:
    (
        app_group_id,
        name,
        max_budget,
        max_requests,
        budget_window,
        key_ids_json,
        team_ids_json,
        metadata_json,
        created_at,
        updated_at,
    ) = row
    return AppGroup(
        app_group_id=str(app_group_id),
        name=str(name or app_group_id),
        max_budget=float(max_budget or 0.0),
        max_requests=int(max_requests or 0),
        budget_window=str(budget_window or "day"),
        key_ids=_decode_str_tuple(key_ids_json),
        team_ids=_decode_str_tuple(team_ids_json),
        metadata=_decode_metadata(metadata_json),
        created_at=str(created_at or ""),
        updated_at=str(updated_at or ""),
    )


class SqliteAppGroups:
    """``app_groups`` CRUD on a VirtualKeyStore-owned SQLite connection."""

    _SELECT = (
        "SELECT app_group_id, name, max_budget, max_requests, budget_window,"
        " key_ids_json, team_ids_json, metadata_json, created_at, updated_at"
        " FROM app_groups"
    )

    def __init__(self, connect: Any, lock: Any) -> None:
        self._connect = connect
        self._lock = lock

    def create(
        self,
        app_group_id: str,
        *,
        name: str | None = None,
        max_budget: float = 0.0,
        max_requests: int = 0,
        budget_window: str = "day",
        key_ids: Iterable[str] | None = None,
        team_ids: Iterable[str] | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> AppGroup:
        gid = normalize_app_group_id(app_group_id)
        display_name = str(name or "").strip() or gid
        budget = coerce_max_budget(max_budget)
        reqs = coerce_max_requests(max_requests)
        window = coerce_budget_window(budget_window)
        keys = normalize_id_list(key_ids)
        teams = normalize_id_list(team_ids)
        meta = dict(metadata) if isinstance(metadata, dict) else {}
        now = _now()
        with self._lock, self._connect() as conn:
            exists = conn.execute(
                "SELECT 1 FROM app_groups WHERE app_group_id = ?", (gid,)
            ).fetchone()
            if exists is not None:
                raise ValueError(f"app_group {gid!r} already exists")
            conn.execute(
                "INSERT INTO app_groups"
                " (app_group_id, name, max_budget, max_requests, budget_window,"
                "  key_ids_json, team_ids_json, metadata_json, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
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

    def get(self, app_group_id: str) -> AppGroup | None:
        gid = str(app_group_id or "").strip()
        if not gid:
            return None
        with self._lock, self._connect() as conn:
            row = conn.execute(f"{self._SELECT} WHERE app_group_id = ?", (gid,)).fetchone()
        return app_group_from_row(row) if row else None

    def list(self) -> list[AppGroup]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(f"{self._SELECT} ORDER BY app_group_id").fetchall()
        return [app_group_from_row(row) for row in rows]

    def update(
        self,
        app_group_id: str,
        *,
        name: str | None = None,
        max_budget: float | None = None,
        max_requests: int | None = None,
        budget_window: str | None = None,
        key_ids: Iterable[str] | None = None,
        team_ids: Iterable[str] | None = None,
        add_key_ids: Iterable[str] | None = None,
        remove_key_ids: Iterable[str] | None = None,
        add_team_ids: Iterable[str] | None = None,
        remove_team_ids: Iterable[str] | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> AppGroup | None:
        gid = str(app_group_id or "").strip()
        if not gid:
            return None
        now = _now()
        with self._lock, self._connect() as conn:
            row = conn.execute(f"{self._SELECT} WHERE app_group_id = ?", (gid,)).fetchone()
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
            conn.execute(
                "UPDATE app_groups SET"
                " name = ?, max_budget = ?, max_requests = ?, budget_window = ?,"
                " key_ids_json = ?, team_ids_json = ?, metadata_json = ?, updated_at = ?"
                " WHERE app_group_id = ?",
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

    def delete(self, app_group_id: str) -> bool:
        gid = str(app_group_id or "").strip()
        if not gid:
            return False
        with self._lock, self._connect() as conn:
            cur = conn.execute("DELETE FROM app_groups WHERE app_group_id = ?", (gid,))
            return cur.rowcount > 0

    def groups_for_member(
        self, *, key_id: str | None = None, team_id: str | None = None
    ) -> list[AppGroup]:
        kid = str(key_id or "").strip()
        tid = str(team_id or "").strip()
        if not kid and not tid:
            return []
        matched: list[AppGroup] = []
        for group in self.list():
            if (kid and kid in group.key_ids) or (tid and tid in group.team_ids):
                matched.append(group)
        return matched


def resolve_app_group_client_ids(store: Any, group: AppGroup) -> list[str]:
    """Resolve all ledger client_ids covered by an app group's key and team members."""
    if store is None or not getattr(store, "enabled", True):
        return []
    seen: set[str] = set()
    ordered: list[str] = []

    def _add(cid: str | None) -> None:
        cleaned = str(cid or "").strip()
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            ordered.append(cleaned)

    get_key = getattr(store, "get_key", None)
    for kid in group.key_ids:
        key_obj = get_key(kid) if callable(get_key) else None
        if key_obj is not None:
            _add(getattr(key_obj, "client_id", None))
            _add(getattr(key_obj, "key_id", None))
        else:
            _add(kid)

    team_cids = getattr(store, "team_client_ids", None)
    if callable(team_cids):
        for tid in group.team_ids:
            for cid in team_cids(tid) or ():
                _add(cid)
    return ordered
