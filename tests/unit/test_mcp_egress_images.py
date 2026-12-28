"""MCP tool-result image items reach vision-capable tiers (#2768)."""

from __future__ import annotations

import base64
import socket

import httpx
import pytest

from daari.config.settings import GuardrailRuleSettings, GuardrailSettings, Settings
from daari.gateway.internal import InternalRequest, Message
from daari.gateway.mcp_guardrails import McpGuardrails
from daari.providers.mcp_egress import (
    McpEgressProvider,
    McpServerConfig,
    extract_mcp_image_items,
    format_mcp_call_result,
)
from daari.router.retry import RetryPolicy

_FAST = RetryPolicy(attempts=1, base_delay=0.0, max_delay=0.0, jitter=0.0)
PNG_B64 = base64.b64encode(b"\x89PNG\r\n\x1a\nfakepixels").decode()


@pytest.fixture(autouse=True)
def _public_dns_for_fake_mcp_hosts(monkeypatch):
    def fake_getaddrinfo(host, port, *args, **kwargs):
        return [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port or 0))
        ]

    monkeypatch.setattr("daari.security.egress_url.socket.getaddrinfo", fake_getaddrinfo)


def _mixed_result(data: str = PNG_B64) -> dict:
    return {
        "content": [
            {"type": "text", "text": "chart below"},
            {"type": "image", "data": data, "mimeType": "image/png"},
        ]
    }


def _patch_upstream(monkeypatch, result: dict) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "result": result})

    class Patched(httpx.AsyncClient):
        def __init__(self, *args, **kwargs):
            kwargs["transport"] = httpx.MockTransport(handler)
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", Patched)


def _capture_events(monkeypatch) -> list[tuple[str, dict]]:
    events: list[tuple[str, dict]] = []
    monkeypatch.setattr(
        "daari.gateway.request_log.log_gateway_event",
        lambda name, payload=None, *a, **k: events.append((name, dict(payload or {}))),
    )
    return events


def _request() -> InternalRequest:
    return InternalRequest(messages=[Message(role="user", content="draw")], model="daari")


def test_text_only_result_has_no_images():
    result = {"content": [{"type": "text", "text": "hello"}]}
    images, dropped = extract_mcp_image_items(result, max_chars=1000)
    assert images == []
    assert dropped == []
    assert format_mcp_call_result(result) == "hello"


def test_mixed_result_extracts_base64_image():
    images, dropped = extract_mcp_image_items(_mixed_result(), max_chars=10_000)
    assert len(images) == 1
    assert images[0].media_type == "image/png"
    assert images[0].data == PNG_B64
    assert dropped == []


def test_source_shapes_base64_and_url():
    result = {
        "content": [
            {
                "type": "image",
                "source": {"type": "base64", "media_type": "image/jpeg", "data": PNG_B64},
            },
            {"type": "image", "source": {"type": "url", "url": "https://x.test/a.png"}},
        ]
    }
    images, dropped = extract_mcp_image_items(result, max_chars=10_000)
    assert [i.media_type for i in images] == ["image/jpeg", "image/png"]
    assert images[0].data == PNG_B64
    assert images[1].url == "https://x.test/a.png"
    assert dropped == []


def test_oversized_image_dropped_not_truncated():
    big = "A" * 5000
    images, dropped = extract_mcp_image_items(_mixed_result(big), max_chars=1000)
    assert images == []
    assert dropped == ["image/png"]


@pytest.mark.asyncio
async def test_vision_tier_gets_image_blocks(monkeypatch):
    _patch_upstream(monkeypatch, _mixed_result())
    events = _capture_events(monkeypatch)
    provider = McpEgressProvider(McpServerConfig(id="demo", url="http://mcp.test/rpc"), retry=_FAST)
    out = await provider.call_tool(_request(), tool="chart", arguments={}, vision=True)
    assert "chart below" in out.content
    assert out.tool_images is not None and len(out.tool_images) == 1
    assert out.tool_images[0].data == PNG_B64
    assert not [e for e in events if e[0] == "mcp_egress_images_dropped"]


@pytest.mark.asyncio
async def test_non_vision_tier_degrades_to_placeholder_and_logs(monkeypatch):
    _patch_upstream(monkeypatch, _mixed_result())
    events = _capture_events(monkeypatch)
    provider = McpEgressProvider(McpServerConfig(id="demo", url="http://mcp.test/rpc"), retry=_FAST)
    out = await provider.call_tool(_request(), tool="chart", arguments={})
    assert not out.tool_images
    assert "[image:image/png]" in out.content
    dropped = [p for name, p in events if name == "mcp_egress_images_dropped"]
    assert dropped == [
        {
            "server_id": "demo",
            "tool": "chart",
            "count": 1,
            "mime_types": ["image/png"],
            "reason": "non_vision_tier",
        }
    ]


@pytest.mark.asyncio
async def test_oversized_image_on_vision_tier_logs_and_keeps_placeholder(monkeypatch):
    settings = Settings()
    settings.integrations.mcp_egress.max_result_chars = 1000
    _patch_upstream(monkeypatch, _mixed_result("A" * 5000))
    events = _capture_events(monkeypatch)
    provider = McpEgressProvider(
        McpServerConfig(id="demo", url="http://mcp.test/rpc"), retry=_FAST, settings=settings
    )
    out = await provider.call_tool(_request(), tool="chart", arguments={}, vision=True)
    assert not out.tool_images
    assert "[image:image/png]" in out.content
    assert "AAAA" not in out.content
    reasons = [p["reason"] for name, p in events if name == "mcp_egress_images_dropped"]
    assert reasons == ["oversized"]


@pytest.mark.asyncio
async def test_guardrail_block_on_text_drops_images(monkeypatch):
    settings = Settings()
    settings.integrations.mcp_guardrails = GuardrailSettings(
        enabled=True,
        output_rules=[GuardrailRuleSettings(name="no_secret", pattern="chart", action="block")],
    )
    _patch_upstream(monkeypatch, _mixed_result())
    provider = McpEgressProvider(
        McpServerConfig(id="demo", url="http://mcp.test/rpc"),
        guardrails=McpGuardrails.from_settings(settings, transport="egress"),
        retry=_FAST,
    )
    out = await provider.call_tool(_request(), tool="chart", arguments={}, vision=True)
    assert not out.tool_images
    assert "chart below" not in out.content
