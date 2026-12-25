"""Hermetic gateway fence for the 2026-11-22 afternoon wave (#2430).

Pins MCP egress ``secret://`` re-resolve near use, Gemini 4 Neon catalog
rates/capabilities, ``include_daari_headers: false`` stripping on JSON and
SSE, Priority × image-input billing, and image-door ``provider.zdr`` /
``data_collection`` forwarding. Same convention as other non-@integration
modules under ``tests/integration/``.
"""

from __future__ import annotations

import json
import socket

import httpx
import pytest
from httpx import ASGITransport, AsyncClient

from daari.config.settings import FrontierProviderConfig, Settings
from daari.gateway.cost_headers import COST_HEADER
from daari.gateway.internal import DaariMeta, InternalRequest, InternalResponse, Message
from daari.pricing import resolve_price
from daari.providers.mcp_egress import McpEgressProvider, McpServerConfig
from daari.router.router import AppContext
from daari.security import secret_refs
from daari.security.secret_refs import (
    RefreshableSecret,
    clear_registered_secrets,
    resolve_secret_ref,
    set_static_refresh_ttl,
)
from daari.server.app import create_app
from tests.conftest import META_HEADERS, MOCK_MODEL_CONTENT, mock_all_ollama_executors

TOKEN_URL = "https://idp.example.com/oauth/token"
CLIENT_SECRET = "s3cr3t-client-value"
MCP_HOST = "mcp.test"
PAYLOAD = {
    "model": "llama3.2:3b",
    "messages": [{"role": "user", "content": "hello there"}],
}
IMAGE_USAGE = {
    "created": 1_700_000_000,
    "data": [{"url": "https://cdn.example/generated.png"}],
    "usage": {
        "input_tokens": 1_000,
        "output_tokens": 2_000,
        "input_tokens_details": {"text_tokens": 400, "image_tokens": 600},
    },
}


def _app(settings: Settings):
    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)
    return application


def _daari_headers(response) -> dict[str, str]:
    return {
        key: value
        for key, value in response.headers.items()
        if key.lower().startswith("x-daari-")
    }


async def _fake_l3(_request: InternalRequest) -> InternalResponse:
    return InternalResponse(
        content=MOCK_MODEL_CONTENT,
        model="llama3.2:3b",
        daari_meta=DaariMeta(
            tier="L3", executor="ollama", provider_id="ollama", latency_ms=5
        ),
    )


@pytest.fixture(autouse=True)
def _fresh_secrets():
    clear_registered_secrets()
    set_static_refresh_ttl(300.0)
    yield
    clear_registered_secrets()
    set_static_refresh_ttl(300.0)


@pytest.fixture(autouse=True)
def _public_dns_for_fake_mcp_hosts(monkeypatch):
    def fake_getaddrinfo(host, port, *args, **kwargs):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port or 0))]

    monkeypatch.setattr("daari.security.egress_url.socket.getaddrinfo", fake_getaddrinfo)


class FakeClock:
    def __init__(self, start: float = 1_000_000.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class TokenServer:
    def __init__(self) -> None:
        self.issued = 0

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.issued += 1
        return httpx.Response(
            200,
            json={
                "access_token": f"tok-{self.issued}",
                "token_type": "Bearer",
                "expires_in": 300,
            },
        )

    @property
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handler)


def _mcp_ok(request: httpx.Request) -> httpx.Response:
    body = json.loads(request.content.decode())
    if body.get("method") == "tools/list":
        return httpx.Response(
            200,
            json={"jsonrpc": "2.0", "id": 1, "result": {"tools": [{"name": "ping"}]}},
        )
    return httpx.Response(
        200,
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "result": {"content": [{"type": "text", "text": "ok"}]},
        },
    )


def _patch_httpx(monkeypatch, handler) -> None:
    class Patched(httpx.AsyncClient):
        def __init__(self, *args, **kwargs):
            kwargs["transport"] = httpx.MockTransport(handler)
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", Patched)


def _patch_images_upstream(monkeypatch, handler) -> None:
    from daari.gateway import images

    images._http = None
    real = httpx.AsyncClient

    class Patched(real):
        def __init__(self, *args, **kwargs):
            if kwargs.get("transport") is None:
                kwargs["transport"] = httpx.MockTransport(handler)
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", Patched)
    monkeypatch.setattr("daari.gateway.images.httpx.AsyncClient", Patched)


