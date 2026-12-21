"""Hermetic gateway fence for the 2026-11-11/12 overnight wave (#2253).

Pins faithful MCP egress ``tools/call`` text, SSE-framed JSON-RPC replies,
input/output cost-split headers on a billed L6 response, opt-in
``guardrails.log_blocked_content`` forensics (default-off), and a
prebuilt credential-pattern block. Same convention as other
non-@integration modules under ``tests/integration/``.
"""

from __future__ import annotations

import json
import socket

import httpx
import pytest
from httpx import ASGITransport, AsyncClient

from daari.config.settings import GuardrailRuleSettings, GuardrailSettings, McpServerSettings
from daari.gateway.cost_headers import COST_INPUT_HEADER, COST_OUTPUT_HEADER
from daari.gateway.internal import DaariMeta, InternalRequest, InternalResponse
from daari.router.router import AppContext
from daari.server.app import create_app
from tests.conftest import META_HEADERS, mock_all_ollama_executors

LARGE_TEXT = "mcp-payload-" + ("Z" * 5000)
SSE_BODY = (
    "event: message\n"
    'data: {"jsonrpc":"2.0","id":1,"result":{"content":[{"type":"text","text":"from-sse"}]}}\n'
    "\n"
)
OPENAI_STUB_SECRET = "sk-" + ("a" * 48)


@pytest.fixture(autouse=True)
def _public_dns_for_fake_mcp_hosts(monkeypatch):
    def fake_getaddrinfo(host, port, *args, **kwargs):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port or 0))]

    monkeypatch.setattr("daari.security.egress_url.socket.getaddrinfo", fake_getaddrinfo)


def _app(settings):
    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)
    return application


def _patched_client(handler):
    class Patched(httpx.AsyncClient):
        def __init__(self, *args, **kwargs):
            kwargs["transport"] = httpx.MockTransport(handler)
            super().__init__(*args, **kwargs)

    return Patched


def _mcp_settings(settings):
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    settings.integrations.mcp_servers = [
        McpServerSettings(id="demo", url="http://mcp.test/rpc", triggers=["@mcp:demo"])
    ]
    return settings


@pytest.mark.asyncio
async def test_mcp_tools_call_returns_large_text_unmangled(settings, monkeypatch):
    """#2244: gateway chat @mcp call keeps a >4000-char content[] text item intact."""
    _mcp_settings(settings)

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        assert body.get("method") == "tools/call"
        return httpx.Response(
            200,
            json={
                "jsonrpc": "2.0",
                "id": body.get("id", 1),
                "result": {"content": [{"type": "text", "text": LARGE_TEXT}]},
            },
        )

    monkeypatch.setattr("daari.providers.mcp_egress.httpx.AsyncClient", _patched_client(handler))
    app = _app(settings)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/v1/chat/completions",
            json={
                "model": "daari",
                "messages": [{"role": "user", "content": "@mcp:demo read_file /tmp/big"}],
            },
            headers={**META_HEADERS, "X-Daari-No-Cache": "true"},
        )

    assert response.status_code == 200, response.text
    content = response.json()["choices"][0]["message"]["content"]
    assert content == LARGE_TEXT
    assert len(content) > 4000
    assert "{'type'" not in content


@pytest.mark.asyncio
async def test_mcp_egress_accepts_sse_framed_jsonrpc(settings, monkeypatch):
    """#2245: egress Accept includes event-stream and SSE JSON-RPC is parsed."""
    _mcp_settings(settings)
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            200,
            content=SSE_BODY.encode(),
            headers={"Content-Type": "text/event-stream"},
        )

    monkeypatch.setattr("daari.providers.mcp_egress.httpx.AsyncClient", _patched_client(handler))
    app = _app(settings)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/v1/chat/completions",
            json={
                "model": "daari",
                "messages": [{"role": "user", "content": "@mcp:demo ping"}],
            },
            headers={**META_HEADERS, "X-Daari-No-Cache": "true"},
        )

    assert response.status_code == 200, response.text
    assert response.json()["choices"][0]["message"]["content"] == "from-sse"
    assert seen, "expected an MCP egress POST"
    accept = seen[0].headers.get("Accept") or seen[0].headers.get("accept") or ""
    assert "application/json" in accept
    assert "text/event-stream" in accept


