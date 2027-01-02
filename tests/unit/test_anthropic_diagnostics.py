"""Provider message ids and Anthropic cache diagnostics passthrough (#2834)."""

from __future__ import annotations

import json

import httpx
import pytest
from httpx import ASGITransport, AsyncClient

from daari.cache.exact import cache_key
from daari.gateway.anthropic import AnthropicRequest
from daari.gateway.internal import DaariMeta, InternalRequest, InternalResponse, Message, RequestMeta
from daari.router.anthropic_messages import anthropic_passthrough_fields, to_anthropic_payload
from daari.router.frontier import FrontierExecutor
from daari.router.router import AppContext
from daari.server.app import create_app
from tests.conftest import mock_all_ollama_executors

PROVIDER_ID = "msg_01providerdiagnostics"
DIAGNOSTICS_REQ = {"previous_message_id": None}
DIAGNOSTICS_RESP = {
    "cache_miss_reason": {"type": "messages_changed"},
    "cache_missed_input_tokens": 42,
}


def _request(**meta) -> InternalRequest:
    return InternalRequest(
        model="daari", messages=[Message(role="user", content="hi")], meta=RequestMeta(**meta)
    )


def _app(settings, monkeypatch, frontier, *, cache: bool = False, local: str = "no"):
    settings.frontier.enabled = True
    settings.frontier.confidence_threshold = 0.99
    settings.cache.l0.enabled = cache
    settings.cache.l1.enabled = False
    settings.server.sse_keepalive_seconds = 0
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")
    app = create_app(settings)
    app.state.ctx = AppContext.from_settings(settings)
    router = app.state.ctx.router
    if frontier is not None:
        router.frontier = frontier
        router.frontier_enabled = True
    else:
        router.frontier_enabled = False

    async def fake_local(request: InternalRequest, **kwargs) -> InternalResponse:
        return InternalResponse(
            content=local,
            model="llama3.2:3b",
            daari_meta=DaariMeta(tier="L3", executor="ollama", provider_id="ollama", latency_ms=1),
        )

    async def fake_stream(request: InternalRequest, **kwargs):
        yield {"message": {"content": local}}
        yield {"done": True, "done_reason": "stop"}

    mock_all_ollama_executors(monkeypatch, router, fake_local)
    for tier in ("ollama", "ollama_l3", "ollama_l4", "ollama_l5"):
        monkeypatch.setattr(getattr(router, tier), "stream", fake_stream)
    return app


def _anthropic_frontier(handler) -> FrontierExecutor:
    return FrontierExecutor(
        base_url="https://api.anthropic.com",
        default_model="claude-sonnet-4-0",
        api_key="sk-ant-test",
        provider="anthropic",
        transport=httpx.MockTransport(handler),
    )


def _openai_frontier(handler) -> FrontierExecutor:
    return FrontierExecutor(
        base_url="https://api.openai.com/v1",
        default_model="gpt-4o",
        api_key="sk-test",
        provider="openai",
        transport=httpx.MockTransport(handler),
    )


async def _post(app, body: dict) -> httpx.Response:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        return await client.post("/v1/messages", json=body, headers={"x-api-key": "k"})


def _events(response: httpx.Response) -> list[dict]:
    return [
        json.loads(line[len("data:") :])
        for line in response.text.splitlines()
        if line.startswith("data:")
    ]


def test_diagnostics_is_accepted_and_forwarded_verbatim():
    body = AnthropicRequest.model_validate(
        {
            "model": "daari",
            "messages": [{"role": "user", "content": "hi"}],
            "diagnostics": DIAGNOSTICS_REQ,
        }
    )
    fields = anthropic_passthrough_fields(body)
    assert fields == {"diagnostics": DIAGNOSTICS_REQ}
    payload = to_anthropic_payload(
        _request(anthropic_passthrough=fields), model="claude-sonnet-4-0"
    )
    assert payload["diagnostics"] == DIAGNOSTICS_REQ


