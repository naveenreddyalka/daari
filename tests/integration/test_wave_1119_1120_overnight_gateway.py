"""Hermetic gateway fence for the 2026-11-19/20 overnight wave (#2388).

Pins frontier ASR billing vs local $0, ``allowed_tools`` on the Messages
facade and local chat, failed/cancelled ``previous_response_id`` rejection,
and Responses ``max_tool_calls`` declared via ``dropped_params``. Same
convention as other non-@integration modules under ``tests/integration/``.
"""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest
from httpx import ASGITransport, AsyncClient

from daari.gateway.cost_headers import COST_HEADER, DROPPED_PARAMS_HEADER
from daari.gateway.internal import DaariMeta, InternalRequest, InternalResponse
from daari.gateway.response_store import ResponseStore
from daari.router.router import AppContext
from daari.server.app import create_app
from tests.conftest import META_HEADERS, mock_all_ollama_executors

AUDIO = b"RIFF"
LOOKUP = {"type": "function", "function": {"name": "lookup", "parameters": {}}}
SEARCH = {"type": "function", "function": {"name": "search", "parameters": {}}}
ANTHROPIC_LOOKUP = {"name": "lookup", "input_schema": {"type": "object"}}
ANTHROPIC_SEARCH = {"name": "search", "input_schema": {"type": "object"}}


def _app(settings):
    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)
    return application


def _enable_spend(settings, tmp_path) -> None:
    settings.usage.spend.enabled = True
    settings.usage.spend.path = str(tmp_path / "spend.sqlite3")


def _spend_rows(app):
    ledger = app.state.ctx.router.spend_ledger
    return list(ledger.iter_rows(since="2000-01-01T00:00:00+00:00"))


def _patch_asr_upstream(monkeypatch, handler) -> None:
    from daari.gateway import transcriptions

    transcriptions._http = None
    real = httpx.AsyncClient

    class Patched(real):
        def __init__(self, *args, **kwargs):
            if kwargs.get("transport") is None:
                kwargs["transport"] = httpx.MockTransport(handler)
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", Patched)
    monkeypatch.setattr("daari.gateway.transcriptions.httpx.AsyncClient", Patched)


def _tool_names(tools) -> list[str]:
    names: list[str] = []
    for tool in tools or []:
        if not isinstance(tool, dict):
            continue
        function = tool.get("function")
        if isinstance(function, dict) and function.get("name"):
            names.append(str(function["name"]))
        elif tool.get("name"):
            names.append(str(tool["name"]))
    return names


def _nested_allowed(mode: str, names: list[str]) -> dict:
    return {
        "type": "allowed_tools",
        "allowed_tools": {
            "mode": mode,
            "tools": [{"type": "function", "function": {"name": n}} for n in names],
        },
    }


def _flat_allowed(mode: str, names: list[str]) -> dict:
    return {
        "type": "allowed_tools",
        "mode": mode,
        "tools": [{"type": "function", "function": {"name": n}} for n in names],
    }


def _store(settings) -> ResponseStore:
    path = Path(settings.trace.path).expanduser().parent / "responses.sqlite3"
    return ResponseStore(path)


def _capture_execute(app):
    async def execute(request: InternalRequest) -> InternalResponse:
        payload = app.state.ctx.router.ollama._payload(
            request, request.model or "llama3.2:3b", stream=False
        )
        execute.last_tools = _tool_names(payload.get("tools"))  # type: ignore[attr-defined]
        return InternalResponse(
            content="local answer with enough length to stand",
            model="llama3.2:3b",
            daari_meta=DaariMeta(
                tier="L3",
                executor="ollama",
                provider_id="ollama:l3",
                latency_ms=1,
            ),
        )

    return execute


async def _local_ok(request: InternalRequest) -> InternalResponse:
    return InternalResponse(
        content="local answer with enough length to stand",
        model="llama3.2:3b",
        daari_meta=DaariMeta(
            tier="L3",
            executor="ollama",
            provider_id="ollama:l3",
            latency_ms=1,
        ),
    )


