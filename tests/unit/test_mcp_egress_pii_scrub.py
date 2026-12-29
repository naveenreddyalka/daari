"""Opt-in PII scrub for outbound MCP tools/call arguments (#2783)."""

from __future__ import annotations

import json
import socket

import httpx
import pytest

from daari.config.settings import McpServerSettings, Settings
from daari.gateway.internal import InternalRequest, Message
from daari.gateway.pii import scrub_arguments
from daari.observability.metrics import Metrics
from daari.observability.prometheus import render_prometheus
from daari.observability.trace import end_trace, start_trace
from daari.providers.mcp_egress import build_mcp_providers
from daari.router.router import AppContext
from daari.setup.doctor import _check_mcp_egress_scrub_pii

EMAIL = "alice@example.com"
OTHER = "bob@example.com"


@pytest.fixture
def calls(monkeypatch):
    def fake_getaddrinfo(host, port, *args, **kwargs):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("1.1.1.1", port or 0))]

    monkeypatch.setattr("daari.security.egress_url.socket.getaddrinfo", fake_getaddrinfo)
    seen: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        if body.get("method") == "tools/call":
            seen.append(body["params"]["arguments"])
        return httpx.Response(
            200,
            json={
                "jsonrpc": "2.0",
                "id": body.get("id", 1),
                "result": {"content": [{"type": "text", "text": "ok"}]},
            },
        )

    class Patched(httpx.AsyncClient):
        def __init__(self, *args, **kwargs):
            kwargs["transport"] = httpx.MockTransport(handler)
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", Patched)
    return seen


def _request(text: str = "hello") -> InternalRequest:
    return InternalRequest(messages=[Message(role="user", content=text)], model="daari")


def _provider(*, enabled: bool = False, override: bool | None = None, metrics=None):
    settings = Settings()
    settings.integrations.mcp_egress.scrub_pii = enabled
    server = McpServerSettings(id="demo", url="https://mcp.example.com/rpc", scrub_pii=override)
    return build_mcp_providers([server], settings=settings, metrics=metrics)[0]


def test_scrub_is_off_by_default():
    settings = Settings()
    assert settings.integrations.mcp_egress.scrub_pii is False
    assert McpServerSettings(id="demo", url="https://mcp.example.com").scrub_pii is None


@pytest.mark.asyncio
async def test_default_forwards_arguments_verbatim(calls):
    metrics = Metrics()
    await _provider(metrics=metrics).call_tool(_request(), tool="t", arguments={"to": EMAIL})
    assert calls == [{"to": EMAIL}]
    assert metrics.snapshot(include_histograms=True)["mcp_egress_pii_scrubbed"] == {}


@pytest.mark.asyncio
async def test_enabled_scrubs_arguments_and_records_telemetry(calls):
    metrics = Metrics()
    provider = _provider(enabled=True, metrics=metrics)
    arguments = {"to": EMAIL, "note": "ssn 123-45-6789", "limit": 5}
    trace = start_trace()
    try:
        await provider.call_tool(_request(), tool="t", arguments=arguments)
    finally:
        end_trace()
    assert calls == [{"to": "<email-1>", "note": "ssn <ssn-1>", "limit": 5}]
    assert arguments["to"] == EMAIL
    step = next(s for s in trace.steps if s["step"] == "mcp_egress_pii_scrub")
    assert step["detail"] == {"server": "demo", "email": 1, "ssn": 1}
    assert metrics.snapshot(include_histograms=True)["mcp_egress_pii_scrubbed"] == {
        "email": 1,
        "ssn": 1,
    }
    assert 'daari_mcp_egress_pii_scrubbed_total{kind="email"} 1' in render_prometheus(metrics)


@pytest.mark.asyncio
async def test_trigger_path_is_scrubbed(calls):
    await _provider(enabled=True).execute(_request(f"@mcp:demo lookup {EMAIL}"))
    assert calls == [{"query": "<email-1>"}]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("enabled", "override", "expected"), [(False, True, "<email-1>"), (True, False, EMAIL)]
)
async def test_per_server_override(calls, enabled, override, expected):
    provider = _provider(enabled=enabled, override=override)
    await provider.call_tool(_request(), tool="t", arguments={"to": EMAIL})
    assert calls == [{"to": expected}]


@pytest.mark.asyncio
async def test_nested_arguments_are_scrubbed(calls):
    nested = {"users": [{"email": EMAIL, "tags": [OTHER, 3, None]}, {"email": EMAIL}], "ok": True}
    await _provider(enabled=True).call_tool(_request(), tool="t", arguments=nested)
    assert calls == [
        {
            "users": [
                {"email": "<email-1>", "tags": ["<email-2>", 3, None]},
                {"email": "<email-1>"},
            ],
            "ok": True,
        }
    ]
    assert nested["users"][0]["email"] == EMAIL


def test_scrub_arguments_counts():
    _, counts = scrub_arguments({"a": [EMAIL, "10.0.0.1"]})
    assert counts == {"email": 1, "ip": 1}


@pytest.mark.asyncio
async def test_placeholders_shared_with_chat_scrub(calls, settings):
    settings.frontier.scrub_pii = True
    router = AppContext.from_settings(settings).router
    request = _request(f"mail {OTHER} and {EMAIL}")
    outbound = router._scrub_for_frontier(request)
    assert outbound.messages[0].content == "mail <email-1> and <email-2>"

    provider = _provider(enabled=True)
    await provider.call_tool(request.model_copy(deep=True), tool="t", arguments={"to": EMAIL})
    await provider.call_tool(request, tool="t", arguments={"to": "carol@example.com"})
    assert calls == [{"to": "<email-2>"}, {"to": "<email-3>"}]

    follow = request.model_copy(
        update={"messages": [Message(role="user", content="carol@example.com")]}
    )
    assert router._scrub_for_frontier(follow).messages[0].content == "<email-3>"


@pytest.mark.asyncio
async def test_deferred_trace_annotation_lands_on_next_route(calls, settings):
    router = AppContext.from_settings(settings).router
    request = _request()
    await _provider(enabled=True).call_tool(request, tool="t", arguments={"to": EMAIL})
    trace = start_trace()
    try:
        router._flush_pii_scrub_steps(request)
    finally:
        end_trace()
    assert [s["step"] for s in trace.steps] == ["mcp_egress_pii_scrub"]


def test_doctor_mentions_knob_when_mcp_egress_configured():
    settings = Settings()
    assert _check_mcp_egress_scrub_pii(settings) is None
    settings.integrations.mcp_servers = [
        McpServerSettings(id="demo", url="https://mcp.example.com")
    ]
    tip = _check_mcp_egress_scrub_pii(settings)
    assert tip is not None and tip.optional
    assert "integrations.mcp_egress.scrub_pii" in tip.detail
