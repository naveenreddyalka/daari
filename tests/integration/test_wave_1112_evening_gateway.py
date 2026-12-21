"""Hermetic gateway fence for the 2026-11-12 evening wave (#2259).

Pins Responses `previous_response_id` rejection of failed store rows,
honest `max_tool_calls` listing in dropped_params, and Anthropic facade
acceptance of `metadata.user_id=cma-server`. Same convention as other
non-@integration modules under ``tests/integration/``.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient

from daari.gateway.cost_headers import DROPPED_PARAMS_HEADER
from daari.gateway.internal import DaariMeta, InternalRequest, InternalResponse
from daari.gateway.response_store import ResponseStore
from daari.router.router import AppContext
from daari.server.app import create_app
from tests.conftest import META_HEADERS, MOCK_MODEL_CONTENT, mock_all_ollama_executors


def _app(settings):
    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)
    return application


def _store(settings) -> ResponseStore:
    path = Path(settings.trace.path).expanduser().parent / "responses.sqlite3"
    return ResponseStore(path)


async def _fake_local(_request: InternalRequest) -> InternalResponse:
    return InternalResponse(
        content=MOCK_MODEL_CONTENT,
        model="llama3.2:3b",
        daari_meta=DaariMeta(
            tier="L3",
            executor="ollama",
            provider_id="ollama:l3",
            latency_ms=1,
        ),
    )


@pytest.mark.asyncio
async def test_previous_response_id_rejects_failed_store_row(settings, monkeypatch):
    """#2255: chaining previous_response_id from a failed store row returns 400."""
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    app = _app(settings)
    mock_all_ollama_executors(monkeypatch, app.state.ctx.router, _fake_local)
    _store(settings).put(
        "resp_bad",
        {"id": "resp_bad", "object": "response", "status": "failed", "output": [], "model": "m"},
        conversation=[
            {"role": "user", "content": "poison turn"},
            {"role": "assistant", "content": "half"},
        ],
        stored=True,
    )
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/v1/responses",
            json={"model": "daari", "input": "retry", "previous_response_id": "resp_bad"},
            headers=META_HEADERS,
        )

    assert response.status_code == 400, response.text
    detail = response.json()["detail"]
    assert "resp_bad" in detail
    assert "failed" in detail


@pytest.mark.asyncio
async def test_responses_max_tool_calls_listed_in_dropped_params(settings, monkeypatch):
    """#2256: max_tool_calls is never silent — listed in dropped_params on local hops."""
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    settings.routing.max_tier_for_chat = "L3"
    app = _app(settings)
    mock_all_ollama_executors(monkeypatch, app.state.ctx.router, _fake_local)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/v1/responses",
            json={"model": "daari", "input": "call a tool", "max_tool_calls": 3},
            headers={**META_HEADERS, "X-Daari-No-Cache": "true"},
        )

    assert response.status_code == 200, response.text
    dropped = response.json().get("daari_meta", {}).get("dropped_params") or []
    header = response.headers.get(DROPPED_PARAMS_HEADER, "")
    assert "max_tool_calls" in dropped or "max_tool_calls" in header.split(",")


@pytest.mark.asyncio
async def test_anthropic_facade_accepts_cma_server_user_id(settings, monkeypatch):
    """#2257: POST /v1/messages with metadata.user_id=cma-server succeeds."""
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    app = _app(settings)
    seen: list[InternalRequest] = []

    async def capture(request: InternalRequest) -> InternalResponse:
        seen.append(request)
        return await _fake_local(request)

    mock_all_ollama_executors(monkeypatch, app.state.ctx.router, capture)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/v1/messages",
            json={
                "model": "daari",
                "max_tokens": 16,
                "messages": [{"role": "user", "content": "hi"}],
                "metadata": {"user_id": "cma-server"},
            },
            headers={
                "anthropic-version": "2023-06-01",
                "x-api-key": "daari-local",
                "anthropic-managed-agents-session-id": "sess-cma",
                "X-Daari-Meta": "true",
            },
        )

    assert response.status_code == 200, response.text
    assert seen
    assert seen[0].meta.user == "cma-server"