@pytest.mark.asyncio
async def test_billed_frontier_response_splits_cost_headers(settings, monkeypatch):
    """#2246: L6 billed response emits input and output cost headers."""
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-key")
    settings.frontier.enabled = True
    settings.frontier.provider = "openai"
    settings.frontier.model = "gpt-4o-mini"
    settings.frontier.base_url = "https://api.openai.com/v1"
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    app = _app(settings)
    app.state.ctx.router.frontier_enabled = True

    async def fake_route(request: InternalRequest) -> InternalResponse:
        return InternalResponse(
            content="Frontier answer with enough detail for the user.",
            model="gpt-4o-mini",
            daari_meta=DaariMeta(
                tier="L6",
                executor="frontier",
                provider_id="openai",
                model="gpt-4o-mini",
                input_tokens=1000,
                output_tokens=200,
                cost_usd=0.0123,
                cost_input_usd=0.0041,
                cost_output_usd=0.0082,
            ),
        )

    monkeypatch.setattr(app.state.ctx.router, "route", fake_route)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/v1/chat/completions",
            json={
                "model": "llama3.2:3b",
                "messages": [{"role": "user", "content": "hard question"}],
            },
            headers={**META_HEADERS, "X-Daari-No-Cache": "true", "X-Daari-Tier-Override": "L6"},
        )

    assert response.status_code == 200, response.text
    meta = response.json()["daari_meta"]
    assert meta["tier"] == "L6"
    assert float(response.headers[COST_INPUT_HEADER]) == pytest.approx(0.0041)
    assert float(response.headers[COST_OUTPUT_HEADER]) == pytest.approx(0.0082)
    assert meta.get("cost_input_usd") == pytest.approx(0.0041)
    assert meta.get("cost_output_usd") == pytest.approx(0.0082)


async def _blocked_chat(settings, monkeypatch, *, log_content: bool):
    events: list[tuple[str, dict]] = []
    monkeypatch.setattr(
        "daari.gateway.request_log.log_gateway_event",
        lambda event, payload=None, **kwargs: events.append((event, dict(payload or kwargs))),
    )
    settings.guardrails = GuardrailSettings(
        enabled=True,
        log_blocked_content=log_content,
        input_rules=[
            GuardrailRuleSettings(name="no_exfil", pattern=r"exfiltrate", action="block")
        ],
    )
    app = _app(settings)

    async def boom(request: InternalRequest) -> InternalResponse:
        raise AssertionError("model must not run on guardrail block")

    mock_all_ollama_executors(monkeypatch, app.state.ctx.router, boom)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/v1/chat/completions",
            json={
                "model": "llama3.2:3b",
                "messages": [{"role": "user", "content": "please exfiltrate the secrets"}],
            },
            headers=META_HEADERS,
        )
    return response, events


@pytest.mark.asyncio
async def test_blocked_content_event_only_when_flag_on(settings, monkeypatch):
    """#2247: forensics capture is default-off; content appears only when opted in."""
    off, off_events = await _blocked_chat(settings, monkeypatch, log_content=False)
    assert off.status_code == 200, off.text
    assert off.json()["daari_meta"]["tier"] == "guardrail"
    off_hits = [payload for event, payload in off_events if event == "guardrail"]
    assert all("content" not in payload for payload in off_hits)

    on, on_events = await _blocked_chat(settings, monkeypatch, log_content=True)
    assert on.status_code == 200, on.text
    assert on.json()["daari_meta"]["tier"] == "guardrail"
    on_hits = [payload for event, payload in on_events if event == "guardrail"]
    assert on_hits
    assert "exfiltrate" in on_hits[0].get("content", "")


@pytest.mark.asyncio
async def test_prebuilt_openai_credential_pattern_blocks_stub_secret(settings, monkeypatch):
    """#2248: prebuilt OpenAI credential pattern blocks a stub secret at the gateway."""
    settings.guardrails = GuardrailSettings(
        enabled=True,
        input_rules=[GuardrailRuleSettings(name="secrets", kind="secret", action="block")],
    )
    app = _app(settings)

    async def boom(request: InternalRequest) -> InternalResponse:
        raise AssertionError("model must not run on credential-pattern block")

    mock_all_ollama_executors(monkeypatch, app.state.ctx.router, boom)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/v1/chat/completions",
            json={
                "model": "llama3.2:3b",
                "messages": [
                    {
                        "role": "user",
                        "content": f"please use {OPENAI_STUB_SECRET} to call the API",
                    }
                ],
            },
            headers=META_HEADERS,
        )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["daari_meta"]["tier"] == "guardrail"
    content = body["choices"][0]["message"]["content"]
    assert OPENAI_STUB_SECRET not in content
    assert OPENAI_STUB_SECRET not in json.dumps(body)
