"""Skip usage/spend rows for pre-authentication refusals (#2563)."""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient

from daari.auth.virtual_keys import VirtualKeyStore
from daari.enterprise.audit import AuditLog, _invalid_key_seen
from daari.gateway.internal import DaariMeta, InternalRequest, InternalResponse
from daari.observability.spend import SpendLedger, install_spend_hook
from daari.observability.usage import UsageLedger
from daari.router.router import AppContext
from daari.server.app import create_app

CHAT = {"model": "daari", "messages": [{"role": "user", "content": "hi"}]}


def _mock_execute(app) -> None:
    async def fake(request: InternalRequest) -> InternalResponse:
        return InternalResponse(
            content="ok mock response with enough length",
            model="llama3.2:3b",
            daari_meta=DaariMeta(
                tier="L3",
                executor="ollama",
                provider_id="ollama",
                latency_ms=1,
                input_tokens=4,
                output_tokens=8,
            ),
        )

    app.state.ctx.router.ollama.execute = fake


def _usage_requests(ledger: UsageLedger) -> int:
    return int(ledger.report(days=1).get("totals", {}).get("requests") or 0)


def _spend_rows(spend: SpendLedger) -> int:
    return int(spend.count_rows(since="2000-01-01T00:00:00+00:00") or 0)


def _app(settings, tmp_path):
    settings.server.api_key = "master"
    settings.server.virtual_keys.enabled = True
    settings.server.virtual_keys.path = str(tmp_path / "vk.sqlite3")
    settings.usage.path = str(tmp_path / "usage.sqlite3")
    settings.usage.spend.enabled = True
    settings.usage.spend.path = str(tmp_path / "spend.sqlite3")
    settings.enterprise.audit_path = str(tmp_path / "audit.sqlite3")
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    store = VirtualKeyStore(settings.virtual_keys_path)
    app = create_app(settings)
    app.state.ctx = AppContext.from_settings(settings)
    app.state.virtual_key_store = store
    app.state.ctx.virtual_key_store = store
    ledger = UsageLedger(tmp_path / "usage.sqlite3")
    spend = SpendLedger(tmp_path / "spend.sqlite3", enabled=True)
    app.state.ctx.router.usage_ledger = ledger
    app.state.ctx.router.spend_ledger = spend
    install_spend_hook(ledger, spend)
    _mock_execute(app)
    return app, store, ledger, spend


def test_preauth_marker_skips_usage_and_spend_writers(tmp_path):
    from daari.observability.preauth_spend import (
        mark_preauth_refusal,
        reset_preauth_refusal,
    )

    ledger = UsageLedger(tmp_path / "usage.sqlite3")
    spend = SpendLedger(tmp_path / "spend.sqlite3", enabled=True)
    install_spend_hook(ledger, spend)
    token = mark_preauth_refusal()
    try:
        ledger.record(tier="L3", client_id="anon", input_tokens=4, output_tokens=2)
        spend.record(tier="L3", client_id="anon", cost_usd=0.0)
    finally:
        reset_preauth_refusal(token)
    assert _usage_requests(ledger) == 0
    assert _spend_rows(spend) == 0

    ledger.record(tier="L3", client_id="key-a", input_tokens=4, output_tokens=2)
    assert _usage_requests(ledger) == 1
    assert _spend_rows(spend) == 1


@pytest.mark.asyncio
async def test_unknown_key_writes_no_usage_or_spend(settings, tmp_path):
    _invalid_key_seen.clear()
    app, store, ledger, spend = _app(settings, tmp_path)
    created = store.create("good", client_id="good")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/v1/chat/completions",
            json=CHAT,
            headers={"Authorization": "Bearer sk-unknown-key"},
        )
    assert response.status_code == 401
    assert response.json()["error"]["type"] == "authentication_error"
    assert _usage_requests(ledger) == 0
    assert _spend_rows(spend) == 0
    assert store.get_key(created.key.key_id).last_used_at is None
    rows = AuditLog(settings.enterprise.audit_path).list(action="auth.invalid_key")
    assert len(rows) == 1


@pytest.mark.asyncio
async def test_missing_key_writes_no_usage_or_spend(settings, tmp_path):
    _invalid_key_seen.clear()
    app, store, ledger, spend = _app(settings, tmp_path)
    created = store.create("good", client_id="good")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post("/v1/chat/completions", json=CHAT)
    assert response.status_code == 401
    assert _usage_requests(ledger) == 0
    assert _spend_rows(spend) == 0
    assert store.get_key(created.key.key_id).last_used_at is None
    rows = AuditLog(settings.enterprise.audit_path).list(action="auth.invalid_key")
    assert len(rows) == 1


@pytest.mark.asyncio
async def test_expired_key_does_not_stamp_last_used(settings, tmp_path):
    app, store, ledger, spend = _app(settings, tmp_path)
    expired = store.create("old", client_id="old", expires_at="2020-01-01T00:00:00+00:00")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/v1/chat/completions",
            json=CHAT,
            headers={"Authorization": f"Bearer {expired.plaintext}"},
        )
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "key_expired"
    assert _usage_requests(ledger) == 0
    assert _spend_rows(spend) == 0
    assert store.get_key(expired.key.key_id).last_used_at is None
    rows = AuditLog(settings.enterprise.audit_path).list(action="auth.key_expired")
    assert len(rows) == 1


@pytest.mark.asyncio
async def test_authenticated_budget_refuse_still_recorded(settings, tmp_path):
    app, store, ledger, spend = _app(settings, tmp_path)
    key = store.create("broke", client_id="broke", daily_budget_usd=0.01)
    ledger.record(tier="L6", client_id="broke", input_tokens=100_000, output_tokens=0)
    before_usage = _usage_requests(ledger)
    before_spend = _spend_rows(spend)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/v1/chat/completions",
            json=CHAT,
            headers={"Authorization": f"Bearer {key.plaintext}"},
        )
    assert response.status_code == 402
    assert response.json()["error"]["type"] == "budget_exceeded"
    # Authenticated refusals keep today's audit/metrics trail (no new $0 ledger row).
    rows = AuditLog(settings.enterprise.audit_path).list(action="budget.exceeded")
    assert len(rows) == 1
    metrics = app.state.ctx.metrics
    assert metrics.rejects.get("budget") == 1
    assert _usage_requests(ledger) == before_usage
    assert _spend_rows(spend) == before_spend


@pytest.mark.asyncio
async def test_successful_request_still_writes_usage_and_spend(settings, tmp_path):
    app, store, ledger, spend = _app(settings, tmp_path)
    key = store.create("good", client_id="good")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/v1/chat/completions",
            json=CHAT,
            headers={
                "Authorization": f"Bearer {key.plaintext}",
                "X-Daari-No-Cache": "true",
            },
        )
    assert response.status_code == 200, response.text
    assert _usage_requests(ledger) == 1
    assert _spend_rows(spend) == 1
    assert store.get_key(key.key.key_id).last_used_at is not None
