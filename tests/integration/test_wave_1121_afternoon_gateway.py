"""Hermetic gateway fence for the 2026-11-21 afternoon/evening wave (#2413).

Pins linked-billing refuse edges (customer-paid + code_execution; batches
``bill_to=user_profile``), TTS ``input_references`` honesty on an incapable
backend, and Extractions team-BYOK modality signing. Same convention as
other non-@integration modules under ``tests/integration/``.
"""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest
from httpx import ASGITransport, AsyncClient

from daari.auth.virtual_keys import VirtualKeyStore
from daari.config.settings import FrontierProviderConfig
from daari.gateway.internal import DaariMeta, InternalRequest, InternalResponse
from daari.router.frontier import FrontierExecutor
from daari.router.router import AppContext
from daari.server.app import create_app
from tests.conftest import META_HEADERS, mock_all_ollama_executors

CODE_EXEC_TOOL = {
    "type": "code_execution_20250825",
    "name": "code_execution",
}
POLICY_CUSTOMER = {"type": "billing_policy", "bill_to": "user_profile"}
POLICY_SELF = {"type": "billing_policy", "bill_to": "self"}
TINY_B64 = "UklGRg=="

_EXTRACTIONS_FRONTIER_OK = {
    "id": "ext_1",
    "model": "cloudflare/clairic",
    "answers": {
        "invoice_number": {"type": "text", "value": "INV-1", "confidence": 1},
    },
    "usage": {"input_tokens": 8, "output_tokens": 2, "cost": 0.00012},
}

_EXTRACTIONS_BODY = {
    "model": "cloudflare/clairic",
    "state": "Invoice INV-1.",
    "fields": {"invoice_number": {"type": "text"}},
}


def _app(settings):
    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)
    return application


def _frontier_slots(router):
    frontier = router.frontier
    if isinstance(frontier, FrontierExecutor):
        return [frontier]
    slots = getattr(frontier, "slots", None) or []
    return [slot.executor for slot in slots if getattr(slot, "executor", None)]


def _forbid_frontier(monkeypatch, router) -> dict[str, int]:
    calls = {"n": 0}

    async def boom(*_a, **_k):
        calls["n"] += 1
        raise AssertionError("frontier must not be called")

    for executor in _frontier_slots(router):
        monkeypatch.setattr(executor, "execute", boom)
        if hasattr(executor, "stream"):
            monkeypatch.setattr(executor, "stream", boom)
    return calls


def _patch_tts_upstream(monkeypatch, handler):
    from daari.gateway import speech

    speech._http = None
    real = httpx.AsyncClient

    class Patched(real):
        def __init__(self, *args, **kwargs):
            if kwargs.get("transport") is None:
                kwargs["transport"] = httpx.MockTransport(handler)
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", Patched)
    monkeypatch.setattr("daari.gateway.speech.httpx.AsyncClient", Patched)


def _patch_extractions_frontier(monkeypatch, handler):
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


async def _poll_batch(client, batch_id: str, *, headers: dict) -> dict:
    final = None
    for _ in range(80):
        retrieved = await client.get(f"/v1/batches/{batch_id}", headers=headers)
        assert retrieved.status_code == 200, retrieved.text
        final = retrieved.json()
        if final["status"] in {"completed", "failed", "cancelled"}:
            break
        await asyncio.sleep(0.02)
    assert final is not None
    return final


@pytest.mark.asyncio
async def test_customer_paid_code_execution_refuses_without_frontier(
    settings, monkeypatch
):
    """#2409: customer-paid + code_execution is 400 and never reaches L6."""
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    settings.frontier.enabled = True
    settings.frontier.base_url = "http://frontier.test/v1"
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    application = _app(settings)
    frontier_calls = _forbid_frontier(monkeypatch, application.state.ctx.router)

    async def fake_route(_request):
        raise AssertionError("must not reach router")

    application.state.ctx.router.route = fake_route  # type: ignore[method-assign]

    async with AsyncClient(
        transport=ASGITransport(app=application), base_url="http://test"
    ) as client:
        messages = await client.post(
            "/v1/messages",
            headers={**META_HEADERS, "anthropic-version": "2023-06-01"},
            json={
                "model": "claude-sonnet-5-5",
                "max_tokens": 16,
                "messages": [{"role": "user", "content": "run code"}],
                "billing_policy": POLICY_CUSTOMER,
                "tools": [CODE_EXEC_TOOL],
            },
        )
        chat = await client.post(
            "/v1/chat/completions",
            headers={**META_HEADERS, "X-Daari-Tier-Override": "L6"},
            json={
                "model": "claude-sonnet-5-5",
                "messages": [{"role": "user", "content": "run"}],
                "billing_policy": POLICY_CUSTOMER,
                "tools": [{"type": "code_interpreter"}],
            },
        )

    assert messages.status_code == 400, messages.text
    assert messages.json()["error"]["type"] == "invalid_request_error"
    assert "code_execution" in messages.json()["error"]["message"]
    assert chat.status_code == 400, chat.text
    assert "code_execution" in chat.text.lower()
    assert frontier_calls["n"] == 0