@pytest.mark.asyncio
async def test_mcp_egress_reresolves_oauth_secret_near_use(monkeypatch, tmp_path):
    """#2281: after expiry the hop sends the reminted Bearer, not the boot token."""
    env = tmp_path / "idp.env"
    env.write_text(f"IDP_SECRET={CLIENT_SECRET}\n", encoding="utf-8")
    secret_env = f"secret://env-file/{env}#IDP_SECRET"
    token_server = TokenServer()
    clock = FakeClock()
    monkeypatch.setattr(secret_refs, "_default_transport", token_server.transport)
    monkeypatch.setattr(secret_refs, "_now", clock)

    ref = (
        f"secret://oauth/{TOKEN_URL}"
        f"?client_id=daari-svc&client_secret={secret_env}"
    )
    boot = resolve_secret_ref(ref)
    assert boot == "tok-1" and isinstance(boot, RefreshableSecret)

    mcp_seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "idp.example.com":
            return token_server.handler(request)
        mcp_seen.append(request)
        return _mcp_ok(request)

    _patch_httpx(monkeypatch, handler)
    provider = McpEgressProvider(
        McpServerConfig(
            id="demo",
            url=f"http://{MCP_HOST}/rpc",
            token=boot,
            triggers=["@mcp:demo"],
        )
    )
    req = InternalRequest(
        messages=[Message(role="user", content="@mcp:demo ping")],
        model="daari",
    )
    first = await provider.execute(req)
    assert first.daari_meta.warning is None, "MCP OAuth hop failed on boot token"
    assert mcp_seen[0].headers["Authorization"] == "Bearer tok-1"

    clock.advance(250)
    second = await provider.execute(req)
    assert second.daari_meta.warning is None, "MCP OAuth remint hop failed"
    assert mcp_seen[1].headers["Authorization"] == "Bearer tok-2", (
        "MCP egress sent a stale secret:// Bearer after rotation"
    )


@pytest.mark.asyncio
async def test_mcp_egress_reresolves_rotated_env_file_secret(monkeypatch, tmp_path):
    """#2281: env-file rotation must not leave a stale MCP Bearer on the hop."""
    env = tmp_path / "mcp.env"
    env.write_text("MCP_TOKEN=boot-secret\n", encoding="utf-8")
    held = resolve_secret_ref(f"secret://env-file/{env}#MCP_TOKEN")
    assert held == "boot-secret" and isinstance(held, RefreshableSecret)

    mcp_seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        mcp_seen.append(request)
        return _mcp_ok(request)

    _patch_httpx(monkeypatch, handler)
    provider = McpEgressProvider(
        McpServerConfig(
            id="demo",
            url=f"http://{MCP_HOST}/rpc",
            token=held,
            triggers=["@mcp:demo"],
        )
    )
    req = InternalRequest(
        messages=[Message(role="user", content="@mcp:demo ping")],
        model="daari",
    )
    first = await provider.execute(req)
    assert first.daari_meta.warning is None, "MCP env-file hop failed on boot secret"
    assert mcp_seen[0].headers["Authorization"] == "Bearer boot-secret"

    env.write_text("MCP_TOKEN=rotated-secret\n", encoding="utf-8")
    second = await provider.execute(req)
    assert second.daari_meta.warning is None, "MCP env-file hop failed after rotation"
    assert mcp_seen[1].headers["Authorization"] == "Bearer rotated-secret", (
        "MCP egress sent a stale env-file secret after rotation"
    )


@pytest.mark.asyncio
async def test_neon_catalog_pin_on_models_and_pricing(settings, monkeypatch):
    """#2426: gemini-4-neon lists with multimodal caps and $3/$15 list rates."""
    settings.frontier.enabled = True
    settings.frontier.providers = [
        FrontierProviderConfig(id="openai", model="gemini-4-neon"),
    ]
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    price = resolve_price(
        "models/gemini-4-neon", settings.pricing, fallback_per_1k=0.002
    )
    assert price.is_fallback is False, "Neon catalog row missing"
    assert price.input_per_1m == pytest.approx(3.00)
    assert price.output_per_1m == pytest.approx(15.00)
    assert price.cached_input_per_1m == pytest.approx(0.15)

    application = _app(settings)
    async with AsyncClient(
        transport=ASGITransport(app=application), base_url="http://test"
    ) as client:
        response = await client.get("/v1/models", headers=META_HEADERS)
    assert response.status_code == 200, response.text
    cards = {item["id"]: item for item in response.json()["data"]}
    assert "gemini-4-neon" in cards, "Neon missing from /v1/models"
    caps = set(cards["gemini-4-neon"].get("capabilities") or [])
    assert {"tools", "json", "vision", "audio", "long_context"} <= caps


