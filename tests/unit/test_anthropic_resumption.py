"""Anthropic Resumable Messages beta: ingress, L6 forward, and stop_details (#2759)."""

from __future__ import annotations

import json

import httpx
import pytest
from httpx import ASGITransport, AsyncClient

from daari.gateway.anthropic import AnthropicRequest
from daari.gateway.internal import DaariMeta, InternalRequest, InternalResponse, Message, RequestMeta
from daari.router.anthropic_messages import (
    anthropic_headers_for_request,
    to_anthropic_payload,
)
from daari.router.frontier import FrontierExecutor
from daari.router.router import AppContext
from daari.server.app import create_app

RESUMPTION_BETA = "resumption-2026-10-08"
PAUSE_TOKEN = "Er0BCkYIBxgC-test-token"


def _internal(**meta_kwargs) -> InternalRequest:
    return InternalRequest(
        messages=[Message(role="user", content="continue the long turn")],
        model="claude-sonnet-4-0",
        meta=RequestMeta(**meta_kwargs),
    )


def test_anthropic_request_keeps_resumption_and_server_timeout() -> None:
    body = AnthropicRequest.model_validate(
        {
            "model": "claude-sonnet-4-0",
            "max_tokens": 64,
            "messages": [{"role": "user", "content": "hi"}],
            "resumption": {"type": "enabled", "token": PAUSE_TOKEN},
            "server_timeout_minutes": 30,
        }
    )
    assert body.resumption == {"type": "enabled", "token": PAUSE_TOKEN}
    assert body.server_timeout_minutes == 30


@pytest.mark.asyncio
async def test_messages_ingress_keeps_resumption_on_meta(settings) -> None:
    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)
    seen: list[InternalRequest] = []

    async def fake_route(request: InternalRequest):
        seen.append(request)
        return InternalResponse(
            content="ok",
            model="llama3.2:3b",
            daari_meta=DaariMeta(tier="L3", executor="ollama", latency_ms=1),
        )

    application.state.ctx.router.route = fake_route
    async with AsyncClient(
        transport=ASGITransport(app=application), base_url="http://test"
    ) as client:
        response = await client.post(
            "/v1/messages",
            json={
                "model": "daari",
                "max_tokens": 16,
                "messages": [{"role": "user", "content": "hi"}],
                "resumption": {"type": "enabled"},
                "server_timeout_minutes": 20,
            },
            headers={
                "anthropic-version": "2023-06-01",
                "anthropic-beta": RESUMPTION_BETA,
            },
        )
    assert response.status_code == 200, response.text
    assert seen, "route must run"
    assert seen[0].meta.anthropic_resumption == {"type": "enabled"}
    assert seen[0].meta.anthropic_server_timeout_minutes == 20
    assert seen[0].meta.anthropic_beta == RESUMPTION_BETA
    joined = " ".join(message.content or "" for message in seen[0].messages)
    assert "resumption" not in joined
    assert "server_timeout" not in joined


def test_to_anthropic_payload_forwards_resumption_fields() -> None:
    payload = to_anthropic_payload(
        _internal(
            anthropic_resumption={"type": "enabled", "token": PAUSE_TOKEN},
            anthropic_server_timeout_minutes=45,
        ),
        model="claude-sonnet-4-0",
    )
    assert payload["resumption"] == {"type": "enabled", "token": PAUSE_TOKEN}
    assert payload["server_timeout_minutes"] == 45


def test_to_anthropic_payload_omits_resumption_when_unset() -> None:
    payload = to_anthropic_payload(_internal(), model="claude-sonnet-4-0")
    assert "resumption" not in payload
    assert "server_timeout_minutes" not in payload


def test_l6_headers_forward_resumption_beta() -> None:
    headers = anthropic_headers_for_request(
        "sk-ant-test",
        _internal(anthropic_beta=RESUMPTION_BETA),
    )
    assert RESUMPTION_BETA in headers.get("anthropic-beta", "")