@pytest.mark.asyncio
async def test_batch_user_profile_item_fails_sibling_proceeds(settings, monkeypatch):
    """#2410: bill_to=user_profile batch item errors; platform-paid sibling proceeds."""
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    application = _app(settings)
    routed: list[str] = []

    async def fake(request: InternalRequest) -> InternalResponse:
        content = (request.messages[0].content if request.messages else "") or ""
        routed.append(content)
        return InternalResponse(
            content=f"ok:{content}",
            model=request.model or "llama3.2:3b",
            daari_meta=DaariMeta(tier="L3", executor="ollama", provider_id="ollama"),
        )

    mock_all_ollama_executors(monkeypatch, application.state.ctx.router, fake)
    payload = {
        "endpoint": "/v1/chat/completions",
        "completion_window": "24h",
        "requests": [
            {
                "custom_id": "platform-ok",
                "method": "POST",
                "url": "/v1/chat/completions",
                "body": {
                    "model": "llama3.2:3b",
                    "messages": [{"role": "user", "content": "platform"}],
                    "billing_policy": POLICY_SELF,
                },
            },
            {
                "custom_id": "customer-paid",
                "method": "POST",
                "url": "/v1/chat/completions",
                "body": {
                    "model": "llama3.2:3b",
                    "messages": [{"role": "user", "content": "customer"}],
                    "billing_policy": POLICY_CUSTOMER,
                },
            },
        ],
    }

    async with AsyncClient(
        transport=ASGITransport(app=application), base_url="http://test"
    ) as client:
        created = await client.post("/v1/batches", json=payload, headers=META_HEADERS)
        assert created.status_code == 200, created.text
        batch_id = created.json()["id"]
        final = await _poll_batch(client, batch_id, headers=META_HEADERS)
        results = await client.get(
            f"/v1/batches/{batch_id}/results", headers=META_HEADERS
        )

    assert final["status"] == "completed", final
    assert final["request_counts"]["completed"] == 1
    assert final["request_counts"]["failed"] == 1
    assert results.status_code == 200, results.text
    rows = [json.loads(line) for line in results.content.decode().splitlines() if line]
    by_id = {row["custom_id"]: row for row in rows}
    failed = by_id["customer-paid"]
    assert failed["error"]["type"] == "invalid_request_error"
    assert "user_profile" in failed["error"]["message"]
    assert failed["response"]["status_code"] == 400
    ok = by_id["platform-ok"]
    assert ok.get("error") in (None, {})
    assert "customer" not in routed
    assert "platform" in routed


@pytest.mark.asyncio
async def test_speech_input_references_refused_on_incapable_backend(
    settings, monkeypatch
):
    """#2411-era TTS cloning: incapable backends refuse input_references."""

    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError(f"must not call TTS upstream for {request.url}")

    _patch_tts_upstream(monkeypatch, handler)
    settings.tts.base_url = "http://tts.local/v1"
    settings.tts.model = "kokoro"
    settings.tts.supports_voice_cloning = False
    application = _app(settings)

    async with AsyncClient(
        transport=ASGITransport(app=application), base_url="http://test"
    ) as client:
        response = await client.post(
            "/v1/audio/speech",
            json={
                "model": "kokoro",
                "input": "hello from a cloned voice",
                "voice": "alloy",
                "input_references": [
                    {
                        "type": "input_audio",
                        "input_audio": {"data": TINY_B64},
                    }
                ],
            },
        )

    assert response.status_code == 400, response.text
    err = response.json()["error"]
    assert err["type"] == "invalid_request_error"
    assert "input_references" in err["message"]
    assert "supports_voice_cloning" in err["message"]


@pytest.mark.asyncio
async def test_extractions_team_byok_uses_bound_credential(
    settings, tmp_path, monkeypatch
):
    """Extractions frontier with team BYOK binding uses the bound credential."""
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=_EXTRACTIONS_FRONTIER_OK)

    _patch_extractions_frontier(monkeypatch, handler)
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
    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)
    application.state.virtual_key_store = store
    application.state.ctx.virtual_key_store = store
    store.create_team("eng", frontier_api_key="sk-eng-byok")
    member = store.create("alice", team="eng")

    async with AsyncClient(
        transport=ASGITransport(app=application), base_url="http://test"
    ) as client:
        response = await client.post(
            "/v1/extractions",
            json=_EXTRACTIONS_BODY,
            headers={"Authorization": f"Bearer {member.plaintext}"},
        )

    assert response.status_code == 200, response.text
    assert seen, "extractions frontier must be called"
    assert seen[-1].headers["authorization"] == "Bearer sk-eng-byok"
    assert seen[-1].url.host == "primary.example"
    rows = list(
        application.state.ctx.router.spend_ledger.iter_rows(
            since="2000-01-01T00:00:00+00:00"
        )
    )
    assert rows[-1]["credential_source"] == "team"
    assert rows[-1]["frontier_slot_id"] == "primary"
