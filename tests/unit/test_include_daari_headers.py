"""Operator dial to omit X-Daari-* response headers (#2427)."""

from __future__ import annotations

from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient

from daari.config.settings import Settings
from daari.gateway.cost_headers import CACHE_HEADER, COST_HEADER, TIER_HEADER
from daari.gateway.internal import DaariMeta, InternalRequest, InternalResponse
from daari.router.router import AppContext
from daari.server.app import create_app
from daari.setup.doctor import _check_include_daari_headers, run_doctor
from tests.conftest import META_HEADERS, MOCK_MODEL_CONTENT, mock_all_ollama_executors

ROOT = Path(__file__).resolve().parents[2]
PAYLOAD = {"model": "llama3.2:3b", "messages": [{"role": "user", "content": "hello there"}]}


def _app(settings: Settings):
    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)
    return application


async def _fake_l3(_request: InternalRequest) -> InternalResponse:
    return InternalResponse(
        content=MOCK_MODEL_CONTENT,
        model="llama3.2:3b",
        daari_meta=DaariMeta(tier="L3", executor="ollama", provider_id="ollama", latency_ms=5),
    )


def _daari_response_headers(response) -> dict[str, str]:
    return {
        key: value
        for key, value in response.headers.items()
        if key.lower().startswith("x-daari-")
    }


def test_include_daari_headers_defaults_true():
    assert Settings().server.include_daari_headers is True


def test_config_documents_include_daari_headers():
    config = (ROOT / "docs/developer/reference/config.md").read_text(encoding="utf-8")
    assert "server.include_daari_headers" in config


def test_doctor_tip_absent_when_headers_included(settings):
    settings.server.include_daari_headers = True
    assert _check_include_daari_headers(settings) is None


def test_doctor_tip_when_headers_omitted(settings):
    settings.server.include_daari_headers = False
    tip = _check_include_daari_headers(settings)
    assert tip is not None
    assert tip.ok
    assert tip.optional
    assert tip.name == "include_daari_headers"
    assert "include_daari_headers" in tip.detail
    assert "cost" in tip.detail.lower() or "tier" in tip.detail.lower()


def test_run_doctor_includes_tip_when_omitted(settings):
    settings.server.include_daari_headers = False
    names = [item.name for item in run_doctor(settings, httpx_client=None)]
    assert "include_daari_headers" in names


@pytest.mark.asyncio
async def test_default_still_emits_cost_and_tier_headers(settings, monkeypatch):
    assert settings.server.include_daari_headers is True
    app = _app(settings)
    mock_all_ollama_executors(monkeypatch, app.state.ctx.router, _fake_l3)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post("/v1/chat/completions", json=PAYLOAD)
    assert response.status_code == 200
    assert response.headers[TIER_HEADER] == "L3"
    assert response.headers[CACHE_HEADER] == "miss"
    assert COST_HEADER in response.headers


@pytest.mark.asyncio
async def test_dial_off_strips_json_success_headers_keeps_body_meta(settings, monkeypatch):
    settings.server.include_daari_headers = False
    app = _app(settings)
    mock_all_ollama_executors(monkeypatch, app.state.ctx.router, _fake_l3)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/v1/chat/completions", json=PAYLOAD, headers=META_HEADERS
        )
    assert response.status_code == 200
    assert _daari_response_headers(response) == {}
    body = response.json()
    assert body["daari_meta"]["tier"] == "L3"
    assert "content-type" in {k.lower() for k in response.headers}


@pytest.mark.asyncio
async def test_dial_off_strips_sse_headers(settings, monkeypatch):
    settings.server.include_daari_headers = False
    app = _app(settings)

    async def fake_stream(_request: InternalRequest):
        yield {"message": {"content": MOCK_MODEL_CONTENT}, "done": False}
        yield {"message": {"content": ""}, "done": True}

    for attr in ("ollama", "ollama_l3", "ollama_l4", "ollama_l5"):
        executor = getattr(app.state.ctx.router, attr, None)
        if executor is not None:
            monkeypatch.setattr(executor, "stream", fake_stream)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post("/v1/chat/completions", json={**PAYLOAD, "stream": True})
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert _daari_response_headers(response) == {}
    assert "data: [DONE]" in response.text


@pytest.mark.asyncio
async def test_dial_off_strips_error_response_headers(settings):
    """4xx/5xx: any x-daari-* attached on the way out is removed."""
    settings.server.include_daari_headers = False
    settings.server.api_key = "master-key"
    app = _app(settings)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post("/v1/chat/completions", json=PAYLOAD)
    assert response.status_code == 401
    assert _daari_response_headers(response) == {}


def test_asgi_strip_removes_daari_headers_on_error_start():
    from daari.server.include_daari_headers import strip_daari_response_headers

    raw = [
        (b"content-type", b"application/json"),
        (b"x-daari-tier", b"L3"),
        (b"X-Daari-Warning", b"budget_warning"),
        (b"x-request-id", b"abc"),
    ]
    cleaned = strip_daari_response_headers(raw)
    names = {key.lower() for key, _ in cleaned}
    assert b"x-daari-tier" not in names
    assert b"x-daari-warning" not in names
    assert (b"content-type", b"application/json") in cleaned
    assert (b"x-request-id", b"abc") in cleaned