@pytest.mark.asyncio
async def test_frontier_execute_echoes_stop_details_and_incomplete_content() -> None:
    stop_details = {
        "type": "server_timeout",
        "resumption": {"type": "available", "token": PAUSE_TOKEN},
    }
    incomplete = [{"type": "incomplete_text", "text": "An ind"}]

    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        assert payload["resumption"] == {"type": "enabled"}
        assert payload["server_timeout_minutes"] == 15
        assert RESUMPTION_BETA in request.headers.get("anthropic-beta", "")
        return httpx.Response(
            200,
            json={
                "id": "msg_pause",
                "type": "message",
                "role": "assistant",
                "model": "claude-sonnet-4-0",
                "content": [{"type": "text", "text": "partial"}],
                "stop_reason": "server_timeout",
                "stop_details": stop_details,
                "incomplete_content": incomplete,
                "usage": {"input_tokens": 4, "output_tokens": 2},
            },
        )

    executor = FrontierExecutor(
        base_url="https://api.anthropic.com",
        default_model="claude-sonnet-4-0",
        api_key="sk-ant-test",
        provider="anthropic",
        transport=httpx.MockTransport(handler),
    )
    response = await executor.execute(
        _internal(
            anthropic_beta=RESUMPTION_BETA,
            anthropic_resumption={"type": "enabled"},
            anthropic_server_timeout_minutes=15,
        ),
        escalated_from="L3",
        local_confidence=0.2,
    )
    assert response.finish_reason == "server_timeout"
    assert response.stop_details == stop_details
    assert response.incomplete_content == incomplete


@pytest.mark.asyncio
async def test_messages_l6_echoes_server_timeout_and_token(settings, monkeypatch) -> None:
    settings.frontier.enabled = True
    settings.frontier.confidence_threshold = 0.99
    settings.frontier.provider = "anthropic"
    settings.frontier.model = "claude-sonnet-4-0"
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")

    captured: list[dict] = []
    captured_headers: list[dict[str, str]] = []
    stop_details = {
        "type": "server_timeout",
        "resumption": {"type": "available", "token": PAUSE_TOKEN},
    }

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(json.loads(request.content))
        captured_headers.append({k.lower(): v for k, v in request.headers.items()})
        return httpx.Response(
            200,
            json={
                "id": "msg_pause",
                "type": "message",
                "role": "assistant",
                "model": "claude-sonnet-4-0",
                "content": [{"type": "text", "text": "partial turn"}],
                "stop_reason": "server_timeout",
                "stop_details": stop_details,
                "incomplete_content": [{"type": "incomplete_text", "text": "partial"}],
                "usage": {"input_tokens": 5, "output_tokens": 2},
            },
        )

    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)
    application.state.ctx.router.frontier = FrontierExecutor(
        base_url="https://api.anthropic.com",
        default_model="claude-sonnet-4-0",
        api_key="sk-ant-test",
        provider="anthropic",
        transport=httpx.MockTransport(handler),
    )
    application.state.ctx.router.frontier_enabled = True

    async def short_local(request: InternalRequest, **kwargs) -> InternalResponse:
        return InternalResponse(
            content="no",
            model="llama3.2:3b",
            daari_meta=DaariMeta(tier="L3", executor="ollama", provider_id="ollama", latency_ms=1),
        )

    for tier in ("ollama", "ollama_l3", "ollama_l4", "ollama_l5"):
        monkeypatch.setattr(getattr(application.state.ctx.router, tier), "execute", short_local)

    async with AsyncClient(
        transport=ASGITransport(app=application), base_url="http://test"
    ) as client:
        response = await client.post(
            "/v1/messages",
            json={
                "model": "claude-sonnet-4-0",
                "max_tokens": 64,
                "messages": [{"role": "user", "content": "long turn"}],
                "resumption": {"type": "enabled"},
                "server_timeout_minutes": 30,
            },
            headers={
                "anthropic-version": "2023-06-01",
                "anthropic-beta": RESUMPTION_BETA,
                "x-api-key": "test",
            },
        )
        local = await client.post(
            "/v1/messages",
            json={
                "model": "daari",
                "max_tokens": 16,
                "messages": [{"role": "user", "content": "short local"}],
            },
            headers={"anthropic-version": "2023-06-01", "x-api-key": "test", "X-Daari-No-Frontier": "true"},
        )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["stop_reason"] == "server_timeout"
    assert body["stop_details"]["resumption"]["token"] == PAUSE_TOKEN
    assert body["incomplete_content"][0]["type"] == "incomplete_text"
    assert captured, "expected an Anthropic L6 hop"
    assert captured[0]["resumption"] == {"type": "enabled"}
    assert captured[0]["server_timeout_minutes"] == 30
    assert RESUMPTION_BETA in captured_headers[0].get("anthropic-beta", "")
    assert local.status_code == 200, local.text
    local_body = local.json()
    assert "stop_details" not in local_body or not (
        (local_body.get("stop_details") or {}).get("resumption") or {}
    ).get("token")
