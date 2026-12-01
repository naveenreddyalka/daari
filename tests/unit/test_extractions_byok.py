"""Team/key BYOK signs POST /v1/extractions frontier legs.

Bound credentials replace the org slot key and land on the spend row as
``credential_source`` (key | team | global). Unbound keys keep the org key.
Chat L6 signing stays on FrontierPool and is unchanged.
"""

from __future__ import annotations

import httpx
import pytest
from httpx import ASGITransport, AsyncClient

from daari.auth.virtual_keys import VirtualKeyStore
from daari.config.settings import FrontierProviderConfig
from daari.gateway.internal import DaariMeta, InternalRequest, InternalResponse, Message
from daari.router.frontier import FrontierExecutor
from daari.router.frontier_pool import FrontierPool, ProviderSlot
from daari.router.router import AppContext
from daari.server.app import create_app

_FRONTIER_OK = {
    "id": "ext_1",
    "model": "cloudflare/clairic",
    "answers": {
        "invoice_number": {"type": "text", "value": "INV-1", "confidence": 1},
    },
    "usage": {"input_tokens": 8, "output_tokens": 2, "cost": 0.00012},
}

_BODY = {
    "model": "cloudflare/clairic",
    "state": "Invoice INV-1.",
    "fields": {"invoice_number": {"type": "text"}},
}


def _patch_frontier(monkeypatch, handler):
    from daari.gateway import extractions

    extractions._http = None
    real = httpx.AsyncClient

    class Patched(real):
        def __init__(self, *args, **kwargs):
            if kwargs.get("transport") is None:
                kwargs["transport"] = httpx.MockTransport(handler)
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", Patched)
    monkeypatch.setattr("daari.gateway.extractions.httpx.AsyncClient", Patched)


def _configure(settings, tmp_path):
    settings.frontier.enabled = True
    settings.frontier.providers = [
        FrontierProviderConfig(
            id="primary",
            base_url="https://primary.example/v1",
            model="gpt-4o",
            keys=["sk-global"],
        )
    ]
    settings.server.api_key = "master"
    settings.server.virtual_keys.path = str(tmp_path / "vk.sqlite3")
    settings.usage.spend.enabled = True
    settings.usage.spend.path = str(tmp_path / "spend.sqlite3")
    store = VirtualKeyStore(settings.virtual_keys_path)
    app = create_app(settings)
    app.state.ctx = AppContext.from_settings(settings)
    app.state.virtual_key_store = store
    app.state.ctx.virtual_key_store = store
    return app, store


def _spend_rows(app):
    ledger = app.state.ctx.router.spend_ledger
    return list(ledger.iter_rows(since="2000-01-01T00:00:00+00:00"))


def _chat_request(**meta_kwargs) -> InternalRequest:
    from daari.gateway.internal import RequestMeta

    return InternalRequest(
        messages=[Message(role="user", content="escalate me")],
        model="daari",
        meta=RequestMeta(**meta_kwargs),
    )


@pytest.mark.asyncio
async def test_bound_key_signs_extractions_and_spend(settings, tmp_path, monkeypatch):
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=_FRONTIER_OK)

    _patch_frontier(monkeypatch, handler)
    app, store = _configure(settings, tmp_path)
    bound = store.create("alice", frontier_api_key="sk-team-byok")

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/v1/extractions",
            json=_BODY,
            headers={"Authorization": f"Bearer {bound.plaintext}"},
        )

    assert response.status_code == 200, response.text
    assert seen[-1].headers["authorization"] == "Bearer sk-team-byok"
    assert seen[-1].url.host == "primary.example"
    rows = _spend_rows(app)
    assert len(rows) == 1
    assert rows[0]["credential_source"] == "key"
    assert rows[0]["frontier_slot_id"] == "primary"
    assert rows[0]["key_id"] == bound.key.key_id


@pytest.mark.asyncio
async def test_team_binding_signs_extractions_spend(settings, tmp_path, monkeypatch):
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=_FRONTIER_OK)

    _patch_frontier(monkeypatch, handler)
    app, store = _configure(settings, tmp_path)
    store.create_team("eng", frontier_api_key="sk-eng-byok")
    member = store.create("alice", team="eng")

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/v1/extractions",
            json=_BODY,
            headers={"Authorization": f"Bearer {member.plaintext}"},
        )

    assert response.status_code == 200, response.text
    assert seen[-1].headers["authorization"] == "Bearer sk-eng-byok"
    rows = _spend_rows(app)
    assert rows[-1]["credential_source"] == "team"
    assert rows[-1]["frontier_slot_id"] == "primary"


@pytest.mark.asyncio
async def test_unbound_key_keeps_org_credential(settings, tmp_path, monkeypatch):
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=_FRONTIER_OK)

    _patch_frontier(monkeypatch, handler)
    app, store = _configure(settings, tmp_path)
    unbound = store.create("bob")

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/v1/extractions",
            json=_BODY,
            headers={"Authorization": f"Bearer {unbound.plaintext}"},
        )

    assert response.status_code == 200, response.text
    assert seen[-1].headers["authorization"] == "Bearer sk-global"
    assert seen[-1].url.host == "primary.example"
    rows = _spend_rows(app)
    assert rows[-1]["credential_source"] == "global"
    assert rows[-1]["frontier_slot_id"] == "primary"


@pytest.mark.asyncio
async def test_key_binding_wins_over_team_on_extractions(settings, tmp_path, monkeypatch):
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=_FRONTIER_OK)

    _patch_frontier(monkeypatch, handler)
    app, store = _configure(settings, tmp_path)
    store.create_team("eng", frontier_api_key="sk-eng-byok")
    key = store.create("alice", team="eng", frontier_api_key="sk-key-byok")

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/v1/extractions",
            json=_BODY,
            headers={"Authorization": f"Bearer {key.plaintext}"},
        )

    assert response.status_code == 200, response.text
    assert seen[-1].headers["authorization"] == "Bearer sk-key-byok"
    assert _spend_rows(app)[-1]["credential_source"] == "key"


@pytest.mark.asyncio
async def test_chat_byok_pool_still_signs_with_bound_key():
    """Extractions BYOK must not change chat L6 key selection."""
    captured: list[str | None] = []
    executor = FrontierExecutor(
        base_url="http://primary",
        default_model="a",
        api_key="sk-global",
        provider="primary",
    )

    async def ok(request, *, escalated_from, local_confidence):
        captured.append(executor.api_key)
        return InternalResponse(
            content="answer",
            model="gpt-4o-mini",
            daari_meta=DaariMeta(tier="L6", executor="frontier", provider_id="primary"),
        )

    executor.execute = ok  # type: ignore[method-assign]
    pool = FrontierPool(slots=[ProviderSlot(id="primary", executor=executor, keys=["sk-global"])])

    unbound = await pool.execute(_chat_request(), escalated_from="L3", local_confidence=0.2)
    assert unbound.content == "answer"
    assert captured[-1] == "sk-global"

    bound = await pool.execute(
        _chat_request(frontier_api_key="sk-team-byok"),
        escalated_from="L3",
        local_confidence=0.2,
    )
    assert bound.content == "answer"
    assert captured[-1] == "sk-team-byok"