@pytest.mark.asyncio
async def test_escalated_asr_bills_ledger_local_stays_zero(settings, tmp_path, monkeypatch):
    def frontier_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "text": "hello from asr",
                "usage": {"input_tokens": 500_000, "output_tokens": 50_000},
            },
        )

    _patch_asr_upstream(monkeypatch, frontier_handler)
    _enable_spend(settings, tmp_path)
    monkeypatch.setenv("DAARI_FRONTIER_API_KEY", "sk-frontier-test")
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    settings.frontier.enabled = True
    settings.frontier.base_url = "https://frontier.example/v1"
    settings.asr.base_url = ""
    settings.asr.frontier_fallback = True
    settings.asr.model = "gpt-4o-transcribe"
    app = _app(settings)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        frontier = await client.post(
            "/v1/audio/transcriptions",
            files={"file": ("note.wav", AUDIO, "audio/wav")},
            data={"model": "gpt-4o-transcribe", "response_format": "json"},
        )
    assert frontier.status_code == 200, frontier.text
    expected = (500_000 / 1_000_000) * 2.50 + (50_000 / 1_000_000) * 10.0
    assert float(frontier.headers[COST_HEADER]) == pytest.approx(expected)
    billed = [row for row in _spend_rows(app) if row["tier"] == "L6"]
    assert len(billed) == 1
    assert float(billed[0]["cost_usd"]) == pytest.approx(expected)
    assert float(billed[0]["cost_usd"]) > 0

    def local_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"text": "local"})

    _patch_asr_upstream(monkeypatch, local_handler)
    settings.asr.base_url = "http://asr.local/v1"
    settings.asr.frontier_fallback = False
    settings.asr.model = "ggml-base"
    local_app = _app(settings)
    async with AsyncClient(
        transport=ASGITransport(app=local_app), base_url="http://test"
    ) as client:
        local = await client.post(
            "/v1/audio/transcriptions",
            files={"file": ("note.wav", AUDIO, "audio/wav")},
            data={"model": "whisper-1", "response_format": "json"},
        )
    assert local.status_code == 200, local.text
    assert float(local.headers[COST_HEADER]) == 0.0
    local_rows = [row for row in _spend_rows(local_app) if row["tier"] == "asr"]
    assert len(local_rows) == 1
    assert float(local_rows[0]["cost_usd"]) == 0.0


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "choice",
    [_nested_allowed("auto", ["lookup"]), _flat_allowed("required", ["lookup"])],
)
async def test_allowed_tools_restricts_messages_and_local_chat(
    settings, monkeypatch, choice
):
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    app = _app(settings)
    execute = _capture_execute(app)
    mock_all_ollama_executors(monkeypatch, app.state.ctx.router, execute)
    headers = {**META_HEADERS, "X-Daari-Tools": "passthrough", "X-Daari-No-Cache": "true"}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        chat = await client.post(
            "/v1/chat/completions",
            headers=headers,
            json={
                "model": "llama3.2:3b",
                "messages": [{"role": "user", "content": "chat-allowed"}],
                "tools": [LOOKUP, SEARCH],
                "tool_choice": choice,
            },
        )
        chat_names = list(getattr(execute, "last_tools"))
        messages = await client.post(
            "/v1/messages",
            headers=headers,
            json={
                "model": "llama3.2:3b",
                "max_tokens": 16,
                "messages": [{"role": "user", "content": "messages-allowed"}],
                "tools": [ANTHROPIC_LOOKUP, ANTHROPIC_SEARCH],
                "tool_choice": choice,
            },
        )
        message_names = list(getattr(execute, "last_tools"))
    assert chat.status_code == 200, chat.text
    assert messages.status_code == 200, messages.text
    assert chat_names == ["lookup"]
    assert message_names == ["lookup"]


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["failed", "cancelled"])
async def test_previous_response_id_rejects_failed_or_cancelled_turn(settings, status):
    app = _app(settings)
    _store(settings).put(
        "resp_bad",
        {"id": "resp_bad", "object": "response", "status": status, "output": [], "model": "m"},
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
        )
    assert response.status_code == 400
    detail = response.json()["detail"]
    assert "resp_bad" in detail
    assert status in detail


@pytest.mark.asyncio
async def test_max_tool_calls_declared_in_dropped_params(settings, monkeypatch):
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    app = _app(settings)
    mock_all_ollama_executors(monkeypatch, app.state.ctx.router, _local_ok)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/v1/responses",
            headers={**META_HEADERS, "X-Daari-No-Cache": "true"},
            json={"model": "daari", "input": "hi", "max_tool_calls": 3},
        )
    assert response.status_code == 200, response.text
    dropped = response.headers.get(DROPPED_PARAMS_HEADER) or ""
    assert "max_tool_calls" in dropped.split(",")