@pytest.mark.asyncio
async def test_frontier_keeps_provider_id_and_diagnostics():
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "id": PROVIDER_ID,
                "content": [{"type": "text", "text": "done"}],
                "stop_reason": "end_turn",
                "diagnostics": DIAGNOSTICS_RESP,
                "usage": {"input_tokens": 5, "output_tokens": 2},
            },
        )

    executor = _anthropic_frontier(handler)
    response = await executor.execute(_request(), escalated_from="L3", local_confidence=0.1)
    assert response.anthropic_message_id == PROVIDER_ID
    assert response.anthropic_diagnostics == DIAGNOSTICS_RESP
    assert response.anthropic_has_diagnostics is True


@pytest.mark.asyncio
async def test_l6_messages_returns_provider_id_and_echoes_diagnostics(settings, monkeypatch):
    sent: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "id": PROVIDER_ID,
                "type": "message",
                "role": "assistant",
                "model": "claude-sonnet-4-0",
                "content": [{"type": "text", "text": "FRONTIER TEXT HERE"}],
                "stop_reason": "end_turn",
                "diagnostics": None,
                "usage": {"input_tokens": 5, "output_tokens": 7},
            },
        )

    app = _app(settings, monkeypatch, _anthropic_frontier(handler))
    body = {
        "model": "daari",
        "max_tokens": 64,
        "messages": [{"role": "user", "content": "escalate please now"}],
        "diagnostics": DIAGNOSTICS_REQ,
    }
    non_stream = await _post(app, body)
    stream = await _post(app, {**body, "stream": True})

    assert non_stream.status_code == 200, non_stream.text
    payload = non_stream.json()
    assert payload["daari_meta"]["tier"] == "L6"
    assert payload["id"] == PROVIDER_ID
    assert payload["diagnostics"] is None
    assert sent[0]["diagnostics"] == DIAGNOSTICS_REQ
    assert "diagnostics" not in (payload["daari_meta"].get("dropped_params") or [])

    events = _events(stream)
    start = next(event for event in events if event.get("type") == "message_start")
    assert start["message"]["id"] == PROVIDER_ID
    assert start["message"].get("diagnostics") is None
    assert "diagnostics" in start["message"]


@pytest.mark.asyncio
async def test_cache_replay_uses_deterministic_id_and_drops_diagnostics(settings, monkeypatch):
    app = _app(
        settings, monkeypatch, frontier=None, cache=True, local="local-answer-long"
    )
    seen: list[InternalRequest] = []
    original_get = app.state.ctx.router.cache.get

    def spy_get(request, **kwargs):
        seen.append(request)
        return original_get(request, **kwargs)

    monkeypatch.setattr(app.state.ctx.router.cache, "get", spy_get)
    body = {
        "model": "daari",
        "max_tokens": 64,
        "messages": [{"role": "user", "content": "cache this local turn"}],
        "diagnostics": {"previous_message_id": "msg_prior"},
    }
    first = await _post(app, body)
    second = await _post(app, body)
    third = await _post(app, body)

    assert first.status_code == 200, first.text
    assert first.json()["daari_meta"]["tier"] == "L3"
    assert first.json()["id"].startswith("msg_")
    assert first.json()["id"] != second.json()["id"]
    assert "diagnostics" in first.json()["daari_meta"]["dropped_params"]

    assert second.json()["daari_meta"]["tier"] == "L0"
    assert third.json()["daari_meta"]["tier"] == "L0"
    expected = f"msg_{cache_key(seen[-1])[:12]}"
    assert second.json()["id"] == expected
    assert third.json()["id"] == expected
    assert "diagnostics" in second.json()["daari_meta"]["dropped_params"]
    assert "diagnostics" not in second.json()


@pytest.mark.asyncio
async def test_openai_l6_reports_diagnostics_dropped(settings, monkeypatch):
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "id": "chatcmpl-1",
                "choices": [
                    {
                        "message": {"role": "assistant", "content": "FRONTIER TEXT HERE"},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 5, "completion_tokens": 7},
            },
        )

    settings.frontier.provider = "openai"
    settings.frontier.model = "gpt-4o"
    app = _app(settings, monkeypatch, _openai_frontier(handler))
    response = await _post(
        app,
        {
            "model": "daari",
            "max_tokens": 64,
            "messages": [{"role": "user", "content": "escalate please now"}],
            "diagnostics": DIAGNOSTICS_REQ,
        },
    )
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["daari_meta"]["tier"] == "L6"
    assert "diagnostics" in (payload["daari_meta"].get("dropped_params") or [])
    assert "diagnostics" not in payload