@pytest.mark.asyncio
async def test_include_daari_headers_false_strips_json_and_sse(settings, monkeypatch):
    """#2427: include_daari_headers false strips x-daari-* on JSON and SSE."""
    settings.server.include_daari_headers = False
    app = _app(settings)
    mock_all_ollama_executors(monkeypatch, app.state.ctx.router, _fake_l3)

    async def fake_stream(_request: InternalRequest):
        yield {"message": {"content": MOCK_MODEL_CONTENT}, "done": False}
        yield {"message": {"content": ""}, "done": True}

    for attr in ("ollama", "ollama_l3", "ollama_l4", "ollama_l5"):
        executor = getattr(app.state.ctx.router, attr, None)
        if executor is not None:
            monkeypatch.setattr(executor, "stream", fake_stream)

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        json_response = await client.post(
            "/v1/chat/completions", json=PAYLOAD, headers=META_HEADERS
        )
        sse_response = await client.post(
            "/v1/chat/completions", json={**PAYLOAD, "stream": True}
        )
    assert json_response.status_code == 200, json_response.text
    assert _daari_headers(json_response) == {}, "JSON path still emitted x-daari-*"
    assert json_response.json()["daari_meta"]["tier"] == "L3"
    assert sse_response.status_code == 200, sse_response.text
    assert sse_response.headers["content-type"].startswith("text/event-stream")
    assert _daari_headers(sse_response) == {}, "SSE path still emitted x-daari-*"
    assert "data: [DONE]" in sse_response.text


@pytest.mark.asyncio
async def test_priority_image_input_costs_more_than_standard(
    settings, monkeypatch
):
    """#2428: Priority × image-input bills higher than standard on the image door."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=IMAGE_USAGE)

    _patch_images_upstream(monkeypatch, handler)
    settings.frontier.enabled = True
    settings.frontier.providers = [
        FrontierProviderConfig(
            id="openai",
            base_url="https://api.openai.com/v1",
            model="gpt-image-2.6-flare",
            keys=["sk-test"],
        )
    ]
    app = _app(settings)
    model = "gpt-image-2.6-flare"
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        standard = await client.post(
            "/v1/images/generations",
            json={"prompt": "a cube", "model": model, "n": 1},
        )
        priority = await client.post(
            "/v1/images/generations",
            json={
                "prompt": "a cube",
                "model": model,
                "n": 1,
                "service_tier": "priority",
            },
        )
    assert standard.status_code == 200, standard.text
    assert priority.status_code == 200, priority.text
    standard_cost = float(standard.headers[COST_HEADER])
    priority_cost = float(priority.headers[COST_HEADER])
    assert standard_cost > 0, "standard image hop booked $0"
    assert priority_cost == pytest.approx(standard_cost * 2.0), (
        "Priority image-input billing did not apply the 2× multiplier"
    )
    assert priority_cost > standard_cost


@pytest.mark.asyncio
async def test_image_door_forwards_provider_zdr_and_data_collection(
    settings, monkeypatch
):
    """#2429: /v1/images/generations forwards provider.zdr / data_collection."""
    seen: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content.decode()))
        return httpx.Response(200, json=IMAGE_USAGE)

    _patch_images_upstream(monkeypatch, handler)
    settings.frontier.enabled = True
    settings.frontier.providers = [
        FrontierProviderConfig(
            id="openrouter",
            base_url="https://openrouter.ai/api/v1",
            model="openai/dall-e-3",
            keys=["sk-or-test"],
            zdr=True,
        )
    ]
    app = _app(settings)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.post(
            "/v1/images/generations",
            json={
                "prompt": "a red cube",
                "model": "openai/dall-e-3",
                "provider": {"zdr": True, "data_collection": "deny"},
            },
        )
    assert response.status_code == 200, response.text
    assert len(seen) == 1, "image door did not call the OpenRouter hop"
    assert seen[0]["provider"] == {"zdr": True, "data_collection": "deny"}, (
        "image door did not forward provider.zdr / data_collection"
    )
