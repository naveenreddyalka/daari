"""Body for the caller-scoped ``GET /v1/budget`` read (#2790)."""

from __future__ import annotations

from typing import Any

from daari.auth.budgets import WindowStatus
from daari.gateway.admin_read import _status_row


def _window_row(status: WindowStatus, soft_ratio: float) -> dict[str, Any]:
    row = _status_row(status)
    remaining = float(status.remaining)
    row["remaining"] = int(remaining) if status.quota == "requests" else round(remaining, 6)
    row["reset_at"] = status.reset_at or None
    if status.exceeded:
        row["state"] = "exceeded"
    elif status.in_soft_band(soft_ratio):
        row["state"] = "soft"
    else:
        row["state"] = "ok"
    return row


def budget_status_payload(
    statuses: list[WindowStatus], *, soft_ratio: float, ledger: Any = None
) -> dict[str, Any]:
    body: dict[str, Any] = {"windows": [_window_row(s, soft_ratio) for s in statuses]}
    snapshot = getattr(ledger, "budget_degrade_snapshot", None)
    if callable(snapshot):
        snap = snapshot() or {}
        if snap.get("degraded"):
            body["degraded"] = True
            body["degrade_mode"] = str(snap.get("degrade_mode") or "soft_allow")
    return body
