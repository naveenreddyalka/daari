"""Caller-scoped budget status on GET /v1/budget (#2790)."""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest
from httpx import ASGITransport, AsyncClient

from daari.auth.virtual_keys import BudgetWindow
from tests.unit.test_exhausted_key_discovery import CHAT, _app_with_keys, _spend


def _auth(key) -> dict[str, str]:
    return {"Authorization": f"Bearer {key.plaintext}"}


async def _get(app, headers=None, params=None):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        return await client.get("/v1/budget", headers=headers, params=params)


@pytest.fixture
def env(settings, tmp_path):
    settings.frontier.soft_budget_ratio = 0.8
    return _app_with_keys(settings, tmp_path)


@pytest.mark.asyncio
async def test_key_window(env):
    app, store, ledger = env
    key = store.create("a", client_id="key-a", daily_budget_usd=10.0)
    _spend(ledger, "key-a", 2.0)
    response = await _get(app, _auth(key))
    assert response.status_code == 200, response.text
    (row,) = response.json()["windows"]
    assert row["window"] == "day"
    assert row["quota"] == "usd"
    assert row["scope"] == "key"
    assert row["spend"] == pytest.approx(2.0)
    assert row["limit"] == 10.0
    assert row["remaining"] == pytest.approx(8.0)
    assert row["state"] == "ok"
    assert datetime.fromisoformat(row["reset_at"]).utcoffset() == timedelta(0)

    _spend(ledger, "key-a", 6.5)
    (row,) = (await _get(app, _auth(key))).json()["windows"]
    assert row["state"] == "soft"


@pytest.mark.asyncio
async def test_team_and_app_group_windows(env):
    app, store, ledger = env
    platform = store.create_team("platform", daily_budget_usd=20.0)
    research = store.create_team("research", daily_budget_usd=30.0)
    store.set_team_memberships("alice", [platform.team_id, research.team_id])
    key = store.create(
        "dev", client_id="alice", team="platform", metadata={"allow_team_override": True}
    )
    store.create("peer", client_id="peer", team="platform")
    store.create_app_group("bot", max_budget=40.0, budget_window="day", key_ids=[key.key.key_id])
    _spend(ledger, "peer", 5.0)

    rows = {r["scope"]: r for r in (await _get(app, _auth(key))).json()["windows"]}
    assert rows["team"]["limit"] == 20.0
    assert rows["team"]["spend"] == pytest.approx(5.0)
    assert rows["app_group"]["limit"] == 40.0

    selected = await _get(app, {**_auth(key), "X-Daari-Team": "research"})
    rows = {r["scope"]: r for r in selected.json()["windows"]}
    assert rows["team"]["limit"] == 30.0


@pytest.mark.asyncio
async def test_request_quota_is_not_consumed(env):
    app, store, ledger = env
    key = store.create(
        "q", client_id="key-q", budget_windows=[BudgetWindow("day", 0.0, max_requests=10)]
    )
    for _ in range(3):
        ledger.record(tier="L3", client_id="key-q", cache_hit=False)
    first = (await _get(app, _auth(key))).json()
    second = (await _get(app, _auth(key))).json()
    assert first == second
    (row,) = first["windows"]
    assert row["quota"] == "requests"
    assert (row["spend"], row["limit"], row["remaining"]) == (3, 10, 7)


@pytest.mark.asyncio
async def test_exceeded_caller_can_still_read(env):
    app, store, ledger = env
    key = store.create("x", client_id="key-x", daily_budget_usd=1.0)
    _spend(ledger, "key-x", 5.0)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        chat = await client.post("/v1/chat/completions", json=CHAT, headers=_auth(key))
        status = await client.get("/v1/budget", headers=_auth(key))
    assert chat.status_code == 402
    assert status.status_code == 200, status.text
    (row,) = status.json()["windows"]
    assert row["state"] == "exceeded"
    assert row["remaining"] == 0


@pytest.mark.asyncio
async def test_isolation_between_keys(env):
    app, store, ledger = env
    a = store.create("a", client_id="key-a", daily_budget_usd=10.0)
    b = store.create("b", client_id="key-b", daily_budget_usd=50.0)
    _spend(ledger, "key-b", 7.0)
    response = await _get(
        app, _auth(a), params={"key_id": b.key.key_id, "client_id": "key-b", "team_id": "t"}
    )
    (row,) = response.json()["windows"]
    assert row["limit"] == 10.0
    assert row["spend"] == 0


@pytest.mark.asyncio
async def test_auth_and_empty_windows(env):
    app, store, _ = env
    key = store.create("free", client_id="free")
    assert (await _get(app)).status_code == 401
    assert (await _get(app, _auth(key))).json() == {"windows": []}
    master = await _get(app, {"Authorization": "Bearer master"})
    assert master.status_code == 200
    assert master.json() == {"windows": []}


@pytest.mark.asyncio
async def test_degraded_ledger(env, monkeypatch):
    app, store, ledger = env
    key = store.create("d", client_id="key-d", daily_budget_usd=10.0)
    monkeypatch.setattr(
        ledger,
        "budget_degrade_snapshot",
        lambda: {"degraded": True, "degrade_mode": "fail_closed"},
        raising=False,
    )
    body = (await _get(app, _auth(key))).json()
    assert body["degraded"] is True
    assert body["degrade_mode"] == "fail_closed"
