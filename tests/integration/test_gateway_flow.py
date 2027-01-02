"""Gateway + router + cache integration (mocked Ollama)."""

from __future__ import annotations

import asyncio
import json
import sqlite3

import pytest
from httpx import ASGITransport, AsyncClient

from daari.gateway.internal import DaariMeta, InternalRequest, InternalResponse, Message
from daari.gateway.streaming import SSE_KEEPALIVE_FRAME
from daari.policy.engine import PolicyResult
from daari.router.router import AppContext
from daari.server.app import create_app
from daari.tools.shell import ShellResult
from tests.conftest import META_HEADERS, MOCK_MODEL_CONTENT, mock_all_ollama_executors


KEEPALIVE_INTERVAL = 0.01
KEEPALIVE_DELAY = 0.05


@pytest.fixture
def keepalive_settings(settings):
    settings.server.sse_keepalive_seconds = KEEPALIVE_INTERVAL
    return settings


@pytest.fixture
def keepalive_app(keepalive_settings):
    application = create_app(keepalive_settings)
    application.state.ctx = AppContext.from_settings(keepalive_settings)
    return application


@pytest.fixture
def app(settings):
    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)
    return application


@pytest.mark.asyncio
async def test_full_stack_l0_after_l3(app, monkeypatch):
    async def fake_execute(request: InternalRequest) -> InternalResponse:
        return InternalResponse(
            content="from-ollama",
            model="llama3.2:3b",
            daari_meta=DaariMeta(
                tier="L3",
                executor="ollama",
                provider_id="ollama",
                latency_ms=50,
            ),
        )

    monkeypatch.setattr(app.state.ctx.router.ollama, "execute", fake_execute)
    payload = {
        "model": "llama3.2:3b",
        "messages": [{"role": "user", "content": "integration smoke"}],
    }

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        first = await client.post("/v1/chat/completions", json=payload, headers=META_HEADERS)
        second = await client.post("/v1/chat/completions", json=payload, headers=META_HEADERS)
        stats = await client.get("/v1/daari/stats")

    assert first.status_code == 200
    assert first.json()["daari_meta"]["tier"] == "L3"
    assert second.json()["daari_meta"]["tier"] == "L0"
    body = stats.json()
    assert body["total_requests"] == 2
    assert body["virtual_keys"] == {
        "active": 0,
        "expired": 0,
        "expiring_soon": 0,
        "revoked": 0,
    }


@pytest.mark.asyncio
async def test_openai_array_content_accepted(app, monkeypatch):
    async def fake_execute(request: InternalRequest) -> InternalResponse:
        return InternalResponse(
            content="4",
            model="llama3.2:3b",
            daari_meta=DaariMeta(
                tier="L3",
                executor="ollama",
                provider_id="ollama",
                latency_ms=1,
            ),
        )

    monkeypatch.setattr(app.state.ctx.router.ollama, "execute", fake_execute)
    payload = {
        "model": "daari",
        "stream": True,
        "messages": [
            {"role": "system", "content": "You are helpful."},
            {"role": "user", "content": [{"type": "text", "text": "What is 2 plus 2?"}]},
        ],
        "max_tokens": 100,
    }

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post("/v1/chat/completions", json=payload)

    assert response.status_code == 200
    assert "data:" in response.text


@pytest.mark.asyncio
async def test_no_cache_header_skips_l0(app, monkeypatch):
    call_count = 0

    async def fake_execute(request: InternalRequest) -> InternalResponse:
        nonlocal call_count
        call_count += 1
        return InternalResponse(
            content=f"hit-{call_count} with enough length",
            model="llama3.2:3b",
            daari_meta=DaariMeta(
                tier="L3",
                executor="ollama",
                provider_id="ollama",
                latency_ms=1,
            ),
        )

    mock_all_ollama_executors(monkeypatch, app.state.ctx.router, fake_execute)
    payload = {
        "model": "llama3.2:3b",
        "messages": [{"role": "user", "content": "no cache please"}],
    }
    headers = {"X-Daari-No-Cache": "true", **META_HEADERS}

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        first = await client.post("/v1/chat/completions", json=payload, headers=headers)
        second = await client.post("/v1/chat/completions", json=payload, headers=headers)

    assert first.json()["daari_meta"]["tier"] == "L3"
    assert second.json()["daari_meta"]["tier"] == "L3"
    assert call_count == 2


@pytest.mark.asyncio
async def test_cursor_tools_stripped_returns_text(app, monkeypatch):
    async def fake_stream(request: InternalRequest):
        assert request.tools is None
        yield {"message": {"content": "4"}}
        yield {"done": True}

    monkeypatch.setattr(app.state.ctx.router.ollama, "stream", fake_stream)
    tools = [
        {
            "type": "function",
            "function": {
                "name": f"tool_{index}",
                "description": "demo",
                "parameters": {"type": "object", "properties": {}},
            },
        }
        for index in range(18)
    ]

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/v1/chat/completions",
            json={
                "model": "daari",
                "stream": True,
                "stream_options": {"include_usage": True},
                "messages": [
                    {"role": "system", "content": "You are a coding assistant with tools."},
                    {"role": "user", "content": [{"type": "text", "text": "What is 2 plus 2?"}]},
                    {"role": "user", "content": [{"type": "text", "text": "What is 2 plus 2?"}]},
                ],
                "tools": tools,
            },
        )

    assert response.status_code == 200
    assert "4" in response.text


@pytest.mark.asyncio
async def test_no_tools_hint_leads_and_neutralizes_tool_prompt(app, monkeypatch):
    """Issue #1: stripped-tools requests must lead with an explicit no-tools system message."""
    from daari.gateway.openai import NO_TOOLS_HINT

    seen_requests: list[InternalRequest] = []

    async def fake_stream(request: InternalRequest):
        seen_requests.append(request)
        yield {"message": {"content": "plain text answer"}}
        yield {"done": True}

    monkeypatch.setattr(app.state.ctx.router.ollama, "stream", fake_stream)
    tools = [
        {
            "type": "function",
            "function": {
                "name": f"tool_{index}",
                "description": "demo",
                "parameters": {"type": "object", "properties": {}},
            },
        }
        for index in range(18)
    ]
    # Multi-turn Cursor-style payload whose system prompt advertises tools.
    body = {
        "model": "daari",
        "stream": True,
        "messages": [
            {
                "role": "system",
                "content": "You are a coding agent. Use the read_file and shell tools when needed.",
            },
            {"role": "user", "content": [{"type": "text", "text": "what is two plus two?"}]},
            {"role": "assistant", "content": "Four."},
            {"role": "user", "content": [{"type": "text", "text": "yes go ahead"}]},
        ],
        "tools": tools,
    }

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        first = await client.post("/v1/chat/completions", json=body)
        second = await client.post("/v1/chat/completions", json=body)

    assert first.status_code == 200 and second.status_code == 200
    for request in seen_requests:
        assert request.tools is None
        # The hint must be the FIRST system instruction the model sees.
        assert request.messages[0].role == "system"
        assert NO_TOOLS_HINT in (request.messages[0].content or "")
        assert "NO tools available" in request.messages[0].content
        # Idempotent: exactly one message carries the hint even on repeat requests.
        hint_count = sum(1 for m in request.messages if NO_TOOLS_HINT in (m.content or ""))
        assert hint_count == 1
        # Original client system prompt is preserved after the hint.
        assert any("read_file" in (m.content or "") for m in request.messages if m.role == "system")


def _demo_tools(count: int = 1) -> list[dict]:
    return [
        {
            "type": "function",
            "function": {
                "name": f"read_file_{index}" if count > 1 else "read_file",
                "description": "demo",
                "parameters": {"type": "object", "properties": {}},
            },
        }
        for index in range(count)
    ]


def _agent_history_messages() -> list[dict]:
    return [
        {"role": "system", "content": "You are a coding agent with tools."},
        {"role": "user", "content": "read a.py"},
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {
                    "id": "call_abc123",
                    "type": "function",
                    "function": {"name": "read_file", "arguments": '{"path": "a.py"}'},
                }
            ],
        },
        {"role": "tool", "content": "print('hello')"},
    ]


@pytest.mark.asyncio
async def test_agent_flow_with_tool_history_passes_tools_through(app, monkeypatch):
    """Issue #2: tool history means agent mode — tools reach the executor untouched."""
    from daari.gateway.openai import NO_TOOLS_HINT

    seen: list[InternalRequest] = []

    async def fake_stream(request: InternalRequest):
        seen.append(request)
        yield {"message": {"content": "the file prints hello"}}
        yield {"done": True}

    monkeypatch.setattr(app.state.ctx.router.ollama, "stream", fake_stream)
    tools = _demo_tools()
    body = {
        "model": "daari",
        "stream": True,
        "messages": _agent_history_messages(),
        "tools": tools,
    }

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post("/v1/chat/completions", json=body)

    assert response.status_code == 200
    request = seen[0]
    assert request.tools == tools
    assert all(NO_TOOLS_HINT not in (m.content or "") for m in request.messages)
    assert any(m.role == "tool" for m in request.messages)
    assert any(m.tool_calls for m in request.messages)


@pytest.mark.asyncio
async def test_tools_header_passthrough_overrides_fresh_request(app, monkeypatch):
    """Issue #2: X-Daari-Tools: passthrough forces agent mode without tool history."""
    seen: list[InternalRequest] = []

    async def fake_stream(request: InternalRequest):
        seen.append(request)
        yield {"message": {"content": "ok"}}
        yield {"done": True}

    monkeypatch.setattr(app.state.ctx.router.ollama, "stream", fake_stream)
    tools = _demo_tools()
    body = {
        "model": "daari",
        "stream": True,
        "messages": [
            {"role": "system", "content": "Agent."},
            {"role": "user", "content": "read a.py"},
        ],
        "tools": tools,
    }

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/v1/chat/completions", json=body, headers={"X-Daari-Tools": "passthrough"}
        )

    assert response.status_code == 200
    assert seen[0].tools == tools


@pytest.mark.asyncio
async def test_tools_header_strip_overrides_agent_history(app, monkeypatch):
    """Issue #2: X-Daari-Tools: strip forces Ask mode even with tool history."""
    from daari.gateway.openai import NO_TOOLS_HINT

    seen: list[InternalRequest] = []

    async def fake_stream(request: InternalRequest):
        seen.append(request)
        yield {"message": {"content": "plain text"}}
        yield {"done": True}

    monkeypatch.setattr(app.state.ctx.router.ollama, "stream", fake_stream)
    body = {
        "model": "daari",
        "stream": True,
        "messages": _agent_history_messages(),
        "tools": _demo_tools(),
    }

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/v1/chat/completions", json=body, headers={"X-Daari-Tools": "strip"}
        )

    assert response.status_code == 200
    request = seen[0]
    assert request.tools is None
    assert NO_TOOLS_HINT in (request.messages[0].content or "")
    # Tool protocol fields sanitized away for the local model.
    assert all(not m.tool_calls for m in request.messages)
    assert all(m.role != "tool" for m in request.messages)


@pytest.mark.asyncio
async def test_stream_emits_openai_tool_call_deltas(app, monkeypatch):
    """Issue #2: agent-mode streams emit OpenAI tool_calls deltas, not JSON text dumps."""

    async def fake_stream(request: InternalRequest):
        # Ollama-native tool call shape: arguments as a dict, no id.
        yield {
            "message": {
                "content": "",
                "tool_calls": [{"function": {"name": "read_file", "arguments": {"path": "a.py"}}}],
            }
        }
        yield {"done": True}

    monkeypatch.setattr(app.state.ctx.router.ollama, "stream", fake_stream)
    body = {
        "model": "daari",
        "stream": True,
        "messages": _agent_history_messages(),
        "tools": _demo_tools(),
    }

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post("/v1/chat/completions", json=body)

    assert response.status_code == 200
    tool_call_delta = None
    finish_reasons = []
    for line in response.text.splitlines():
        if not line.startswith("data: ") or line == "data: [DONE]":
            continue
        chunk = json.loads(line[len("data: ") :])
        for choice in chunk.get("choices", []):
            if choice.get("finish_reason"):
                finish_reasons.append(choice["finish_reason"])
            delta = choice.get("delta", {})
            if delta.get("tool_calls"):
                tool_call_delta = delta["tool_calls"]

    assert tool_call_delta is not None, f"no tool_calls delta in stream: {response.text}"
    call = tool_call_delta[0]
    assert call["index"] == 0
    assert call["type"] == "function"
    assert call["id"].startswith("call_")
    assert call["function"]["name"] == "read_file"
    assert json.loads(call["function"]["arguments"]) == {"path": "a.py"}
    assert "tool_calls" in finish_reasons


@pytest.mark.asyncio
async def test_stream_l0_cache_hit_on_repeat(app, monkeypatch):
    """Issue #13: identical non-agent streams are served from L0 on repeat."""
    calls = 0

    async def fake_stream(request: InternalRequest):
        nonlocal calls
        calls += 1
        yield {"message": {"content": "a cache stores answers "}}
        yield {"message": {"content": "for reuse"}}
        yield {"done": True}

    monkeypatch.setattr(app.state.ctx.router.ollama, "stream", fake_stream)
    body = {
        "model": "daari",
        "stream": True,
        "stream_options": {"include_usage": True},
        "messages": [{"role": "user", "content": "what is a cache?"}],
    }

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        first = await client.post("/v1/chat/completions", json=body)
        second = await client.post("/v1/chat/completions", json=body)
        stats = (await client.get("/v1/daari/stats")).json()

    assert first.status_code == 200 and second.status_code == 200
    assert calls == 1, "second stream should be served from L0 without hitting the executor"
    assert "a cache stores answers" in second.text
    assert "data: [DONE]" in second.text
    assert '"finish_reason": "stop"' in second.text or '"finish_reason":"stop"' in second.text
    assert stats["tiers"].get("L0", {}).get("cache_hits") == 1
    assert stats["tiers"].get("L3", {}).get("count") == 1
    usage_chunks = [
        json.loads(line[len("data: ") :])
        for line in second.text.splitlines()
        if line.startswith("data: ") and "[DONE]" not in line
    ]
    costs = [p["usage"]["cost"] for p in usage_chunks if p.get("usage")]
    assert costs and costs[-1] == 0.0
    cached = [
        p["usage"]["prompt_tokens_details"]["cached_tokens"]
        for p in usage_chunks
        if p.get("usage") and p["usage"].get("prompt_tokens_details")
    ]
    prompts = [p["usage"]["prompt_tokens"] for p in usage_chunks if p.get("usage")]
    assert cached and prompts and cached[-1] == prompts[-1]


@pytest.mark.asyncio
async def test_stream_no_cache_header_bypasses_l0(app, monkeypatch):
    calls = 0

    async def fake_stream(request: InternalRequest):
        nonlocal calls
        calls += 1
        yield {"message": {"content": "fresh answer every time"}}
        yield {"done": True}

    monkeypatch.setattr(app.state.ctx.router.ollama, "stream", fake_stream)
    body = {
        "model": "daari",
        "stream": True,
        "messages": [{"role": "user", "content": "no cache stream"}],
    }
    headers = {"X-Daari-No-Cache": "true"}

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        await client.post("/v1/chat/completions", json=body, headers=headers)
        await client.post("/v1/chat/completions", json=body, headers=headers)

    assert calls == 2


@pytest.mark.asyncio
async def test_agent_flow_identical_turn_hits_l0(app, monkeypatch):
    """G1 / #223: identical tool-bearing request is an L0 hit, not a skip."""
    calls = 0

    async def fake_stream(request: InternalRequest):
        nonlocal calls
        calls += 1
        yield {"message": {"content": "the file prints hello"}}
        yield {"done": True}

    monkeypatch.setattr(app.state.ctx.router.ollama, "stream", fake_stream)
    body = {
        "model": "daari",
        "stream": True,
        "messages": _agent_history_messages(),
        "tools": _demo_tools(),
    }

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        first = await client.post("/v1/chat/completions", json=body)
        second = await client.post("/v1/chat/completions", json=body)
        stats = (await client.get("/v1/daari/stats")).json()

    assert first.status_code == 200 and second.status_code == 200
    assert calls == 1, "second identical agent turn should be served from L0"
    assert "the file prints hello" in second.text
    assert stats["tiers"].get("L0", {}).get("cache_hits") == 1
    assert stats["tiers"].get("L3", {}).get("count") == 1


@pytest.mark.asyncio
async def test_agent_flow_changed_tool_result_misses_l0(app, monkeypatch):
    """G1 / #223: changing only the last tool result must not serve the prior answer."""
    calls = 0
    answers = ["first answer about hello", "second answer about goodbye"]

    async def fake_stream(request: InternalRequest):
        nonlocal calls
        text = answers[min(calls, 1)]
        calls += 1
        yield {"message": {"content": text}}
        yield {"done": True}

    monkeypatch.setattr(app.state.ctx.router.ollama, "stream", fake_stream)
    first_body = {
        "model": "daari",
        "stream": True,
        "messages": _agent_history_messages(),
        "tools": _demo_tools(),
    }
    second_messages = _agent_history_messages()
    second_messages[-1] = {"role": "tool", "content": "print('goodbye')"}
    second_body = {**first_body, "messages": second_messages}

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        first = await client.post("/v1/chat/completions", json=first_body)
        second = await client.post("/v1/chat/completions", json=second_body)

    assert first.status_code == 200 and second.status_code == 200
    assert calls == 2, "changed tool result is a different cache key"
    assert "first answer about hello" in first.text
    assert "second answer about goodbye" in second.text
    assert "first answer about hello" not in second.text


@pytest.mark.asyncio
async def test_agent_flow_nonstream_identical_hits_l0(app, monkeypatch):
    """G1 / #223: non-stream tool history also writes and hits L0."""
    calls = 0

    async def fake_execute(request: InternalRequest) -> InternalResponse:
        nonlocal calls
        calls += 1
        return InternalResponse(
            content="cached agent answer",
            model="llama3.2:3b",
            daari_meta=DaariMeta(tier="L3", executor="ollama", provider_id="ollama", latency_ms=5),
        )

    monkeypatch.setattr(app.state.ctx.router.ollama, "execute", fake_execute)
    body = {
        "model": "daari",
        "messages": _agent_history_messages(),
        "tools": _demo_tools(),
    }

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        first = await client.post("/v1/chat/completions", json=body, headers=META_HEADERS)
        second = await client.post("/v1/chat/completions", json=body, headers=META_HEADERS)

    assert first.status_code == 200 and second.status_code == 200
    assert calls == 1
    assert first.json()["daari_meta"]["tier"] == "L3"
    assert second.json()["daari_meta"]["tier"] == "L0"
    assert second.json()["choices"][0]["message"]["content"] == "cached agent answer"


@pytest.mark.asyncio
async def test_report_endpoint_tracks_route_and_stream_usage(app, monkeypatch):
    """Issue #14: /v1/daari/report aggregates persisted usage with savings estimate."""

    async def fake_execute(request: InternalRequest) -> InternalResponse:
        return InternalResponse(
            content="a response with enough characters to count",
            model="llama3.2:3b",
            daari_meta=DaariMeta(tier="L3", executor="ollama", provider_id="ollama", latency_ms=5),
        )

    async def fake_stream(request: InternalRequest):
        yield {"message": {"content": "streamed answer body"}}
        yield {"done": True}

    monkeypatch.setattr(app.state.ctx.router.ollama, "execute", fake_execute)
    monkeypatch.setattr(app.state.ctx.router.ollama, "stream", fake_stream)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        await client.post(
            "/v1/chat/completions",
            json={
                "model": "daari",
                "messages": [{"role": "user", "content": "usage ledger check"}],
            },
        )
        await client.post(
            "/v1/chat/completions",
            json={
                "model": "daari",
                "stream": True,
                "messages": [{"role": "user", "content": "usage ledger stream check"}],
            },
        )
        report = (await client.get("/v1/daari/report?days=7")).json()

    assert report["enabled"] is True
    assert report["totals"]["requests"] == 2
    assert report["totals"]["local_requests"] == 2
    assert report["totals"]["estimated_saved_usd"] > 0
    assert len(report["days"]) == 1
    assert report["days"][0]["tiers"]["L3"]["requests"] == 2


@pytest.mark.asyncio
async def test_report_rollups_are_bounded_and_paginated(app):
    """#1552: clients/users rollups page with limit/offset/total/has_more."""
    ledger = app.state.ctx.router.usage_ledger
    for index in range(7):
        for _ in range(7 - index):
            ledger.record(tier="L3", client_id=f"client-{index}", prompt_chars=8)
    for index in range(5):
        for _ in range(5 - index):
            ledger.record(tier="L3", client_id="client-0", user_id=f"user-{index}", prompt_chars=4)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        default = (await client.get("/v1/daari/report?days=1")).json()
        paged = (
            await client.get(
                "/v1/daari/report?days=1&clients_limit=3&clients_offset=3"
                "&users_limit=2&users_offset=1"
            )
        ).json()
        clamped = (
            await client.get("/v1/daari/report?days=1&clients_limit=9999&users_limit=0")
        ).json()

    assert len(default["clients"]) == 7
    assert default["clients_total"] == 7
    assert default["clients_limit"] == 100
    assert default["clients_offset"] == 0
    assert default["clients_has_more"] is False
    assert default["users_total"] >= 5
    assert default["users_limit"] == 100
    assert default["users_has_more"] is False

    assert [row["client_id"] for row in paged["clients"]] == ["client-3", "client-4", "client-5"]
    assert paged["clients_total"] == 7
    assert paged["clients_limit"] == 3
    assert paged["clients_offset"] == 3
    assert paged["clients_has_more"] is True
    assert len(paged["users"]) == 2
    assert paged["users_limit"] == 2
    assert paged["users_offset"] == 1
    assert paged["users_has_more"] is True

    assert clamped["clients_limit"] == 500
    assert clamped["users_limit"] == 1
    assert len(clamped["users"]) == 1
    assert clamped["users_has_more"] is True


@pytest.mark.asyncio
async def test_report_rollup_pages_respect_team_scope(settings, tmp_path):
    """#1552: page totals count only the scoped team's clients; teams stay whole."""
    application, ledger, _headers = _budgeted_app(settings, tmp_path, team_month_usd=5.0)
    team_id = application.state.virtual_key_store.list_teams()[0].team_id
    for client_id, count in (("key-a", 3), ("key-b", 2), ("outsider", 9)):
        for _ in range(count):
            ledger.record(tier="L3", client_id=client_id, user_id="u", prompt_chars=4)

    transport = ASGITransport(app=application)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        scoped = (
            await client.get(
                f"/v1/daari/report?days=1&team_id={team_id}&clients_limit=1",
                headers={"Authorization": "Bearer master"},
            )
        ).json()
        unscoped = (
            await client.get(
                "/v1/daari/report?days=1&clients_limit=1",
                headers={"Authorization": "Bearer master"},
            )
        ).json()

    assert scoped["team_id"] == team_id
    assert [row["client_id"] for row in scoped["clients"]] == ["key-a"]
    assert scoped["clients_total"] == 2
    assert scoped["clients_has_more"] is True
    assert scoped["users_total"] == 2
    assert {row["client_id"] for row in scoped["users"]} == {"key-a", "key-b"}
    assert [team["team"] for team in scoped["teams"]] == ["eng"]
    assert scoped["teams"][0]["requests"] == 5

    assert [row["client_id"] for row in unscoped["clients"]] == ["outsider"]
    assert unscoped["clients_total"] == 3
    assert unscoped["clients_has_more"] is True
    assert unscoped["teams"][0]["requests"] == 5


@pytest.mark.asyncio
async def test_provider_reported_tokens_reach_api_and_ledger(app, monkeypatch):
    """#156: usage must be the provider's counts, not chars/4, end to end."""

    async def fake_execute(request: InternalRequest) -> InternalResponse:
        return InternalResponse(
            content="short",
            model="llama3.2:3b",
            daari_meta=DaariMeta(
                tier="L3",
                executor="ollama",
                provider_id="ollama",
                model="llama3.2:3b",
                input_tokens=777,
                output_tokens=123,
                usage_estimated=False,
            ),
        )

    router = app.state.ctx.router
    for executor in (router.ollama, router.ollama_l3, router.ollama_l4, router.ollama_l5):
        monkeypatch.setattr(executor, "execute", fake_execute)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/v1/chat/completions",
            json={"model": "daari", "messages": [{"role": "user", "content": "token check"}]},
            headers=META_HEADERS,
        )
        payload = response.json()

    assert payload["daari_meta"]["executor"] == "ollama", "must not have hit a live model"
    # chars/4 on a 5-character answer would be 1, not 123.
    assert payload["usage"]["prompt_tokens"] == 777
    assert payload["usage"]["completion_tokens"] == 123
    assert payload["usage"]["total_tokens"] == 900
    assert payload["daari_meta"]["usage_estimated"] is False

    # The tier depends on the confidence ladder; the token columns are the point.
    ledger = app.state.ctx.router.usage_ledger
    ledger.flush()
    with sqlite3.connect(ledger.path) as conn:
        row = conn.execute(
            "SELECT model, provider, input_tokens, output_tokens FROM usage"
        ).fetchone()
    assert row == ("llama3.2:3b", "ollama", 777, 123)


@pytest.mark.asyncio
async def test_tier_cap_header_caps_long_prompt_at_l3(app, monkeypatch):
    """Issue #3: X-Daari-Tier-Cap keeps long-context Ask requests on L3."""
    seen_tiers: list[str] = []

    def make_fake(tier: str):
        async def fake_execute(request: InternalRequest) -> InternalResponse:
            seen_tiers.append(tier)
            return InternalResponse(
                content="a confident answer that is long enough to avoid escalation",
                model=f"model-{tier.lower()}",
                daari_meta=DaariMeta(
                    tier=tier, executor="ollama", provider_id="ollama", latency_ms=5
                ),
            )

        return fake_execute

    router = app.state.ctx.router
    monkeypatch.setattr(router.ollama, "execute", make_fake("L3"))
    monkeypatch.setattr(router.ollama_l4, "execute", make_fake("L4"))
    monkeypatch.setattr(router.ollama_l5, "execute", make_fake("L5"))

    long_prompt = "please explain this " + "word " * 300

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/v1/chat/completions",
            json={"model": "daari", "messages": [{"role": "user", "content": long_prompt}]},
            headers={**META_HEADERS, "X-Daari-Tier-Cap": "L3"},
        )

    assert response.status_code == 200
    assert response.json()["daari_meta"]["tier"] == "L3"
    assert seen_tiers == ["L3"]


@pytest.mark.asyncio
async def test_cost_tier_body_caps_long_prompt_at_l3(app, monkeypatch):
    seen_tiers: list[str] = []

    def make_fake(tier: str):
        async def fake_execute(request: InternalRequest) -> InternalResponse:
            seen_tiers.append(tier)
            return InternalResponse(
                content="a confident answer that is long enough to avoid escalation",
                model=f"model-{tier.lower()}",
                daari_meta=DaariMeta(
                    tier=tier, executor="ollama", provider_id="ollama", latency_ms=5
                ),
            )

        return fake_execute

    router = app.state.ctx.router
    monkeypatch.setattr(router.ollama, "execute", make_fake("L3"))
    monkeypatch.setattr(router.ollama_l4, "execute", make_fake("L4"))
    monkeypatch.setattr(router.ollama_l5, "execute", make_fake("L5"))

    long_prompt = "please explain this " + "word " * 300

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/v1/chat/completions",
            json={
                "model": "daari",
                "messages": [{"role": "user", "content": long_prompt}],
                "cost_tier": "low",
            },
            headers=META_HEADERS,
        )

    assert response.status_code == 200
    assert response.json()["daari_meta"]["tier"] == "L3"
    assert seen_tiers == ["L3"]


@pytest.mark.asyncio
async def test_trace_recorded_and_retrievable_by_id(app, monkeypatch):
    """Issue #20: every request carries a trace_id whose steps are retrievable."""

    async def fake_execute(request: InternalRequest) -> InternalResponse:
        return InternalResponse(
            content="a confident answer that is long enough",
            model="llama3.2:3b",
            daari_meta=DaariMeta(tier="L3", executor="ollama", provider_id="ollama", latency_ms=5),
        )

    monkeypatch.setattr(app.state.ctx.router.ollama, "execute", fake_execute)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/v1/chat/completions",
            json={"model": "daari", "messages": [{"role": "user", "content": "what is a trace?"}]},
            headers=META_HEADERS,
        )
        trace_id = response.json()["daari_meta"]["trace_id"]
        detail = (await client.get(f"/v1/daari/traces/{trace_id}")).json()
        listing = (await client.get("/v1/daari/traces?limit=5")).json()

    assert trace_id
    steps = [s["step"] for s in detail["steps"]]
    assert "profile" in steps
    assert "l0_lookup" in steps
    assert "served" in steps
    assert detail["tier"] == "L3"
    assert any(item["trace_id"] == trace_id for item in listing["traces"])


@pytest.mark.asyncio
async def test_stream_requests_record_traces(app, monkeypatch):
    async def fake_stream(request: InternalRequest):
        yield {"message": {"content": "streamed trace answer"}}
        yield {"done": True}

    monkeypatch.setattr(app.state.ctx.router.ollama, "stream", fake_stream)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        await client.post(
            "/v1/chat/completions",
            json={
                "model": "daari",
                "stream": True,
                "messages": [{"role": "user", "content": "trace my stream"}],
            },
        )
        listing = (await client.get("/v1/daari/traces?limit=5")).json()

    assert listing["traces"], "stream request should have recorded a trace"
    detail_id = listing["traces"][0]["trace_id"]
    transport2 = ASGITransport(app=app)
    async with AsyncClient(transport=transport2, base_url="http://test") as client:
        detail = (await client.get(f"/v1/daari/traces/{detail_id}")).json()
    steps = [s["step"] for s in detail["steps"]]
    assert "served" in steps


@pytest.mark.asyncio
async def test_cursor_input_text_content_returns_text(app, monkeypatch):
    async def fake_stream(request: InternalRequest):
        assert any(message.role == "user" for message in request.messages)
        yield {"message": {"content": "4"}}
        yield {"done": True}

    monkeypatch.setattr(app.state.ctx.router.ollama, "stream", fake_stream)
    tools = [
        {
            "type": "function",
            "function": {
                "name": f"tool_{index}",
                "description": "demo",
                "parameters": {"type": "object", "properties": {}},
            },
        }
        for index in range(18)
    ]

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/v1/chat/completions",
            json={
                "model": "daari",
                "stream": True,
                "messages": [
                    {"role": "system", "content": "You are a coding assistant."},
                    {
                        "role": "user",
                        "content": [{"type": "input_text", "text": "What is 2 plus 2?"}],
                    },
                    {
                        "role": "user",
                        "content": [{"type": "input_text", "text": "What is 2 plus 2?"}],
                    },
                ],
                "tools": tools,
            },
        )

    assert response.status_code == 200
    assert "4" in response.text


@pytest.mark.asyncio
async def test_stream_falls_back_to_l3_when_l4_unavailable(app, monkeypatch):
    seen_models: list[str] = []

    async def l4_stream(_request: InternalRequest):
        raise RuntimeError("404 Not Found")
        yield {"done": True}  # pragma: no cover

    async def l3_stream(request: InternalRequest):
        seen_models.append(request.model)
        yield {"message": {"content": "fallback-text"}}
        yield {"done": True}

    monkeypatch.setattr(app.state.ctx.router.ollama_l4, "stream", l4_stream)
    monkeypatch.setattr(app.state.ctx.router.ollama_l3, "stream", l3_stream)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/v1/chat/completions",
            json={
                "model": "daari",
                "stream": True,
                "messages": [
                    {"role": "system", "content": "sys"},
                    {"role": "user", "content": "short"},
                    {"role": "user", "content": " ".join(["word"] * 260)},
                ],
            },
        )

    assert response.status_code == 200
    assert "fallback-text" in response.text
    assert seen_models == ["llama3.2:3b"]


@pytest.mark.asyncio
async def test_stream_sanitizes_assistant_tool_calls(app, monkeypatch):
    """With an explicit strip override, tool protocol is flattened to plain text.

    (Without the header this payload is an agent flow since issue #2 — see
    test_agent_flow_with_tool_history_passes_tools_through.)
    """
    seen_messages: list[InternalRequest] = []

    async def fake_stream(request: InternalRequest):
        seen_messages.append(request.model_copy(deep=True))
        yield {"message": {"content": "done"}}
        yield {"done": True}

    monkeypatch.setattr(app.state.ctx.router.ollama, "stream", fake_stream)
    tools = [
        {
            "type": "function",
            "function": {
                "name": "grep",
                "description": "demo",
                "parameters": {"type": "object", "properties": {}},
            },
        }
    ]

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/v1/chat/completions",
            json={
                "model": "daari",
                "stream": True,
                "messages": [
                    {"role": "user", "content": "run tool"},
                    {
                        "role": "assistant",
                        "content": None,
                        "tool_calls": [
                            {
                                "id": "1",
                                "type": "function",
                                "function": {"name": "grep", "arguments": "{}"},
                            }
                        ],
                    },
                    {"role": "user", "content": "now what?"},
                ],
                "tools": tools,
            },
            headers={"X-Daari-Tools": "strip"},
        )

    assert response.status_code == 200
    assert "done" in response.text
    assert seen_messages
    assert all(message.tool_calls is None for message in seen_messages[0].messages)
    assert any("grep" in (message.content or "") for message in seen_messages[0].messages)


@pytest.mark.asyncio
async def test_openai_models_list(app):
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/v1/models")
        model_response = await client.get("/v1/models/daari")

    assert response.status_code == 200
    payload = response.json()
    assert payload["object"] == "list"
    assert any(item["id"] == "daari" for item in payload["data"])
    assert all("capabilities" in item for item in payload["data"])
    l3_id = app.state.ctx.settings.models.l3
    l3_card = next(item for item in payload["data"] if item["id"] == l3_id)
    assert l3_card["context_length"] == app.state.ctx.settings.routing.context_windows["L3"]
    assert model_response.status_code == 200
    assert model_response.json()["id"] == "daari"
    assert "capabilities" in model_response.json()


@pytest.mark.asyncio
async def test_anthropic_models_list_via_x_api_key(app):
    """Claude Desktop verify hint uses x-api-key against /v1/models (#454)."""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get(
            "/v1/models",
            headers={"x-api-key": "test-key", "anthropic-version": "2023-06-01"},
        )
        bearer = await client.get("/v1/models", headers={"Authorization": "Bearer test-key"})
    assert response.status_code == 200
    body = response.json()
    assert body["has_more"] is False
    assert any(item["id"] == "daari" and item["type"] == "model" for item in body["data"])
    assert all("display_name" in item and "created_at" in item for item in body["data"])
    assert bearer.json()["object"] == "list"
    assert "capabilities" in bearer.json()["data"][0]


@pytest.mark.asyncio
async def test_reload_caches_endpoint_refreshes_app_context_handles(app, monkeypatch):
    monkeypatch.setattr(
        app.state.ctx,
        "reload_cache_handles",
        lambda: {
            "reloaded": True,
            "l0_path": "/tmp/l0",
            "l1_path": "/tmp/l1",
            "ccs_path": "/tmp/ccs",
        },
    )
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post("/v1/daari/reload-caches")

    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "ok"
    assert payload["reloaded"] is True
    assert payload["l0_path"] == "/tmp/l0"


@pytest.mark.asyncio
async def test_reload_config_endpoint_applies_file_changes_live(app, tmp_path, monkeypatch):
    """Edit config.yaml → reload-config → the next request sees it (#1234)."""
    monkeypatch.setenv("HOME", str(tmp_path))
    config = tmp_path / ".daari" / "config.yaml"
    config.parent.mkdir(parents=True)
    config.write_text("routing:\n  prefer: cost\nserver:\n  port: 19999\n", encoding="utf-8")
    assert app.state.ctx.router.model_preference != "cost"
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        reloaded = await client.post("/v1/daari/reload-config")
        assert reloaded.status_code == 200, reloaded.text
        body = reloaded.json()
        assert body["ok"] is True
        assert "routing.prefer" in body["changed_keys"]
        assert "server.port" in body["requires_restart"]
        assert app.state.ctx.router.model_preference == "cost"
        assert app.state.ctx.settings.server.port != 19999

        config.write_text("routing: [broken\n", encoding="utf-8")
        broken = await client.post("/v1/daari/reload-config")
    assert broken.status_code == 400
    assert app.state.ctx.router.model_preference == "cost"


@pytest.mark.asyncio
async def test_org_learning_sync_endpoint_refreshes_profile(app, monkeypatch):
    async def fake_sync() -> bool:
        app.state.ctx.router.model_preference = "accuracy"
        app.state.ctx.router.confidence_threshold = 0.81
        return True

    monkeypatch.setattr(app.state.ctx, "sync_org_learning_profile_once", fake_sync)
    app.state.ctx.org_learning_client = object()
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post("/v1/org-learning/sync")

    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "ok"
    assert payload["changed"] is True
    assert payload["routing"]["prefer"] == "accuracy"
    assert payload["routing"]["confidence_threshold"] == 0.81


@pytest.mark.asyncio
async def test_anthropic_messages_adapter_routes_to_daari(app, monkeypatch):
    async def fake_execute(request: InternalRequest) -> InternalResponse:
        return InternalResponse(
            content="anthropic-compatible-response",
            model="claude-sonnet-4-20250514",
            daari_meta=DaariMeta(
                tier="L3",
                executor="ollama",
                provider_id="ollama:l3",
                latency_ms=7,
            ),
        )

    monkeypatch.setattr(app.state.ctx.router.ollama, "execute", fake_execute)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/v1/messages",
            json={
                "model": "claude-sonnet-4-20250514",
                "messages": [{"role": "user", "content": "Explain this file."}],
                "max_tokens": 256,
            },
        )

    assert response.status_code == 200
    payload = response.json()
    assert payload["type"] == "message"
    assert payload["content"][0]["text"] == "anthropic-compatible-response"
    assert payload["daari_meta"]["tier"] == "L3"


@pytest.mark.asyncio
async def test_stream_chunks_are_openai_compatible(app, monkeypatch):
    async def fake_stream(_request: InternalRequest):
        yield {"message": {"content": "Hello"}}
        yield {"done": True}

    monkeypatch.setattr(app.state.ctx.router.ollama, "stream", fake_stream)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/v1/chat/completions",
            json={
                "model": "daari",
                "messages": [{"role": "user", "content": "stream this"}],
                "stream": True,
            },
        )

    assert response.status_code == 200
    lines = [
        line
        for line in response.text.splitlines()
        if line.startswith("data: ") and line != "data: [DONE]"
    ]
    first_payload = json.loads(lines[0].replace("data: ", ""))
    assert first_payload["model"] == "daari"
    assert first_payload["choices"][0]["delta"]["role"] == "assistant"
    assert "daari_meta" not in first_payload
    content_payload = json.loads(lines[1].replace("data: ", ""))
    assert content_payload["choices"][0]["delta"]["content"] == "Hello"
    assert content_payload["model"] == "daari"


@pytest.mark.asyncio
async def test_non_stream_includes_daari_meta(app, monkeypatch):
    async def fake_execute(_request: InternalRequest) -> InternalResponse:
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

    mock_all_ollama_executors(monkeypatch, app.state.ctx.router, fake_execute)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/v1/chat/completions",
            json={
                "model": "daari",
                "messages": [{"role": "user", "content": "hello"}],
                "stream": False,
            },
            headers={"X-Daari-Meta": "true"},
        )

    assert response.status_code == 200
    payload = response.json()
    assert payload["model"] == "daari"
    assert payload["usage"]["total_tokens"] >= 1
    assert payload["daari_meta"]["tier"] == "L3"


@pytest.mark.asyncio
async def test_virtual_model_meta_on_chat(settings, monkeypatch):
    """Virtual model name + serving candidate land on daari_meta (#2023)."""
    settings.routing.virtual_models = {"chat-default": ["L3", "L5"]}
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)

    async def fake_execute(_request: InternalRequest) -> InternalResponse:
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

    mock_all_ollama_executors(monkeypatch, application.state.ctx.router, fake_execute)

    transport = ASGITransport(app=application)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/v1/chat/completions",
            json={
                "model": "chat-default",
                "messages": [{"role": "user", "content": "virtual gateway"}],
                "stream": False,
            },
            headers=META_HEADERS,
        )

    assert response.status_code == 200
    meta = response.json()["daari_meta"]
    assert meta["tier"] == "L3"
    assert meta["virtual_model"] == "chat-default"
    assert meta["virtual_candidate"] == "L3"


@pytest.mark.asyncio
async def test_cost_mode_virtual_model_prefers_cheap_candidate(settings, monkeypatch):
    """Cost selection tries cheaper frontier candidate first (#2164)."""
    settings.routing.virtual_models = {"chat-default": ["gpt-4o", "gpt-4o-mini"]}
    settings.routing.virtual_model_selection = "cost"
    settings.frontier.enabled = True
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)

    calls: list[str] = []

    async def fake_l6(request, *, escalated_from: str, local_confidence: float):
        calls.append(request.model)
        return InternalResponse(
            content=MOCK_MODEL_CONTENT,
            model=request.model,
            daari_meta=DaariMeta(
                tier="L6",
                executor="frontier",
                provider_id="openai",
                escalated_from=escalated_from,
                latency_ms=1,
            ),
        )

    monkeypatch.setattr(application.state.ctx.router.frontier, "execute", fake_l6)

    transport = ASGITransport(app=application)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/v1/chat/completions",
            json={
                "model": "chat-default",
                "messages": [{"role": "user", "content": "cost prefer cheap"}],
                "stream": False,
            },
            headers=META_HEADERS,
        )

    assert response.status_code == 200
    meta = response.json()["daari_meta"]
    assert meta["virtual_model"] == "chat-default"
    assert meta["virtual_candidate"] == "gpt-4o-mini"
    assert calls == ["gpt-4o-mini"]


@pytest.mark.asyncio
async def test_non_stream_daari_meta_includes_signals(app, monkeypatch):
    """Routed chat responses expose bounded request-fact signals (#1996)."""

    async def fake_execute(_request: InternalRequest) -> InternalResponse:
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

    mock_all_ollama_executors(monkeypatch, app.state.ctx.router, fake_execute)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/v1/chat/completions",
            json={
                "model": "daari",
                "messages": [{"role": "user", "content": "hello there"}],
                "stream": False,
            },
            headers={"X-Daari-Meta": "true"},
        )

    assert response.status_code == 200
    signals = response.json()["daari_meta"]["signals"]
    assert signals["has_images"] is False
    assert signals["has_tools"] is False
    assert signals["tool_count"] == 0
    assert signals["approx_context_tokens"] in {"lt_1k", "1k_4k", "4k_16k", "gte_16k"}
    assert signals["client_agent"] in {"none", "other", "cursor", "claude-code", "codex"}
    assert signals["category"]
    assert signals["complexity"]


@pytest.mark.asyncio
async def test_stream_include_usage_chunk(app, monkeypatch):
    async def fake_stream(_request: InternalRequest):
        yield {"message": {"content": "Hi"}}
        yield {"done": True}

    monkeypatch.setattr(app.state.ctx.router.ollama, "stream", fake_stream)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/v1/chat/completions",
            json={
                "model": "daari",
                "messages": [{"role": "user", "content": "hello"}],
                "stream": True,
                "stream_options": {"include_usage": True},
            },
        )

    assert response.status_code == 200
    lines = [
        line
        for line in response.text.splitlines()
        if line.startswith("data: ") and line != "data: [DONE]"
    ]
    usage_payload = json.loads(lines[-1].replace("data: ", ""))
    assert usage_payload["choices"] == []
    assert usage_payload["usage"]["total_tokens"] >= 1


@pytest.mark.asyncio
async def test_stream_daari_model_alias_uses_ollama_default(app, monkeypatch):
    seen_models: list[str] = []

    async def fake_stream(request: InternalRequest):
        seen_models.append(request.model)
        yield {"message": {"content": "4"}}
        yield {"done": True}

    monkeypatch.setattr(app.state.ctx.router.ollama, "stream", fake_stream)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/v1/chat/completions",
            json={
                "model": "daari",
                "messages": [{"role": "user", "content": [{"type": "text", "text": "2+2"}]}],
                "stream": True,
            },
        )

    assert response.status_code == 200
    assert seen_models == ["llama3.2:3b"]
    assert "4" in response.text


@pytest.mark.asyncio
async def test_stream_error_payload_is_valid_json(app, monkeypatch):
    async def broken_stream(_request: InternalRequest):
        raise RuntimeError("Client error '404 Not Found'\nFor more information")
        yield {"done": True}  # pragma: no cover

    monkeypatch.setattr(app.state.ctx.router.ollama, "stream", broken_stream)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/v1/chat/completions",
            json={
                "model": "daari",
                "messages": [{"role": "user", "content": "ping"}],
                "stream": True,
            },
        )

    assert response.status_code == 200
    error_lines = [
        line.removeprefix("data: ")
        for line in response.text.splitlines()
        if line.startswith("data: ") and line != "data: [DONE]"
    ]
    error_payload = json.loads(error_lines[-1])
    assert "error" in error_payload
    assert "404 Not Found" in error_payload["error"]


@pytest.mark.asyncio
async def test_anthropic_streaming_events(app, monkeypatch):
    async def fake_stream(_request: InternalRequest):
        yield {"message": {"content": "Hello "}}
        yield {"message": {"content": "world"}}
        yield {"done": True}

    monkeypatch.setattr(app.state.ctx.router.ollama, "stream", fake_stream)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/v1/messages",
            json={
                "model": "claude-sonnet-4-20250514",
                "messages": [{"role": "user", "content": "stream this"}],
                "stream": True,
            },
        )

    assert response.status_code == 200
    body = response.text
    assert "event: message_start" in body
    assert "event: content_block_start" in body
    assert "event: content_block_delta" in body
    assert "Hello " in body
    assert "world" in body
    assert "event: message_stop" in body


def _anthropic_events(body: str) -> list[dict]:
    events = []
    for line in body.splitlines():
        if line.startswith("data: "):
            events.append(json.loads(line[len("data: ") :]))
    return events


@pytest.mark.asyncio
async def test_anthropic_stream_reports_estimated_usage(app, monkeypatch):
    """Issue #5: usage must use the chars/4 estimate, not hardcoded zeros."""

    async def fake_stream(_request: InternalRequest):
        yield {"message": {"content": "Hello "}}
        yield {"message": {"content": "world"}}
        yield {"done": True}

    monkeypatch.setattr(app.state.ctx.router.ollama, "stream", fake_stream)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/v1/messages",
            json={
                "model": "claude-sonnet-4-20250514",
                "messages": [{"role": "user", "content": "stream this"}],
                "stream": True,
            },
        )

    events = _anthropic_events(response.text)
    message_start = next(e for e in events if e.get("type") == "message_start")
    message_delta = next(e for e in events if e.get("type") == "message_delta")
    # "stream this" = 11 chars -> 2 input tokens; "Hello world" = 11 chars -> 2 output tokens
    assert message_start["message"]["usage"]["input_tokens"] == 2
    assert message_delta["usage"]["output_tokens"] == 2
    assert message_delta["usage"]["cost"] == 0.0


@pytest.mark.asyncio
async def test_anthropic_stream_falls_back_l4_to_l3(app, monkeypatch):
    """Issue #5: Anthropic stream gets the same tier fallback as the OpenAI path."""

    async def broken_l4(_request: InternalRequest):
        raise RuntimeError("L4 model not pulled")
        yield  # pragma: no cover

    async def fake_l3(_request: InternalRequest):
        yield {"message": {"content": "fallback answer"}}
        yield {"done": True}

    router = app.state.ctx.router
    monkeypatch.setattr(router.ollama_l4, "stream", broken_l4)
    monkeypatch.setattr(router.ollama, "stream", fake_l3)

    long_prompt = "word " * 300  # >250 words -> L4 first

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/v1/messages",
            json={
                "model": "claude-sonnet-4-20250514",
                "messages": [{"role": "user", "content": long_prompt}],
                "stream": True,
            },
        )

    assert response.status_code == 200
    assert "fallback answer" in response.text
    events = _anthropic_events(response.text)
    deltas = [e for e in events if e.get("type") == "content_block_delta"]
    assert deltas and deltas[0]["daari_meta"]["tier"] == "L3"


@pytest.mark.asyncio
async def test_anthropic_stream_passes_tool_history_through(app, monkeypatch):
    """ADR-0004 / issue #84: tool history marks an agent loop — protocol preserved."""
    seen: dict = {}

    async def fake_stream(request: InternalRequest):
        seen["messages"] = [message.model_dump() for message in request.messages]
        yield {"message": {"content": "clean"}}
        yield {"done": True}

    router = app.state.ctx.router
    monkeypatch.setattr(router.ollama, "stream", fake_stream)

    request = InternalRequest(
        model="llama3.2:3b",
        messages=[
            Message(
                role="assistant",
                content=None,
                tool_calls=[
                    {"id": "c1", "type": "function", "function": {"name": "f", "arguments": "{}"}}
                ],
            ),
            Message(role="tool", content="result"),
            Message(role="user", content="continue please"),
        ],
    )
    chunks = [chunk async for chunk in router.stream_anthropic_events(request)]

    assert any("clean" in chunk for chunk in chunks)
    assert any(message.get("tool_calls") for message in seen["messages"])
    assert any(message.get("role") == "tool" for message in seen["messages"])


@pytest.mark.asyncio
async def test_anthropic_stream_sanitizes_plain_chat(app, monkeypatch):
    """Plain chat (no tools, no tool history) still gets sanitized messages."""
    seen: dict = {}

    async def fake_stream(request: InternalRequest):
        seen["messages"] = [message.model_dump() for message in request.messages]
        yield {"message": {"content": "plain"}}
        yield {"done": True}

    router = app.state.ctx.router
    monkeypatch.setattr(router.ollama, "stream", fake_stream)

    request = InternalRequest(
        model="llama3.2:3b",
        messages=[Message(role="user", content="hello there")],
    )
    chunks = [chunk async for chunk in router.stream_anthropic_events(request)]

    assert any("plain" in chunk for chunk in chunks)
    assert all(not message.get("tool_calls") for message in seen["messages"])


@pytest.mark.asyncio
async def test_mcp_gateway_query_routes(app, monkeypatch):
    async def fake_execute(_request: InternalRequest) -> InternalResponse:
        return InternalResponse(
            content="mcp-routed-response",
            model="llama3.2:3b",
            daari_meta=DaariMeta(tier="L3", executor="ollama", provider_id="ollama:l3"),
        )

    mock_all_ollama_executors(monkeypatch, app.state.ctx.router, fake_execute)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post("/v1/mcp/query", json={"tool": "route", "input": "hello"})
    assert response.status_code == 200
    assert response.json()["result"]["content"] == "mcp-routed-response"


@pytest.mark.asyncio
async def test_mcp_tools_list_and_tools_call(app, monkeypatch):
    async def fake_execute(_request: InternalRequest) -> InternalResponse:
        return InternalResponse(
            content="from-tools-call",
            model="llama3.2:3b",
            daari_meta=DaariMeta(tier="L3", executor="ollama", provider_id="ollama:l3"),
        )

    monkeypatch.setattr(app.state.ctx.router.ollama, "execute", fake_execute)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        tools_list = await client.post("/v1/mcp/query", json={"tool": "tools/list"})
        tools_call = await client.post(
            "/v1/mcp/query",
            json={"tool": "tools/call", "args": {"name": "route", "arguments": {"input": "hello"}}},
        )

    assert tools_list.status_code == 200
    assert any(tool["name"] == "route" for tool in tools_list.json()["result"]["tools"])
    assert tools_call.status_code == 200
    assert tools_call.json()["result"]["name"] == "route"
    assert tools_call.json()["result"]["result"]["content"] == "from-tools-call"


@pytest.mark.asyncio
async def test_mcp_tools_call_schema_validation_error(app):
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/v1/mcp/query",
            json={"tool": "tools/call", "args": {"name": "route", "arguments": {"input": 123}}},
        )

    assert response.status_code == 200
    payload = response.json()
    assert payload["ok"] is False
    assert payload["result"]["error"]["code"] == "MCP_ERR_SCHEMA_VALIDATION"
    assert payload["result"]["error"]["details"][0]["code"] == "MCP_ERR_INVALID_ARGUMENT_TYPE"


@pytest.mark.asyncio
async def test_mcp_tools_call_missing_name_has_structured_error(app):
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post("/v1/mcp/query", json={"tool": "tools/call", "args": {}})
    assert response.status_code == 200
    assert response.json()["result"]["error"]["code"] == "MCP_ERR_MISSING_TOOL_NAME"


@pytest.mark.asyncio
async def test_router_integration_prefix_routes_before_l3(app, monkeypatch):
    async def fail_if_model_called(_request: InternalRequest) -> InternalResponse:
        raise AssertionError("model tier should not execute for integration-prefixed request")

    async def fake_sourcegraph(_request: InternalRequest) -> InternalResponse:
        return InternalResponse(
            content="sourcegraph-result",
            model="llama3.2:3b",
            daari_meta=DaariMeta(
                tier="Lt", executor="integration", provider_id="integration:sourcegraph"
            ),
        )

    monkeypatch.setattr(app.state.ctx.router.ollama, "execute", fail_if_model_called)
    sourcegraph_provider = app.state.ctx.providers.get("integration:sourcegraph")
    assert sourcegraph_provider is not None
    monkeypatch.setattr(sourcegraph_provider, "execute", fake_sourcegraph)

    payload = {
        "model": "llama3.2:3b",
        "messages": [{"role": "user", "content": "@sourcegraph search auth middleware"}],
    }
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/v1/chat/completions",
            json=payload,
            headers={"X-Daari-No-Cache": "true", **META_HEADERS},
        )

    assert response.status_code == 200
    assert response.json()["choices"][0]["message"]["content"] == "sourcegraph-result"
    assert response.json()["daari_meta"]["provider_id"] == "integration:sourcegraph"


@pytest.mark.asyncio
async def test_router_gitlab_prefix_routes_before_l3(app, monkeypatch):
    async def fail_if_model_called(_request: InternalRequest) -> InternalResponse:
        raise AssertionError("model tier should not execute for integration-prefixed request")

    async def fake_gitlab(_request: InternalRequest) -> InternalResponse:
        return InternalResponse(
            content="gitlab-result",
            model="llama3.2:3b",
            daari_meta=DaariMeta(
                tier="Lt", executor="integration", provider_id="integration:gitlab"
            ),
        )

    monkeypatch.setattr(app.state.ctx.router.ollama, "execute", fail_if_model_called)
    gitlab_provider = app.state.ctx.providers.get("integration:gitlab")
    assert gitlab_provider is not None
    monkeypatch.setattr(gitlab_provider, "execute", fake_gitlab)

    payload = {
        "model": "llama3.2:3b",
        "messages": [{"role": "user", "content": "@gitlab search auth middleware"}],
    }
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/v1/chat/completions",
            json=payload,
            headers={"X-Daari-No-Cache": "true", **META_HEADERS},
        )

    assert response.status_code == 200
    assert response.json()["choices"][0]["message"]["content"] == "gitlab-result"
    assert response.json()["daari_meta"]["provider_id"] == "integration:gitlab"


@pytest.mark.asyncio
async def test_anthropic_stream_falls_back_to_non_stream(app, monkeypatch):
    async def broken_stream(_request: InternalRequest, *, outcome=None):
        raise RuntimeError("stream broke")
        yield

    async def fallback_route(_request: InternalRequest) -> InternalResponse:
        return InternalResponse(
            content="fallback-non-stream",
            model="claude-sonnet-4-20250514",
            daari_meta=DaariMeta(tier="L3", executor="ollama", provider_id="ollama:l3"),
        )

    monkeypatch.setattr(app.state.ctx.router, "stream_anthropic_events", broken_stream)
    monkeypatch.setattr(app.state.ctx.router, "route", fallback_route)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/v1/messages",
            json={
                "model": "claude-sonnet-4-20250514",
                "messages": [{"role": "user", "content": "stream this"}],
                "stream": True,
            },
        )

    assert response.status_code == 200
    text = response.text
    assert "event: error" in text
    assert "stream_failed_fell_back_to_non_stream" in text
    assert "fallback-non-stream" in text


@pytest.mark.asyncio
async def test_lt_ask_response_includes_confirmation_prompt(app, monkeypatch):
    def fake_policy(command: str, *, confirmed: bool = False) -> PolicyResult:
        if confirmed:
            return PolicyResult(outcome="allow", reason="confirmed")
        return PolicyResult(outcome="ask", reason="needs confirmation")

    async def fake_shell(command: str, *, cwd: str | None = None) -> ShellResult:
        return ShellResult(command=command, output="confirmed-output", exit_code=0)

    monkeypatch.setattr(app.state.ctx.router.policy, "evaluate", fake_policy)
    monkeypatch.setattr(app.state.ctx.router.shell_executor, "run", fake_shell)

    payload = {"model": "llama3.2:3b", "messages": [{"role": "user", "content": "run git status"}]}
    headers = {"X-Daari-No-Cache": "true", **META_HEADERS}
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        first = await client.post("/v1/chat/completions", json=payload, headers=headers)
        second = await client.post(
            "/v1/chat/completions",
            json=payload,
            headers={**headers, "X-Daari-Confirm": "yes"},
        )

    first_body = first.json()
    second_body = second.json()
    assert first.status_code == 200
    assert first_body["daari_meta"]["policy"] == "ask"
    assert "X-Daari-Confirm: yes" in first_body["daari_meta"]["confirmation_prompt"]
    assert second_body["daari_meta"]["policy"] == "allow"


@pytest.mark.asyncio
async def test_stream_serves_l1_hit_for_paraphrase(app, monkeypatch):
    """Issue #43: streaming requests get L1 semantic hits through the gateway."""
    from daari.cache.semantic import SemanticCache

    class KeywordEmbedder:
        async def embed(self, text: str) -> list[float] | None:
            if "capital of France" in text:
                return [1.0, 0.0]
            if "France's capital" in text:
                return [0.96, 0.28]  # cosine vs seed ≈ 0.96 — above hit threshold
            return [0.0, 1.0]

    router = app.state.ctx.router
    router.semantic_cache = SemanticCache(
        path=str(router.semantic_cache._path) + "-stream",
        embedder=KeywordEmbedder(),
        enabled=True,
        similarity_threshold=0.88,
    )
    await router.semantic_cache.put(
        InternalRequest(
            messages=[Message(role="user", content="What is the capital of France?")],
            model="daari",
        ),
        InternalResponse(
            content="Paris is the capital of France.",
            model="llama3.2:3b",
            daari_meta=DaariMeta(tier="L3", executor="ollama", provider_id="ollama", latency_ms=2),
        ),
    )

    async def fail_stream(request: InternalRequest):
        raise AssertionError("L1 hit should never reach the model")
        yield

    monkeypatch.setattr(router.ollama, "stream", fail_stream)

    payload = {
        "model": "daari",
        "stream": True,
        "messages": [{"role": "user", "content": "Tell me France's capital"}],
    }
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post("/v1/chat/completions", json=payload)

    assert response.status_code == 200
    assert "Paris is the capital of France." in response.text
    assert "data: [DONE]" in response.text


@pytest.mark.asyncio
async def test_feedback_endpoint_joins_by_trace_id(app, monkeypatch):
    """Issue #53: explicit accept/reject feedback lands on the recorded outcome."""

    async def fake_execute(request: InternalRequest) -> InternalResponse:
        return InternalResponse(
            content=MOCK_MODEL_CONTENT,
            model="llama3.2:3b",
            daari_meta=DaariMeta(tier="L3", executor="ollama", provider_id="ollama", latency_ms=3),
        )

    mock_all_ollama_executors(monkeypatch, app.state.ctx.router, fake_execute)
    payload = {
        "model": "llama3.2:3b",
        "messages": [{"role": "user", "content": "rate this answer"}],
    }
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        first = await client.post("/v1/chat/completions", json=payload, headers=META_HEADERS)
        trace_id = first.json()["daari_meta"]["trace_id"]
        assert trace_id

        ok = await client.post(
            "/v1/daari/feedback", json={"trace_id": trace_id, "signal": "accept"}
        )
        unknown = await client.post(
            "/v1/daari/feedback", json={"trace_id": "does-not-exist", "signal": "accept"}
        )
        invalid = await client.post(
            "/v1/daari/feedback", json={"trace_id": trace_id, "signal": "maybe"}
        )

    assert ok.status_code == 200
    assert ok.json()["recorded"] is True
    assert unknown.status_code == 404
    assert invalid.status_code == 422

    rows = app.state.ctx.router.feedback_store.outcomes(limit=5)
    assert rows[0]["trace_id"] == trace_id
    assert rows[0]["signal"] == "accept"


@pytest.mark.asyncio
async def test_feedback_promotes_or_deletes_examples(app, monkeypatch, tmp_path):
    """Issue #61: accept marks the captured example; reject deletes it."""
    from daari.learning.examples import ExampleStore

    router = app.state.ctx.router
    router.example_store = ExampleStore(str(tmp_path / "examples.sqlite3"))

    async def fake_execute(request: InternalRequest) -> InternalResponse:
        return InternalResponse(
            content=MOCK_MODEL_CONTENT,
            model="llama3.2:3b",
            daari_meta=DaariMeta(tier="L3", executor="ollama", provider_id="ollama", latency_ms=3),
        )

    mock_all_ollama_executors(monkeypatch, router, fake_execute)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        headers = {"X-Daari-No-Cache": "true", **META_HEADERS}
        first = await client.post(
            "/v1/chat/completions",
            json={"model": "llama3.2:3b", "messages": [{"role": "user", "content": "q one"}]},
            headers=headers,
        )
        second = await client.post(
            "/v1/chat/completions",
            json={"model": "llama3.2:3b", "messages": [{"role": "user", "content": "q two"}]},
            headers=headers,
        )
        accept_id = first.json()["daari_meta"]["trace_id"]
        reject_id = second.json()["daari_meta"]["trace_id"]

        await client.post("/v1/daari/feedback", json={"trace_id": accept_id, "signal": "accept"})
        await client.post("/v1/daari/feedback", json={"trace_id": reject_id, "signal": "reject"})

    rows = router.example_store.examples(limit=10)
    assert len(rows) == 1, "rejected example must be deleted"
    assert rows[0]["trace_id"] == accept_id
    assert rows[0]["accepted"] is True


@pytest.mark.asyncio
async def test_shadow_sampled_l1_hit_records_false_hit_evidence(app, monkeypatch):
    """Issue #69: sampled L1 hits are verified in the background and surfaced."""
    import asyncio

    from daari.cache.semantic import SemanticCache

    class KeywordEmbedder:
        async def embed(self, text: str) -> list[float] | None:
            if "capital of France" in text:
                return [1.0, 0.0]
            if "France's capital" in text:
                return [0.96, 0.28]
            # Shadow comparison embeds raw answers: make them disagree.
            if "Paris" in text:
                return [1.0, 0.0]
            return [0.0, 1.0]

    router = app.state.ctx.router
    router.semantic_cache = SemanticCache(
        path=str(router.semantic_cache._path) + "-shadow",
        embedder=KeywordEmbedder(),
        enabled=True,
        similarity_threshold=0.88,
    )
    router.l1_shadow_sample_rate = 1.0
    await router.semantic_cache.put(
        InternalRequest(
            messages=[Message(role="user", content="What is the capital of France?")],
            model="daari",
        ),
        InternalResponse(
            content="Paris is the capital of France.",
            model="llama3.2:3b",
            daari_meta=DaariMeta(tier="L3", executor="ollama", provider_id="ollama", latency_ms=2),
        ),
    )

    async def fresh_answer(request: InternalRequest) -> InternalResponse:
        return InternalResponse(
            content="Completely different fresh answer.",
            model="llama3.2:3b",
            daari_meta=DaariMeta(tier="L3", executor="ollama", provider_id="ollama", latency_ms=2),
        )

    mock_all_ollama_executors(monkeypatch, router, fresh_answer)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        hit = await client.post(
            "/v1/chat/completions",
            json={
                "model": "daari",
                "messages": [{"role": "user", "content": "Tell me France's capital"}],
            },
            headers=META_HEADERS,
        )
        assert hit.json()["daari_meta"]["tier"] == "L1"
        await asyncio.gather(*router._shadow_tasks)

        stats = await client.get("/v1/daari/learn/stats")
        diversity = await client.get("/v1/daari/cache/diversity")
        report = await client.get("/v1/daari/report")

    shadow = stats.json()["shadow"]
    assert sum(row["samples"] for row in shadow.values()) == 1
    assert sum(row["disagreements"] for row in shadow.values()) == 1
    assert diversity.json()["categories"], "diversity stats must be exposed"
    assert "cache_trust" in report.json()


def _budgeted_app(settings, tmp_path, *, daily_usd: float = 1.0, team_month_usd: float = 0.0):
    """Issue #319: master key + one virtual key with a daily budget (+ optional team)."""
    from daari.auth.virtual_keys import BudgetWindow, VirtualKeyStore
    from daari.observability.usage import UsageLedger

    settings.server.api_key = "master"
    settings.server.virtual_keys.path = str(tmp_path / "vk.sqlite3")
    settings.usage.path = str(tmp_path / "usage.sqlite3")
    store = VirtualKeyStore(settings.virtual_keys_path)
    team = None
    if team_month_usd > 0:
        store.create_team("eng", budget_windows=[BudgetWindow("month", team_month_usd)])
        team = "eng"
        store.create("teammate", client_id="key-b", team=team)
    created = store.create("agent", client_id="key-a", daily_budget_usd=daily_usd, team=team)
    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)
    application.state.virtual_key_store = store
    application.state.ctx.virtual_key_store = store
    ledger = UsageLedger(tmp_path / "usage.sqlite3")
    application.state.ctx.router.usage_ledger = ledger

    async def local_answer(request: InternalRequest) -> InternalResponse:
        return InternalResponse(
            content="ok",
            model="llama3.2:3b",
            daari_meta=DaariMeta(tier="L3", executor="ollama", provider_id="ollama", latency_ms=1),
        )

    application.state.ctx.router.ollama.execute = local_answer
    return application, ledger, {"Authorization": f"Bearer {created.plaintext}"}


def _frontier_spend(ledger, client_id: str, usd: float) -> None:
    ledger.record(tier="L6", client_id=client_id, model="", input_tokens=int(usd / 0.002 * 1000))


def _frontier_spend_user(ledger, client_id: str, user_id: str, usd: float) -> None:
    ledger.record(
        tier="L6",
        client_id=client_id,
        user_id=user_id,
        model="",
        input_tokens=int(usd / 0.002 * 1000),
    )


@pytest.mark.asyncio
async def test_user_attribution_and_per_user_cap(settings, tmp_path):
    """Issue #410: OpenAI `user` hits the ledger; per-key user caps are isolated."""
    from daari.auth.virtual_keys import VirtualKeyStore
    from daari.observability.usage import UsageLedger

    settings.server.api_key = "master"
    settings.server.virtual_keys.path = str(tmp_path / "vk.sqlite3")
    settings.usage.path = str(tmp_path / "usage.sqlite3")
    store = VirtualKeyStore(settings.virtual_keys_path)
    created = store.create(
        "shared-agent",
        client_id="key-a",
        user_daily_usd_cap=1.0,
    )
    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)
    application.state.virtual_key_store = store
    application.state.ctx.virtual_key_store = store
    ledger = UsageLedger(tmp_path / "usage.sqlite3")
    application.state.ctx.router.usage_ledger = ledger

    async def local_answer(request: InternalRequest) -> InternalResponse:
        return InternalResponse(
            content="ok",
            model="llama3.2:3b",
            daari_meta=DaariMeta(tier="L3", executor="ollama", provider_id="ollama", latency_ms=1),
        )

    application.state.ctx.router.ollama.execute = local_answer
    headers = {"Authorization": f"Bearer {created.plaintext}"}

    transport = ASGITransport(app=application)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        attributed = await client.post(
            "/v1/chat/completions",
            json={
                "model": "daari",
                "user": "alice",
                "messages": [{"role": "user", "content": "hi alice"}],
            },
            headers=headers,
        )
        no_user = await client.post(
            "/v1/chat/completions",
            json={"model": "daari", "messages": [{"role": "user", "content": "anon"}]},
            headers=headers,
        )
        _frontier_spend_user(ledger, "key-a", "alice", 1.0)
        alice_blocked = await client.post(
            "/v1/chat/completions",
            json={
                "model": "daari",
                "user": "alice",
                "messages": [{"role": "user", "content": "again"}],
            },
            headers=headers,
        )
        bob_ok = await client.post(
            "/v1/chat/completions",
            json={
                "model": "daari",
                "user": "bob",
                "messages": [{"role": "user", "content": "hi bob"}],
            },
            headers=headers,
        )
        report = await client.get(
            "/v1/daari/report?days=1", headers={"Authorization": "Bearer master"}
        )

    assert attributed.status_code == 200
    assert no_user.status_code == 200
    assert alice_blocked.status_code == 402
    assert alice_blocked.json()["error"]["type"] == "budget_exceeded"
    assert alice_blocked.json()["error"]["scope"] == "user"
    assert alice_blocked.json()["error"]["user_id"] == "alice"
    assert bob_ok.status_code == 200

    users = {((u["client_id"], u["user_id"])): u for u in report.json().get("users", [])}
    assert users[("key-a", "alice")]["requests"] >= 1
    assert users[("key-a", "unknown")]["requests"] >= 1
    assert users[("key-a", "bob")]["requests"] >= 1


def _end_user_app(settings, tmp_path):
    """Issue #1547: two shared keys, one ledger, master key for the admin plane."""
    from daari.auth.virtual_keys import VirtualKeyStore
    from daari.observability.usage import UsageLedger

    settings.server.api_key = "master"
    settings.server.virtual_keys.path = str(tmp_path / "vk.sqlite3")
    settings.usage.path = str(tmp_path / "usage.sqlite3")
    settings.enterprise.audit_path = str(tmp_path / "audit.sqlite3")
    store = VirtualKeyStore(settings.virtual_keys_path)
    key_a = store.create("agent-a", client_id="key-a", user_daily_usd_cap=5.0)
    key_b = store.create("agent-b", client_id="key-b")
    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)
    application.state.virtual_key_store = store
    application.state.ctx.virtual_key_store = store
    ledger = UsageLedger(tmp_path / "usage.sqlite3")
    application.state.ctx.router.usage_ledger = ledger

    async def local_answer(request: InternalRequest) -> InternalResponse:
        return InternalResponse(
            content="ok",
            model="llama3.2:3b",
            daari_meta=DaariMeta(tier="L3", executor="ollama", provider_id="ollama", latency_ms=1),
        )

    application.state.ctx.router.ollama.execute = local_answer
    return (
        application,
        store,
        ledger,
        {"Authorization": f"Bearer {key_a.plaintext}"},
        {"Authorization": f"Bearer {key_b.plaintext}"},
    )


def _chat(user: str, text: str = "hi") -> dict:
    return {"model": "daari", "user": user, "messages": [{"role": "user", "content": text}]}


@pytest.mark.asyncio
async def test_blocked_end_user_is_403_across_keys(settings, tmp_path):
    """Issue #1547: an admin block on one end-user stops them on every shared key."""
    from daari.enterprise.audit import AuditLog

    app, store, ledger, headers_a, headers_b = _end_user_app(settings, tmp_path)
    admin = {"Authorization": "Bearer master", "x-daari-actor": "ops-bob"}
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        before = await client.post("/v1/chat/completions", json=_chat("mallory"), headers=headers_a)
        assert before.status_code == 200

        blocked = await client.patch(
            "/v1/daari/users/mallory",
            json={"blocked": True, "reason": "offboarded"},
            headers=admin,
        )
        assert blocked.status_code == 200, blocked.text
        assert blocked.json()["user_id"] == "mallory"
        assert blocked.json()["blocked"] is True
        assert blocked.json()["reason"] == "offboarded"

        on_a = await client.post("/v1/chat/completions", json=_chat("mallory"), headers=headers_a)
        on_b = await client.post("/v1/chat/completions", json=_chat("mallory"), headers=headers_b)
        anthropic = await client.post(
            "/v1/messages",
            json={
                "model": "daari",
                "max_tokens": 16,
                "metadata": {"user_id": "mallory"},
                "messages": [{"role": "user", "content": "hi"}],
            },
            headers=headers_a,
        )
        responses = await client.post(
            "/v1/responses",
            json={"model": "daari", "input": "hi", "user": "mallory"},
            headers=headers_a,
        )
        other_user = await client.post(
            "/v1/chat/completions", json=_chat("alice"), headers=headers_a
        )
        unblocked = await client.patch(
            "/v1/daari/users/mallory", json={"blocked": False}, headers=admin
        )
        after = await client.post("/v1/chat/completions", json=_chat("mallory"), headers=headers_a)

    for denied in (on_a, on_b, anthropic, responses):
        assert denied.status_code == 403, denied.text
        err = denied.json()["error"]
        assert err["type"] == "end_user_blocked"
        assert err["user_id"] == "mallory"
    assert other_user.status_code == 200
    assert unblocked.status_code == 200
    assert unblocked.json()["blocked"] is False
    assert after.status_code == 200

    actions = [
        row["action"]
        for row in AuditLog(settings.enterprise.audit_path).list(limit=50)
        if row["action"].startswith("admin.users.")
    ]
    assert "admin.users.block" in actions
    assert "admin.users.unblock" in actions
    audit_rows = AuditLog(settings.enterprise.audit_path).list(limit=50, action="admin.users.block")
    assert audit_rows and audit_rows[0]["actor"] == "ops-bob"
    assert audit_rows[0]["detail"]["user_id"] == "mallory"


@pytest.mark.asyncio
async def test_end_user_cap_override_beats_key_cap(settings, tmp_path):
    """Issue #1547: a per-user USD cap overrides the key's user_daily_usd_cap (402)."""
    app, store, ledger, headers_a, headers_b = _end_user_app(settings, tmp_path)
    admin = {"Authorization": "Bearer master"}
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        # Key cap is $5/day; alice has spent $1.50 across both shared keys.
        _frontier_spend_user(ledger, "key-a", "alice", 1.0)
        _frontier_spend_user(ledger, "key-b", "alice", 0.5)
        under_key_cap = await client.post(
            "/v1/chat/completions", json=_chat("alice"), headers=headers_a
        )
        assert under_key_cap.status_code == 200

        capped = await client.patch(
            "/v1/daari/users/alice", json={"user_usd_cap": 1.25}, headers=admin
        )
        assert capped.status_code == 200, capped.text
        assert capped.json()["user_usd_cap"] == 1.25

        over = await client.post("/v1/chat/completions", json=_chat("alice"), headers=headers_a)
        over_b = await client.post("/v1/chat/completions", json=_chat("alice"), headers=headers_b)
        bob = await client.post("/v1/chat/completions", json=_chat("bob"), headers=headers_a)

        raised = await client.patch(
            "/v1/daari/users/alice", json={"user_usd_cap": 10.0}, headers=admin
        )
        again = await client.post("/v1/chat/completions", json=_chat("alice"), headers=headers_a)

    for denied in (over, over_b):
        assert denied.status_code == 402, denied.text
        err = denied.json()["error"]
        assert err["type"] == "budget_exceeded"
        assert err["scope"] == "user"
        assert err["user_id"] == "alice"
        assert err["budget_usd"] == 1.25
        assert err["spend_usd"] >= 1.5
    assert bob.status_code == 200
    assert raised.status_code == 200
    assert again.status_code == 200


@pytest.mark.asyncio
async def test_end_user_inventory_paginates_and_is_admin_gated(settings, tmp_path):
    """Issue #1547: GET /v1/daari/users is ledger-derived, paginated, master-key gated."""
    app, store, ledger, headers_a, headers_b = _end_user_app(settings, tmp_path)
    admin = {"Authorization": "Bearer master"}
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        for user in ("alice", "bob", "carol"):
            ok = await client.post("/v1/chat/completions", json=_chat(user), headers=headers_a)
            assert ok.status_code == 200
        _frontier_spend_user(ledger, "key-b", "alice", 0.25)
        await client.patch("/v1/daari/users/carol", json={"blocked": True}, headers=admin)
        await client.patch("/v1/daari/users/dave", json={"user_usd_cap": 2.0}, headers=admin)

        denied = await client.get("/v1/daari/users", headers=headers_a)
        page1 = await client.get("/v1/daari/users?limit=2", headers=admin)
        page2 = await client.get("/v1/daari/users?limit=2&offset=2", headers=admin)
        only_blocked = await client.get("/v1/daari/users?blocked=true", headers=admin)

    assert denied.status_code == 403
    assert page1.status_code == 200, page1.text
    body = page1.json()
    assert body["total"] == 4
    assert body["limit"] == 2 and body["offset"] == 0
    assert body["has_more"] is True
    assert len(body["users"]) == 2
    rest = page2.json()
    assert rest["has_more"] is False
    assert len(rest["users"]) == 2
    rows = {row["user_id"]: row for row in body["users"] + rest["users"]}
    assert set(rows) == {"alice", "bob", "carol", "dave"}
    alice = rows["alice"]
    assert alice["requests"] >= 2
    assert sorted(alice["client_ids"]) == ["key-a", "key-b"]
    assert alice["first_seen"] and alice["last_seen"]
    assert alice["spend"]["today_usd"] == pytest.approx(0.25)
    assert alice["spend"]["lifetime_usd"] == pytest.approx(0.25)
    assert alice["blocked"] is False
    assert rows["carol"]["blocked"] is True
    assert rows["dave"]["requests"] == 0
    assert rows["dave"]["user_usd_cap"] == 2.0
    assert rows["dave"]["first_seen"] is None
    assert "unknown" not in rows
    assert [row["user_id"] for row in only_blocked.json()["users"]] == ["carol"]


@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["local", "frontier"])
async def test_openai_refusal_passthrough_on_chat_and_messages(settings, monkeypatch, source):
    """Upstream `refusal` text reaches chat and Messages clients (#2816)."""
    from tests.unit.test_refusal_passthrough import (
        PARTS,
        REFUSAL,
        _anthropic,
        _deltas,
        _finish_reasons,
        _frontier,
        _local,
    )
    from tests.unit.test_stream_frontier_finish_reason import _LocalIdk

    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)
    router = application.state.ctx.router
    executor = _local() if source == "local" else _LocalIdk()
    mock_all_ollama_executors(monkeypatch, router, executor.execute)
    for attr in ("ollama_l3", "ollama_l4", "ollama_l5"):
        monkeypatch.setattr(getattr(router, attr), "stream", executor.stream)
    if source == "frontier":
        router.frontier = _frontier()
        router.frontier_enabled = True
        router.confidence_threshold = 0.99

    body = {"model": "daari", "messages": [{"role": "user", "content": "explain tides"}]}
    messages = {**body, "max_tokens": 64}
    async with AsyncClient(
        transport=ASGITransport(app=application), base_url="http://test"
    ) as client:
        chat = await client.post("/v1/chat/completions", json=body)
        chat_stream = await client.post("/v1/chat/completions", json={**body, "stream": True})
        msg = await client.post("/v1/messages", json=messages)
        msg_stream = await client.post("/v1/messages", json={**messages, "stream": True})

    assert chat.status_code == 200, chat.text
    choice = chat.json()["choices"][0]
    assert choice["message"]["refusal"] == REFUSAL
    assert choice["finish_reason"] == "stop"
    assert _deltas(chat_stream.text, "refusal") == PARTS
    assert _finish_reasons(chat_stream.text) == ["stop"]
    assert msg.json()["stop_reason"] == "refusal"
    assert msg.json()["content"][-1]["text"] == REFUSAL
    assert _anthropic(msg_stream.text) == (REFUSAL, ["refusal"])


@pytest.mark.asyncio
async def test_budget_headers_count_down_and_402_carries_contract(settings, tmp_path):
    app, ledger, headers = _budgeted_app(settings, tmp_path, daily_usd=1.0)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        first = await client.post(
            "/v1/chat/completions",
            json={"model": "daari", "messages": [{"role": "user", "content": "one"}]},
            headers=headers,
        )
        _frontier_spend(ledger, "key-a", 0.25)
        second = await client.post(
            "/v1/chat/completions",
            json={"model": "daari", "messages": [{"role": "user", "content": "two"}]},
            headers=headers,
        )
        _frontier_spend(ledger, "key-a", 0.75)
        exhausted = await client.post(
            "/v1/chat/completions",
            json={"model": "daari", "messages": [{"role": "user", "content": "three"}]},
            headers=headers,
        )

    assert first.status_code == 200
    assert first.headers["x-daari-budget-remaining"] == "1"
    assert first.headers["x-daari-budget-limit"] == "1"
    assert first.headers["x-daari-budget-window"] == "1d"
    assert first.headers["x-daari-budget-scope"] == "key"
    assert int(first.headers["x-daari-budget-reset"]) > 0
    assert second.status_code == 200
    assert second.headers["x-daari-budget-remaining"] == "0.75"

    assert exhausted.status_code == 402
    assert exhausted.json()["error"]["type"] == "budget_exceeded"
    assert exhausted.headers["x-daari-budget-remaining"] == "0"
    assert exhausted.headers["x-daari-budget-limit"] == "1"
    assert exhausted.headers["x-daari-budget-window"] == "1d"
    assert exhausted.headers["x-daari-budget-reset"] == first.headers["x-daari-budget-reset"]
    assert int(exhausted.headers["retry-after"]) >= 1
    reset_epoch = int(exhausted.headers["x-daari-budget-reset"])
    body_reset = exhausted.json()["error"]["reset_at"]
    from datetime import datetime

    assert int(datetime.fromisoformat(body_reset).timestamp()) == reset_epoch


@pytest.mark.asyncio
async def test_budget_headers_report_tightest_window_across_key_and_team(settings, tmp_path):
    app, ledger, headers = _budgeted_app(settings, tmp_path, daily_usd=5.0, team_month_usd=10.0)
    _frontier_spend(ledger, "key-a", 1.0)
    _frontier_spend(ledger, "key-b", 8.5)  # another team member's spend counts for the team window
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/v1/chat/completions",
            json={"model": "daari", "messages": [{"role": "user", "content": "team"}]},
            headers=headers,
        )
    assert response.status_code == 200
    assert response.headers["x-daari-budget-scope"] == "team"
    assert response.headers["x-daari-budget-window"] == "1mo"
    assert response.headers["x-daari-budget-limit"] == "10"
    assert response.headers["x-daari-budget-remaining"] == "0.5"


@pytest.mark.asyncio
async def test_budget_headers_present_on_streams(settings, tmp_path):
    app, _ledger, headers = _budgeted_app(settings, tmp_path, daily_usd=2.0)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/v1/chat/completions",
            json={
                "model": "daari",
                "stream": True,
                "messages": [{"role": "user", "content": "stream me"}],
            },
            headers=headers,
        )
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert response.headers["x-daari-budget-remaining"] == "2"
    assert response.headers["x-daari-budget-window"] == "1d"


@pytest.mark.asyncio
async def test_no_budget_means_no_budget_headers(settings, tmp_path):
    app, _ledger, headers = _budgeted_app(settings, tmp_path, daily_usd=0.0)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        virtual = await client.post(
            "/v1/chat/completions",
            json={"model": "daari", "messages": [{"role": "user", "content": "free"}]},
            headers=headers,
        )
        master = await client.post(
            "/v1/chat/completions",
            json={"model": "daari", "messages": [{"role": "user", "content": "master"}]},
            headers={"Authorization": "Bearer master"},
        )
    for response in (virtual, master):
        assert response.status_code == 200
        assert not any(name.startswith("x-daari-budget") for name in response.headers)


@pytest.mark.asyncio
async def test_shadow_sampled_tier_decision_records_divergence(app, monkeypatch):
    """Issue #318: a sampled L3 answer is replayed at the top local tier in the
    background; divergence lands in learn stats + report, the client sees nothing."""
    import asyncio

    class AnswerEmbedder:
        async def embed(self, text: str) -> list[float] | None:
            return [1.0, 0.0] if "small-model" in text else [0.0, 1.0]

    router = app.state.ctx.router
    router.semantic_cache.embedder = AnswerEmbedder()
    router.tier_shadow_sample_rate = 1.0
    seen_models: list[str] = []

    async def by_model(request: InternalRequest) -> InternalResponse:
        seen_models.append(request.model)
        content = "small-model answer" if request.model == "llama3.2:3b" else "big-model answer"
        return InternalResponse(
            content=content,
            model=request.model,
            daari_meta=DaariMeta(tier="L3", executor="ollama", provider_id="ollama", latency_ms=2),
        )

    mock_all_ollama_executors(monkeypatch, router, by_model)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        served = await client.post(
            "/v1/chat/completions",
            json={"model": "daari", "messages": [{"role": "user", "content": "Define a mutex"}]},
            headers=META_HEADERS,
        )
        assert served.json()["daari_meta"]["tier"] == "L3"
        assert served.json()["choices"][0]["message"]["content"] == "small-model answer"
        await asyncio.gather(*router._shadow_tasks)

        stats = await client.get("/v1/daari/learn/stats")
        report = await client.get("/v1/daari/report")
        metrics = await client.get("/v1/daari/stats")

    assert seen_models == ["llama3.2:3b", "llama3.1:70b"]
    tier_shadow = stats.json()["tier_shadow"]
    assert sum(row["samples"] for row in tier_shadow.values()) == 1
    assert sum(row["agreements"] for row in tier_shadow.values()) == 0
    assert report.json()["tier_divergence"] == tier_shadow
    # Only the served L3 answer is a learned-routing outcome; the shadow run is not.
    outcomes = stats.json()["categories"]
    assert {tier for rows in outcomes.values() for tier in rows} == {"L3"}
    assert metrics.status_code == 200


@pytest.mark.asyncio
async def test_shadow_rules_copy_session_sample_without_changing_response(app, monkeypatch):
    """Issue #2782: a matching session is copied to the rule target in the background."""
    class AnswerEmbedder:
        async def embed(self, text: str) -> list[float] | None:
            return [1.0, 0.0] if "small-model" in text else [0.0, 1.0]

    router = app.state.ctx.router
    router.semantic_cache.embedder = AnswerEmbedder()
    router.shadow_rules = [
        {
            "id": "cutover-local",
            "source": "*",
            "target": "L5",
            "sample_percent": 100,
        }
    ]
    seen_models: list[str] = []

    async def by_model(request: InternalRequest) -> InternalResponse:
        seen_models.append(request.model)
        content = "small-model answer" if request.model == "llama3.2:3b" else "big-model answer"
        return InternalResponse(
            content=content,
            model=request.model,
            daari_meta=DaariMeta(tier="L3", executor="ollama", provider_id="ollama", latency_ms=2),
        )

    mock_all_ollama_executors(monkeypatch, router, by_model)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        served = await client.post(
            "/v1/chat/completions",
            json={"model": "daari", "messages": [{"role": "user", "content": "Define a mutex"}]},
            headers={**META_HEADERS, "X-Daari-Session": "sess-cutover"},
        )
        assert served.json()["daari_meta"]["tier"] == "L3"
        assert served.json()["choices"][0]["message"]["content"] == "small-model answer"
        await asyncio.gather(*router._shadow_tasks)
        stats = await client.get("/v1/daari/stats")
        trace = await client.get(f"/v1/daari/traces/{served.json()['daari_meta']['trace_id']}")

    assert "llama3.1:70b" in seen_models
    assert stats.json()["shadow_rules"]["cutover-local"]["samples"] == 1
    assert any(step.get("step") == "shadow_rule" for step in trace.json()["steps"])


@pytest.mark.asyncio
async def test_openai_stream_emits_keepalive_before_first_chunk(keepalive_app, monkeypatch):
    async def delayed_chunks(_request: InternalRequest, *, outcome=None):
        await asyncio.sleep(KEEPALIVE_DELAY)
        yield 'data: {"choices":[{"index":0,"delta":{"content":"ok"}}]}\n\n'
        yield "data: [DONE]\n\n"

    monkeypatch.setattr(keepalive_app.state.ctx.router, "stream_openai_chunks", delayed_chunks)
    transport = ASGITransport(app=keepalive_app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/v1/chat/completions",
            json={
                "model": "llama3.2:3b",
                "stream": True,
                "messages": [{"role": "user", "content": "keepalive smoke"}],
            },
        )

    assert response.status_code == 200
    text = response.text
    assert SSE_KEEPALIVE_FRAME.strip() in text or ": keepalive" in text
    assert text.index(": keepalive") < text.index("data:")
    # #278: headers left on the keepalive frame, before the router chose a tier.
    assert "x-daari-tier" not in response.headers
    assert "x-daari-response-cost" not in response.headers


@pytest.mark.asyncio
async def test_anthropic_stream_emits_keepalive_before_first_chunk(keepalive_app, monkeypatch):
    async def delayed_events(_request: InternalRequest, *, outcome=None):
        await asyncio.sleep(KEEPALIVE_DELAY)
        yield 'event: content_block_delta\ndata: {"type":"content_block_delta","index":0,"delta":{"type":"text_delta","text":"ok"}}\n\n'
        yield 'event: message_stop\ndata: {"type":"message_stop"}\n\n'

    monkeypatch.setattr(keepalive_app.state.ctx.router, "stream_anthropic_events", delayed_events)
    transport = ASGITransport(app=keepalive_app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/v1/messages",
            json={
                "model": "llama3.2:3b",
                "stream": True,
                "max_tokens": 32,
                "messages": [{"role": "user", "content": "keepalive smoke"}],
            },
        )

    assert response.status_code == 200
    text = response.text
    assert ": keepalive" in text
    assert text.index(": keepalive") < text.index("event:")


@pytest.mark.asyncio
async def test_responses_stream_emits_keepalive_before_model_chunk(keepalive_app, monkeypatch):
    async def delayed_chunks(_request: InternalRequest):
        await asyncio.sleep(KEEPALIVE_DELAY)
        yield 'data: {"choices":[{"index":0,"delta":{"content":"ok"}}]}\n\n'
        yield "data: [DONE]\n\n"

    monkeypatch.setattr(keepalive_app.state.ctx.router, "stream_openai_chunks", delayed_chunks)
    transport = ASGITransport(app=keepalive_app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/v1/responses",
            json={
                "model": "llama3.2:3b",
                "stream": True,
                "input": "keepalive smoke",
            },
        )

    assert response.status_code == 200
    text = response.text
    assert ": keepalive" in text
    assert text.index(": keepalive") < text.index("response.output_text.delta")


@pytest.mark.asyncio
async def test_ollama_facade_stream_emits_keepalive_before_first_line(keepalive_app, monkeypatch):
    async def delayed_chunks(_request: InternalRequest):
        await asyncio.sleep(KEEPALIVE_DELAY)
        yield 'data: {"choices":[{"index":0,"delta":{"content":"streamed"}}]}\n\n'
        yield "data: [DONE]\n\n"

    monkeypatch.setattr(keepalive_app.state.ctx.router, "stream_openai_chunks", delayed_chunks)
    transport = ASGITransport(app=keepalive_app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/api/chat",
            json={
                "model": "llama3.2:3b",
                "stream": True,
                "messages": [{"role": "user", "content": "keepalive smoke"}],
            },
        )

    assert response.status_code == 200
    body = response.text
    assert body.startswith("\n") or "\n\n" in body[:4]
    assert "streamed" in body


@pytest.mark.asyncio
async def test_reasoning_effort_accepted_and_recorded(app, monkeypatch):
    """#297: reasoning_effort is not dropped; daari_meta records it."""

    async def fake_execute(request: InternalRequest) -> InternalResponse:
        assert request.sampling.reasoning_effort == "high"
        return InternalResponse(
            content="ok",
            model="llama3.2:3b",
            daari_meta=DaariMeta(
                tier="L3",
                executor="ollama",
                provider_id="ollama",
                latency_ms=5,
            ),
        )

    monkeypatch.setattr(app.state.ctx.router.ollama, "execute", fake_execute)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/v1/chat/completions",
            json={
                "model": "llama3.2:3b",
                "messages": [{"role": "user", "content": "reason carefully"}],
                "reasoning_effort": "high",
            },
            headers=META_HEADERS,
        )
    assert response.status_code == 200
    assert response.json()["daari_meta"]["reasoning_effort"] == "high"


@pytest.mark.asyncio
async def test_signal_override_reasoning_effort_precedence(settings, monkeypatch):
    """#2162: signal_overrides sets effort only when the client omitted it."""
    from daari.config.settings import SignalOverrideRule

    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    settings.routing.signal_overrides = [
        SignalOverrideRule(
            id="trivial-minimal",
            match={"complexity": "trivial"},
            reasoning_effort="minimal",
        )
    ]
    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)

    async def fake_execute(request: InternalRequest) -> InternalResponse:
        return InternalResponse(
            content="ok",
            model="llama3.2:3b",
            daari_meta=DaariMeta(
                tier="L3",
                executor="ollama",
                provider_id="ollama",
                latency_ms=5,
                reasoning_effort=request.sampling.reasoning_effort,
            ),
        )

    mock_all_ollama_executors(monkeypatch, application.state.ctx.router, fake_execute)
    transport = ASGITransport(app=application)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        omitted = await client.post(
            "/v1/chat/completions",
            json={
                "model": "daari",
                "messages": [{"role": "user", "content": "hi"}],
                "stream": False,
            },
            headers=META_HEADERS,
        )
        explicit = await client.post(
            "/v1/chat/completions",
            json={
                "model": "daari",
                "messages": [{"role": "user", "content": "hi"}],
                "reasoning_effort": "high",
                "stream": False,
            },
            headers=META_HEADERS,
        )

    assert omitted.status_code == 200
    assert omitted.json()["daari_meta"]["reasoning_effort"] == "minimal"
    assert explicit.status_code == 200
    assert explicit.json()["daari_meta"]["reasoning_effort"] == "high"


@pytest.mark.asyncio
async def test_reasoning_effort_mapped_on_thinking_local_tier(settings, monkeypatch):
    """#297: thinking-capable local models get Ollama think= from effort."""
    settings.models.l3 = "gpt-oss:20b"
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    settings.routing.max_tier_for_chat = "L3"
    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)
    captured: list[InternalRequest] = []

    async def fake_execute(request: InternalRequest) -> InternalResponse:
        captured.append(request)
        # Exercise the real payload builder for think mapping.
        payload = application.state.ctx.router.ollama._payload(request, "gpt-oss:20b", stream=False)
        assert payload.get("think") == "medium"
        return InternalResponse(
            content="thoughtful",
            model="gpt-oss:20b",
            daari_meta=DaariMeta(
                tier="L3",
                executor="ollama",
                provider_id="ollama",
                latency_ms=5,
            ),
        )

    monkeypatch.setattr(application.state.ctx.router.ollama, "execute", fake_execute)
    transport = ASGITransport(app=application)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/v1/chat/completions",
            json={
                "model": "daari",
                "messages": [{"role": "user", "content": "hello there friend"}],
                "reasoning_effort": "medium",
            },
            headers=META_HEADERS,
        )
    assert response.status_code == 200
    assert captured[0].sampling.reasoning_effort == "medium"


@pytest.mark.asyncio
async def test_reasoning_effort_forwarded_on_frontier_fallback(settings, monkeypatch):
    """#297: L6 openai_payload includes reasoning_effort unchanged."""
    settings.frontier.enabled = True
    settings.frontier.confidence_threshold = 0.99
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)

    async def short_local(request: InternalRequest) -> InternalResponse:
        return InternalResponse(
            content="no",
            model="llama3.2:3b",
            daari_meta=DaariMeta(
                tier="L3",
                executor="ollama",
                provider_id="ollama",
                latency_ms=1,
            ),
        )

    frontier_bodies: list[dict] = []

    async def fake_l6(
        request: InternalRequest,
        *,
        escalated_from: str,
        local_confidence: float,
    ) -> InternalResponse:
        from daari.router.frontier import FrontierExecutor

        # Use the real payload builder against a stub executor.
        stub = FrontierExecutor(
            api_key="sk-test",
            base_url="https://api.openai.com/v1",
            default_model="gpt-4o-mini",
            provider="openai",
        )
        frontier_bodies.append(stub._openai_payload(request, stream=False))
        return InternalResponse(
            content="Frontier answer with enough detail for the user.",
            model="gpt-4o-mini",
            daari_meta=DaariMeta(
                tier="L6",
                executor="frontier",
                provider_id="openai",
                latency_ms=20,
                escalated_from=escalated_from,
                confidence=local_confidence,
            ),
        )

    for tier in ("ollama_l3", "ollama_l4", "ollama_l5"):
        monkeypatch.setattr(getattr(application.state.ctx.router, tier), "execute", short_local)
    monkeypatch.setattr(application.state.ctx.router.frontier, "execute", fake_l6)

    transport = ASGITransport(app=application)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/v1/chat/completions",
            json={
                "model": "daari",
                "messages": [{"role": "user", "content": "escalate please"}],
                "reasoning_effort": "high",
            },
            headers=META_HEADERS,
        )
    assert response.status_code == 200
    assert response.json()["daari_meta"]["tier"] == "L6"
    assert frontier_bodies[0]["reasoning_effort"] == "high"


@pytest.mark.asyncio
async def test_nonstream_frontier_openai_payload_includes_tools(settings, monkeypatch):
    """#1006: non-stream L6 OpenAI payload carries tools (parity with stream)."""
    settings.frontier.enabled = True
    settings.frontier.confidence_threshold = 0.99
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)

    async def short_local(request: InternalRequest) -> InternalResponse:
        return InternalResponse(
            content="no",
            model="llama3.2:3b",
            daari_meta=DaariMeta(
                tier="L3",
                executor="ollama",
                provider_id="ollama",
                latency_ms=1,
            ),
        )

    frontier_bodies: list[dict] = []
    tools = [
        {
            "type": "function",
            "function": {"name": "lookup", "parameters": {"type": "object"}},
        }
    ]

    async def fake_l6(
        request: InternalRequest,
        *,
        escalated_from: str,
        local_confidence: float,
    ) -> InternalResponse:
        from daari.router.frontier import FrontierExecutor

        stub = FrontierExecutor(
            api_key="sk-test",
            base_url="https://api.openai.com/v1",
            default_model="gpt-4o-mini",
            provider="openai",
        )
        frontier_bodies.append(stub._openai_payload(request, stream=False))
        return InternalResponse(
            content="Frontier answer with enough detail for the user.",
            model="gpt-4o-mini",
            daari_meta=DaariMeta(
                tier="L6",
                executor="frontier",
                provider_id="openai",
                latency_ms=20,
                escalated_from=escalated_from,
                confidence=local_confidence,
            ),
        )

    for tier in ("ollama_l3", "ollama_l4", "ollama_l5"):
        monkeypatch.setattr(getattr(application.state.ctx.router, tier), "execute", short_local)
    monkeypatch.setattr(application.state.ctx.router.frontier, "execute", fake_l6)

    transport = ASGITransport(app=application)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/v1/chat/completions",
            json={
                "model": "daari",
                "stream": False,
                "messages": [{"role": "user", "content": "use lookup please"}],
                "tools": tools,
                "tool_choice": "required",
            },
            headers={**META_HEADERS, "X-Daari-No-Cache": "true", "X-Daari-Tools": "passthrough"},
        )
    assert response.status_code == 200
    assert response.json()["daari_meta"]["tier"] == "L6"
    assert frontier_bodies[0]["tools"] == tools
    assert frontier_bodies[0]["tool_choice"] == "required"


@pytest.mark.asyncio
async def test_local_chat_sets_dropped_params_header(settings, monkeypatch):
    """#1032: local tier surfaces x-daari-dropped-params for unsupported knobs."""
    from daari.gateway.cost_headers import DROPPED_PARAMS_HEADER

    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    settings.routing.max_tier_for_chat = "L3"
    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)

    async def local_ok(request: InternalRequest) -> InternalResponse:
        return InternalResponse(
            content="ok with enough length to avoid confidence escalation.",
            model="llama3.2:3b",
            daari_meta=DaariMeta(
                tier="L3",
                executor="ollama",
                provider_id="ollama",
                latency_ms=5,
            ),
        )

    monkeypatch.setattr(application.state.ctx.router.ollama, "execute", local_ok)
    for attr in ("ollama_l3", "ollama_l4", "ollama_l5"):
        executor = getattr(application.state.ctx.router, attr, None)
        if executor is not None:
            monkeypatch.setattr(executor, "execute", local_ok)

    transport = ASGITransport(app=application)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/v1/chat/completions",
            json={
                "model": "daari",
                "messages": [{"role": "user", "content": "hello there"}],
                "logprobs": True,
                "store": True,
            },
            headers=META_HEADERS,
        )
    assert response.status_code == 200, response.text
    assert response.json()["daari_meta"]["tier"] == "L3"
    dropped = response.headers.get(DROPPED_PARAMS_HEADER)
    assert dropped is not None
    names = dropped.split(",")
    assert "logprobs" in names
    assert "store" in names


@pytest.mark.asyncio
async def test_frontier_omits_dropped_params_header(settings, monkeypatch):
    """#1032: L6 serves omit x-daari-dropped-params when frontier honors knobs."""
    from daari.gateway.cost_headers import DROPPED_PARAMS_HEADER

    settings.frontier.enabled = True
    settings.frontier.confidence_threshold = 0.99
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)

    async def short_local(request: InternalRequest) -> InternalResponse:
        return InternalResponse(
            content="no",
            model="llama3.2:3b",
            daari_meta=DaariMeta(
                tier="L3",
                executor="ollama",
                provider_id="ollama",
                latency_ms=1,
            ),
        )

    async def fake_l6(
        request: InternalRequest,
        *,
        escalated_from: str,
        local_confidence: float,
    ) -> InternalResponse:
        return InternalResponse(
            content="Frontier answer with enough detail for the user.",
            model="gpt-4o-mini",
            daari_meta=DaariMeta(
                tier="L6",
                executor="frontier",
                provider_id="openai",
                latency_ms=20,
                escalated_from=escalated_from,
                confidence=local_confidence,
            ),
        )

    for tier in ("ollama_l3", "ollama_l4", "ollama_l5"):
        monkeypatch.setattr(getattr(application.state.ctx.router, tier), "execute", short_local)
    monkeypatch.setattr(application.state.ctx.router.frontier, "execute", fake_l6)

    transport = ASGITransport(app=application)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/v1/chat/completions",
            json={
                "model": "daari",
                "messages": [{"role": "user", "content": "escalate please"}],
                "logprobs": True,
            },
            headers=META_HEADERS,
        )
    assert response.status_code == 200, response.text
    assert response.json()["daari_meta"]["tier"] == "L6"
    assert DROPPED_PARAMS_HEADER not in response.headers


@pytest.mark.asyncio
async def test_anthropic_2026_10_21_omits_and_strips_sampling_on_l6(settings, monkeypatch):
    """#1849: API version 2026-10-21 must not put sampling knobs on L6 Anthropic."""
    settings.frontier.enabled = True
    settings.frontier.confidence_threshold = 0.99
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)

    async def short_local(request: InternalRequest) -> InternalResponse:
        return InternalResponse(
            content="no",
            model="llama3.2:3b",
            daari_meta=DaariMeta(
                tier="L3",
                executor="ollama",
                provider_id="ollama",
                latency_ms=1,
            ),
        )

    frontier_bodies: list[dict] = []
    dropped_lists: list[list[str]] = []

    async def fake_l6(
        request: InternalRequest,
        *,
        escalated_from: str,
        local_confidence: float,
    ) -> InternalResponse:
        from daari.router.frontier import FrontierExecutor

        # Build the Anthropic L6 body the same way a Claude frontier slot would.
        stub = FrontierExecutor(
            api_key="sk-ant-test",
            base_url="https://api.anthropic.com",
            default_model="claude-sonnet-4-0",
            provider="anthropic",
        )
        body = stub._anthropic_payload(request, stream=False)
        frontier_bodies.append(body)
        compat = stub.last_param_compat
        dropped_lists.append(list(compat.dropped_params) if compat else [])
        return InternalResponse(
            content="Frontier answer with enough detail for the user.",
            model="claude-sonnet-4-0",
            daari_meta=DaariMeta(
                tier="L6",
                executor="frontier",
                provider_id="anthropic",
                latency_ms=20,
                escalated_from=escalated_from,
                confidence=local_confidence,
                dropped_params=list(compat.dropped_params) if compat else None,
            ),
        )

    for tier in ("ollama_l3", "ollama_l4", "ollama_l5"):
        monkeypatch.setattr(getattr(application.state.ctx.router, tier), "execute", short_local)
    monkeypatch.setattr(application.state.ctx.router.frontier, "execute", fake_l6)

    transport = ASGITransport(app=application)
    headers = {
        "anthropic-version": "2026-10-21",
        "x-api-key": "test-key",
        "X-Daari-No-Cache": "true",
    }
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        omitted = await client.post(
            "/v1/messages",
            json={
                "model": "daari",
                "messages": [{"role": "user", "content": "escalate please"}],
                "max_tokens": 64,
            },
            headers=headers,
        )
        with_temp = await client.post(
            "/v1/messages",
            json={
                "model": "daari",
                "messages": [{"role": "user", "content": "escalate with temp"}],
                "max_tokens": 64,
                "temperature": 0.55,
                "top_p": 0.8,
                "top_k": 12,
            },
            headers=headers,
        )

    assert omitted.status_code == 200, omitted.text
    assert with_temp.status_code == 200, with_temp.text
    assert omitted.json()["daari_meta"]["tier"] == "L6"
    assert with_temp.json()["daari_meta"]["tier"] == "L6"
    assert len(frontier_bodies) == 2
    assert "temperature" not in frontier_bodies[0]
    assert "top_p" not in frontier_bodies[0]
    assert "top_k" not in frontier_bodies[0]
    assert "temperature" not in frontier_bodies[1]
    assert "top_p" not in frontier_bodies[1]
    assert "top_k" not in frontier_bodies[1]
    for name in ("temperature", "top_p", "top_k"):
        assert name in dropped_lists[1]


@pytest.mark.asyncio
async def test_anthropic_2026_10_21_strips_documents_and_citations_on_l6(
    settings, monkeypatch
):
    """#1891: API version 2026-10-21 strips assistant documents + user citations."""
    settings.frontier.enabled = True
    settings.frontier.confidence_threshold = 0.99
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)

    banned_messages = [
        {
            "role": "assistant",
            "content": [
                {"type": "text", "text": "see attached"},
                {
                    "type": "document",
                    "source": {
                        "type": "base64",
                        "media_type": "application/pdf",
                        "data": "AQID",
                    },
                },
            ],
        },
        {
            "role": "user",
            "content": [
                {
                    "type": "text",
                    "text": "quoted",
                    "citations": [{"type": "char_location", "cited_text": "x"}],
                }
            ],
        },
    ]

    async def short_local(request: InternalRequest) -> InternalResponse:
        return InternalResponse(
            content="no",
            model="llama3.2:3b",
            daari_meta=DaariMeta(
                tier="L3",
                executor="ollama",
                provider_id="ollama",
                latency_ms=1,
            ),
        )

    frontier_bodies: list[dict] = []
    soft_kinds: list[str] = []

    async def fake_l6(
        request: InternalRequest,
        *,
        escalated_from: str,
        local_confidence: float,
    ) -> InternalResponse:
        from daari.observability.metrics import Metrics
        from daari.router import frontier as frontier_mod
        from daari.router.frontier import FrontierExecutor

        metrics = Metrics()
        stub = FrontierExecutor(
            api_key="sk-ant-test",
            base_url="https://api.anthropic.com",
            default_model="claude-sonnet-4-0",
            provider="anthropic",
            metrics=metrics,
        )
        prev = frontier_mod.to_anthropic_payload

        def fake_to_anthropic_payload(req, **kwargs):
            import copy

            return {
                "model": "claude-sonnet-4-0",
                "messages": copy.deepcopy(banned_messages),
                "max_tokens": 64,
                "stream": False,
            }

        frontier_mod.to_anthropic_payload = fake_to_anthropic_payload
        try:
            body = stub._anthropic_payload(request, stream=False)
        finally:
            frontier_mod.to_anthropic_payload = prev
        frontier_bodies.append(body)
        soft_kinds.extend(k for k, v in metrics.soft_warnings.items() if v)
        meta = DaariMeta(
            tier="L6",
            executor="frontier",
            provider_id="anthropic",
            latency_ms=20,
            escalated_from=escalated_from,
            confidence=local_confidence,
        )
        stub._apply_param_compat_meta(meta)
        return InternalResponse(
            content="Frontier answer with enough detail for the user.",
            model="claude-sonnet-4-0",
            daari_meta=meta,
        )

    for tier in ("ollama_l3", "ollama_l4", "ollama_l5"):
        monkeypatch.setattr(getattr(application.state.ctx.router, tier), "execute", short_local)
    monkeypatch.setattr(application.state.ctx.router.frontier, "execute", fake_l6)

    transport = ASGITransport(app=application)
    headers = {
        "anthropic-version": "2026-10-21",
        "x-api-key": "test-key",
        "X-Daari-No-Cache": "true",
    }
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        new_ver = await client.post(
            "/v1/messages",
            json={
                "model": "daari",
                "messages": [{"role": "user", "content": "escalate please"}],
                "max_tokens": 64,
            },
            headers=headers,
        )
        legacy = await client.post(
            "/v1/messages",
            json={
                "model": "daari",
                "messages": [{"role": "user", "content": "escalate legacy"}],
                "max_tokens": 64,
            },
            headers={
                "anthropic-version": "2023-06-01",
                "x-api-key": "test-key",
                "X-Daari-No-Cache": "true",
            },
        )

    assert new_ver.status_code == 200, new_ver.text
    assert legacy.status_code == 200, legacy.text
    assert len(frontier_bodies) == 2
    stripped, kept = frontier_bodies
    assert all(b.get("type") != "document" for b in stripped["messages"][0]["content"])
    assert "citations" not in stripped["messages"][1]["content"][0]
    assert any(b.get("type") == "document" for b in kept["messages"][0]["content"])
    assert "citations" in kept["messages"][1]["content"][0]
    assert "anthropic_document_stripped" in soft_kinds
    assert "anthropic_citations_stripped" in soft_kinds
    warning = (new_ver.json().get("daari_meta") or {}).get("warning") or ""
    assert "anthropic_document_stripped" in warning
    assert "anthropic_citations_stripped" in warning


@pytest.mark.asyncio
async def test_input_audio_escalates_to_l6_with_openai_payload(settings, monkeypatch):
    """#1000: chat input_audio reaches L6 OpenAI payload (integration pin)."""
    import base64

    # Stable tiny WAV (RIFF header + silence) — matches unit fixture shape.
    tiny_wav = base64.b64encode(b"RIFF" + b"\x00" * 36 + b"data" + b"\x00" * 8).decode()

    settings.frontier.enabled = True
    settings.frontier.model = "gpt-4o-mini"
    settings.frontier.confidence_threshold = 0.99
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)

    async def short_local(request: InternalRequest) -> InternalResponse:
        return InternalResponse(
            content="no",
            model="llama3.2:3b",
            daari_meta=DaariMeta(
                tier="L3",
                executor="ollama",
                provider_id="ollama",
                latency_ms=1,
            ),
        )

    frontier_bodies: list[dict] = []

    async def fake_l6(
        request: InternalRequest,
        *,
        escalated_from: str,
        local_confidence: float,
    ) -> InternalResponse:
        from daari.router.frontier import FrontierExecutor

        stub = FrontierExecutor(
            api_key="sk-test",
            base_url="https://api.openai.com/v1",
            default_model="gpt-4o-mini",
            provider="openai",
        )
        frontier_bodies.append(stub._openai_payload(request, stream=False))
        return InternalResponse(
            content="Frontier heard the audio turn with enough detail.",
            model="gpt-4o-mini",
            daari_meta=DaariMeta(
                tier="L6",
                executor="frontier",
                provider_id="openai",
                latency_ms=20,
                escalated_from=escalated_from,
                confidence=local_confidence,
            ),
        )

    for tier in ("ollama_l3", "ollama_l4", "ollama_l5"):
        monkeypatch.setattr(getattr(application.state.ctx.router, tier), "execute", short_local)
    monkeypatch.setattr(application.state.ctx.router.frontier, "execute", fake_l6)

    transport = ASGITransport(app=application)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/v1/chat/completions",
            json={
                "model": "daari",
                "messages": [
                    {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": "what did I say?"},
                            {
                                "type": "input_audio",
                                "input_audio": {"data": tiny_wav, "format": "wav"},
                            },
                        ],
                    }
                ],
            },
            headers=META_HEADERS,
        )
    assert response.status_code == 200, response.text
    assert response.json()["daari_meta"]["tier"] == "L6"
    assert frontier_bodies, "frontier payload must be recorded"
    content = frontier_bodies[0]["messages"][0]["content"]
    assert isinstance(content, list)
    audio_parts = [p for p in content if p.get("type") == "input_audio"]
    assert len(audio_parts) == 1
    assert audio_parts[0]["input_audio"]["data"] == tiny_wav
    assert audio_parts[0]["input_audio"]["format"] == "wav"


@pytest.mark.asyncio
async def test_input_audio_asr_injects_transcript_on_local_tier(settings, monkeypatch):
    """#1000: with asr.base_url mocked, local-tier prompt contains the transcript."""
    import base64
    import json as _json

    import httpx

    from daari.gateway import transcriptions

    tiny_wav = base64.b64encode(b"RIFF" + b"\x00" * 36 + b"data" + b"\x00" * 8).decode()

    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    settings.routing.max_tier_for_chat = "L3"
    settings.asr.base_url = "http://asr.local/v1"
    settings.asr.model = "whisper"

    ollama_bodies: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/audio/transcriptions"):
            return httpx.Response(200, json={"text": "hello from audio"})
        ollama_bodies.append(_json.loads(request.content))
        return httpx.Response(200, json={"message": {"content": MOCK_MODEL_CONTENT}})

    transport_mock = httpx.MockTransport(handler)
    transcriptions._http = None
    real = httpx.AsyncClient

    class Patched(real):
        def __init__(self, *args, **kwargs):
            if kwargs.get("transport") is None:
                kwargs["transport"] = transport_mock
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", Patched)
    monkeypatch.setattr("daari.gateway.transcriptions.httpx.AsyncClient", Patched)

    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)

    transport = ASGITransport(app=application)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/v1/chat/completions",
            json={
                "model": "daari",
                "messages": [
                    {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": "what did I say?"},
                            {
                                "type": "input_audio",
                                "input_audio": {"data": tiny_wav, "format": "wav"},
                            },
                        ],
                    }
                ],
            },
            headers=META_HEADERS,
        )
    assert response.status_code == 200, response.text
    assert ollama_bodies, "local tier must be called"
    prompt = ollama_bodies[0]["messages"][0]["content"]
    assert "hello from audio" in prompt


@pytest.mark.asyncio
async def test_stall_escalation_lands_one_tier_higher(settings, monkeypatch):
    """Three identical tool calls bump a short prompt from L3 to L4."""
    settings.routing.stall_escalation.enabled = True
    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)
    seen: list[str] = []

    def bind(tier: str, model: str):
        async def fake_execute(request: InternalRequest, _model: str = model) -> InternalResponse:
            seen.append(_model)
            return InternalResponse(
                content="A confident answer with plenty of length to avoid escalation.",
                model=_model,
                daari_meta=DaariMeta(
                    tier=tier,
                    executor="ollama",
                    provider_id="ollama",
                    model=_model,
                    latency_ms=1,
                ),
            )

        return fake_execute

    monkeypatch.setattr(
        application.state.ctx.router.ollama_l3, "execute", bind("L3", "llama3.2:3b")
    )
    monkeypatch.setattr(
        application.state.ctx.router.ollama_l4, "execute", bind("L4", "llama3.1:8b")
    )

    messages = [{"role": "user", "content": "hi"}]
    for index in range(3):
        messages.append(
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": f"call_{index}",
                        "type": "function",
                        "function": {"name": "read_file", "arguments": '{"path": "a.py"}'},
                    }
                ],
            }
        )
        messages.append(
            {"role": "tool", "content": "print('hello')", "tool_call_id": f"call_{index}"}
        )

    transport = ASGITransport(app=application)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        stalled = await client.post(
            "/v1/chat/completions",
            json={"model": "daari", "messages": messages, "tools": _demo_tools()},
            headers={**META_HEADERS, "X-Daari-No-Cache": "true"},
        )
        fresh = await client.post(
            "/v1/chat/completions",
            json={"model": "daari", "messages": [{"role": "user", "content": "hi"}]},
            headers={**META_HEADERS, "X-Daari-No-Cache": "true"},
        )

    assert stalled.status_code == 200
    assert stalled.json()["daari_meta"]["tier"] == "L4"
    assert fresh.json()["daari_meta"]["tier"] == "L3"
    assert seen == ["llama3.1:8b", "llama3.2:3b"]


@pytest.mark.asyncio
async def test_phase_routing_explore_drops_one_tier(settings, monkeypatch):
    """Explore-phase tool history routes a long prompt one tier below L4."""
    settings.routing.phase_routing.enabled = True
    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)
    seen: list[str] = []

    def bind(tier: str, model: str):
        async def fake_execute(request: InternalRequest, _model: str = model) -> InternalResponse:
            seen.append(_model)
            return InternalResponse(
                content="A confident answer with plenty of length to avoid escalation.",
                model=_model,
                daari_meta=DaariMeta(
                    tier=tier,
                    executor="ollama",
                    provider_id="ollama",
                    model=_model,
                    latency_ms=1,
                ),
            )

        return fake_execute

    monkeypatch.setattr(
        application.state.ctx.router.ollama_l3, "execute", bind("L3", "llama3.2:3b")
    )
    monkeypatch.setattr(
        application.state.ctx.router.ollama_l4, "execute", bind("L4", "llama3.1:8b")
    )

    long_user = "please explain this " + "word " * 300
    messages: list[dict] = [{"role": "user", "content": long_user}]
    for index, name in enumerate(("read_file", "list_dir", "search_code")):
        messages.append(
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": f"call_{index}",
                        "type": "function",
                        "function": {"name": name, "arguments": "{}"},
                    }
                ],
            }
        )
        messages.append({"role": "tool", "content": "ok", "tool_call_id": f"call_{index}"})

    transport = ASGITransport(app=application)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        explore = await client.post(
            "/v1/chat/completions",
            json={"model": "daari", "messages": messages, "tools": _demo_tools()},
            headers={**META_HEADERS, "X-Daari-No-Cache": "true"},
        )
        plain = await client.post(
            "/v1/chat/completions",
            json={"model": "daari", "messages": [{"role": "user", "content": long_user}]},
            headers={**META_HEADERS, "X-Daari-No-Cache": "true"},
        )

    assert explore.status_code == 200
    assert explore.json()["daari_meta"]["tier"] == "L3"
    assert plain.json()["daari_meta"]["tier"] == "L4"
    assert seen == ["llama3.2:3b", "llama3.1:8b"]


@pytest.mark.asyncio
async def test_phase_routing_stall_overrides_explore_downgrade(settings, monkeypatch):
    """Stall escalation beats an explore-phase downgrade."""
    settings.routing.phase_routing.enabled = True
    settings.routing.stall_escalation.enabled = True
    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)
    seen: list[str] = []

    def bind(tier: str, model: str):
        async def fake_execute(request: InternalRequest, _model: str = model) -> InternalResponse:
            seen.append(_model)
            return InternalResponse(
                content="A confident answer with plenty of length to avoid escalation.",
                model=_model,
                daari_meta=DaariMeta(
                    tier=tier,
                    executor="ollama",
                    provider_id="ollama",
                    model=_model,
                    latency_ms=1,
                ),
            )

        return fake_execute

    monkeypatch.setattr(
        application.state.ctx.router.ollama_l3, "execute", bind("L3", "llama3.2:3b")
    )
    monkeypatch.setattr(
        application.state.ctx.router.ollama_l4, "execute", bind("L4", "llama3.1:8b")
    )

    # Long prompt → L4; explore would drop to L3; three identical reads stall back to L4.
    long_user = "please explain this " + "word " * 300
    messages: list[dict] = [{"role": "user", "content": long_user}]
    for index in range(3):
        messages.append(
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": f"call_{index}",
                        "type": "function",
                        "function": {"name": "read_file", "arguments": '{"path": "a.py"}'},
                    }
                ],
            }
        )
        messages.append(
            {"role": "tool", "content": "print('hello')", "tool_call_id": f"call_{index}"}
        )

    transport = ASGITransport(app=application)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/v1/chat/completions",
            json={"model": "daari", "messages": messages, "tools": _demo_tools()},
            headers={**META_HEADERS, "X-Daari-No-Cache": "true"},
        )

    assert response.status_code == 200
    assert response.json()["daari_meta"]["tier"] == "L4"
    assert seen == ["llama3.1:8b"]


@pytest.mark.asyncio
async def test_session_affinity_pins_tool_continuation_and_reroutes_new_user(settings, monkeypatch):
    """A tool-result turn stays on the pinned model; a new user turn re-routes."""
    settings.routing.session_affinity = True
    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)
    seen: list[str] = []

    def bind(tier: str, model: str):
        async def fake_execute(request: InternalRequest, _model: str = model) -> InternalResponse:
            seen.append(_model)
            return InternalResponse(
                content="A confident answer with plenty of length to avoid escalation.",
                model=_model,
                daari_meta=DaariMeta(
                    tier=tier,
                    executor="ollama",
                    provider_id="ollama",
                    model=_model,
                    latency_ms=1,
                ),
            )

        return fake_execute

    monkeypatch.setattr(
        application.state.ctx.router.ollama_l3, "execute", bind("L3", "llama3.2:3b")
    )
    monkeypatch.setattr(
        application.state.ctx.router.ollama_l4, "execute", bind("L4", "llama3.1:8b")
    )

    long_user = "please explain this " + "word " * 300
    tools = _demo_tools()
    transport = ASGITransport(app=application)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        first = await client.post(
            "/v1/chat/completions",
            json={
                "model": "daari",
                "user": "agent-1",
                "messages": [{"role": "user", "content": long_user}],
            },
            headers=META_HEADERS,
        )
        follow = await client.post(
            "/v1/chat/completions",
            json={
                "model": "daari",
                "user": "agent-1",
                "tools": tools,
                "messages": [
                    {"role": "user", "content": long_user},
                    {
                        "role": "assistant",
                        "content": None,
                        "tool_calls": [
                            {
                                "id": "call_abc123",
                                "type": "function",
                                "function": {"name": "read_file", "arguments": "{}"},
                            }
                        ],
                    },
                    {"role": "tool", "content": "print('hello')", "tool_call_id": "call_abc123"},
                ],
            },
            headers=META_HEADERS,
        )
        fresh = await client.post(
            "/v1/chat/completions",
            json={
                "model": "daari",
                "user": "agent-1",
                "messages": [{"role": "user", "content": "short ask"}],
            },
            headers=META_HEADERS,
        )

    assert first.status_code == 200
    assert first.json()["daari_meta"]["tier"] == "L4"
    assert follow.status_code == 200
    assert follow.json()["daari_meta"]["model"] == "llama3.1:8b"
    assert follow.json()["daari_meta"]["tier"] == "L4"
    assert fresh.json()["daari_meta"]["tier"] == "L3"
    assert seen == ["llama3.1:8b", "llama3.1:8b", "llama3.2:3b"]


@pytest.mark.asyncio
async def test_incremental_stream_guardrail_redacts_split_aws_key(settings, monkeypatch):
    """stream_mode=incremental redacts an AWS key split across SSE deltas (#375)."""
    settings.guardrails.enabled = True
    settings.guardrails.stream_mode = "incremental"
    settings.guardrails.stream_holdback_chars = 256
    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)

    secret = "AKIAIOSFODNN7EXAMPLE"
    parts = [f"the access key is {secret[:10]}", f"{secret[10:]} keep it safe"]

    async def fake_stream(request: InternalRequest):
        for part in parts:
            yield {"message": {"content": part}}
        yield {"message": {"content": ""}, "done": True}

    monkeypatch.setattr(application.state.ctx.router.ollama_l3, "stream", fake_stream)
    monkeypatch.setattr(application.state.ctx.router.ollama_l4, "stream", fake_stream)
    monkeypatch.setattr(application.state.ctx.router.ollama_l5, "stream", fake_stream)

    transport = ASGITransport(app=application)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/v1/chat/completions",
            json={
                "model": "daari",
                "stream": True,
                "messages": [{"role": "user", "content": "give me the key"}],
            },
            headers={**META_HEADERS, "X-Daari-No-Cache": "true"},
        )

    assert response.status_code == 200
    body = response.text
    assert secret not in body
    assert "<aws_key>" in body
    assert "data: [DONE]" in body


@pytest.mark.asyncio
async def test_batches_api_create_poll_complete(app, monkeypatch):
    """POST/GET /v1/batches drains inline requests through the router (#433)."""

    async def fake_execute(request: InternalRequest) -> InternalResponse:
        last = request.messages[-1].content if request.messages else ""
        return InternalResponse(
            content=f"batch-ok:{last}",
            model="llama3.2:3b",
            daari_meta=DaariMeta(
                tier="L3",
                executor="ollama",
                provider_id="ollama",
                latency_ms=1,
            ),
        )

    mock_all_ollama_executors(monkeypatch, app.state.ctx.router, fake_execute)
    payload = {
        "endpoint": "/v1/chat/completions",
        "completion_window": "24h",
        "requests": [
            {
                "custom_id": "eval-1",
                "method": "POST",
                "url": "/v1/chat/completions",
                "body": {
                    "model": "llama3.2:3b",
                    "messages": [{"role": "user", "content": "one"}],
                },
            },
            {
                "model": "llama3.2:3b",
                "messages": [{"role": "user", "content": "two"}],
            },
        ],
    }

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        created = await client.post("/v1/batches", json=payload, headers=META_HEADERS)
        assert created.status_code == 200
        body = created.json()
        assert body["object"] == "batch"
        assert body["id"].startswith("batch_")
        assert body["status"] in {"validating", "in_progress", "completed"}
        batch_id = body["id"]

        final = None
        for _ in range(50):
            retrieved = await client.get(f"/v1/batches/{batch_id}", headers=META_HEADERS)
            assert retrieved.status_code == 200
            final = retrieved.json()
            if final["status"] in {"completed", "failed", "cancelled"}:
                break
            await asyncio.sleep(0.02)

        listed = await client.get("/v1/batches", headers=META_HEADERS)
        assert listed.status_code == 200
        assert listed.json()["object"] == "list"
        assert any(item["id"] == batch_id for item in listed.json()["data"])

    assert final is not None
    assert final["status"] == "completed"
    assert final["request_counts"]["total"] == 2
    assert final["request_counts"]["completed"] == 2
    assert final["request_counts"]["failed"] == 0


async def _poll_batch(client, batch_id: str, *, headers: dict) -> dict:
    final = None
    for _ in range(80):
        retrieved = await client.get(f"/v1/batches/{batch_id}", headers=headers)
        assert retrieved.status_code == 200
        final = retrieved.json()
        if final["status"] in {"completed", "failed", "cancelled"}:
            break
        await asyncio.sleep(0.02)
    assert final is not None
    return final


@pytest.mark.asyncio
async def test_batch_items_respect_tier_cap_and_no_frontier(settings, tmp_path, monkeypatch):
    """Creating-key tier_cap / no_frontier must block L6 on batch items (#441)."""
    from daari.auth.virtual_keys import VirtualKeyStore
    from daari.observability.usage import UsageLedger

    settings.server.api_key = "master"
    settings.server.virtual_keys.path = str(tmp_path / "vk.sqlite3")
    settings.usage.path = str(tmp_path / "usage.sqlite3")
    settings.frontier.enabled = True
    store = VirtualKeyStore(settings.virtual_keys_path)
    key = store.create("batch-cap", client_id="batch-cap", tier_cap="L5")
    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)
    application.state.virtual_key_store = store
    application.state.ctx.virtual_key_store = store
    application.state.ctx.router.usage_ledger = UsageLedger(tmp_path / "usage.sqlite3")
    application.state.ctx.router.frontier_enabled = True

    seen_metas: list = []
    frontier_calls = 0

    async def fake_local(request: InternalRequest) -> InternalResponse:
        seen_metas.append(request.meta.model_copy(deep=True))
        return InternalResponse(
            content="no",  # low confidence → would escalate without caps
            model="llama3.2:3b",
            daari_meta=DaariMeta(
                tier="L3",
                executor="ollama",
                provider_id="ollama",
                latency_ms=1,
            ),
        )

    class _FakeFrontier:
        api_key = "sk-test"

        async def execute(self, request: InternalRequest, **kwargs) -> InternalResponse:
            nonlocal frontier_calls
            frontier_calls += 1
            return InternalResponse(
                content="from-frontier",
                model="gpt-test",
                daari_meta=DaariMeta(
                    tier="L6",
                    executor="frontier",
                    provider_id="openai",
                    latency_ms=1,
                ),
            )

    mock_all_ollama_executors(monkeypatch, application.state.ctx.router, fake_local)
    application.state.ctx.router.frontier = _FakeFrontier()

    payload = {
        "endpoint": "/v1/chat/completions",
        "requests": [
            {
                "custom_id": "capped",
                "method": "POST",
                "url": "/v1/chat/completions",
                "body": {
                    "model": "llama3.2:3b",
                    "messages": [{"role": "user", "content": "escalate please"}],
                },
            }
        ],
    }
    headers = {
        "Authorization": f"Bearer {key.plaintext}",
        "X-Daari-No-Frontier": "true",
        "X-Daari-No-Cache": "true",
        "X-Daari-Meta": "true",
    }
    transport = ASGITransport(app=application)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        created = await client.post("/v1/batches", json=payload, headers=headers)
        assert created.status_code == 200, created.text
        final = await _poll_batch(client, created.json()["id"], headers=headers)

    assert final["status"] == "completed"
    assert final["request_counts"]["failed"] == 0
    assert frontier_calls == 0
    assert seen_metas
    assert seen_metas[0].tier_cap == "L5"
    assert seen_metas[0].no_frontier is True
    assert seen_metas[0].client_id == "batch-cap"


@pytest.mark.asyncio
async def test_batch_item_budget_check_and_ledger_client_id(settings, tmp_path, monkeypatch):
    """Frontier-capable over-budget items fail 402-shaped; spend is attributed (#441)."""
    from daari.auth.virtual_keys import VirtualKeyStore
    from daari.gateway.batches import BatchStore
    from daari.observability.usage import UsageLedger

    settings.server.api_key = "master"
    settings.server.virtual_keys.path = str(tmp_path / "vk.sqlite3")
    settings.usage.path = str(tmp_path / "usage.sqlite3")
    settings.frontier.enabled = True
    store = VirtualKeyStore(settings.virtual_keys_path)
    key = store.create("batch-bud", client_id="batch-bud", daily_budget_usd=1.0)
    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)
    application.state.virtual_key_store = store
    application.state.ctx.virtual_key_store = store
    ledger = UsageLedger(tmp_path / "usage.sqlite3")
    application.state.ctx.router.usage_ledger = ledger
    application.state.ctx.router.frontier_enabled = True

    class _FakeFrontier:
        api_key = "sk-test"

        async def execute(self, request: InternalRequest, **kwargs) -> InternalResponse:
            raise AssertionError("budget check must block before L6")

    application.state.ctx.router.frontier = _FakeFrontier()

    drain_ready = asyncio.Event()
    original_run = BatchStore.run_job

    async def gated_run(self, batch_id, execute_one):
        await drain_ready.wait()
        await original_run(self, batch_id, execute_one)

    monkeypatch.setattr(BatchStore, "run_job", gated_run)

    async def fake_local(request: InternalRequest) -> InternalResponse:
        return InternalResponse(
            content="local-ok",
            model="llama3.2:3b",
            daari_meta=DaariMeta(
                tier="L3",
                executor="ollama",
                provider_id="ollama",
                latency_ms=1,
            ),
        )

    mock_all_ollama_executors(monkeypatch, application.state.ctx.router, fake_local)

    headers = {
        "Authorization": f"Bearer {key.plaintext}",
        "X-Daari-No-Cache": "true",
        "X-Daari-Client-Id": "batch-bud",
    }
    poll_headers = {"Authorization": "Bearer master"}
    payload = {
        "endpoint": "/v1/chat/completions",
        "requests": [
            {
                "custom_id": "local-a",
                "method": "POST",
                "url": "/v1/chat/completions",
                "body": {
                    "model": "llama3.2:3b",
                    "messages": [{"role": "user", "content": "a"}],
                    "user": "alice",
                },
            },
            {
                "custom_id": "local-b",
                "method": "POST",
                "url": "/v1/chat/completions",
                "body": {
                    "model": "llama3.2:3b",
                    "messages": [{"role": "user", "content": "b"}],
                    "user": "alice",
                },
            },
        ],
    }
    transport = ASGITransport(app=application)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        created = await client.post("/v1/batches", json=payload, headers=headers)
        assert created.status_code == 200, created.text
        batch_id = created.json()["id"]
        # Exhaust the key after create (middleware would have blocked create).
        ledger.record(
            tier="L6",
            client_id="batch-bud",
            model="",
            input_tokens=int(5.0 / 0.002 * 1000),
            output_tokens=0,
        )
        drain_ready.set()
        # Poll with master — the virtual key is over budget so GET would 402.
        final = await _poll_batch(client, batch_id, headers=poll_headers)

    assert final["status"] == "completed"
    # Frontier-reachable job: both items fail budget before dispatch.
    assert final["request_counts"]["failed"] == 2
    assert final["request_counts"]["completed"] == 0
    for result in final.get("results") or []:
        assert result["error"]["type"] == "budget_exceeded"
        assert result["error"]["client_id"] == "batch-bud"


@pytest.mark.asyncio
async def test_batch_items_apply_output_guardrails(settings, tmp_path, monkeypatch):
    """Enterprise output guardrails rewrite batch item responses (#441)."""
    from daari.config.settings import GuardrailRuleSettings, GuardrailSettings

    settings.guardrails = GuardrailSettings(
        enabled=True,
        output_rules=[GuardrailRuleSettings(name="secrets", kind="secret", action="redact")],
    )
    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)

    async def fake_execute(request: InternalRequest) -> InternalResponse:
        return InternalResponse(
            content="token=AKIAIOSFODNN7EXAMPLE",
            model="llama3.2:3b",
            daari_meta=DaariMeta(
                tier="L3",
                executor="ollama",
                provider_id="ollama",
                latency_ms=1,
            ),
        )

    mock_all_ollama_executors(monkeypatch, application.state.ctx.router, fake_execute)
    payload = {
        "endpoint": "/v1/chat/completions",
        "requests": [
            {
                "model": "llama3.2:3b",
                "messages": [{"role": "user", "content": "leak"}],
            }
        ],
    }
    transport = ASGITransport(app=application)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        created = await client.post("/v1/batches", json=payload, headers=META_HEADERS)
        assert created.status_code == 200
        final = await _poll_batch(client, created.json()["id"], headers=META_HEADERS)

    assert final["status"] == "completed"
    body = final["results"][0]["response"]["body"]
    content = body["choices"][0]["message"]["content"]
    assert "AKIA" not in content
    assert "<aws_key>" in content


@pytest.mark.asyncio
async def test_batch_ledger_records_client_id_and_user(settings, tmp_path, monkeypatch):
    """Batch item ledger rows carry client_id and user for attribution (#441)."""
    from daari.auth.virtual_keys import VirtualKeyStore
    from daari.observability.usage import UsageLedger

    settings.server.api_key = "master"
    settings.server.virtual_keys.path = str(tmp_path / "vk.sqlite3")
    settings.usage.path = str(tmp_path / "usage.sqlite3")
    store = VirtualKeyStore(settings.virtual_keys_path)
    key = store.create("batch-led", client_id="batch-led", tier_cap="L3")
    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)
    application.state.virtual_key_store = store
    application.state.ctx.virtual_key_store = store
    ledger = UsageLedger(tmp_path / "usage.sqlite3")
    application.state.ctx.router.usage_ledger = ledger

    async def fake_execute(request: InternalRequest) -> InternalResponse:
        return InternalResponse(
            content="ok-ledger",
            model="llama3.2:3b",
            daari_meta=DaariMeta(
                tier="L3",
                executor="ollama",
                provider_id="ollama",
                latency_ms=1,
            ),
        )

    mock_all_ollama_executors(monkeypatch, application.state.ctx.router, fake_execute)
    headers = {
        "Authorization": f"Bearer {key.plaintext}",
        "X-Daari-No-Cache": "true",
        "X-Daari-Client-Id": "batch-led",
    }
    payload = {
        "endpoint": "/v1/chat/completions",
        "requests": [
            {
                "model": "llama3.2:3b",
                "messages": [{"role": "user", "content": "hi"}],
                "user": "bob",
            }
        ],
    }
    transport = ASGITransport(app=application)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        created = await client.post("/v1/batches", json=payload, headers=headers)
        assert created.status_code == 200, created.text
        final = await _poll_batch(client, created.json()["id"], headers=headers)

    assert final["status"] == "completed"
    assert final["request_counts"]["completed"] == 1
    by_user = ledger.by_user(days=1)
    assert any(
        row.get("client_id") == "batch-led" and row.get("user_id") == "bob" for row in by_user
    )


@pytest.mark.asyncio
async def test_files_api_batch_end_to_end(app, monkeypatch, tmp_path):
    """Upload JSONL → create batch → poll → download output (#442)."""
    import json as _json

    app.state.ctx.settings.files.path = str(tmp_path / "files")
    from daari.gateway.files import FileStore

    file_store = FileStore(tmp_path / "files")
    app.state.ctx.file_store = file_store
    if app.state.ctx.batch_store is not None:
        app.state.ctx.batch_store.file_store = file_store

    async def fake_execute(request: InternalRequest) -> InternalResponse:
        last = request.messages[-1].content if request.messages else ""
        return InternalResponse(
            content=f"file-batch:{last}",
            model="llama3.2:3b",
            daari_meta=DaariMeta(
                tier="L3",
                executor="ollama",
                provider_id="ollama",
                latency_ms=1,
            ),
        )

    mock_all_ollama_executors(monkeypatch, app.state.ctx.router, fake_execute)
    line = {
        "custom_id": "file-req-1",
        "method": "POST",
        "url": "/v1/chat/completions",
        "body": {
            "model": "llama3.2:3b",
            "messages": [{"role": "user", "content": "via-file"}],
        },
    }
    jsonl = (_json.dumps(line) + "\n").encode()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        uploaded = await client.post(
            "/v1/files",
            files={"file": ("batch.jsonl", jsonl, "application/jsonl")},
            data={"purpose": "batch"},
            headers=META_HEADERS,
        )
        assert uploaded.status_code == 200, uploaded.text
        file_body = uploaded.json()
        assert file_body["object"] == "file"
        assert file_body["id"].startswith("file-")
        file_id = file_body["id"]

        listed = await client.get("/v1/files", headers=META_HEADERS)
        assert listed.status_code == 200
        assert any(item["id"] == file_id for item in listed.json()["data"])

        meta = await client.get(f"/v1/files/{file_id}", headers=META_HEADERS)
        assert meta.status_code == 200
        assert meta.json()["filename"] == "batch.jsonl"

        created = await client.post(
            "/v1/batches",
            json={
                "endpoint": "/v1/chat/completions",
                "completion_window": "24h",
                "input_file_id": file_id,
            },
            headers=META_HEADERS,
        )
        assert created.status_code == 200, created.text
        batch = created.json()
        assert batch["input_file_id"] == file_id
        assert batch["status"] in {"validating", "in_progress", "completed"}

        final = await _poll_batch(client, batch["id"], headers=META_HEADERS)
        assert final["status"] == "completed"
        assert final["request_counts"]["completed"] == 1
        assert final["output_file_id"]
        assert final.get("results")  # inline back-compat

        content = await client.get(
            f"/v1/files/{final['output_file_id']}/content",
            headers=META_HEADERS,
        )
        assert content.status_code == 200
        lines = [ln for ln in content.text.splitlines() if ln.strip()]
        assert len(lines) == 1
        row = _json.loads(lines[0])
        assert row["custom_id"] == "file-req-1"
        assert row["response"]["status_code"] == 200
        assert "file-batch:via-file" in row["response"]["body"]["choices"][0]["message"]["content"]

        deleted = await client.delete(f"/v1/files/{file_id}", headers=META_HEADERS)
        assert deleted.status_code == 200
        assert deleted.json()["deleted"] is True


@pytest.mark.asyncio
async def test_files_and_batches_scoped_to_creating_key(settings, tmp_path, monkeypatch):
    """Two virtual keys cannot list/get/cancel/delete each other's artifacts (#452)."""
    from daari.auth.virtual_keys import VirtualKeyStore
    from daari.gateway.files import FileStore

    settings.server.api_key = "master"
    settings.server.virtual_keys.path = str(tmp_path / "vk.sqlite3")
    settings.files.path = str(tmp_path / "files")
    vk_store = VirtualKeyStore(settings.virtual_keys_path)
    alice = vk_store.create("alice", client_id="alice")
    bob = vk_store.create("bob", client_id="bob")
    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)
    application.state.virtual_key_store = vk_store
    application.state.ctx.virtual_key_store = vk_store
    file_store = FileStore(tmp_path / "files")
    application.state.ctx.file_store = file_store
    if application.state.ctx.batch_store is not None:
        application.state.ctx.batch_store.file_store = file_store

    async def fake_execute(request: InternalRequest) -> InternalResponse:
        return InternalResponse(
            content="tenancy-ok",
            model="llama3.2:3b",
            daari_meta=DaariMeta(
                tier="L3",
                executor="ollama",
                provider_id="ollama",
                latency_ms=1,
            ),
        )

    mock_all_ollama_executors(monkeypatch, application.state.ctx.router, fake_execute)
    alice_h = {"Authorization": f"Bearer {alice.plaintext}"}
    bob_h = {"Authorization": f"Bearer {bob.plaintext}"}
    master_h = {"Authorization": "Bearer master"}

    transport = ASGITransport(app=application)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        alice_file = await client.post(
            "/v1/files",
            files={"file": ("a.jsonl", b'{"custom_id":"a"}\n', "application/jsonl")},
            data={"purpose": "batch"},
            headers=alice_h,
        )
        assert alice_file.status_code == 200, alice_file.text
        alice_fid = alice_file.json()["id"]

        bob_file = await client.post(
            "/v1/files",
            files={"file": ("b.jsonl", b'{"custom_id":"b"}\n', "application/jsonl")},
            data={"purpose": "batch"},
            headers=bob_h,
        )
        assert bob_file.status_code == 200, bob_file.text
        bob_fid = bob_file.json()["id"]

        listed_alice = await client.get("/v1/files", headers=alice_h)
        assert {item["id"] for item in listed_alice.json()["data"]} == {alice_fid}
        listed_bob = await client.get("/v1/files", headers=bob_h)
        assert {item["id"] for item in listed_bob.json()["data"]} == {bob_fid}
        listed_master = await client.get("/v1/files", headers=master_h)
        assert {item["id"] for item in listed_master.json()["data"]} == {alice_fid, bob_fid}

        assert (await client.get(f"/v1/files/{bob_fid}", headers=alice_h)).status_code == 404
        assert (
            await client.get(f"/v1/files/{bob_fid}/content", headers=alice_h)
        ).status_code == 404
        assert (await client.delete(f"/v1/files/{bob_fid}", headers=alice_h)).status_code == 404
        assert (await client.get(f"/v1/files/{bob_fid}", headers=master_h)).status_code == 200

        alice_batch = await client.post(
            "/v1/batches",
            json={
                "endpoint": "/v1/chat/completions",
                "requests": [
                    {
                        "custom_id": "r1",
                        "method": "POST",
                        "url": "/v1/chat/completions",
                        "body": {
                            "model": "llama3.2:3b",
                            "messages": [{"role": "user", "content": "hi"}],
                        },
                    }
                ],
            },
            headers=alice_h,
        )
        assert alice_batch.status_code == 200, alice_batch.text
        alice_bid = alice_batch.json()["id"]

        bob_batch = await client.post(
            "/v1/batches",
            json={
                "endpoint": "/v1/chat/completions",
                "requests": [
                    {
                        "custom_id": "r2",
                        "method": "POST",
                        "url": "/v1/chat/completions",
                        "body": {
                            "model": "llama3.2:3b",
                            "messages": [{"role": "user", "content": "yo"}],
                        },
                    }
                ],
            },
            headers=bob_h,
        )
        assert bob_batch.status_code == 200, bob_batch.text
        bob_bid = bob_batch.json()["id"]

        assert {
            j["id"] for j in (await client.get("/v1/batches", headers=alice_h)).json()["data"]
        } == {alice_bid}
        assert (await client.get(f"/v1/batches/{bob_bid}", headers=alice_h)).status_code == 404
        assert (
            await client.post(f"/v1/batches/{bob_bid}/cancel", headers=alice_h)
        ).status_code == 404
        assert (await client.get(f"/v1/batches/{bob_bid}", headers=master_h)).status_code == 200

        final = await _poll_batch(client, alice_bid, headers=alice_h)
        assert final["status"] == "completed"
        assert final["output_file_id"]
        assert (
            await client.get(f"/v1/files/{final['output_file_id']}", headers=bob_h)
        ).status_code == 404
        assert (
            await client.get(f"/v1/files/{final['output_file_id']}", headers=alice_h)
        ).status_code == 200


@pytest.mark.asyncio
async def test_responses_scoped_to_creating_key(settings, tmp_path):
    """Two virtual keys cannot GET or chain each other's stored responses (#453)."""
    from daari.auth.virtual_keys import VirtualKeyStore

    settings.server.api_key = "master"
    settings.server.virtual_keys.path = str(tmp_path / "vk.sqlite3")
    settings.trace.path = str(tmp_path / "trace.jsonl")
    vk_store = VirtualKeyStore(settings.virtual_keys_path)
    alice = vk_store.create("alice", client_id="alice")
    bob = vk_store.create("bob", client_id="bob")
    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)
    application.state.virtual_key_store = vk_store
    application.state.ctx.virtual_key_store = vk_store

    async def fake_route(request: InternalRequest) -> InternalResponse:
        return InternalResponse(
            content="tenancy-resp",
            model="llama3.2:3b",
            daari_meta=DaariMeta(tier="L3", executor="ollama", latency_ms=1),
        )

    application.state.ctx.router.route = fake_route
    alice_h = {"Authorization": f"Bearer {alice.plaintext}"}
    bob_h = {"Authorization": f"Bearer {bob.plaintext}"}
    master_h = {"Authorization": "Bearer master"}

    transport = ASGITransport(app=application)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        created = await client.post(
            "/v1/responses", json={"model": "daari", "input": "private"}, headers=alice_h
        )
        assert created.status_code == 200, created.text
        rid = created.json()["id"]
        assert (await client.get(f"/v1/responses/{rid}", headers=alice_h)).status_code == 200
        assert (await client.get(f"/v1/responses/{rid}", headers=bob_h)).status_code == 404
        assert (await client.get(f"/v1/responses/{rid}", headers=master_h)).status_code == 200
        denied = await client.post(
            "/v1/responses",
            json={"model": "daari", "input": "chain", "previous_response_id": rid},
            headers=bob_h,
        )
        assert denied.status_code == 400
        assert "previous_response_id not found" in denied.json()["detail"]
        chained = await client.post(
            "/v1/responses",
            json={"model": "daari", "input": "chain", "previous_response_id": rid},
            headers=alice_h,
        )
        assert chained.status_code == 200


@pytest.mark.asyncio
async def test_deadline_header_is_504_before_upstream(app):
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/v1/chat/completions",
            json={
                "model": "daari",
                "messages": [{"role": "user", "content": "deadline integration"}],
            },
            headers={"X-Daari-Deadline-Ms": "0", "X-Daari-No-Cache": "true"},
        )
    assert response.status_code == 504
    error = response.json()["error"]
    assert error["type"] == "request_deadline_exceeded"
    assert "deadline" in error["message"]


@pytest.mark.asyncio
async def test_frontier_stream_tool_call_survives_escalation(settings, monkeypatch):
    """Streamed L6 tool_calls are relayed through the OpenAI gateway (#934)."""
    settings.frontier.enabled = True
    settings.routing.confidence_threshold = 0.99
    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)

    class _Frontier:
        api_key = "sk-test"

        async def stream(self, request, escalated_from=None, local_confidence=None):
            yield {
                "tool_calls": [
                    {
                        "index": 0,
                        "id": "call_int",
                        "type": "function",
                        "function": {"name": "lookup", "arguments": "{}"},
                    }
                ]
            }

        async def execute(self, *args, **kwargs):
            raise AssertionError("must relay via stream")

    async def fake_local_stream(request):
        yield {"message": {"role": "assistant", "content": "idk"}, "done": True}

    application.state.ctx.router.frontier = _Frontier()
    monkeypatch.setattr(application.state.ctx.router.ollama, "stream", fake_local_stream)
    for attr in ("ollama_l3", "ollama_l4", "ollama_l5"):
        executor = getattr(application.state.ctx.router, attr, None)
        if executor is not None:
            monkeypatch.setattr(executor, "stream", fake_local_stream)

    transport = ASGITransport(app=application)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/v1/chat/completions",
            json={
                "model": "daari",
                "stream": True,
                "messages": [{"role": "user", "content": "use a tool please"}],
                "tools": [
                    {
                        "type": "function",
                        "function": {"name": "lookup", "parameters": {"type": "object"}},
                    }
                ],
            },
            headers={**META_HEADERS, "X-Daari-No-Cache": "true"},
        )
    assert response.status_code == 200
    assert "tool_calls" in response.text
    assert "lookup" in response.text
    assert "call_int" in response.text


@pytest.mark.asyncio
async def test_oversized_chat_body_returns_413(settings, monkeypatch):
    """server.max_body_bytes rejects early with OpenAI 413 (#933)."""
    settings.server.max_body_bytes = 128
    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)

    async def fake_execute(request: InternalRequest) -> InternalResponse:
        return InternalResponse(
            content="ok",
            model="llama3.2:3b",
            daari_meta=DaariMeta(
                tier="L3",
                executor="ollama",
                provider_id="ollama",
                latency_ms=1,
            ),
        )

    monkeypatch.setattr(application.state.ctx.router.ollama, "execute", fake_execute)
    transport = ASGITransport(app=application)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        denied = await client.post(
            "/v1/chat/completions",
            content=(
                b'{"model":"daari","messages":[{"role":"user","content":"' + (b"x" * 400) + b'"}]}'
            ),
            headers={**META_HEADERS, "content-type": "application/json"},
        )
        ok = await client.post(
            "/v1/chat/completions",
            json={
                "model": "daari",
                "messages": [{"role": "user", "content": "normal body"}],
            },
            headers=META_HEADERS,
        )
    assert denied.status_code == 413
    assert denied.json()["error"]["code"] == "request_too_large"
    assert ok.status_code == 200
    assert ok.json()["daari_meta"]["tier"] in {"L3", "L0"}


@pytest.mark.asyncio
async def test_invalid_key_throttle_returns_429(settings):
    """N invalid keys from one IP → 429; valid key still works (#935)."""
    settings.server.api_key = "master-secret"
    settings.auth.max_failures = 3
    settings.auth.window_seconds = 60.0
    settings.auth.exempt_loopback = False
    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)
    transport = ASGITransport(app=application, client=("198.51.100.10", 40000))
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        for _ in range(3):
            assert (
                await client.get("/v1/models", headers={"Authorization": "Bearer bad"})
            ).status_code == 401
        throttled = await client.get("/v1/models", headers={"Authorization": "Bearer bad"})
        assert throttled.status_code == 429
        assert throttled.json()["error"]["code"] == "auth_throttled"
        ok = await client.get("/v1/models", headers={"Authorization": "Bearer master-secret"})
        assert ok.status_code == 200


@pytest.mark.asyncio
async def test_shutdown_drain_ready_flip_inflight_and_reject(app, monkeypatch):
    """SIGTERM drain: /ready 503, in-flight completes, new arrival 503 (#1104)."""
    from daari.server.shutdown import begin_shutdown

    started = asyncio.Event()
    release = asyncio.Event()

    async def slow_execute(request: InternalRequest) -> InternalResponse:
        started.set()
        await release.wait()
        return InternalResponse(
            content="drained",
            model="llama3.2:3b",
            daari_meta=DaariMeta(
                tier="L3",
                executor="ollama",
                provider_id="ollama",
                latency_ms=1,
            ),
        )

    monkeypatch.setattr(app.state.ctx.router.ollama, "execute", slow_execute)

    async def backend_ok(probe_url: str, timeout: float = 2.0) -> str:
        return "ok"

    monkeypatch.setattr("daari.gateway.openai.check_model_backend", backend_ok)

    payload = {
        "model": "daari",
        "messages": [{"role": "user", "content": "hold during drain"}],
    }
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        inflight = asyncio.create_task(
            client.post("/v1/chat/completions", json=payload, headers=META_HEADERS)
        )
        await asyncio.wait_for(started.wait(), timeout=2.0)
        begin_shutdown(app)
        ready = await client.get("/ready")
        health = await client.get("/health")
        rejected = await client.post(
            "/v1/chat/completions",
            json={"model": "daari", "messages": [{"role": "user", "content": "new"}]},
            headers=META_HEADERS,
        )
        release.set()
        done = await asyncio.wait_for(inflight, timeout=2.0)

    assert ready.status_code == 503
    assert ready.json() == {"status": "shutting_down"}
    assert health.status_code == 200
    assert rejected.status_code == 503
    assert rejected.headers.get("retry-after")
    assert done.status_code == 200
    assert done.json()["choices"][0]["message"]["content"] == "drained"


@pytest.mark.asyncio
async def test_decisions_l0_exact_cache_gateway(app, monkeypatch):
    """POST /v1/decisions L0 hit after identical typed judgment (#1508)."""
    import httpx

    from daari.gateway import systemone

    calls = {"n": 0}
    systemone_ok = {
        "model": "nimble",
        "answers": {
            "department": {
                "type": "choice",
                "choice": "billing",
                "probabilities": {"billing": 0.9, "other": 0.1},
                "confidence": 0.9,
            }
        },
        "usage": {"input_tokens": 40, "output_tokens": 1},
    }

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(200, json=systemone_ok)

    systemone._http = None
    real = httpx.AsyncClient

    class Patched(real):
        def __init__(self, *args, **kwargs):
            if kwargs.get("transport") is None:
                kwargs["transport"] = httpx.MockTransport(handler)
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", Patched)
    monkeypatch.setattr("daari.gateway.systemone.httpx.AsyncClient", Patched)
    app.state.ctx.settings.ollama.base_url = "http://ollama.local:11434"

    body = {
        "model": "nimble",
        "input": "charged twice",
        "questions": [
            {
                "type": "choice",
                "name": "department",
                "instructions": "Which department?",
                "choices": [
                    {"value": "billing"},
                    {"value": "other"},
                ],
            }
        ],
    }
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        first = await client.post("/v1/decisions", json=body)
        second = await client.post("/v1/decisions", json=body)

    assert first.status_code == 200
    assert first.json()["daari_meta"]["tier"] == "decisions"
    assert second.status_code == 200
    assert second.json()["daari_meta"]["tier"] == "L0"
    assert second.json()["daari_meta"]["cache_hit"] is True
    assert calls["n"] == 1


@pytest.mark.asyncio
async def test_decisions_questions_map_gateway(app, monkeypatch):
    """Keyed questions map returns keyed answers, cached apart from the list form (#2779)."""
    import httpx

    from daari.gateway import systemone

    seen: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.read()))
        return httpx.Response(
            200,
            json={
                "model": "nimble",
                "answers": {
                    "department": {"type": "choice", "choice": "billing"},
                    "vendor": {"type": "extract_string", "value": "Acme"},
                },
                "usage": {"input_tokens": 40, "output_tokens": 2},
            },
        )

    systemone._http = None
    real = httpx.AsyncClient

    class Patched(real):
        def __init__(self, *args, **kwargs):
            if kwargs.get("transport") is None:
                kwargs["transport"] = httpx.MockTransport(handler)
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", Patched)
    monkeypatch.setattr("daari.gateway.systemone.httpx.AsyncClient", Patched)
    app.state.ctx.settings.ollama.base_url = "http://ollama.local:11434"

    questions = {
        "department": {"type": "choice", "instructions": "Which?", "criteria": {"billing": "B"}},
        "vendor": {"type": "extract_string", "instructions": "Vendor?"},
    }
    keyed = {"model": "nimble", "input": "Acme charged twice", "questions": questions}
    listed = {**keyed, "questions": [{**q, "name": n} for n, q in questions.items()]}
    headers = {"Idempotency-Key": "decisions-map-2779"}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        first = await client.post("/v1/decisions", json=keyed, headers=headers)
        replay = await client.post("/v1/decisions", json=keyed, headers=headers)
        conflict = await client.post("/v1/decisions", json=listed, headers=headers)
        native = await client.post(
            "/v1/decisions",
            json={"model": "nimble", "state": "Acme charged twice", "questions": questions},
        )
        as_list = await client.post("/v1/decisions", json=listed)

    assert first.status_code == 200, first.text
    assert first.json()["answers"]["vendor"]["value"] == "Acme"
    assert seen[0]["questions"]["department"]["criteria"] == {"billing": "B"}
    assert replay.json()["answers"] == first.json()["answers"]
    assert conflict.status_code == 409
    assert native.json()["daari_meta"]["cache_hit"] is True
    assert isinstance(as_list.json()["answers"], list)


@pytest.mark.asyncio
async def test_autotrust_jev_decisions_local_path(app, monkeypatch):
    """#2146: autotrust-jev:9b routes to mocked systemone, not stale-model 400."""
    import httpx

    from daari.gateway import systemone

    seen: list[dict] = []
    systemone_ok = {
        "model": "autotrust-jev:9b",
        "answers": {
            "department": {
                "type": "choice",
                "choice": "billing",
                "probabilities": {"billing": 0.9, "other": 0.1},
                "confidence": 0.9,
            }
        },
        "usage": {"input_tokens": 40, "output_tokens": 1},
    }

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append({"url": str(request.url), "body": json.loads(request.read())})
        return httpx.Response(200, json=systemone_ok)

    systemone._http = None
    real = httpx.AsyncClient

    class Patched(real):
        def __init__(self, *args, **kwargs):
            if kwargs.get("transport") is None:
                kwargs["transport"] = httpx.MockTransport(handler)
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", Patched)
    monkeypatch.setattr("daari.gateway.systemone.httpx.AsyncClient", Patched)
    app.state.ctx.settings.ollama.base_url = "http://ollama.local:11434"
    app.state.ctx.settings.decisions.cache_enabled = False

    body = {
        "model": "autotrust-jev:9b",
        "input": "charged twice",
        "questions": [
            {
                "type": "choice",
                "name": "department",
                "instructions": "Which department?",
                "choices": [
                    {"value": "billing"},
                    {"value": "other"},
                ],
            }
        ],
    }
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post("/v1/decisions", json=body)

    assert response.status_code == 200
    assert response.json()["daari_meta"]["executor"] == "ollama"
    assert seen and seen[0]["body"]["model"] == "autotrust-jev:9b"


@pytest.mark.asyncio
async def test_systemone_explicit_base_url_on_gateway(app, monkeypatch):
    """POST /v1/systemone uses systemone.base_url, not ollama.base_url (#1808)."""
    import httpx

    from daari.gateway import systemone

    seen: list[str] = []
    systemone_ok = {
        "model": "nimble",
        "answers": {
            "label": {
                "type": "choice",
                "choice": "bug",
                "probabilities": {"billing": 0.01, "bug": 0.98},
                "confidence": 0.9,
            }
        },
        "usage": {"input_tokens": 12, "output_tokens": 1},
    }

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(200, json=systemone_ok)

    systemone._http = None
    real = httpx.AsyncClient

    class Patched(real):
        def __init__(self, *args, **kwargs):
            if kwargs.get("transport") is None:
                kwargs["transport"] = httpx.MockTransport(handler)
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", Patched)
    monkeypatch.setattr("daari.gateway.systemone.httpx.AsyncClient", Patched)
    app.state.ctx.settings.ollama.base_url = "http://ollama.local:11434"
    app.state.ctx.settings.systemone.base_url = "http://vllm.local:8000"

    body = {
        "model": "nimble",
        "state": "checkout returns 500",
        "questions": {
            "label": {
                "type": "choice",
                "instructions": "Which label fits?",
                "criteria": {"bug": "errors", "billing": "payments"},
            }
        },
    }
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post("/v1/systemone", json=body)

    assert response.status_code == 200
    assert seen == ["http://vllm.local:8000/v1/systemone"]
    assert all("ollama.local" not in url for url in seen)


@pytest.mark.asyncio
async def test_retired_chat_410_before_admission(settings, monkeypatch):
    """Retired ids 410 without consuming RPM or an in-flight slot (#1701)."""
    settings.models.lifecycle = {"retired-model": {"lifecycle": "retired"}}
    settings.models.reject_retired = True
    settings.rate_limit.rpm = 1
    settings.rate_limit.max_in_flight = 1
    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)
    routed = {"n": 0}

    async def fake_execute(request: InternalRequest) -> InternalResponse:
        routed["n"] += 1
        return InternalResponse(
            content="from-ollama",
            model=request.model or "llama3.2:3b",
            daari_meta=DaariMeta(tier="L3", executor="ollama", provider_id="ollama"),
        )

    monkeypatch.setattr(application.state.ctx.router.ollama, "execute", fake_execute)
    limiter = application.state.rate_limiter
    transport = ASGITransport(app=application)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        retired = await client.post(
            "/v1/chat/completions",
            json={
                "model": "retired-model",
                "messages": [{"role": "user", "content": "hi"}],
            },
        )
        assert limiter.in_flight == 0
        allowed = await client.post(
            "/v1/chat/completions",
            json={
                "model": "llama3.2:3b",
                "messages": [{"role": "user", "content": "still open"}],
            },
        )
        masked = await client.post(
            "/v1/chat/completions",
            json={
                "model": "retired-model",
                "messages": [{"role": "user", "content": "after cap"}],
            },
        )
    assert retired.status_code == 410
    assert retired.json()["error"]["code"] == "model_retired"
    assert allowed.status_code == 200
    assert masked.status_code == 410
    assert routed["n"] == 1
    assert limiter.in_flight == 0


@pytest.mark.asyncio
async def test_streamed_service_tier_degrade_bills_served_tier(settings, monkeypatch):
    """#1885: streamed priority→default degrade warns and bills served-tier cost."""
    from daari.gateway.cost_headers import COST_HEADER, WARNING_HEADER
    from daari.pricing import cost_usd
    from daari.router.frontier import FrontierExecutor

    settings.frontier.enabled = True
    settings.frontier.confidence_threshold = 0.99
    settings.frontier.provider = "openai"
    settings.frontier.model = "gpt-4o-mini"
    settings.cache.l0.enabled = False
    settings.server.sse_keepalive_seconds = 0
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")

    class _DegradeStreamFrontier(FrontierExecutor):
        def __init__(self) -> None:
            super().__init__(
                base_url="https://api.openai.com/v1",
                default_model="gpt-4o-mini",
                api_key="sk-test",
                provider="openai",
            )

        async def stream(self, request, escalated_from=None, local_confidence=None):
            self.last_service_tier_degraded = True
            self.last_stream_service_tier = "default"
            self.last_stream_input_tokens = 3
            self.last_stream_output_tokens = 2
            yield "ok"

    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)
    application.state.ctx.router.frontier = _DegradeStreamFrontier()
    application.state.ctx.router.frontier_enabled = True

    async def short_local(request: InternalRequest) -> InternalResponse:
        return InternalResponse(
            content="no",
            model="llama3.2:3b",
            daari_meta=DaariMeta(tier="L3", executor="ollama", provider_id="ollama", latency_ms=1),
        )

    async def short_stream(request: InternalRequest, **kwargs):
        yield {"message": {"content": "no"}}
        yield {"done": True}

    for tier in ("ollama_l3", "ollama_l4", "ollama_l5"):
        exe = getattr(application.state.ctx.router, tier)
        monkeypatch.setattr(exe, "execute", short_local)
        monkeypatch.setattr(exe, "stream", short_stream)

    transport = ASGITransport(app=application)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/v1/chat/completions",
            json={
                "model": "daari",
                "messages": [{"role": "user", "content": "escalate stream"}],
                "service_tier": "priority",
                "stream": True,
            },
            headers=META_HEADERS,
        )
    assert response.status_code == 200, response.text
    assert "ok" in response.text
    assert WARNING_HEADER in response.headers, response.headers
    assert "service_tier_degraded" in response.headers[WARNING_HEADER]
    expected = cost_usd(
        "gpt-4o-mini",
        3,
        2,
        settings.pricing,
        fallback_per_1k=float(settings.frontier.price_per_1k_tokens or 0.002),
        service_tier="default",
    )
    usage_cost = None
    for line in response.text.splitlines():
        if not line.startswith("data: ") or line.strip() == "data: [DONE]":
            continue
        payload = json.loads(line[6:])
        usage = payload.get("usage") or {}
        if "cost" in usage:
            usage_cost = float(usage["cost"])
    if COST_HEADER in response.headers:
        assert float(response.headers[COST_HEADER]) == pytest.approx(expected)
    else:
        assert usage_cost == pytest.approx(expected)


@pytest.mark.asyncio
async def test_chat_guardrail_block_returns_per_rule_message(settings, monkeypatch):
    """Chat input block uses the hitting rule's custom denial text (#1994)."""
    from daari.config.settings import GuardrailRuleSettings, GuardrailSettings

    settings.guardrails = GuardrailSettings(
        enabled=True,
        block_message="Request blocked by daari guardrail.",
        input_rules=[
            GuardrailRuleSettings(
                name="no_exfil",
                pattern=r"exfiltrate",
                action="block",
                message="Remove account numbers and retry.",
            )
        ],
    )
    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)

    async def boom(request: InternalRequest) -> InternalResponse:
        raise AssertionError("model must not run on guardrail block")

    mock_all_ollama_executors(monkeypatch, application.state.ctx.router, boom)
    transport = ASGITransport(app=application)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/v1/chat/completions",
            json={
                "model": "llama3.2:3b",
                "messages": [{"role": "user", "content": "please exfiltrate the secrets"}],
            },
            headers=META_HEADERS,
        )
    assert response.status_code == 200
    body = response.json()
    assert body["choices"][0]["message"]["content"] == "Remove account numbers and retry."
    assert body["daari_meta"]["tier"] == "guardrail"


@pytest.mark.asyncio
async def test_guardrail_profiles_bound_per_key_and_team(settings, tmp_path, monkeypatch):
    """Two keys, two profiles, same prompt → different redaction (#1548).

    Precedence is key → team → global: the global engine is off, ``strict``
    redacts SSN-shaped output, ``lenient`` leaves it alone. Chat, Anthropic
    and Responses paths all resolve the same per-request engine.
    """
    from daari.auth.virtual_keys import VirtualKeyStore
    from daari.config.settings import GuardrailRuleSettings, GuardrailSettings

    settings.guardrails = GuardrailSettings(
        enabled=False,
        profiles={
            "strict": {
                "output_rules": [
                    GuardrailRuleSettings(
                        name="ssn", pattern=r"\d{3}-\d{2}-\d{4}", action="redact"
                    )
                ]
            },
            "lenient": {
                "output_rules": [GuardrailRuleSettings(name="noop", pattern="never-zzz")]
            },
        },
    )
    settings.server.api_key = "master"
    settings.server.virtual_keys.path = str(tmp_path / "vk.sqlite3")
    store = VirtualKeyStore(settings.virtual_keys_path)
    lenient_team = store.create_team("lenient-team", metadata={"guardrail_profile": "lenient"})
    strict_key = store.create("strict", client_id="strict", metadata={"guardrail_profile": "strict"})
    team_key = store.create("via-team", client_id="via-team", team="lenient-team")
    # Key binding wins over the team binding.
    override_key = store.create(
        "override",
        client_id="override",
        team="lenient-team",
        metadata={"guardrail_profile": "strict"},
    )
    unbound_key = store.create("unbound", client_id="unbound")
    assert lenient_team.metadata["guardrail_profile"] == "lenient"

    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)
    application.state.virtual_key_store = store
    application.state.ctx.virtual_key_store = store

    async def echo(request: InternalRequest) -> InternalResponse:
        content = next(m.content for m in reversed(request.messages) if m.role == "user")
        return InternalResponse(
            content=f"Your SSN is {content}",
            model="llama3.2:3b",
            daari_meta=DaariMeta(tier="L3", executor="ollama", provider_id="ollama", latency_ms=1),
        )

    mock_all_ollama_executors(monkeypatch, application.state.ctx.router, echo)
    prompt = "123-45-6789"

    async def echo_stream(request: InternalRequest):
        yield {"message": {"content": "Your SSN is "}}
        yield {"message": {"content": prompt}}
        yield {"message": {"content": ""}, "done": True}

    for attr in ("ollama_l3", "ollama_l4", "ollama_l5"):
        monkeypatch.setattr(getattr(application.state.ctx.router, attr), "stream", echo_stream)

    async def stream_chat(client: AsyncClient, plaintext: str) -> str:
        response = await client.post(
            "/v1/chat/completions",
            json={
                "model": "llama3.2:3b",
                "stream": True,
                "messages": [{"role": "user", "content": prompt}],
            },
            headers={"Authorization": f"Bearer {plaintext}", "X-Daari-No-Cache": "true"},
        )
        assert response.status_code == 200, response.text
        texts = []
        for line in response.text.splitlines():
            if not line.startswith("data: ") or line.endswith("[DONE]"):
                continue
            payload = json.loads(line[len("data: ") :])
            for choice in payload.get("choices", []):
                texts.append(choice.get("delta", {}).get("content") or "")
        return "".join(texts)

    async def chat(client: AsyncClient, plaintext: str) -> str:
        response = await client.post(
            "/v1/chat/completions",
            json={
                "model": "llama3.2:3b",
                "messages": [{"role": "user", "content": prompt}],
            },
            headers={"Authorization": f"Bearer {plaintext}", "X-Daari-No-Cache": "true"},
        )
        assert response.status_code == 200, response.text
        return response.json()["choices"][0]["message"]["content"]

    transport = ASGITransport(app=application)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        assert await chat(client, strict_key.plaintext) == "Your SSN is <redacted>"
        assert await chat(client, team_key.plaintext) == f"Your SSN is {prompt}"
        assert await chat(client, override_key.plaintext) == "Your SSN is <redacted>"
        assert await chat(client, unbound_key.plaintext) == f"Your SSN is {prompt}"

        # Buffered stream semantics: the bound profile scans the full answer
        # before the first byte, exactly like the global engine does.
        assert await stream_chat(client, strict_key.plaintext) == "Your SSN is <redacted>"
        assert await stream_chat(client, team_key.plaintext) == f"Your SSN is {prompt}"

        anthropic = await client.post(
            "/v1/messages",
            json={
                "model": "llama3.2:3b",
                "max_tokens": 64,
                "messages": [{"role": "user", "content": prompt}],
            },
            headers={"x-api-key": strict_key.plaintext, "anthropic-version": "2023-06-01"},
        )
        assert anthropic.status_code == 200, anthropic.text
        assert anthropic.json()["content"][0]["text"] == "Your SSN is <redacted>"

        responses = await client.post(
            "/v1/responses",
            json={"model": "llama3.2:3b", "input": prompt},
            headers={"Authorization": f"Bearer {strict_key.plaintext}"},
        )
        assert responses.status_code == 200, responses.text
        texts = [
            part["text"]
            for item in responses.json()["output"]
            if item.get("type") == "message"
            for part in item.get("content", [])
            if part.get("type") == "output_text"
        ]
        assert texts == ["Your SSN is <redacted>"]


@pytest.mark.asyncio
async def test_stream_fallback_continue_after_mid_chunk_death(app, monkeypatch):
    """#2003: opt-in mid-stream continue yields fallback tokens on same SSE id."""
    router = app.state.ctx.router
    router.stream_fallback_continue = True
    calls = {"n": 0}

    async def dying_then_continue(request: InternalRequest):
        calls["n"] += 1
        if calls["n"] == 1:
            yield {"message": {"content": "HI "}}
            raise RuntimeError("upstream died mid-chunk")
        yield {"message": {"content": "THERE"}}
        yield {"done": True}

    for attr in ("ollama_l3", "ollama_l4", "ollama_l5", "ollama"):
        executor = getattr(router, attr, None)
        if executor is not None:
            monkeypatch.setattr(executor, "stream", dying_then_continue)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/v1/chat/completions",
            json={
                "model": "daari",
                "stream": True,
                "messages": [
                    {
                        "role": "user",
                        "content": "explain quantum decoherence in detail please",
                    }
                ],
            },
            headers={**META_HEADERS, "X-Daari-Tier-Override": "L4"},
        )
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    body = response.text
    texts = []
    ids = set()
    for line in body.splitlines():
        if not line.startswith("data: ") or line.endswith("[DONE]"):
            continue
        payload = json.loads(line[len("data: ") :])
        if isinstance(payload, dict) and payload.get("id"):
            ids.add(payload["id"])
        if "error" in payload:
            continue
        for choice in payload.get("choices", []):
            texts.append(choice.get("delta", {}).get("content") or "")
    joined = "".join(texts)
    assert "HI " in joined
    assert "THERE" in joined
    assert len(ids) == 1
    assert router.metrics.stream_fallback_continue >= 1


@pytest.mark.asyncio
async def test_agent_access_default_deny_on_multi_agent(settings, tmp_path, monkeypatch):
    """Issue #2004: opt-in deny blocks multi_agent without an agent grant."""
    from daari.auth.virtual_keys import VirtualKeyStore

    settings.server.api_key = "master"
    settings.server.virtual_keys.path = str(tmp_path / "vk.sqlite3")
    settings.server.virtual_keys.agent_access_default_deny = True
    settings.frontier.enabled = True
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    store = VirtualKeyStore(settings.virtual_keys_path)
    denied = store.create("nogrant", client_id="nogrant")
    granted = store.create(
        "withgrant", client_id="withgrant", metadata={"agents_access": True}
    )
    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)
    application.state.virtual_key_store = store
    application.state.ctx.virtual_key_store = store
    application.state.ctx.router.frontier_enabled = True
    application.state.ctx.router.frontier = type("F", (), {"api_key": "sk-test"})()

    async def fake_route(request: InternalRequest) -> InternalResponse:
        return InternalResponse(
            content="ok",
            model="m",
            daari_meta=DaariMeta(tier="L6", executor="openai", latency_ms=1),
        )

    application.state.ctx.router.route = fake_route
    body = {
        "model": "gpt-6.1-sol",
        "input": "delegate",
        "multi_agent": {"enabled": True},
    }
    transport = ASGITransport(app=application)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        blocked = await client.post(
            "/v1/responses",
            headers={"Authorization": f"Bearer {denied.plaintext}"},
            json=body,
        )
        allowed = await client.post(
            "/v1/responses",
            headers={"Authorization": f"Bearer {granted.plaintext}"},
            json=body,
        )
        off = await client.post(
            "/v1/responses",
            headers={"Authorization": f"Bearer {denied.plaintext}"},
            json={**body, "multi_agent": {"enabled": False}},
        )
    assert blocked.status_code == 403
    assert "agent" in str(blocked.json().get("detail", "")).lower() or "grant" in str(
        blocked.json().get("detail", "")
    ).lower()
    assert allowed.status_code != 403
    assert off.status_code != 403


@pytest.mark.asyncio
async def test_virtual_key_ip_allowlist_deny_and_allow(settings, tmp_path, monkeypatch):
    """#2144: per-key CIDR allowlist accepts in-range client IP and 403s outside."""
    from daari.auth.virtual_keys import VirtualKeyStore

    settings.server.api_key = "master"
    settings.server.virtual_keys.path = str(tmp_path / "vk-ip.sqlite3")
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    store = VirtualKeyStore(settings.virtual_keys_path)
    locked = store.create("locked", allowed_ips=["203.0.113.0/24"])
    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)
    application.state.virtual_key_store = store
    application.state.ctx.virtual_key_store = store

    async def fake_execute(request: InternalRequest) -> InternalResponse:
        return InternalResponse(
            content="ok",
            model=request.model or "llama3.2:3b",
            daari_meta=DaariMeta(tier="L3", executor="ollama", latency_ms=1),
        )

    mock_all_ollama_executors(monkeypatch, application.state.ctx.router, fake_execute)

    from daari.auth import invalid_key_throttle

    monkeypatch.setattr(
        invalid_key_throttle,
        "client_ip_from_request",
        lambda _req: "198.51.100.9",
    )
    transport = ASGITransport(app=application)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        denied = await client.post(
            "/v1/chat/completions",
            headers={
                "Authorization": f"Bearer {locked.plaintext}",
                "X-Daari-No-Cache": "true",
            },
            json={
                "model": "llama3.2:3b",
                "messages": [{"role": "user", "content": "hi"}],
            },
        )
        assert denied.status_code == 403
        assert denied.json()["error"]["code"] == "ip_not_allowed"

        monkeypatch.setattr(
            invalid_key_throttle,
            "client_ip_from_request",
            lambda _req: "203.0.113.44",
        )
        allowed = await client.post(
            "/v1/chat/completions",
            headers={
                "Authorization": f"Bearer {locked.plaintext}",
                "X-Daari-No-Cache": "true",
            },
            json={
                "model": "llama3.2:3b",
                "messages": [{"role": "user", "content": "hi"}],
            },
        )
        assert allowed.status_code == 200


@pytest.mark.asyncio
async def test_revoke_subject_offboarding_kill_switch(settings, tmp_path, monkeypatch):
    """#2145: admin revoke-subject kills SSO keys and leaves others intact."""
    from daari.auth.virtual_keys import VirtualKeyStore
    from daari.enterprise.audit import AuditLog

    settings.server.api_key = "master"
    settings.server.virtual_keys.path = str(tmp_path / "vk-revoke-subject.sqlite3")
    settings.enterprise.audit_path = str(tmp_path / "audit-revoke-subject.sqlite3")
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    store = VirtualKeyStore(settings.virtual_keys_path)
    alice_keys = [store.create(f"alice-{i}", client_id="sso:alice") for i in range(3)]
    bob = store.create("bob", client_id="sso:bob")
    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)
    application.state.virtual_key_store = store
    application.state.ctx.virtual_key_store = store

    async def fake_execute(request: InternalRequest) -> InternalResponse:
        return InternalResponse(
            content="ok",
            model=request.model or "llama3.2:3b",
            daari_meta=DaariMeta(tier="L3", executor="ollama", latency_ms=1),
        )

    mock_all_ollama_executors(monkeypatch, application.state.ctx.router, fake_execute)
    transport = ASGITransport(app=application)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        denied = await client.post(
            "/v1/daari/keys/revoke-subject",
            headers={"Authorization": f"Bearer {bob.plaintext}"},
            json={"subject": "alice"},
        )
        assert denied.status_code == 403

        ok = await client.post(
            "/v1/daari/keys/revoke-subject",
            headers={"Authorization": "Bearer master"},
            json={"subject": "alice"},
        )
        assert ok.status_code == 200
        assert ok.json() == {"revoked": 3}

        for created in alice_keys:
            chat = await client.post(
                "/v1/chat/completions",
                headers={
                    "Authorization": f"Bearer {created.plaintext}",
                    "X-Daari-No-Cache": "true",
                },
                json={
                    "model": "llama3.2:3b",
                    "messages": [{"role": "user", "content": "hi"}],
                },
            )
            assert chat.status_code in (401, 403)

        bob_ok = await client.post(
            "/v1/chat/completions",
            headers={
                "Authorization": f"Bearer {bob.plaintext}",
                "X-Daari-No-Cache": "true",
            },
            json={
                "model": "llama3.2:3b",
                "messages": [{"role": "user", "content": "hi"}],
            },
        )
        assert bob_ok.status_code == 200

        again = await client.post(
            "/v1/daari/keys/revoke-subject",
            headers={"Authorization": "Bearer master"},
            json={"subject": "alice"},
        )
        assert again.status_code == 200
        assert again.json() == {"revoked": 0}

    audit = AuditLog(settings.enterprise.audit_path)
    events = [e for e in audit.list() if e["action"] == "keys.revoke_subject"]
    assert len(events) == 3


@pytest.mark.asyncio
async def test_baggage_to_tags_on_chat(settings, monkeypatch):
    """Opt-in W3C baggage keys land on meta.tags for signal_overrides (#2153)."""
    settings.routing.baggage_to_tags = True
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)
    seen: list[InternalRequest] = []

    async def fake_execute(request: InternalRequest) -> InternalResponse:
        seen.append(request)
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

    mock_all_ollama_executors(monkeypatch, application.state.ctx.router, fake_execute)
    transport = ASGITransport(app=application)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/v1/chat/completions",
            json={
                "model": "daari",
                "messages": [{"role": "user", "content": "hello"}],
                "metadata": {"tags": ["eval"]},
            },
            headers={
                "X-Daari-Tags": "canary",
                "baggage": "team=eng,env=prod",
            },
        )
    assert response.status_code == 200
    assert seen
    assert seen[0].meta.tags == ["baggage:env", "baggage:team", "canary", "eval"]


@pytest.mark.asyncio
async def test_messages_maps_finish_reason_to_stop_reason(app, monkeypatch):
    """Non-stream /v1/messages maps length→max_tokens; L6 pause_turn passes (#2232)."""

    async def truncated(_request: InternalRequest) -> InternalResponse:
        return InternalResponse(
            content="cut off",
            model="llama3.2:3b",
            finish_reason="length",
            daari_meta=DaariMeta(
                tier="L3",
                executor="ollama",
                provider_id="ollama:l3",
                latency_ms=1,
            ),
        )

    monkeypatch.setattr(app.state.ctx.router, "route", truncated)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/v1/messages",
            json={
                "model": "daari",
                "messages": [{"role": "user", "content": "write a lot"}],
                "max_tokens": 8,
            },
        )
    assert response.status_code == 200
    assert response.json()["stop_reason"] == "max_tokens"

    async def paused(_request: InternalRequest) -> InternalResponse:
        return InternalResponse(
            content="server paused",
            model="claude-sonnet-4-0",
            finish_reason="pause_turn",
            daari_meta=DaariMeta(
                tier="L6",
                executor="frontier",
                provider_id="anthropic",
                latency_ms=10,
            ),
        )

    monkeypatch.setattr(app.state.ctx.router, "route", paused)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/v1/messages",
            json={
                "model": "claude-sonnet-4-0",
                "messages": [{"role": "user", "content": "long tool turn"}],
                "max_tokens": 256,
            },
        )
    assert response.status_code == 200
    assert response.json()["stop_reason"] == "pause_turn"


@pytest.mark.asyncio
async def test_chat_finish_reason_length_from_anthropic_truncation(app, monkeypatch):
    """OpenAI chat reports finish_reason length when L6 Anthropic truncated (#2232)."""

    async def truncated_l6(_request: InternalRequest) -> InternalResponse:
        return InternalResponse(
            content="truncated",
            model="claude-sonnet-4-0",
            finish_reason="length",
            daari_meta=DaariMeta(
                tier="L6",
                executor="frontier",
                provider_id="anthropic",
                latency_ms=12,
            ),
        )

    monkeypatch.setattr(app.state.ctx.router, "route", truncated_l6)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/v1/chat/completions",
            json={
                "model": "daari",
                "messages": [{"role": "user", "content": "hello"}],
                "stream": False,
            },
            headers={"X-Daari-Meta": "true"},
        )
    assert response.status_code == 200
    assert response.json()["choices"][0]["finish_reason"] == "length"


@pytest.mark.asyncio
async def test_messages_stream_stop_reason_from_finish_reason(app, monkeypatch):
    """Streamed message_delta uses max_tokens when the backend truncated (#2232)."""

    async def fake_stream(_request: InternalRequest):
        yield {"message": {"role": "assistant", "content": "hi"}}
        yield {
            "message": {"role": "assistant", "content": "hi"},
            "done": True,
            "done_reason": "length",
        }

    monkeypatch.setattr(app.state.ctx.router.ollama, "stream", fake_stream)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/v1/messages",
            json={
                "model": "daari",
                "messages": [{"role": "user", "content": "hi"}],
                "max_tokens": 8,
                "stream": True,
            },
        )
    assert response.status_code == 200
    deltas = []
    for line in response.text.splitlines():
        if not line.startswith("data: "):
            continue
        event = json.loads(line[6:])
        if event.get("type") == "message_delta":
            deltas.append(event)
    assert deltas
    assert deltas[-1]["delta"]["stop_reason"] == "max_tokens"


@pytest.mark.asyncio
async def test_length_truncated_local_turn_served_honestly_but_never_l0(app, monkeypatch):
    """A max_tokens-truncated local answer re-executes on repeat; complete ones hit L0 (#2330)."""
    calls: list[str] = []

    async def truncated_execute(request: InternalRequest) -> InternalResponse:
        calls.append(request.messages[-1].content or "")
        truncated = "truncated" in (request.messages[-1].content or "")
        return InternalResponse(
            content="partial answer" if truncated else "complete answer",
            model="llama3.2:3b",
            finish_reason="length" if truncated else "stop",
            daari_meta=DaariMeta(tier="L3", executor="ollama", provider_id="ollama", latency_ms=5),
        )

    monkeypatch.setattr(app.state.ctx.router.ollama, "execute", truncated_execute)
    truncated_payload = {
        "model": "llama3.2:3b",
        "messages": [{"role": "user", "content": "truncated turn"}],
        "max_tokens": 4,
    }
    complete_payload = {
        "model": "llama3.2:3b",
        "messages": [{"role": "user", "content": "complete turn"}],
    }
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:

        async def chat(payload: dict) -> dict:
            response = await client.post(
                "/v1/chat/completions", json=payload, headers=META_HEADERS
            )
            assert response.status_code == 200
            return response.json()

        first = await chat(truncated_payload)
        second = await chat(truncated_payload)
        third = await chat(complete_payload)
        fourth = await chat(complete_payload)

    assert first["choices"][0]["finish_reason"] == "length"
    assert second["choices"][0]["finish_reason"] == "length"
    assert second["daari_meta"]["tier"] == "L3", "truncated turn must not replay from L0"
    assert third["daari_meta"]["tier"] == "L3"
    assert fourth["daari_meta"]["tier"] == "L0"
    assert fourth["choices"][0]["finish_reason"] == "stop"
    assert calls == ["truncated turn", "truncated turn", "complete turn"]


@pytest.mark.asyncio
async def test_stream_abort_finish_reason_not_successful_stop(app, monkeypatch):
    """Upstream abort must not look like a clean stop to the client (#2241)."""

    async def fake_stream(_request: InternalRequest):
        yield {"message": {"role": "assistant", "content": "partial"}}
        yield {"done": True, "done_reason": "abort"}

    monkeypatch.setattr(app.state.ctx.router.ollama, "stream", fake_stream)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/v1/chat/completions",
            json={
                "model": "daari",
                "messages": [{"role": "user", "content": "hi"}],
                "stream": True,
            },
            headers={"X-Daari-No-Cache": "true"},
        )
    assert response.status_code == 200
    finish_reasons = []
    errors = []
    for line in response.text.splitlines():
        if not line.startswith("data: ") or line == "data: [DONE]":
            continue
        payload = json.loads(line[len("data: ") :])
        if "error" in payload:
            errors.append(payload["error"])
        for choice in payload.get("choices") or []:
            if choice.get("finish_reason"):
                finish_reasons.append(choice["finish_reason"])
    assert errors, f"expected stream_incomplete, got: {response.text}"
    assert errors[-1].get("type") == "stream_incomplete"
    assert "stop" not in finish_reasons


@pytest.mark.asyncio
async def test_stream_missing_terminal_not_successful_stop(app, monkeypatch):
    """Content without a terminal done/finish_reason is not a clean stop (#2241)."""

    async def fake_stream(_request: InternalRequest):
        yield {"message": {"role": "assistant", "content": "truncated"}}
        # No done event — connection dropped after partial tokens.

    monkeypatch.setattr(app.state.ctx.router.ollama, "stream", fake_stream)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/v1/chat/completions",
            json={
                "model": "daari",
                "messages": [{"role": "user", "content": "hi"}],
                "stream": True,
            },
            headers={"X-Daari-No-Cache": "true"},
        )
    assert response.status_code == 200
    finish_reasons = []
    errors = []
    for line in response.text.splitlines():
        if not line.startswith("data: ") or line == "data: [DONE]":
            continue
        payload = json.loads(line[len("data: ") :])
        if "error" in payload:
            errors.append(payload["error"])
        for choice in payload.get("choices") or []:
            if choice.get("finish_reason"):
                finish_reasons.append(choice["finish_reason"])
    assert errors, f"expected stream_incomplete, got: {response.text}"
    assert errors[-1].get("type") == "stream_incomplete"
    assert "stop" not in finish_reasons



def _frontier_sse_fixture(settings, monkeypatch, *, stop_reason: str, tool_use: bool = False):
    """Real FrontierExecutor over a mocked Anthropic upstream ending ``stop_reason`` (#2331)."""
    from daari.router.frontier import FrontierExecutor

    settings.frontier.enabled = True
    settings.frontier.confidence_threshold = 0.99
    settings.frontier.provider = "anthropic"
    settings.frontier.model = "claude-sonnet-4-0"
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    settings.server.sse_keepalive_seconds = 0
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")

    if tool_use:
        blocks = (
            'event: content_block_start\ndata: {"type":"content_block_start","index":0,'
            '"content_block":{"type":"tool_use","id":"toolu_1","name":"lookup","input":{}}}\n\n'
            'event: content_block_delta\ndata: {"type":"content_block_delta","index":0,'
            '"delta":{"type":"input_json_delta","partial_json":"{\\"q\\":\\"x\\"}"}}\n\n'
            'event: content_block_stop\ndata: {"type":"content_block_stop","index":0}\n\n'
        )
        content = [{"type": "tool_use", "id": "toolu_1", "name": "lookup", "input": {"q": "x"}}]
    else:
        blocks = (
            'event: content_block_delta\ndata: {"type":"content_block_delta","index":0,'
            '"delta":{"type":"text_delta","text":"FRONTIER TEXT"}}\n\n'
        )
        content = [{"type": "text", "text": "FRONTIER TEXT"}]
    sse_body = (
        'event: message_start\ndata: {"type":"message_start","message":{"id":"msg_1",'
        '"usage":{"input_tokens":5,"output_tokens":0}}}\n\n'
        + blocks
        + 'event: message_delta\ndata: {"type":"message_delta","delta":{"stop_reason":"'
        + stop_reason
        + '","stop_sequence":null},"usage":{"output_tokens":7}}\n\n'
        'event: message_stop\ndata: {"type":"message_stop"}\n\n'
    )

    def handler(request):
        import httpx

        payload = json.loads(request.content)
        if payload.get("stream"):
            return httpx.Response(
                200, content=sse_body.encode(), headers={"content-type": "text/event-stream"}
            )
        return httpx.Response(
            200,
            json={
                "id": "msg_1",
                "type": "message",
                "role": "assistant",
                "model": "claude-sonnet-4-0",
                "content": content,
                "stop_reason": stop_reason,
                "usage": {"input_tokens": 5, "output_tokens": 7},
            },
        )

    import httpx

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

    async def short_stream(request: InternalRequest, **kwargs):
        yield {"message": {"content": "no"}}
        yield {"done": True, "done_reason": "stop"}

    for tier in ("ollama", "ollama_l3", "ollama_l4", "ollama_l5"):
        exe = getattr(application.state.ctx.router, tier)
        monkeypatch.setattr(exe, "execute", short_local)
        monkeypatch.setattr(exe, "stream", short_stream)
    return application


def _chat_finish_reasons(text: str) -> list[str]:
    out = []
    for line in text.splitlines():
        if not line.startswith("data: ") or line.strip() == "data: [DONE]":
            continue
        payload = json.loads(line[6:])
        for choice in payload.get("choices") or []:
            if choice.get("finish_reason"):
                out.append(choice["finish_reason"])
    return out


@pytest.mark.asyncio
async def test_chat_stream_relay_frontier_max_tokens_is_length(settings, monkeypatch):
    """Relayed L6 Anthropic stream ending max_tokens → terminal finish_reason length (#2331)."""
    application = _frontier_sse_fixture(settings, monkeypatch, stop_reason="max_tokens")
    transport = ASGITransport(app=application)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/v1/chat/completions",
            json={
                "model": "daari",
                "messages": [{"role": "user", "content": "escalate stream please"}],
                "stream": True,
            },
            headers=META_HEADERS,
        )
    assert response.status_code == 200, response.text
    assert "FRONTIER TEXT" in response.text
    assert _chat_finish_reasons(response.text) == ["length"]


@pytest.mark.asyncio
async def test_chat_stream_relay_frontier_tool_use_is_tool_calls(settings, monkeypatch):
    """Relayed L6 Anthropic stream ending tool_use → finish_reason tool_calls (#2331)."""
    application = _frontier_sse_fixture(
        settings, monkeypatch, stop_reason="tool_use", tool_use=True
    )
    transport = ASGITransport(app=application)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/v1/chat/completions",
            json={
                "model": "daari",
                "messages": [{"role": "user", "content": "escalate stream please"}],
                "tools": [
                    {
                        "type": "function",
                        "function": {"name": "lookup", "parameters": {"type": "object"}},
                    }
                ],
                "stream": True,
            },
            headers=META_HEADERS,
        )
    assert response.status_code == 200, response.text
    assert "toolu_1" in response.text
    assert _chat_finish_reasons(response.text) == ["tool_calls"]


@pytest.mark.asyncio
async def test_messages_stream_frontier_max_tokens_stop_reason(settings, monkeypatch):
    """/v1/messages stream escalated to L6 mirrors upstream max_tokens (#2331)."""
    application = _frontier_sse_fixture(settings, monkeypatch, stop_reason="max_tokens")
    transport = ASGITransport(app=application)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/v1/messages",
            json={
                "model": "daari",
                "messages": [{"role": "user", "content": "escalate stream please"}],
                "max_tokens": 64,
                "stream": True,
            },
        )
    assert response.status_code == 200, response.text
    assert "FRONTIER TEXT" in response.text
    deltas = []
    for line in response.text.splitlines():
        if not line.startswith("data: "):
            continue
        event = json.loads(line[6:])
        if event.get("type") == "message_delta":
            deltas.append(event)
    assert deltas
    assert deltas[-1]["delta"]["stop_reason"] == "max_tokens"


@pytest.mark.asyncio
async def test_responses_deferred_tools_withheld_until_visible(app, monkeypatch):
    """Deferred schemas never reach the model; search tool does (#2392)."""
    seen: list[InternalRequest] = []

    async def fake_execute(request: InternalRequest) -> InternalResponse:
        seen.append(request)
        return InternalResponse(
            content="ok",
            model="llama3.2:3b",
            daari_meta=DaariMeta(tier="L3", executor="ollama", provider_id="ollama"),
        )

    monkeypatch.setattr(app.state.ctx.router.ollama, "execute", fake_execute)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/v1/responses",
            json={
                "model": "daari",
                "input": "weather?",
                "tools": [
                    {"type": "openrouter:tool_search"},
                    {
                        "type": "function",
                        "name": "get_weather",
                        "description": "weather in a city",
                        "parameters": {"type": "object", "properties": {}},
                        "defer_loading": True,
                    },
                    {
                        "type": "function",
                        "name": "ping",
                        "description": "always on",
                        "parameters": {"type": "object", "properties": {}},
                    },
                ],
            },
            headers=META_HEADERS,
        )
    assert response.status_code == 200, response.text
    assert seen
    names = []
    for tool in seen[0].tools or []:
        if isinstance(tool, dict):
            fn = tool.get("function") if isinstance(tool.get("function"), dict) else {}
            names.append(fn.get("name") or tool.get("name"))
    assert "get_weather" not in names
    assert "ping" in names
    assert "tool_search" in names


@pytest.mark.asyncio
async def test_responses_deferred_tools_invalid_scope_400(app, monkeypatch):
    async def fake_execute(request: InternalRequest) -> InternalResponse:
        return InternalResponse(
            content="ok",
            model="llama3.2:3b",
            daari_meta=DaariMeta(tier="L3", executor="ollama", provider_id="ollama"),
        )

    monkeypatch.setattr(app.state.ctx.router.ollama, "execute", fake_execute)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/v1/responses",
            json={
                "model": "daari",
                "input": "hi",
                "deferred_tools": {"scope": "client"},
                "tools": [
                    {
                        "type": "function",
                        "name": "ping",
                        "parameters": {"type": "object", "properties": {}},
                    }
                ],
            },
            headers=META_HEADERS,
        )
    assert response.status_code == 400
    assert "scope" in response.text.lower()


@pytest.mark.asyncio
async def test_messages_deferred_tools_withheld(app, monkeypatch):
    seen: list[InternalRequest] = []

    async def fake_execute(request: InternalRequest) -> InternalResponse:
        seen.append(request)
        return InternalResponse(
            content="ok",
            model="llama3.2:3b",
            daari_meta=DaariMeta(tier="L3", executor="ollama", provider_id="ollama"),
        )

    monkeypatch.setattr(app.state.ctx.router.ollama, "execute", fake_execute)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/v1/messages",
            json={
                "model": "daari",
                "max_tokens": 32,
                "messages": [{"role": "user", "content": "weather?"}],
                "tools": [
                    {"type": "tool_search_tool_regex"},
                    {
                        "name": "get_weather",
                        "description": "weather",
                        "input_schema": {"type": "object", "properties": {}},
                        "defer_loading": True,
                    },
                ],
            },
            headers=META_HEADERS,
        )
    assert response.status_code == 200, response.text
    assert seen
    names = [
        ((t.get("function") or {}).get("name") if isinstance(t, dict) else None)
        for t in (seen[0].tools or [])
    ]
    assert "get_weather" not in names
    assert "tool_search" in names


@pytest.mark.asyncio
async def test_gateway_chat_compaction_trigger_compacts_locally_and_forwards_on_l6(
    settings, monkeypatch
):
    import httpx
    from daari.router.frontier import FrontierExecutor
    from daari.router.frontier_pool import FrontierPool

    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    settings.routing.compact_to_fit.enabled = True
    settings.routing.compact_to_fit.max_messages = 20
    settings.routing.compact_to_fit.max_tokens = 0
    settings.frontier.enabled = True
    settings.frontier.confidence_threshold = 0.99
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)

    captured_l6: dict = {}

    def l6_handler(request: httpx.Request) -> httpx.Response:
        captured_l6["body"] = json.loads(request.content)
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": "Frontier compacted answer."}}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5},
            },
        )

    l6_exe = FrontierExecutor(
        base_url="https://api.openai.com/v1",
        default_model="gpt-5",
        api_key="sk-test",
        provider="openai",
        transport=httpx.MockTransport(l6_handler),
    )
    application.state.ctx.router.frontier = FrontierPool.from_single(l6_exe)

    async def low_conf_local(request: InternalRequest) -> InternalResponse:
        return InternalResponse(
            content="no",
            model="llama3.2:3b",
            daari_meta=DaariMeta(tier="L3", executor="ollama", provider_id="ollama"),
        )

    mock_all_ollama_executors(monkeypatch, application.state.ctx.router, low_conf_local)
    messages = [
        {"role": "system", "content": "You are a helpful coding assistant."},
        {"role": "user", "content": "x" * 240},
        {"role": "assistant", "content": "y" * 240},
        {"role": "user", "content": "z" * 240},
        {"role": "assistant", "content": "w" * 240},
        {
            "role": "user",
            "content": "Compare Raft and Paxos consensus failure modes in detail.",
        },
    ]
    transport = ASGITransport(app=application)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/v1/chat/completions",
            json={
                "model": "daari",
                "messages": messages,
                "compaction_trigger": 150,
            },
            headers=META_HEADERS,
        )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["daari_meta"]["tier"] == "L6", f"meta={body['daari_meta']} captured={captured_l6}"
    assert body["daari_meta"]["compact_to_fit"] is not None
    assert body["daari_meta"]["compact_to_fit"]["messages_after"] < len(messages)
    assert captured_l6["body"]["compaction_trigger"] == 150


@pytest.mark.asyncio
async def test_gateway_messages_accepts_compaction_trigger(app, monkeypatch):
    async def fake_execute(request: InternalRequest) -> InternalResponse:
        return InternalResponse(
            content="ok",
            model="llama3.2:3b",
            daari_meta=DaariMeta(tier="L3", executor="ollama", provider_id="ollama"),
        )

    monkeypatch.setattr(app.state.ctx.router.ollama, "execute", fake_execute)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/v1/messages",
            json={
                "model": "daari",
                "max_tokens": 32,
                "messages": [{"role": "user", "content": "hello"}],
                "compaction_trigger": "auto",
            },
            headers=META_HEADERS,
        )
    assert response.status_code == 200, response.text


@pytest.mark.asyncio
async def test_gateway_private_frontier_host_blocked_returns_403(settings, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    monkeypatch.delenv("TRUSTED_CUSTOM_HOSTS", raising=False)
    settings.frontier.enabled = True
    settings.frontier.base_url = "http://169.254.169.254/v1"
    settings.frontier.confidence_threshold = 0.99
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)

    async def low_conf_local(request: InternalRequest) -> InternalResponse:
        return InternalResponse(
            content="no",
            model="llama3.2:3b",
            daari_meta=DaariMeta(tier="L3", executor="ollama", provider_id="ollama"),
        )

    mock_all_ollama_executors(monkeypatch, application.state.ctx.router, low_conf_local)
    transport = ASGITransport(app=application)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/v1/chat/completions",
            json={
                "model": "daari",
                "messages": [
                    {
                        "role": "user",
                        "content": "Compare Raft and Paxos consensus failure modes in detail.",
                    }
                ],
            },
            headers=META_HEADERS,
        )
    assert response.status_code == 403, response.text
    assert "blocked" in response.text.lower()


@pytest.mark.asyncio
async def test_gateway_provisional_providers_fail_closed_returns_400(settings, monkeypatch):
    from daari.config.settings import FrontierProviderConfig

    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-test")
    settings.frontier.enabled = True
    settings.frontier.allow_provisional_providers = False
    settings.frontier.confidence_threshold = 0.99
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    settings.frontier.providers = [
        FrontierProviderConfig(
            id="openrouter-prov",
            base_url="https://openrouter.ai/api/v1",
            model="openrouter/auto",
            api_key_env="OPENROUTER_API_KEY",
            provisional=True,
        )
    ]
    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)

    async def low_conf_execute(request: InternalRequest) -> InternalResponse:
        return InternalResponse(
            content="no",
            model="llama3.2:3b",
            daari_meta=DaariMeta(tier="L3", executor="ollama", provider_id="ollama"),
        )

    mock_all_ollama_executors(monkeypatch, application.state.ctx.router, low_conf_execute)
    transport = ASGITransport(app=application)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/v1/chat/completions",
            json={
                "model": "daari",
                "messages": [
                    {
                        "role": "user",
                        "content": (
                            "Provide a thorough architectural comparison of Raft and Paxos "
                            "consensus protocols with failure mode analysis."
                        ),
                    }
                ],
                "provider": {"allow_provisional_providers": True},
            },
            headers=META_HEADERS,
        )
    assert response.status_code == 400, response.text
    assert "provisional" in response.text.lower()


@pytest.mark.asyncio
async def test_gateway_app_group_shared_budget_402_and_attribution(
    settings, tmp_path, monkeypatch
):
    from daari.auth.virtual_keys import BudgetWindow

    settings.server.api_key = "master-secret-key"
    settings.server.virtual_keys.enabled = True
    settings.server.virtual_keys.path = str(tmp_path / "vk.db")
    settings.usage.enabled = True
    settings.usage.path = str(tmp_path / "usage.db")
    settings.usage.spend.enabled = True
    settings.usage.spend.path = str(tmp_path / "spend.db")
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False

    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)
    store = application.state.virtual_key_store
    ledger = application.state.ctx.router.usage_ledger
    spend_ledger = application.state.ctx.router.spend_ledger

    k1 = store.create("app-svc-a", budget_windows=(BudgetWindow("day", 50.0),))
    k2 = store.create("app-svc-b", budget_windows=(BudgetWindow("day", 50.0),))
    k3 = store.create("outsider-svc", budget_windows=(BudgetWindow("day", 50.0),))

    async def fake_execute(request: InternalRequest) -> InternalResponse:
        return InternalResponse(
            content="ok",
            model="llama3.2:3b",
            daari_meta=DaariMeta(tier="L3", executor="ollama", provider_id="ollama"),
        )

    mock_all_ollama_executors(monkeypatch, application.state.ctx.router, fake_execute)

    master_headers = {"Authorization": "Bearer master-secret-key"}
    transport = ASGITransport(app=application)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        # Admin CRUD: create app group with shared $1.00/day budget for k1 + k2.
        created = await client.post(
            "/v1/daari/app-groups",
            json={
                "app_group_id": "checkout-bot",
                "name": "Checkout Bot",
                "max_budget": 1.0,
                "budget_window": "day",
                "key_ids": [k1.key.key_id, k2.key.key_id],
            },
            headers=master_headers,
        )
        assert created.status_code == 201, created.text
        assert created.json()["app_group_id"] == "checkout-bot"

        # Member key A succeeds while under budget and attributes spend row.
        r1 = await client.post(
            "/v1/chat/completions",
            json={"model": "daari", "messages": [{"role": "user", "content": "hi"}]},
            headers={"Authorization": f"Bearer {k1.plaintext}"},
        )
        assert r1.status_code == 200, r1.text

        # Spend rows carry app_group_id.
        spend_rows = list(spend_ledger.iter_rows(since="2000-01-01T00:00:00+00:00"))
        assert any(row.get("app_group_id") == "checkout-bot" for row in spend_rows)

        # Stats & report surface app_groups.
        stats = await client.get("/v1/daari/stats", headers=master_headers)
        assert stats.status_code == 200, stats.text
        assert any(
            g["app_group_id"] == "checkout-bot" for g in stats.json().get("app_groups", [])
        )

        report = await client.get("/v1/daari/report", headers=master_headers)
        assert report.status_code == 200, report.text
        assert any(
            g["app_group_id"] == "checkout-bot" for g in report.json().get("app_groups", [])
        )

        # Exhaust shared $1.00/day budget across k1 ($0.60) + k2 ($0.50).
        ledger.record(
            tier="L6",
            client_id=k1.key.client_id or k1.key.key_id,
            input_tokens=300_000,
            output_tokens=0,
        )
        ledger.record(
            tier="L6",
            client_id=k2.key.client_id or k2.key.key_id,
            input_tokens=250_000,
            output_tokens=0,
        )

        # Both member keys receive HTTP 402 with app_group scope.
        for plaintext in (k1.plaintext, k2.plaintext):
            denied = await client.post(
                "/v1/chat/completions",
                json={"model": "daari", "messages": [{"role": "user", "content": "hi"}]},
                headers={"Authorization": f"Bearer {plaintext}"},
            )
            assert denied.status_code == 402, denied.text
            err = denied.json()["error"]
            assert err["scope"] == "app_group"
            assert err["app_group_id"] == "checkout-bot"

        # Non-member key is isolated and still succeeds.
        outsider = await client.post(
            "/v1/chat/completions",
            json={"model": "daari", "messages": [{"role": "user", "content": "hi"}]},
            headers={"Authorization": f"Bearer {k3.plaintext}"},
        )
        assert outsider.status_code == 200, outsider.text

        # Admin PATCH & DELETE work.
        patched = await client.patch(
            "/v1/daari/app-groups/checkout-bot",
            json={"max_budget": 5.0},
            headers=master_headers,
        )
        assert patched.status_code == 200, patched.text
        assert patched.json()["max_budget"] == 5.0

        deleted = await client.delete(
            "/v1/daari/app-groups/checkout-bot",
            headers=master_headers,
        )
        assert deleted.status_code == 200, deleted.text


@pytest.mark.asyncio
async def test_gateway_sso_mint_and_keys_creator_user_id_filter(settings, tmp_path):
    """End-to-end SSO login mint persists creator_user_id and GET /v1/daari/keys filters it (#2531)."""
    from daari.auth.virtual_keys import VirtualKeyStore
    from daari.enterprise.config import SsoKeyPolicy
    from daari.enterprise.sso import mint_dev_token

    settings.server.api_key = "master-sekret"
    settings.server.virtual_keys.enabled = True
    settings.server.virtual_keys.path = str(tmp_path / "vk.sqlite3")
    settings.enterprise.audit_path = str(tmp_path / "audit.sqlite3")
    settings.enterprise.sso.enabled = True
    settings.enterprise.sso.secret = "sso-hs-secret"
    settings.enterprise.sso.issuer = "daari-dev"
    settings.enterprise.sso.mint_virtual_key_on_login = True
    settings.enterprise.sso.key_mappings = {"eng": SsoKeyPolicy(daily_budget_usd=5.0)}

    store = VirtualKeyStore(settings.virtual_keys_path)
    app = create_app(settings)
    app.state.ctx = AppContext.from_settings(settings)
    app.state.virtual_key_store = store
    app.state.ctx.virtual_key_store = store

    alice_token = mint_dev_token(
        subject="alice-sub",
        role="user",
        secret="sso-hs-secret",
        issuer="daari-dev",
        extra={"groups": ["eng"]},
    )
    bob_token = mint_dev_token(
        subject="bob-sub",
        role="user",
        secret="sso-hs-secret",
        issuer="daari-dev",
        extra={"groups": ["eng"]},
    )
    limited_admin = mint_dev_token(
        subject="ops-no-creators",
        role="admin",
        secret="sso-hs-secret",
        issuer="daari-dev",
        extra={"can_view_creators": False},
    )

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        r_alice = await client.post(
            "/v1/daari/sso/session",
            headers={"Authorization": f"Bearer {alice_token}"},
        )
        assert r_alice.status_code == 200, r_alice.text
        alice_key_id = r_alice.json()["virtual_key_id"]

        r_bob = await client.post(
            "/v1/daari/sso/session",
            headers={"Authorization": f"Bearer {bob_token}"},
        )
        assert r_bob.status_code == 200, r_bob.text

        # Master key filters to alice-sub and sees creator_user_id.
        filtered = await client.get(
            "/v1/daari/keys",
            params={"creator_user_id": "alice-sub"},
            headers={"Authorization": "Bearer master-sekret"},
        )
        assert filtered.status_code == 200, filtered.text
        body = filtered.json()
        assert body["total"] == 1
        assert body["keys"][0]["key_id"] == alice_key_id
        assert body["keys"][0]["creator_user_id"] == "alice-sub"

        # Caller without creator-view permission gets 403 on filter and omits field on list.
        denied = await client.get(
            "/v1/daari/keys",
            params={"creator_user_id": "alice-sub"},
            headers={"Authorization": f"Bearer {limited_admin}"},
        )
        assert denied.status_code == 403

        listing = await client.get(
            "/v1/daari/keys",
            headers={"Authorization": f"Bearer {limited_admin}"},
        )
        assert listing.status_code == 200
        assert listing.json()["total"] == 2
        assert all("creator_user_id" not in row for row in listing.json()["keys"])


@pytest.mark.asyncio
async def test_gateway_byok_only_skips_same_provider_shared_slot(
    settings, tmp_path, monkeypatch
):
    import httpx

    from daari.auth.virtual_keys import VirtualKeyStore
    from daari.config.settings import FrontierProviderConfig

    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-org-anth")
    settings.server.api_key = "master-secret"
    settings.server.virtual_keys.enabled = True
    settings.server.virtual_keys.path = str(tmp_path / "vk.sqlite3")
    settings.frontier.enabled = True
    settings.frontier.confidence_threshold = 0.99
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    settings.frontier.providers = [
        FrontierProviderConfig(
            id="anthropic-byok",
            base_url="https://api.anthropic.com",
            model="claude-sonnet-4",
            keys=["sk-org-anth"],
        ),
        FrontierProviderConfig(
            id="anthropic-shared",
            base_url="https://api.anthropic.com",
            model="claude-opus-4",
            keys=["sk-org-anth"],
        ),
    ]
    store = VirtualKeyStore(settings.virtual_keys_path)
    created = store.create(
        "byok-user",
        frontier_api_key="sk-tenant-revoked",
        frontier_is_byok_only=True,
    )

    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)
    application.state.virtual_key_store = store
    application.state.ctx.virtual_key_store = store

    async def low_conf_execute(request: InternalRequest) -> InternalResponse:
        return InternalResponse(
            content="no",
            model="llama3.2:3b",
            daari_meta=DaariMeta(tier="L3", executor="ollama", provider_id="ollama"),
        )

    mock_all_ollama_executors(monkeypatch, application.state.ctx.router, low_conf_execute)

    seen: list[str] = []
    pool = application.state.ctx.router.frontier

    async def fail_401(request, *, escalated_from, local_confidence):
        seen.append("anthropic-byok")
        req = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
        raise httpx.HTTPStatusError("401", request=req, response=httpx.Response(401, request=req))

    async def should_not_run(request, *, escalated_from, local_confidence):
        seen.append("anthropic-shared")
        return InternalResponse(
            content="leaked org shared slot",
            model="claude-opus-4",
            daari_meta=DaariMeta(tier="L6", executor="frontier", provider_id="anthropic-shared"),
        )

    pool.slots[0].executor.execute = fail_401  # type: ignore[method-assign]
    pool.slots[1].executor.execute = should_not_run  # type: ignore[method-assign]

    transport = ASGITransport(app=application)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/v1/chat/completions",
            json={
                "model": "daari",
                "messages": [
                    {
                        "role": "user",
                        "content": (
                            "Provide a thorough architectural comparison of Raft and Paxos "
                            "consensus protocols with failure mode analysis."
                        ),
                    }
                ],
            },
            headers={**META_HEADERS, "Authorization": f"Bearer {created.plaintext}"},
        )
    assert response.status_code == 200, response.text
    assert response.json()["daari_meta"]["tier"] == "L3"
    assert seen == ["anthropic-byok"]
    snap = application.state.ctx.metrics.snapshot(include_histograms=True)["frontier_binding"]
    assert snap.get("key:byok_only_skip") == 1
    assert snap.get("key:byok_only_miss") == 1


@pytest.mark.asyncio
async def test_gateway_is_required_skips_covered_shared_slot(
    settings, tmp_path, monkeypatch
):
    import httpx

    from daari.auth.virtual_keys import VirtualKeyStore
    from daari.config.settings import FrontierProviderConfig

    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-org-anth")
    settings.server.api_key = "master-secret"
    settings.server.virtual_keys.enabled = True
    settings.server.virtual_keys.path = str(tmp_path / "vk.sqlite3")
    settings.frontier.enabled = True
    settings.frontier.confidence_threshold = 0.99
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    settings.frontier.providers = [
        FrontierProviderConfig(
            id="anthropic-byok",
            base_url="https://api.anthropic.com",
            model="claude-sonnet-4",
            keys=["sk-org-anth"],
        ),
        FrontierProviderConfig(
            id="anthropic-shared",
            base_url="https://api.anthropic.com",
            model="claude-opus-4",
            keys=["sk-org-anth"],
        ),
    ]
    store = VirtualKeyStore(settings.virtual_keys_path)
    created = store.create(
        "required-user",
        frontier_api_key="sk-tenant-revoked",
        frontier_is_required=True,
    )

    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)
    application.state.virtual_key_store = store
    application.state.ctx.virtual_key_store = store

    async def low_conf_execute(request: InternalRequest) -> InternalResponse:
        return InternalResponse(
            content="no",
            model="llama3.2:3b",
            daari_meta=DaariMeta(tier="L3", executor="ollama", provider_id="ollama"),
        )

    mock_all_ollama_executors(monkeypatch, application.state.ctx.router, low_conf_execute)

    seen: list[str] = []
    pool = application.state.ctx.router.frontier

    async def fail_401(request, *, escalated_from, local_confidence):
        seen.append("anthropic-byok")
        req = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
        raise httpx.HTTPStatusError("401", request=req, response=httpx.Response(401, request=req))

    async def should_not_run(request, *, escalated_from, local_confidence):
        seen.append("anthropic-shared")
        return InternalResponse(
            content="leaked org shared slot",
            model="claude-opus-4",
            daari_meta=DaariMeta(tier="L6", executor="frontier", provider_id="anthropic-shared"),
        )

    pool.slots[0].executor.execute = fail_401  # type: ignore[method-assign]
    pool.slots[1].executor.execute = should_not_run  # type: ignore[method-assign]

    transport = ASGITransport(app=application)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/v1/chat/completions",
            json={
                "model": "daari",
                "messages": [
                    {
                        "role": "user",
                        "content": (
                            "Provide a thorough architectural comparison of Raft and Paxos "
                            "consensus protocols with failure mode analysis."
                        ),
                    }
                ],
            },
            headers={**META_HEADERS, "Authorization": f"Bearer {created.plaintext}"},
        )
    assert response.status_code == 200, response.text
    assert response.json()["daari_meta"]["tier"] == "L3"
    assert seen == ["anthropic-byok"]
    snap = application.state.ctx.metrics.snapshot(include_histograms=True)["frontier_binding"]
    assert snap.get("key:is_required_skip") == 1
    assert snap.get("key:is_required_miss") == 1


@pytest.mark.asyncio
async def test_gateway_zdr_allow_safety_retention_openai_fail_closed_400(settings, monkeypatch):
    from daari.config.settings import FrontierProviderConfig

    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-test")
    settings.frontier.enabled = True
    settings.frontier.allow_safety_retention_openai = False
    settings.frontier.confidence_threshold = 0.99
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    settings.frontier.providers = [
        FrontierProviderConfig(
            id="openrouter-sr",
            base_url="https://openrouter.ai/api/v1",
            model="openai/gpt-4o",
            api_key_env="OPENROUTER_API_KEY",
            zdr=True,
            safety_retention=True,
        )
    ]
    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)

    async def low_conf_execute(request: InternalRequest) -> InternalResponse:
        return InternalResponse(
            content="no",
            model="llama3.2:3b",
            daari_meta=DaariMeta(tier="L3", executor="ollama", provider_id="ollama"),
        )

    mock_all_ollama_executors(monkeypatch, application.state.ctx.router, low_conf_execute)
    transport = ASGITransport(app=application)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/v1/chat/completions",
            json={
                "model": "openai/gpt-4o",
                "messages": [{"role": "user", "content": "hello"}],
                "provider": {"zdr": True, "allow_safety_retention_openai": True},
            },
            headers=META_HEADERS,
        )
    assert response.status_code == 400, response.text
    assert "safety retention" in response.text.lower()


@pytest.mark.asyncio
async def test_gateway_zdr_allow_safety_retention_google_fail_closed_400(settings, monkeypatch):
    from daari.config.settings import FrontierProviderConfig

    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-test")
    settings.frontier.enabled = True
    settings.frontier.allow_safety_retention_google = False
    settings.frontier.confidence_threshold = 0.99
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    settings.frontier.providers = [
        FrontierProviderConfig(
            id="openrouter-sr",
            base_url="https://openrouter.ai/api/v1",
            model="google/gemini-2.5-pro",
            api_key_env="OPENROUTER_API_KEY",
            zdr=True,
            safety_retention=True,
        )
    ]
    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)

    async def low_conf_execute(request: InternalRequest) -> InternalResponse:
        return InternalResponse(
            content="no",
            model="llama3.2:3b",
            daari_meta=DaariMeta(tier="L3", executor="ollama", provider_id="ollama"),
        )

    mock_all_ollama_executors(monkeypatch, application.state.ctx.router, low_conf_execute)
    transport = ASGITransport(app=application)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/v1/chat/completions",
            json={
                "model": "google/gemini-2.5-pro",
                "messages": [{"role": "user", "content": "hello"}],
                "provider": {"zdr": True, "allow_safety_retention_google": True},
            },
            headers=META_HEADERS,
        )
    assert response.status_code == 400, response.text
    assert "safety retention" in response.text.lower()
    assert "google" in response.text.lower()


@pytest.mark.asyncio
async def test_preauth_unknown_key_skips_usage_ledger(settings, tmp_path):
    """Unknown keys must not grow the usage ledger (#2563)."""
    from daari.auth.virtual_keys import VirtualKeyStore
    from daari.observability.usage import UsageLedger

    settings.server.api_key = "master"
    settings.server.virtual_keys.path = str(tmp_path / "vk.sqlite3")
    settings.usage.path = str(tmp_path / "usage.sqlite3")
    store = VirtualKeyStore(settings.virtual_keys_path)
    store.create("agent", client_id="key-a")
    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)
    application.state.virtual_key_store = store
    application.state.ctx.virtual_key_store = store
    ledger = UsageLedger(tmp_path / "usage.sqlite3")
    application.state.ctx.router.usage_ledger = ledger

    transport = ASGITransport(app=application)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        denied = await client.post(
            "/v1/chat/completions",
            json={"model": "daari", "messages": [{"role": "user", "content": "hi"}]},
            headers={"Authorization": "Bearer sk-unknown-key"},
        )
    assert denied.status_code == 401
    assert ledger.report(days=1)["totals"]["requests"] == 0


@pytest.mark.asyncio
async def test_messages_l6_replays_interleaved_thinking_order(settings, monkeypatch):
    """Interleaved Claude 5.6 history must reach Anthropic L6 in written order (#2749)."""
    import httpx

    from daari.router.frontier import FrontierExecutor

    settings.frontier.enabled = True
    settings.frontier.confidence_threshold = 0.99
    settings.frontier.provider = "anthropic"
    settings.frontier.model = "claude-sonnet-5-6"
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")

    captured: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "id": "msg_1",
                "type": "message",
                "role": "assistant",
                "model": "claude-sonnet-5-6",
                "content": [{"type": "text", "text": "ok"}],
                "stop_reason": "end_turn",
                "usage": {"input_tokens": 5, "output_tokens": 1},
            },
        )

    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)
    application.state.ctx.router.frontier = FrontierExecutor(
        base_url="https://api.anthropic.com",
        default_model="claude-sonnet-5-6",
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

    transport = ASGITransport(app=application)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/v1/messages",
            json={
                "model": "claude-sonnet-5-6",
                "max_tokens": 64,
                "messages": [
                    {"role": "user", "content": "search"},
                    {
                        "role": "assistant",
                        "content": [
                            {
                                "type": "thinking",
                                "thinking": "plan a",
                                "signature": "sig_a",
                            },
                            {"type": "text", "text": "calling"},
                            {
                                "type": "thinking",
                                "thinking": "plan b",
                                "signature": "sig_b",
                            },
                            {"type": "text", "text": "done"},
                            {
                                "type": "tool_use",
                                "id": "toolu_1",
                                "name": "search",
                                "input": {"q": "x"},
                            },
                        ],
                    },
                    {
                        "role": "user",
                        "content": [
                            {
                                "type": "tool_result",
                                "tool_use_id": "toolu_1",
                                "content": "found",
                            }
                        ],
                    },
                ],
            },
            headers={"anthropic-version": "2023-06-01", "x-api-key": "test"},
        )
    assert response.status_code == 200, response.text
    assert captured, "expected an Anthropic L6 hop"
    assistant = next(
        message
        for message in captured[0]["messages"]
        if message.get("role") == "assistant"
    )
    content = assistant["content"]
    assert [block["type"] for block in content] == [
        "thinking",
        "text",
        "thinking",
        "text",
        "tool_use",
    ]
    assert content[0]["signature"] == "sig_a"
    assert content[1]["text"] == "calling"
    assert content[2]["signature"] == "sig_b"
    assert content[3]["text"] == "done"


@pytest.mark.asyncio
async def test_messages_l6_resumable_pause_keeps_server_timeout_and_token(
    settings, monkeypatch
):
    """L6 Resumable Messages pause must not collapse server_timeout or drop the token (#2759)."""
    import httpx

    from daari.router.frontier import FrontierExecutor

    settings.frontier.enabled = True
    settings.frontier.confidence_threshold = 0.99
    settings.frontier.provider = "anthropic"
    settings.frontier.model = "claude-sonnet-4-0"
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")

    token = "Er0BCkYIBxgC-pause-token"
    captured: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "id": "msg_pause",
                "type": "message",
                "role": "assistant",
                "model": "claude-sonnet-4-0",
                "content": [{"type": "text", "text": "partial"}],
                "stop_reason": "server_timeout",
                "stop_details": {
                    "type": "server_timeout",
                    "resumption": {"type": "available", "token": token},
                },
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

    transport = ASGITransport(app=application)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/v1/messages",
            json={
                "model": "claude-sonnet-4-0",
                "max_tokens": 64,
                "messages": [{"role": "user", "content": "keep going"}],
                "resumption": {"type": "enabled"},
                "server_timeout_minutes": 30,
            },
            headers={
                "anthropic-version": "2023-06-01",
                "anthropic-beta": "resumption-2026-10-08",
                "x-api-key": "test",
            },
        )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["stop_reason"] == "server_timeout"
    assert body["stop_details"]["resumption"]["token"] == token
    assert captured, "expected an Anthropic L6 hop"
    assert captured[0]["resumption"] == {"type": "enabled"}
    assert captured[0]["server_timeout_minutes"] == 30






def _async_tools_app(settings, monkeypatch, *, anthropic_frontier: bool = True):
    settings.frontier.enabled = anthropic_frontier
    settings.frontier.provider = "anthropic"
    settings.frontier.base_url = "https://api.anthropic.com"
    settings.frontier.confidence_threshold = 0.99
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)

    async def short_local(request: InternalRequest) -> InternalResponse:
        return InternalResponse(
            content="",
            model="llama3.2:3b",
            daari_meta=DaariMeta(
                tier="L3", executor="ollama", provider_id="ollama", latency_ms=1
            ),
        )

    seen: list[tuple[InternalRequest, dict]] = []

    async def fake_l6(
        request: InternalRequest, *, escalated_from: str, local_confidence: float
    ) -> InternalResponse:
        from daari.router.frontier import FrontierExecutor

        stub = FrontierExecutor(
            api_key="sk-ant-test",
            base_url="https://api.anthropic.com",
            default_model="claude-sonnet-5-6",
            provider="anthropic",
        )
        seen.append((request, stub._anthropic_payload(request, stream=False)))
        return InternalResponse(
            content="Still waiting on the job; here is what I know so far in detail.",
            model="claude-sonnet-5-6",
            daari_meta=DaariMeta(
                tier="L6",
                executor="frontier",
                provider_id="anthropic",
                latency_ms=20,
                escalated_from=escalated_from,
                confidence=local_confidence,
            ),
        )

    for tier in ("ollama_l3", "ollama_l4", "ollama_l5"):
        monkeypatch.setattr(getattr(application.state.ctx.router, tier), "execute", short_local)
    monkeypatch.setattr(application.state.ctx.router.frontier, "execute", fake_l6)
    return application, seen


_ASYNC_RUNNING_RESULT = {
    "type": "tool_result",
    "tool_use_id": "toolu_job",
    "status": "running",
    "content": [{"type": "text", "text": "job 42 started"}],
}
_ASYNC_WAIT_TOOL = {"type": "wait_20261209", "name": "wait"}


def _async_tools_body(result: dict, *, tools: list[dict] | None = None) -> dict:
    return {
        "model": "claude-sonnet-5-6",
        "max_tokens": 64,
        "tools": tools
        or [{"name": "job", "description": "run a job", "input_schema": {"type": "object"}}],
        "messages": [
            {"role": "user", "content": "start the job"},
            {
                "role": "assistant",
                "content": [{"type": "tool_use", "id": "toolu_job", "name": "job", "input": {}}],
            },
            {"role": "user", "content": [result]},
        ],
    }


@pytest.mark.asyncio
async def test_anthropic_async_running_tool_result_passthrough_and_no_cache(
    settings, monkeypatch
):
    """#2767: running tool_result reaches L6 byte-identically and never caches."""
    application, seen = _async_tools_app(settings, monkeypatch)
    body = _async_tools_body(_ASYNC_RUNNING_RESULT)
    async with AsyncClient(
        transport=ASGITransport(app=application), base_url="http://test"
    ) as client:
        first = await client.post("/v1/messages", json=body, headers={"x-api-key": "k"})
        second = await client.post("/v1/messages", json=body, headers={"x-api-key": "k"})

    assert first.status_code == 200, first.text
    assert second.status_code == 200, second.text
    assert second.json()["daari_meta"]["cache_hit"] is False
    assert len(seen) == 2
    request, payload = seen[0]
    assert request.meta.skip_cache_read and request.meta.skip_cache_put
    egress_result = payload["messages"][-1]["content"][0]
    assert json.dumps(egress_result) == json.dumps(_ASYNC_RUNNING_RESULT)


@pytest.mark.asyncio
async def test_anthropic_async_wait_tool_reaches_l6_unmodified(settings, monkeypatch):
    """#2767: the wait server tool passes through to L6 verbatim."""
    application, seen = _async_tools_app(settings, monkeypatch)
    tools = [
        {"name": "job", "description": "run a job", "input_schema": {"type": "object"}},
        dict(_ASYNC_WAIT_TOOL),
    ]
    body = _async_tools_body(_ASYNC_RUNNING_RESULT, tools=tools)
    async with AsyncClient(
        transport=ASGITransport(app=application), base_url="http://test"
    ) as client:
        response = await client.post("/v1/messages", json=body, headers={"x-api-key": "k"})

    assert response.status_code == 200, response.text
    request, payload = seen[0]
    assert _ASYNC_WAIT_TOOL in payload["tools"]
    assert all(
        (tool.get("function") or {}).get("name") != "wait" for tool in request.tools or []
    )


@pytest.mark.asyncio
async def test_anthropic_async_wait_tool_fails_honestly_without_l6(settings, monkeypatch):
    """#2767: local-only tiers cannot honor wait and must not silently drop it."""
    application, seen = _async_tools_app(settings, monkeypatch, anthropic_frontier=False)
    tools = [dict(_ASYNC_WAIT_TOOL)]
    body = _async_tools_body(_ASYNC_RUNNING_RESULT, tools=tools)
    async with AsyncClient(
        transport=ASGITransport(app=application), base_url="http://test"
    ) as client:
        response = await client.post("/v1/messages", json=body, headers={"x-api-key": "k"})

    assert response.status_code == 400, response.text
    assert "wait" in response.text
    assert seen == []


@pytest.mark.asyncio
async def test_anthropic_model_cards_advertise_async_tools(app):
    """#2767: Anthropic-shape cards carry capabilities.async_tools; locals do not."""
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        listing = await client.get("/v1/models", headers={"anthropic-version": "2023-06-01"})
        claude = await client.get(
            "/v1/models/claude-sonnet-5-6", headers={"anthropic-version": "2023-06-01"}
        )
        local = await client.get(
            "/v1/models/llama3.2:3b", headers={"anthropic-version": "2023-06-01"}
        )

    assert listing.status_code == 200, listing.text
    for card in listing.json()["data"]:
        assert "async_tools" in card["capabilities"]
    assert claude.json()["capabilities"]["async_tools"] == {"supported": True}
    assert local.json()["capabilities"]["async_tools"] == {"supported": False}


def _mcp_image_flow_app(settings, monkeypatch, *, vision: bool):
    import socket

    import httpx

    from daari.config.settings import McpServerSettings
    from daari.gateway.responses_mcp import function_name_for

    settings.integrations.mcp_egress.server_side_responses = True
    settings.integrations.mcp_servers = [
        McpServerSettings(id="charts", url="http://mcp.test/rpc"),
    ]
    settings.models.capabilities = {"vl-model": ["tools", "vision"], "text-model": ["tools"]}
    monkeypatch.setattr(
        "daari.security.egress_url.socket.getaddrinfo",
        lambda host, port, *a, **k: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port or 0))
        ],
    )

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode())
        if body.get("method") == "tools/list":
            result = {"tools": [{"name": "plot", "inputSchema": {"type": "object"}}]}
        else:
            result = {
                "content": [
                    {"type": "text", "text": "plot ready"},
                    {"type": "image", "data": "iVBORw0KGgo=", "mimeType": "image/png"},
                ]
            }
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": body.get("id", 1), "result": result})

    class Patched(httpx.AsyncClient):
        def __init__(self, *args, **kwargs):
            kwargs["transport"] = httpx.MockTransport(handler)
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", Patched)
    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)
    model = "vl-model" if vision else "text-model"
    fn = function_name_for("charts", "plot")
    seen: list[InternalRequest] = []

    async def fake_route(request: InternalRequest) -> InternalResponse:
        seen.append(request)
        if len(seen) == 1:
            return InternalResponse(
                content="",
                model=model,
                tool_calls=[
                    {"id": "call_1", "type": "function", "function": {"name": fn, "arguments": "{}"}}
                ],
                daari_meta=DaariMeta(tier="L5", executor="ollama", model=model, latency_ms=1),
            )
        return InternalResponse(
            content="described",
            model=model,
            daari_meta=DaariMeta(tier="L5", executor="ollama", model=model, latency_ms=1),
        )

    application.state.ctx.router.route = fake_route
    return application, seen


@pytest.mark.asyncio
@pytest.mark.parametrize("vision", [True, False])
async def test_mcp_tool_result_images_reach_vision_tier_only(settings, monkeypatch, vision):
    """#2768: MCP tool-result images ride the tool message on vision tiers only."""
    events: list[tuple[str, dict]] = []
    monkeypatch.setattr(
        "daari.gateway.request_log.log_gateway_event",
        lambda name, payload=None, *a, **k: events.append((name, dict(payload or {}))),
    )
    application, seen = _mcp_image_flow_app(settings, monkeypatch, vision=vision)
    async with AsyncClient(
        transport=ASGITransport(app=application), base_url="http://test"
    ) as client:
        response = await client.post(
            "/v1/responses",
            json={
                "model": "daari",
                "input": "plot it",
                "tools": [{"type": "mcp", "server_label": "charts"}],
            },
        )

    assert response.status_code == 200, response.text
    assert len(seen) == 2
    tool_msgs = [m for m in seen[1].messages if m.role == "tool"]
    assert len(tool_msgs) == 1
    assert "plot ready" in (tool_msgs[0].content or "")
    dropped = [p for name, p in events if name == "mcp_egress_images_dropped"]
    if vision:
        assert [img.data for img in tool_msgs[0].images] == ["iVBORw0KGgo="]
        assert dropped == []
    else:
        assert tool_msgs[0].images == []
        assert "[image:image/png]" in (tool_msgs[0].content or "")
        assert dropped and dropped[0]["reason"] == "non_vision_tier"
        assert dropped[0]["mime_types"] == ["image/png"]


@pytest.mark.asyncio
async def test_gateway_verified_zdr_with_zdr_false_is_400(app):
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/v1/chat/completions",
            json={
                "model": "llama3.2:3b",
                "messages": [{"role": "user", "content": "hello"}],
                "provider": {"verified_zdr": True, "zdr": False},
            },
            headers=META_HEADERS,
        )
    assert response.status_code == 400, response.text
    assert "verified_zdr" in response.text


@pytest.mark.asyncio
async def test_gateway_verified_zdr_without_verified_slot_400(settings, monkeypatch):
    from daari.config.settings import FrontierProviderConfig

    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-test")
    settings.frontier.enabled = True
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    settings.frontier.providers = [
        FrontierProviderConfig(
            id="openrouter",
            base_url="https://openrouter.ai/api/v1",
            model="openai/gpt-4o",
            api_key_env="OPENROUTER_API_KEY",
            zdr=True,
        )
    ]
    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)
    transport = ASGITransport(app=application)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/v1/chat/completions",
            json={
                "model": "openai/gpt-4o",
                "messages": [{"role": "user", "content": "hello"}],
                "provider": {"verified_zdr": True},
            },
            headers=META_HEADERS,
        )
    assert response.status_code == 400, response.text
    assert "verified_zdr" in response.text


@pytest.mark.asyncio
async def test_introspect_reports_key_data_policy(settings, monkeypatch):
    from daari.auth.virtual_keys import VirtualKeyStore
    from daari.config.settings import FrontierProviderConfig, ProviderFloorConfig

    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-test")
    settings.server.api_key = "master-secret"
    settings.server.virtual_keys.enabled = True
    settings.frontier.enabled = True
    settings.frontier.providers = [
        FrontierProviderConfig(
            id="openrouter",
            base_url="https://openrouter.ai/api/v1",
            model="openai/gpt-4o",
            api_key_env="OPENROUTER_API_KEY",
            zdr=True,
            verified_zdr=True,
            provider_floor=ProviderFloorConfig(verified_zdr=True),
        )
    ]
    store = VirtualKeyStore(settings.virtual_keys_path)
    created = store.create("alice", client_id="cid-a")
    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)
    application.state.virtual_key_store = store
    application.state.ctx.virtual_key_store = store
    transport = ASGITransport(app=application)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/introspect",
            json={"token": created.plaintext},
            headers={"Authorization": f"Bearer {created.plaintext}"},
        )
    assert response.status_code == 200, response.text
    policy = response.json()["data_policy"]
    assert policy["zdr"] is True
    assert policy["verified_zdr"] is True
    assert policy["local_only"] is False


@pytest.mark.asyncio
async def test_traces_list_filters_zdr_enforced(app):
    from daari.observability.trace import RequestTrace

    store = app.state.ctx.router.trace_store
    store.save(RequestTrace("zdr-trace"), tier="L6", zdr_enforced=True)
    store.save(RequestTrace("plain-trace"), tier="L3")
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        only = await client.get("/v1/daari/traces", params={"zdr_enforced": "true"})
        everything = await client.get("/v1/daari/traces")
    assert only.status_code == 200, only.text
    ids = [row["trace_id"] for row in only.json()["traces"]]
    assert ids == ["zdr-trace"]
    assert only.json()["zdr_enforced"] is True
    assert {"zdr-trace", "plain-trace"} <= {
        row["trace_id"] for row in everything.json()["traces"]
    }


@pytest.mark.asyncio
async def test_batch_item_bills_frontier_at_batch_discount(settings, tmp_path, monkeypatch):
    """#2771: a /v1/batches frontier item lands on the ledger at 0.5× list."""
    from daari.pricing import cost_usd
    from daari.router.frontier_pool import FrontierPool
    from tests.integration import test_wave_1119_afternoon_gateway as wave

    wave._enable_l6(settings, wave.GPT62)
    wave._enable_spend(settings, tmp_path)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    application = wave._app(settings)
    wave._wire_openai(application, monkeypatch, {}, model=wave.GPT62, tokens=wave.TOKENS)
    router = application.state.ctx.router
    pool = FrontierPool.from_single(router.frontier)
    pool.slots[0].id = "primary"
    router.frontier.provider = "primary"
    router.frontier = pool

    async with AsyncClient(
        transport=ASGITransport(app=application), base_url="http://test"
    ) as client:
        created = await client.post(
            "/v1/batches",
            json={
                "endpoint": "/v1/chat/completions",
                "requests": [
                    {"model": wave.GPT62, "messages": [{"role": "user", "content": "batch me"}]}
                ],
            },
            headers=META_HEADERS,
        )
        assert created.status_code == 200, created.text
        batch_id = created.json()["id"]
        for _ in range(100):
            final = (await client.get(f"/v1/batches/{batch_id}", headers=META_HEADERS)).json()
            if final["status"] in {"completed", "failed", "cancelled"}:
                break
            await asyncio.sleep(0.02)
        assert final["status"] == "completed", final
        stats = (await client.get("/v1/daari/stats", headers=META_HEADERS)).json()

    (row,) = [r for r in wave._spend_rows(application) if r["tier"] == "L6"]
    standard = cost_usd(
        wave.GPT62,
        int(row["input_tokens"]),
        int(row["output_tokens"]),
        settings.pricing,
        fallback_per_1k=float(settings.usage.frontier_price_per_1k_tokens or 0.002),
    )
    assert row["provider"] == "primary"
    assert row["batch_factor"] == pytest.approx(0.5)
    assert row["cost_usd"] == pytest.approx(standard * 0.5, abs=1e-7)
    assert stats["batch_discount_applied"] == {"openai": 1}


def _tee_app(settings, monkeypatch, *, openrouter: bool, low_confidence: bool = True):
    import httpx

    from daari.config.settings import FrontierProviderConfig
    from daari.router.retry import RetryPolicy

    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-test")
    settings.frontier.enabled = True
    settings.frontier.confidence_threshold = 0.99 if low_confidence else 0.0
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    settings.frontier.providers = [
        FrontierProviderConfig(
            id="openrouter" if openrouter else "openai",
            base_url="https://openrouter.ai/api/v1" if openrouter else "https://api.openai.com/v1",
            model="openai/gpt-4o" if openrouter else "gpt-4o-mini",
            api_key_env="OPENROUTER_API_KEY",
        )
    ]
    seen: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": MOCK_MODEL_CONTENT}}],
                "usage": {"prompt_tokens": 8, "completion_tokens": 6},
            },
        )

    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)
    executor = application.state.ctx.router.frontier.slots[0].executor
    executor.transport = httpx.MockTransport(handler)
    executor.retry = RetryPolicy(attempts=1, base_delay=0.0, max_delay=0.0, jitter=0.0)

    async def local(request: InternalRequest) -> InternalResponse:
        return InternalResponse(
            content="no" if low_confidence else MOCK_MODEL_CONTENT,
            model="llama3.2:3b",
            daari_meta=DaariMeta(
                tier="L3", executor="ollama", provider_id="ollama", model="llama3.2:3b"
            ),
        )

    mock_all_ollama_executors(monkeypatch, application.state.ctx.router, local)
    return application, seen


@pytest.mark.asyncio
async def test_gateway_tee_slug_passes_through_to_openrouter(settings, monkeypatch):
    application, seen = _tee_app(settings, monkeypatch, openrouter=True)
    async with AsyncClient(
        transport=ASGITransport(app=application), base_url="http://test"
    ) as client:
        response = await client.post(
            "/v1/chat/completions",
            json={
                "model": "openai/gpt-4o:tee",
                "messages": [{"role": "user", "content": "escalate please"}],
            },
            headers=META_HEADERS,
        )
    assert response.status_code == 200, response.text
    assert seen, response.text
    assert seen[0]["model"] == "openai/gpt-4o:tee"
    assert seen[0]["provider"]["tee"] is True
    assert response.json()["daari_meta"]["tee_enforced"] == "frontier"


_TEE_DOORS = {
    "/v1/chat/completions": {"messages": [{"role": "user", "content": "escalate please"}]},
    "/v1/responses": {"input": "escalate please"},
    "/v1/messages": {
        "max_tokens": 64,
        "messages": [{"role": "user", "content": "escalate please"}],
    },
}


@pytest.mark.asyncio
@pytest.mark.parametrize("path", list(_TEE_DOORS))
@pytest.mark.parametrize("via_slug", [False, True])
async def test_gateway_tee_without_capable_slot_400(settings, monkeypatch, path, via_slug):
    application, seen = _tee_app(settings, monkeypatch, openrouter=False)
    body = {**_TEE_DOORS[path], "model": "daari:tee" if via_slug else "daari"}
    if not via_slug:
        body["provider"] = {"tee": True}
    async with AsyncClient(
        transport=ASGITransport(app=application), base_url="http://test"
    ) as client:
        response = await client.post(path, json=body, headers=META_HEADERS)
    assert response.status_code == 400, response.text
    assert "tee" in response.json()["detail"]
    assert "refusing to drop the constraint" in response.json()["detail"]
    assert seen == []


@pytest.mark.asyncio
async def test_gateway_tee_local_success_is_traced(settings, monkeypatch):
    application, seen = _tee_app(settings, monkeypatch, openrouter=False, low_confidence=False)
    async with AsyncClient(
        transport=ASGITransport(app=application), base_url="http://test"
    ) as client:
        response = await client.post(
            "/v1/chat/completions",
            json={
                "model": "llama3.2:3b",
                "messages": [{"role": "user", "content": "hello"}],
                "provider": {"tee": True},
            },
            headers=META_HEADERS,
        )
    assert response.status_code == 200, response.text
    meta = response.json()["daari_meta"]
    assert meta["tier"] != "L6"
    assert meta["tee_enforced"] == "on_box"
    trace = application.state.ctx.router.trace_store.get(meta["trace_id"])
    assert any(step.get("step") == "tee_on_box" for step in trace["steps"])
    assert seen == []


def _opus_56_app(settings, monkeypatch):
    import httpx

    from daari.router.frontier import FrontierExecutor

    settings.frontier.enabled = True
    settings.frontier.confidence_threshold = 0.99
    settings.frontier.provider = "anthropic"
    settings.frontier.model = "claude-opus-5-6"
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    settings.server.sse_keepalive_seconds = 0
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")

    captured: list[tuple[dict, dict]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append((dict(request.headers), json.loads(request.content)))
        return httpx.Response(
            200,
            json={
                "id": "msg_1",
                "type": "message",
                "role": "assistant",
                "model": "claude-opus-5-6",
                "content": [
                    {"type": "thinking", "thinking": "Checking the inputs", "signature": "sig_a"},
                    {"type": "text", "text": "The frontier answer is complete."},
                ],
                "stop_reason": "end_turn",
                "usage": {"input_tokens": 5, "output_tokens": 9},
            },
        )

    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)
    application.state.ctx.router.frontier = FrontierExecutor(
        base_url="https://api.anthropic.com",
        default_model="claude-opus-5-6",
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

    async def short_stream(request: InternalRequest, **kwargs):
        yield {"message": {"content": "no"}}
        yield {"done": True, "done_reason": "stop"}

    for tier in ("ollama", "ollama_l3", "ollama_l4", "ollama_l5"):
        executor = getattr(application.state.ctx.router, tier)
        monkeypatch.setattr(executor, "execute", short_local)
        monkeypatch.setattr(executor, "stream", short_stream)
    return application, captured


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "beta,display",
    (
        ("thinking-display-titles-2026-12-01", "titles"),
        ("thinking-display-updates-2026-08-18", "updates"),
    ),
)
async def test_opus_5_6_thinking_display_beta_reaches_l6_and_streams_deltas(
    settings, monkeypatch, beta, display
):
    """#2788: client display beta and thinking.display reach L6; deltas return intact."""
    application, captured = _opus_56_app(settings, monkeypatch)
    body = {
        "model": "daari",
        "max_tokens": 64,
        "stream": True,
        "thinking": {"type": "adaptive", "display": display},
        "messages": [{"role": "user", "content": "explain the inputs please"}],
    }
    async with AsyncClient(
        transport=ASGITransport(app=application), base_url="http://test"
    ) as client:
        response = await client.post(
            "/v1/messages",
            json=body,
            headers={"x-api-key": "k", "anthropic-version": "2023-06-01", "anthropic-beta": beta},
        )
        bare = await client.post(
            "/v1/messages",
            json={**body, "stream": False},
            headers={"x-api-key": "k", "anthropic-version": "2023-06-01"},
        )

    assert response.status_code == 200, response.text
    assert bare.status_code == 200, bare.text
    assert len(captured) == 2
    headers, payload = captured[0]
    assert beta in headers["anthropic-beta"].split(",")
    assert payload["thinking"] == {"type": "adaptive", "display": display}
    deltas = [
        json.loads(line[len("data:") :])
        for line in response.text.splitlines()
        if line.startswith("data:")
    ]
    thinking = [
        event["delta"]
        for event in deltas
        if (event.get("delta") or {}).get("type") == "thinking_delta"
    ]
    assert thinking == [{"type": "thinking_delta", "thinking": "Checking the inputs"}]
    assert "thinking-display-titles" not in captured[1][0].get("anthropic-beta", "")


@pytest.mark.asyncio
async def test_opus_5_6_legacy_thinking_and_forced_tools_are_rewritten(settings, monkeypatch):
    """#2788: Opus 5.6 rewrites rejected settings and advertises always-on thinking."""
    application, captured = _opus_56_app(settings, monkeypatch)
    async with AsyncClient(
        transport=ASGITransport(app=application), base_url="http://test"
    ) as client:
        response = await client.post(
            "/v1/messages",
            json={
                "model": "daari",
                "max_tokens": 8000,
                "thinking": {"type": "enabled", "budget_tokens": 4000, "display": "summarized"},
                "tools": [{"name": "lookup", "input_schema": {"type": "object"}}],
                "tool_choice": {"type": "any"},
                "messages": [{"role": "user", "content": "look up the inputs please"}],
            },
            headers={"x-api-key": "k", "anthropic-version": "2023-06-01"},
        )
        card = await client.get(
            "/v1/models/claude-opus-5-6", headers={"anthropic-version": "2023-06-01"}
        )
        listing = await client.get("/v1/models", headers={"anthropic-version": "2023-06-01"})

    assert response.status_code == 200, response.text
    payload = captured[0][1]
    assert payload["thinking"] == {"type": "adaptive", "display": "summarized"}
    assert payload["output_config"]["effort"] == "medium"
    assert payload["tool_choice"] == {"type": "auto"}
    dropped = response.json()["daari_meta"]["dropped_params"]
    assert {"budget_tokens", "tool_choice"} <= set(dropped)
    assert card.json()["capabilities"]["thinking"]["types"]["disabled"]["supported"] is False
    cards = {c["id"]: c for c in listing.json()["data"]}
    opus = cards["claude-opus-5-6"]
    assert opus["capabilities"]["thinking"]["types"]["disabled"]["supported"] is False


@pytest.mark.asyncio
async def test_structured_outputs_reach_anthropic_l6_as_output_config_format(
    settings, monkeypatch
):
    """#2791: Messages and Chat Completions schemas egress as output_config.format."""
    import httpx

    from daari.router.frontier import FrontierExecutor

    settings.frontier.enabled = True
    settings.frontier.confidence_threshold = 0.99
    settings.frontier.provider = "anthropic"
    settings.frontier.model = "claude-sonnet-5-6"
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")

    captured: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "id": "msg_1",
                "type": "message",
                "role": "assistant",
                "model": "claude-sonnet-5-6",
                "content": [{"type": "text", "text": '{"ok": true}'}],
                "stop_reason": "end_turn",
                "usage": {"input_tokens": 5, "output_tokens": 4},
            },
        )

    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)
    application.state.ctx.router.frontier = FrontierExecutor(
        base_url="https://api.anthropic.com",
        default_model="claude-sonnet-5-6",
        api_key="sk-ant-test",
        provider="anthropic",
        transport=httpx.MockTransport(handler),
    )
    application.state.ctx.router.frontier_enabled = True

    local: list[InternalRequest] = []

    async def short_local(request: InternalRequest, **kwargs) -> InternalResponse:
        local.append(request)
        return InternalResponse(
            content="no",
            model="llama3.2:3b",
            daari_meta=DaariMeta(tier="L3", executor="ollama", provider_id="ollama", latency_ms=1),
        )

    for tier in ("ollama", "ollama_l3", "ollama_l4", "ollama_l5"):
        monkeypatch.setattr(getattr(application.state.ctx.router, tier), "execute", short_local)

    schema = {"type": "object", "properties": {"ok": {"type": "boolean"}}}
    fmt = {"type": "json_schema", "schema": schema}
    turns = [{"role": "user", "content": "is this ok?"}]
    async with AsyncClient(
        transport=ASGITransport(app=application), base_url="http://test"
    ) as client:
        responses = [
            await client.post(
                "/v1/messages",
                json={"model": "daari", "max_tokens": 64, "messages": turns, "output_format": fmt},
                headers={"x-api-key": "k"},
            ),
            await client.post(
                "/v1/messages",
                json={
                    "model": "daari",
                    "max_tokens": 64,
                    "messages": turns,
                    "output_config": {"format": fmt},
                },
                headers={"x-api-key": "k"},
            ),
            await client.post(
                "/v1/chat/completions",
                json={
                    "model": "daari",
                    "messages": turns,
                    "response_format": {
                        "type": "json_schema",
                        "json_schema": {"name": "ok", "schema": schema},
                    },
                },
            ),
        ]

    for response in responses:
        assert response.status_code == 200, response.text
    assert local and local[0].sampling.ollama_format() == schema
    assert len(captured) == 3
    for payload in captured:
        assert "output_format" not in payload
        assert payload["output_config"] == {"effort": "medium", "format": fmt}


@pytest.mark.asyncio
@pytest.mark.parametrize("stream", (False, True))
async def test_messages_l6_keeps_mid_conversation_system_in_place(settings, monkeypatch, stream):
    """#2789: in-array system turns, clear_at, and tool changes reach Claude L6 in place."""
    import httpx

    from daari.router.frontier import FrontierExecutor

    settings.frontier.enabled = True
    settings.frontier.confidence_threshold = 0.99
    settings.frontier.provider = "anthropic"
    settings.frontier.model = "claude-opus-5-6"
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    settings.server.sse_keepalive_seconds = 0
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")

    captured: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "id": "msg_1",
                "type": "message",
                "role": "assistant",
                "model": "claude-opus-5-6",
                "content": [{"type": "text", "text": "The frontier answer is complete."}],
                "stop_reason": "end_turn",
                "usage": {"input_tokens": 5, "output_tokens": 6},
            },
        )

    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)
    application.state.ctx.router.frontier = FrontierExecutor(
        base_url="https://api.anthropic.com",
        default_model="claude-opus-5-6",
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

    async def short_stream(request: InternalRequest, **kwargs):
        yield {"message": {"content": "no"}}
        yield {"done": True, "done_reason": "stop"}

    for tier in ("ollama", "ollama_l3", "ollama_l4", "ollama_l5"):
        executor = getattr(application.state.ctx.router, tier)
        monkeypatch.setattr(executor, "execute", short_local)
        monkeypatch.setattr(executor, "stream", short_stream)

    addition = {
        "type": "tool_addition",
        "tool": {
            "type": "tool_definition",
            "definition": {"name": "query", "input_schema": {"type": "object"}},
        },
    }
    messages = [
        {"role": "user", "content": "first question"},
        {"role": "system", "content": [addition]},
        {"role": "assistant", "content": "first answer"},
        {"role": "user", "content": "second question"},
        {"role": "system", "content": "Answer in one line.", "clear_at": "next_user_message"},
    ]
    async with AsyncClient(
        transport=ASGITransport(app=application), base_url="http://test"
    ) as client:
        response = await client.post(
            "/v1/messages",
            json={
                "model": "daari",
                "max_tokens": 64,
                "stream": stream,
                "system": "base system",
                "messages": messages,
            },
            headers={
                "x-api-key": "k",
                "anthropic-beta": "inline-tools-2026-09-15,mid-conversation-system-clear-at-2026-08-21",
            },
        )

    assert response.status_code == 200, response.text
    assert captured, "expected an Anthropic L6 hop"
    payload = captured[0]
    assert [block["text"] for block in payload["system"]] == ["base system"]
    assert payload["messages"] == messages


@pytest.mark.asyncio
@pytest.mark.parametrize("stream", (False, True))
async def test_messages_inference_geo_reaches_claude_l6(settings, monkeypatch, stream):
    """#2792: inference_geo is forwarded to Claude L6 and reported back."""
    import httpx

    from daari.router.frontier import FrontierExecutor
    from daari.router.frontier_pool import FrontierPool

    settings.frontier.enabled = True
    settings.frontier.confidence_threshold = 0.99
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    settings.server.sse_keepalive_seconds = 0
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")

    captured: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "id": "msg_1",
                "type": "message",
                "role": "assistant",
                "model": "claude-opus-5-6",
                "content": [{"type": "text", "text": "The frontier answer is complete."}],
                "stop_reason": "end_turn",
                "usage": {"input_tokens": 1000, "output_tokens": 100, "inference_geo": "us"},
            },
        )

    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)
    application.state.ctx.router.frontier = FrontierPool.from_single(
        FrontierExecutor(
            base_url="https://api.anthropic.com",
            default_model="claude-opus-5-6",
            api_key="sk-ant-test",
            provider="anthropic",
            transport=httpx.MockTransport(handler),
        )
    )
    application.state.ctx.router.frontier_enabled = True

    async def short_local(request: InternalRequest, **kwargs) -> InternalResponse:
        return InternalResponse(
            content="no",
            model="llama3.2:3b",
            daari_meta=DaariMeta(tier="L3", executor="ollama", provider_id="ollama", latency_ms=1),
        )

    async def short_stream(request: InternalRequest, **kwargs):
        yield {"message": {"content": "no"}}
        yield {"done": True, "done_reason": "stop"}

    for tier in ("ollama", "ollama_l3", "ollama_l4", "ollama_l5"):
        executor = getattr(application.state.ctx.router, tier)
        monkeypatch.setattr(executor, "execute", short_local)
        monkeypatch.setattr(executor, "stream", short_stream)

    body = {
        "model": "daari",
        "max_tokens": 64,
        "stream": stream,
        "messages": [{"role": "user", "content": "keep this in the us"}],
    }
    async with AsyncClient(
        transport=ASGITransport(app=application), base_url="http://test"
    ) as client:
        rejected = await client.post(
            "/v1/messages", json={**body, "inference_geo": "eu"}, headers={"x-api-key": "k"}
        )
        response = await client.post(
            "/v1/messages", json={**body, "inference_geo": "us"}, headers={"x-api-key": "k"}
        )

    assert rejected.status_code == 400
    assert rejected.json()["error"]["type"] == "invalid_request_error"
    assert response.status_code == 200, response.text
    assert [payload["inference_geo"] for payload in captured] == ["us"]
    if stream:
        events = [
            json.loads(line[len("data:") :])
            for line in response.text.splitlines()
            if line.startswith("data:")
        ]
        start = next(event for event in events if event["type"] == "message_start")
        usage, meta = start["message"]["usage"], start["daari_meta"]
    else:
        usage, meta = response.json()["usage"], response.json()["daari_meta"]
    assert usage["inference_geo"] == "us"
    assert meta["tier"] == "L6"
    assert meta["inference_geo"] == "us"
    snap = application.state.ctx.metrics.snapshot(include_histograms=True)
    assert snap["regional_processing_applied"] == {"us": 1}


@pytest.mark.asyncio
async def test_transcription_and_rerank_model_discovery(settings):
    """#2780: ASR and rerank discovery doors match the /v1/models capability mirrors."""
    from daari.config.settings import FrontierProviderConfig

    settings.server.api_key = "master"
    settings.asr.base_url = "http://127.0.0.1:8080/v1"
    settings.asr.model = "whisper-1"
    settings.frontier.enabled = True
    settings.frontier.providers = [FrontierProviderConfig(id="cohere", model="rerank-v3.5")]
    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)
    headers = {"Authorization": "Bearer master"}
    async with AsyncClient(
        transport=ASGITransport(app=application), base_url="http://test"
    ) as client:
        assert (await client.get("/v1/rerank/models")).status_code == 401
        asr = await client.get("/v1/audio/transcriptions/models", headers=headers)
        rerank = await client.get("/v1/rerank/models", headers=headers)
        catalog = await client.get("/v1/models", headers=headers)

    assert [card["id"] for card in asr.json()["data"]] == ["whisper-1"]
    assert asr.json()["data"][0]["modality"] == "transcriptions"
    assert [card["id"] for card in rerank.json()["data"]] == ["rerank-v3.5"]
    assert rerank.json()["data"][0]["modality"] == "rerank"
    cards = {card["id"]: card for card in catalog.json()["data"]}
    assert "transcriptions" in cards["whisper-1"]["capabilities"]
    assert "rerank" in cards["rerank-v3.5"]["capabilities"]


@pytest.mark.asyncio
async def test_responses_mcp_scrubs_pii_with_chat_placeholders(settings, monkeypatch):
    """#2783: server-side MCP arguments reuse the chat scrub's placeholders."""
    settings.frontier.scrub_pii = True
    settings.integrations.mcp_egress.scrub_pii = True
    application, _ = _mcp_image_flow_app(settings, monkeypatch, vision=False)
    router = application.state.ctx.router
    fake_route = router.route
    provider = application.state.ctx.providers.get("mcp:charts")
    sent: list[dict] = []
    post_json = provider._post_json

    async def capture(payload, headers):
        if payload.get("method") == "tools/call":
            sent.append(payload["params"]["arguments"])
        return await post_json(payload, headers)

    async def route(request: InternalRequest) -> InternalResponse:
        router._scrub_for_frontier(request)
        result = await fake_route(request)
        if result.tool_calls:
            result.tool_calls[0]["function"]["arguments"] = json.dumps(
                {"owner": {"email": "bob@example.com"}}
            )
        return result

    monkeypatch.setattr(provider, "_post_json", capture)
    router.route = route
    async with AsyncClient(
        transport=ASGITransport(app=application), base_url="http://test"
    ) as client:
        response = await client.post(
            "/v1/responses",
            json={
                "model": "daari",
                "input": "plot for alice@example.com and bob@example.com",
                "tools": [{"type": "mcp", "server_label": "charts"}],
            },
        )
        stats = await client.get("/v1/daari/stats")

    assert response.status_code == 200, response.text
    assert sent == [{"owner": {"email": "<email-2>"}}]
    assert stats.json()["mcp_egress_pii_scrubbed"] == {"email": 1}


@pytest.mark.asyncio
async def test_mcp_oauth_metadata_refuses_http_issuer(settings):
    oauth = settings.integrations.mcp_oauth
    oauth.protected_resource = True
    oauth.local_as = True
    oauth.resource = "http://gateway.example.com"
    app = create_app(settings)
    app.state.ctx = AppContext.from_settings(settings)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        for path in (
            "/.well-known/oauth-protected-resource",
            "/.well-known/oauth-protected-resource/mcp",
            "/.well-known/oauth-authorization-server",
        ):
            response = await client.get(path)
            assert response.status_code == 500
            assert "http://gateway.example.com" in response.text


@pytest.mark.asyncio
async def test_context_window_exceeded_passes_through_messages_and_chat(settings, monkeypatch):
    """#2802: Anthropic model_context_window_exceeded survives every chat surface."""
    reason = "model_context_window_exceeded"
    application = _frontier_sse_fixture(settings, monkeypatch, stop_reason=reason)
    router = application.state.ctx.router
    router.cache.enabled = True
    writes: list[InternalResponse] = []
    put = router.cache.put

    def spy_put(request, response, *args, **kwargs):
        writes.append(response)
        return put(request, response, *args, **kwargs)

    monkeypatch.setattr(router.cache, "put", spy_put)
    messages = [{"role": "user", "content": "escalate stream please"}]
    body = {"model": "daari", "messages": messages, "max_tokens": 64}
    transport = ASGITransport(app=application)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        message = await client.post("/v1/messages", json=body)
        stream = await client.post("/v1/messages", json={**body, "stream": True})
        repeat = await client.post("/v1/messages", json={**body, "stream": True})
        chat = await client.post("/v1/chat/completions", json=body, headers=META_HEADERS)
        chat_stream = await client.post(
            "/v1/chat/completions", json={**body, "stream": True}, headers=META_HEADERS
        )

    for response in (message, stream, repeat, chat, chat_stream):
        assert response.status_code == 200, response.text
        assert "FRONTIER TEXT" in response.text
    assert message.json()["stop_reason"] == reason
    for response in (stream, repeat):
        events = [
            json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: ")
        ]
        deltas = [event for event in events if event.get("type") == "message_delta"]
        assert deltas[-1]["delta"]["stop_reason"] == reason
    assert chat.json()["choices"][0]["finish_reason"] == reason
    assert _chat_finish_reasons(chat_stream.text) == [reason]
    assert writes == []


@pytest.mark.asyncio
async def test_messages_context_fields_pass_through_l6_and_are_dropped_locally(
    settings, monkeypatch
):
    """#2803: context_management, compaction, and fallbacks reach L6 or are reported dropped."""
    import httpx

    from daari.router.frontier import FrontierExecutor
    from tests.unit.test_anthropic_messages import COMPACTION, FIELDS

    application = _frontier_sse_fixture(settings, monkeypatch, stop_reason="end_turn")
    managed = {"applied_edits": [{"type": "clear_tool_uses_20250919"}]}
    iterations = [{"type": "compaction", "input_tokens": 10, "output_tokens": 2}]
    sent: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "id": "msg_1",
                "type": "message",
                "role": "assistant",
                "model": "claude-sonnet-4-0",
                "content": [COMPACTION, {"type": "text", "text": "FRONTIER TEXT"}],
                "stop_reason": "end_turn",
                "context_management": managed,
                "usage": {"input_tokens": 5, "output_tokens": 7, "iterations": iterations},
            },
        )

    router = application.state.ctx.router
    router.frontier = FrontierExecutor(
        base_url="https://api.anthropic.com",
        default_model="claude-sonnet-4-0",
        api_key="sk-ant-test",
        provider="anthropic",
        transport=httpx.MockTransport(handler),
    )
    body = {
        "model": "daari",
        "max_tokens": 64,
        "messages": [{"role": "user", "content": "escalate stream please"}],
        **FIELDS,
    }
    async with AsyncClient(transport=ASGITransport(app=application), base_url="http://test") as client:
        l6 = await client.post("/v1/messages", json=body)
        stream = await client.post("/v1/messages", json={**body, "stream": True})
        local_headers = {"X-Daari-No-Frontier": "true"}
        local = await client.post("/v1/messages", json=body, headers=local_headers)
        local_stream = await client.post(
            "/v1/messages", json={**body, "stream": True}, headers=local_headers
        )

    assert l6.status_code == 200, l6.text
    for name, value in FIELDS.items():
        assert sent[0][name] == value
    payload = l6.json()
    assert payload["content"][0] == COMPACTION
    assert payload["context_management"] == managed
    assert payload["usage"]["iterations"] == iterations
    assert not set(FIELDS) & set(payload["daari_meta"].get("dropped_params") or [])

    events = [json.loads(line[6:]) for line in stream.text.splitlines() if line.startswith("data: ")]
    starts = [e["content_block"] for e in events if e.get("type") == "content_block_start"]
    assert starts[0]["type"] == "compaction"
    deltas = [e["delta"] for e in events if e.get("type") == "content_block_delta"]
    assert {"type": "compaction_delta", "content": COMPACTION["content"]} in deltas
    final = [e for e in events if e.get("type") == "message_delta"][-1]
    assert final["context_management"] == managed
    assert final["usage"]["iterations"] == iterations

    assert local.status_code == 200, local.text
    assert set(FIELDS) <= set(local.json()["daari_meta"]["dropped_params"])
    assert set(FIELDS) <= set(local_stream.headers["x-daari-dropped-params"].split(","))


@pytest.mark.asyncio
async def test_messages_provider_ids_and_cache_diagnostics(settings, monkeypatch):
    """#2834: L6 keeps the provider message id and diagnostics; cache replay is stable."""
    import httpx

    from daari.cache.exact import cache_key
    from daari.router.frontier import FrontierExecutor

    application = _frontier_sse_fixture(settings, monkeypatch, stop_reason="end_turn")
    router = application.state.ctx.router
    sent: list[dict] = []
    diagnostics = {
        "cache_miss_reason": {"type": "system_changed"},
        "cache_missed_input_tokens": 12,
    }

    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        sent.append(payload)
        if payload.get("stream"):
            return httpx.Response(
                200,
                content=(
                    'event: message_start\ndata: {"type":"message_start","message":'
                    '{"id":"msg_01l6diagnostics","usage":{"input_tokens":5,"output_tokens":0},'
                    '"diagnostics":null}}\n\n'
                    'event: content_block_delta\ndata: {"type":"content_block_delta","index":0,'
                    '"delta":{"type":"text_delta","text":"FRONTIER TEXT"}}\n\n'
                    'event: message_delta\ndata: {"type":"message_delta","delta":{"stop_reason":'
                    '"end_turn","stop_sequence":null},"usage":{"output_tokens":7}}\n\n'
                    'event: message_stop\ndata: {"type":"message_stop"}\n\n'
                ).encode(),
                headers={"content-type": "text/event-stream"},
            )
        return httpx.Response(
            200,
            json={
                "id": "msg_01l6diagnostics",
                "type": "message",
                "role": "assistant",
                "model": "claude-sonnet-4-0",
                "content": [{"type": "text", "text": "FRONTIER TEXT"}],
                "stop_reason": "end_turn",
                "diagnostics": diagnostics,
                "usage": {"input_tokens": 5, "output_tokens": 7},
            },
        )

    router.frontier = FrontierExecutor(
        base_url="https://api.anthropic.com",
        default_model="claude-sonnet-4-0",
        api_key="sk-ant-test",
        provider="anthropic",
        transport=httpx.MockTransport(handler),
    )
    body = {
        "model": "daari",
        "max_tokens": 64,
        "messages": [{"role": "user", "content": "escalate stream please"}],
        "diagnostics": {"previous_message_id": None},
    }
    async with AsyncClient(transport=ASGITransport(app=application), base_url="http://test") as client:
        l6 = await client.post("/v1/messages", json=body)
        stream = await client.post("/v1/messages", json={**body, "stream": True})

    assert l6.status_code == 200, l6.text
    assert sent[0]["diagnostics"] == {"previous_message_id": None}
    payload = l6.json()
    assert payload["id"] == "msg_01l6diagnostics"
    assert payload["diagnostics"] == diagnostics
    events = [json.loads(line[6:]) for line in stream.text.splitlines() if line.startswith("data: ")]
    start = next(event for event in events if event.get("type") == "message_start")
    assert start["message"]["id"] == "msg_01l6diagnostics"

    router.cache.enabled = True
    router.frontier_enabled = False
    seen: list = []
    original_get = router.cache.get

    def spy_get(request, **kwargs):
        seen.append(request)
        return original_get(request, **kwargs)

    monkeypatch.setattr(router.cache, "get", spy_get)
    local_body = {
        "model": "daari",
        "max_tokens": 64,
        "messages": [{"role": "user", "content": "cache replay please stay"}],
        "diagnostics": {"previous_message_id": "msg_01l6diagnostics"},
    }
    async with AsyncClient(transport=ASGITransport(app=application), base_url="http://test") as client:
        fill = await client.post(
            "/v1/messages", json=local_body, headers={"X-Daari-No-Frontier": "true"}
        )
        replay = await client.post(
            "/v1/messages", json=local_body, headers={"X-Daari-No-Frontier": "true"}
        )
        replay_again = await client.post(
            "/v1/messages", json=local_body, headers={"X-Daari-No-Frontier": "true"}
        )

    assert fill.status_code == 200, fill.text
    assert replay.json()["daari_meta"]["tier"] == "L0"
    expected = f"msg_{cache_key(seen[-1])[:12]}"
    assert replay.json()["id"] == expected
    assert replay_again.json()["id"] == expected
    assert "diagnostics" in replay.json()["daari_meta"]["dropped_params"]


@pytest.mark.asyncio
async def test_messages_compaction_iterations_are_billed_without_changing_echo(
    settings, monkeypatch, tmp_path
):
    """#2831: compaction iteration tokens reach ledger, budget, cost headers, Prometheus."""
    import sqlite3

    import httpx

    from daari.observability.usage import UsageLedger
    from daari.router.frontier import FrontierExecutor

    application = _frontier_sse_fixture(settings, monkeypatch, stop_reason="end_turn")
    ledger = UsageLedger(tmp_path / "usage.sqlite3")
    application.state.ctx.router.usage_ledger = ledger
    iterations = [
        {"type": "compaction", "input_tokens": 180000, "output_tokens": 3500},
        {"type": "message", "input_tokens": 23000, "output_tokens": 1000},
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "id": "msg_1",
                "type": "message",
                "role": "assistant",
                "model": "claude-sonnet-4-0",
                "content": [{"type": "text", "text": "FRONTIER TEXT"}],
                "stop_reason": "end_turn",
                "usage": {
                    "input_tokens": 23000,
                    "output_tokens": 1000,
                    "iterations": iterations,
                },
            },
        )

    application.state.ctx.router.frontier = FrontierExecutor(
        base_url="https://api.anthropic.com",
        default_model="claude-sonnet-4-0",
        api_key="sk-ant-test",
        provider="anthropic",
        transport=httpx.MockTransport(handler),
    )
    body = {
        "model": "daari",
        "max_tokens": 64,
        "messages": [{"role": "user", "content": "escalate compacted turn please"}],
    }
    async with AsyncClient(transport=ASGITransport(app=application), base_url="http://test") as client:
        response = await client.post("/v1/messages", json=body)
        metrics = await client.get("/metrics")

    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["usage"]["iterations"] == iterations
    billed = float(response.headers["x-daari-response-cost"])
    assert billed > 0
    assert "x-daari-cost-input-usd" in response.headers
    assert "x-daari-cost-output-usd" in response.headers
    ledger.flush()
    with sqlite3.connect(ledger.path) as conn:
        row = conn.execute(
            "SELECT input_tokens, output_tokens FROM usage WHERE tier = 'L6'"
        ).fetchone()
    assert row == (203000, 4500)
    assert 'daari_tokens_total{modality="chat",tier="L6",direction="input"} 203000' in metrics.text
    assert 'daari_tokens_total{modality="chat",tier="L6",direction="output"} 4500' in metrics.text


@pytest.mark.asyncio
async def test_budget_status_endpoint_reports_caller_windows(settings, tmp_path):
    """#2790: GET /v1/budget exposes the caller's windows and stays open when exceeded."""
    from tests.unit.test_exhausted_key_discovery import _app_with_keys, _spend

    application, store, ledger = _app_with_keys(settings, tmp_path)
    key = store.create("caller", client_id="caller", daily_budget_usd=4.0)
    _spend(ledger, "caller", 4.0)
    headers = {"Authorization": f"Bearer {key.plaintext}"}
    async with AsyncClient(transport=ASGITransport(app=application), base_url="http://test") as client:
        anonymous = await client.get("/v1/budget")
        status = await client.get("/v1/budget", headers=headers)
        chat = await client.post(
            "/v1/chat/completions",
            json={"model": "daari", "messages": [{"role": "user", "content": "hi"}]},
            headers=headers,
        )
    assert anonymous.status_code == 401
    assert status.status_code == 200, status.text
    (row,) = status.json()["windows"]
    assert row["state"] == "exceeded" and row["limit"] == 4.0
    assert chat.status_code == 402


@pytest.mark.asyncio
async def test_image_only_messages_skips_decision_guardrail(settings, monkeypatch):
    """#2804: no-text requests pass decision guardrails even when the backend is down."""
    from daari.config.settings import GuardrailRuleSettings, GuardrailSettings
    from tests.integration.test_mcp_guardrails import _app as _mcp_app
    from tests.integration.test_mcp_guardrails import _call as _mcp_call
    from tests.unit.test_guardrails_decision import _mock_client

    judge = GuardrailSettings(
        enabled=True,
        input_rules=[
            GuardrailRuleSettings(
                name="judge", kind="decision", statement="Is this bad?", model="nimble",
                on_error="block",
            )
        ],
    )
    settings.guardrails = judge
    settings.integrations.mcp_guardrails = judge
    application, headers, _ = _mcp_app(settings, monkeypatch)
    calls: list[float] = []
    application.state.ctx.router.guardrails.decision_client = _mock_client(error=True, calls=calls)
    image = {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "iVBORw0KGgo="}}
    async with AsyncClient(transport=ASGITransport(app=application), base_url="http://test") as client:
        response = await client.post(
            "/v1/messages",
            json={"model": "daari", "max_tokens": 16, "messages": [{"role": "user", "content": [image]}]},
            headers=headers,
        )
        mcp = await _mcp_call(client, {}, headers=headers)
    assert response.status_code == 200, response.text
    assert response.json()["daari_meta"]["tier"] != "guardrail"
    assert calls == []
    assert "blocked by daari guardrail" not in mcp.text
    assert application.state.ctx.metrics.soft_warnings["guardrail_decision_skipped_no_text"] >= 2


_LEAKED_KEY = "AKIAIOSFODNN7EXAMPLE"


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["/v1/chat/completions", "/v1/messages"])
@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("agent", [False, True])
async def test_input_guardrail_redaction_reaches_model(settings, monkeypatch, path, stream, agent):
    """#2807: input redact and scan_system redact reach the executor on every surface."""
    from daari.config.settings import GuardrailRuleSettings, GuardrailSettings

    settings.guardrails = GuardrailSettings(
        enabled=True,
        scan_system=True,
        input_rules=[
            GuardrailRuleSettings(name="secrets", kind="secret", action="redact"),
            GuardrailRuleSettings(name="pii", kind="pii", action="redact"),
        ],
    )
    settings.server.sse_keepalive_seconds = 0
    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)
    router = application.state.ctx.router
    seen: list[str] = []

    async def capture(request: InternalRequest, **kwargs) -> InternalResponse:
        seen.append(request.model_dump_json(include={"messages"}))
        return InternalResponse(
            content="A complete and thorough answer to the question that was asked.",
            model="llama3.2:3b",
            daari_meta=DaariMeta(tier="L3", executor="ollama", provider_id="ollama", latency_ms=1),
        )

    async def capture_stream(request: InternalRequest, **kwargs):
        seen.append(request.model_dump_json(include={"messages"}))
        yield {"message": {"content": "A complete and thorough answer to the question asked."}}
        yield {"done": True, "done_reason": "stop"}

    for tier in ("ollama", "ollama_l3", "ollama_l4", "ollama_l5"):
        executor = getattr(router, tier)
        monkeypatch.setattr(executor, "execute", capture)
        monkeypatch.setattr(executor, "stream", capture_stream)

    system = f"operator key {_LEAKED_KEY}"
    user = {"role": "user", "content": f"explain this key {_LEAKED_KEY} for bob@example.com"}
    if path == "/v1/messages":
        body = {"model": "daari", "max_tokens": 64, "system": system, "messages": [user]}
        tool = {"name": "lookup", "input_schema": {"type": "object"}}
    else:
        body = {"model": "daari", "messages": [{"role": "system", "content": system}, user]}
        tool = {"type": "function", "function": {"name": "lookup", "parameters": {"type": "object"}}}
    if agent:
        body["tools"] = [tool]
    body["stream"] = stream
    async with AsyncClient(transport=ASGITransport(app=application), base_url="http://test") as client:
        response = await client.post(path, json=body)
    assert response.status_code == 200, response.text
    assert seen
    for payload in seen:
        assert _LEAKED_KEY not in payload
        assert "bob@example.com" not in payload
        assert payload.count("<aws_key>") == 2
        assert "<email-1>" in payload


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["input", "tool_results", "scrub_pii"])
async def test_redaction_reaches_anthropic_replay_fields_upstream(settings, monkeypatch, mode):
    """#2807: replay blocks, status tool results, and tool arguments are redacted on L6."""
    from daari.config.settings import GuardrailRuleSettings, GuardrailSettings

    secret_rule = GuardrailRuleSettings(name="secrets", kind="secret", action="redact")
    value, placeholder = _LEAKED_KEY, "<aws_key>"
    if mode == "input":
        settings.guardrails = GuardrailSettings(enabled=True, input_rules=[secret_rule])
    elif mode == "tool_results":
        settings.guardrails = GuardrailSettings(
            enabled=True, scan_tool_results=True, output_rules=[secret_rule]
        )
    else:
        settings.frontier.scrub_pii = True
        value, placeholder = "bob@example.com", "<email-1>"
    application, seen = _async_tools_app(settings, monkeypatch)

    thinking = {"type": "thinking", "thinking": "consider the job", "signature": "sig-1"}
    replay_text = "plain" if mode == "tool_results" else f"value {value}"
    argument = "plain" if mode == "input" else value
    result = {**_ASYNC_RUNNING_RESULT, "content": [{"type": "text", "text": f"got {value}"}]}
    body = _async_tools_body(result)
    body["messages"][1]["content"] = [
        {"type": "text", "text": replay_text},
        thinking,
        {"type": "tool_use", "id": "toolu_job", "name": "job", "input": {"arg": argument}},
    ]
    async with AsyncClient(transport=ASGITransport(app=application), base_url="http://test") as client:
        response = await client.post("/v1/messages", json=body, headers={"x-api-key": "k"})
    assert response.status_code == 200, response.text
    assert seen
    request, payload = seen[0]
    assert any(m.anthropic_replay_blocks for m in request.messages)
    assert any(m.anthropic_tool_result for m in request.messages)
    wire = json.dumps(payload)
    assert value not in wire
    assert placeholder in wire
    assistant = payload["messages"][1]["content"]
    assert thinking in assistant
    egress = payload["messages"][-1]["content"][0]
    assert egress["status"] == "running" and egress["tool_use_id"] == "toolu_job"
    assert egress["content"][0]["text"] == f"got {placeholder}"


@pytest.mark.asyncio
async def test_main_port_metrics_admin_gate_and_scrape_token(settings, tmp_path):
    from daari.auth.virtual_keys import VirtualKeyStore

    settings.server.api_key = "master"
    settings.server.virtual_keys.path = str(tmp_path / "vk.sqlite3")
    settings.observability.prometheus = True
    settings.observability.metrics_token = "scrape-sekret"
    store = VirtualKeyStore(settings.virtual_keys_path)
    created = store.create("tenant", client_id="tenant")
    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)
    application.state.virtual_key_store = store
    application.state.ctx.virtual_key_store = store

    async with AsyncClient(
        transport=ASGITransport(app=application), base_url="http://test"
    ) as client:
        vk = await client.get(
            "/metrics",
            headers={"Authorization": f"Bearer {created.plaintext}"},
        )
        token = await client.get(
            "/metrics",
            headers={"Authorization": "Bearer scrape-sekret"},
        )
        master = await client.get(
            "/metrics",
            headers={"Authorization": "Bearer master"},
        )
        token_elsewhere = await client.get(
            "/v1/models",
            headers={"Authorization": "Bearer scrape-sekret"},
        )
    assert vk.status_code == 403
    assert token.status_code == 200
    assert master.status_code == 200
    assert token_elsewhere.status_code == 401



@pytest.mark.asyncio
@pytest.mark.parametrize("partial", [False, True], ids=["first-event", "after-partial"])
async def test_ollama_in_stream_error_chunk_reaches_client(app, monkeypatch, partial):
    """An Ollama error chunk inside an HTTP 200 stream is surfaced verbatim (#2815)."""
    import httpx

    from daari.router.router import OllamaExecutor

    events = [{"error": "CUDA error: out of memory"}]
    if partial:
        events.insert(0, {"message": {"role": "assistant", "content": "partial"}, "done": False})
    ndjson = "".join(json.dumps(event) + "\n" for event in events).encode()

    def handler(request):
        if json.loads(request.content).get("stream"):
            return httpx.Response(200, content=ndjson)
        # /v1/messages retries a pre-output stream failure without streaming.
        return httpx.Response(200, json={"message": {"content": MOCK_MODEL_CONTENT}})

    transport = httpx.MockTransport(handler)
    # Class-level so pool-bound executor copies use the mock too.
    monkeypatch.setattr(
        OllamaExecutor,
        "_client",
        lambda self: httpx.AsyncClient(base_url=self.base_url, transport=transport),
    )

    body = {"model": "daari", "stream": True, "messages": [{"role": "user", "content": "hi"}]}
    headers = {"X-Daari-No-Cache": "true"}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        chat = await client.post("/v1/chat/completions", json=body, headers=headers)
        messages = await client.post(
            "/v1/messages", json={**body, "max_tokens": 64}, headers=headers
        )

    for response in (chat, messages):
        assert response.status_code == 200
        frames = [
            json.loads(line[6:])
            for line in response.text.splitlines()
            if line.startswith("data: ") and line != "data: [DONE]"
        ]
        errors = [frame["error"] for frame in frames if "error" in frame]
        assert errors, response.text
        assert "CUDA error: out of memory" in json.dumps(errors[-1])
        if partial:
            assert errors[-1]["type"] == "stream_incomplete"
            assert "partial" in response.text
        elif response is messages:
            assert errors[-1]["type"] == "stream_error"
            assert "stream_failed_fell_back_to_non_stream" in response.text
    assert '"finish_reason": "stop"' not in chat.text
    if partial:
        assert '"stop_reason": "end_turn"' not in messages.text


def _guarded_app(settings, action="redact"):
    from daari.config.settings import GuardrailRuleSettings, GuardrailSettings

    settings.guardrails = GuardrailSettings(
        enabled=True,
        block_message="Blocked by policy.",
        output_rules=[GuardrailRuleSettings(name="secrets", kind="secret", action=action)],
    )
    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)
    return application


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["/v1/chat/completions", "/v1/messages"])
@pytest.mark.parametrize(
    ("action", "expected"), [("redact", "<aws_key>"), ("block", "Blocked by policy.")]
)
async def test_streamed_cache_hit_applies_output_guardrails(
    settings, monkeypatch, path, action, expected
):
    """A raw L0 entry written by a non-stream call is scanned on a streamed hit (#2821)."""
    application = _guarded_app(settings, action)
    router = application.state.ctx.router
    secret = "AKIAIOSFODNN7EXAMPLE"
    calls = []

    async def fake_execute(request: InternalRequest) -> InternalResponse:
        calls.append("execute")
        return InternalResponse(
            content=f"{MOCK_MODEL_CONTENT} key {secret}",
            model="llama3.2:3b",
            daari_meta=DaariMeta(tier="L3", executor="ollama", provider_id="ollama"),
        )

    async def fake_stream(request: InternalRequest):
        calls.append("stream")
        yield {"message": {"content": "regenerated"}, "done": True}

    mock_all_ollama_executors(monkeypatch, router, fake_execute)
    for attr in ("ollama_l3", "ollama_l4", "ollama_l5"):
        monkeypatch.setattr(getattr(router, attr), "stream", fake_stream)

    body = {"model": "daari", "messages": [{"role": "user", "content": "give me the key"}]}
    if path == "/v1/messages":
        body["max_tokens"] = 256
    async with AsyncClient(
        transport=ASGITransport(app=application), base_url="http://test"
    ) as client:
        first = await client.post(path, json=body, headers=META_HEADERS)
        second = await client.post(path, json={**body, "stream": True}, headers=META_HEADERS)
    assert first.status_code == 200 and expected in first.text
    assert second.status_code == 200
    assert calls == ["execute"], "second request must be served from cache"
    assert secret not in second.text
    assert expected in second.text
    assert ("[DONE]" if path != "/v1/messages" else "message_stop") in second.text
    assert sum(router.metrics.guardrails.values()) == 2


@pytest.mark.asyncio
async def test_streamed_web_search_applies_output_guardrails(settings):
    """`web_search_options` cannot bypass output guardrails on a stream (#2821)."""
    from tests.unit.test_stream_policy_parity import LEAKED_SECRET, _LeakyFrontier

    application = _guarded_app(settings)
    router = application.state.ctx.router
    router.frontier = _LeakyFrontier()
    router.frontier_enabled = True
    async with AsyncClient(
        transport=ASGITransport(app=application), base_url="http://test"
    ) as client:
        response = await client.post(
            "/v1/chat/completions",
            json={
                "model": "daari",
                "stream": True,
                "messages": [{"role": "user", "content": "latest headlines?"}],
                "web_search_options": {"search_context_size": "low"},
            },
            headers=META_HEADERS,
        )
    assert response.status_code == 200, response.text
    assert router.frontier.calls == 1
    assert LEAKED_SECRET not in response.text
    assert "<aws_key>" in response.text
    assert "data: [DONE]" in response.text


_THINKING_LEAK = "AKIAIOSFODNN7EXAMPLE"


def _l6_thinking_app(settings, monkeypatch, *, action="redact", stream_mode="buffered", **payload):
    """L6 Anthropic /v1/messages with signed thinking and a secret in text (#2830)."""
    import httpx

    from daari.config.settings import GuardrailRuleSettings, GuardrailSettings
    from daari.router.frontier import FrontierExecutor

    settings.guardrails = GuardrailSettings(
        enabled=True,
        block_message="Blocked by policy.",
        stream_mode=stream_mode,
        output_rules=[GuardrailRuleSettings(name="secrets", kind="secret", action=action)],
    )
    settings.frontier.enabled = True
    settings.frontier.confidence_threshold = 0.99
    settings.frontier.provider = "anthropic"
    settings.frontier.model = "claude-sonnet-5-6"
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    settings.server.sse_keepalive_seconds = 0
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")

    content = payload.get(
        "content",
        [
            {"type": "thinking", "thinking": "plan a", "signature": "sig_a"},
            {"type": "text", "text": f"here is {_THINKING_LEAK}"},
        ],
    )

    def handler(request: httpx.Request) -> httpx.Response:
        body = {
            "id": "msg_1",
            "type": "message",
            "role": "assistant",
            "model": "claude-sonnet-5-6",
            "content": content,
            "stop_reason": "end_turn",
            "usage": {"input_tokens": 5, "output_tokens": 7},
        }
        body.update({k: v for k, v in payload.items() if k != "content"})
        if b'"stream": true' in request.content or b'"stream":true' in request.content:
            # Escalation uses non-stream execute(); keep a JSON body if stream is asked.
            pass
        return httpx.Response(200, json=body)

    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)
    application.state.ctx.router.frontier = FrontierExecutor(
        base_url="https://api.anthropic.com",
        default_model="claude-sonnet-5-6",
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

    async def short_stream(request: InternalRequest, **kwargs):
        yield {"message": {"content": "no"}}
        yield {"done": True, "done_reason": "stop"}

    for tier in ("ollama", "ollama_l3", "ollama_l4", "ollama_l5"):
        exe = getattr(application.state.ctx.router, tier)
        monkeypatch.setattr(exe, "execute", short_local)
        monkeypatch.setattr(exe, "stream", short_stream)
    return application


@pytest.mark.asyncio
@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("stream_mode", ["buffered", "incremental"])
@pytest.mark.parametrize(
    ("action", "needle"),
    [("redact", "<aws_key>"), ("block", "Blocked by policy.")],
)
async def test_l6_messages_thinking_blocks_honor_output_guardrails(
    settings, monkeypatch, stream, stream_mode, action, needle
):
    """Echoed L6 thinking responses must deliver rewritten text, not the raw secret (#2830)."""
    application = _l6_thinking_app(
        settings, monkeypatch, action=action, stream_mode=stream_mode
    )
    async with AsyncClient(
        transport=ASGITransport(app=application), base_url="http://test"
    ) as client:
        response = await client.post(
            "/v1/messages",
            json={
                "model": "daari",
                "max_tokens": 64,
                "stream": stream,
                "messages": [{"role": "user", "content": "give me the key"}],
            },
            headers={"anthropic-version": "2023-06-01", "x-api-key": "test", **META_HEADERS},
        )
    assert response.status_code == 200, response.text
    assert _THINKING_LEAK not in response.text
    assert needle in response.text
    if action == "block":
        assert "sig_a" not in response.text
        assert "plan a" not in response.text


@pytest.mark.asyncio
async def test_l6_messages_scans_incomplete_and_compaction_output(settings, monkeypatch):
    """incomplete_content and compaction summaries pass through output rules (#2830)."""
    application = _l6_thinking_app(
        settings,
        monkeypatch,
        content=[
            {"type": "compaction", "content": f"summary {_THINKING_LEAK}"},
            {"type": "text", "text": "done"},
        ],
        incomplete_content=[{"type": "incomplete_text", "text": f"partial {_THINKING_LEAK}"}],
        stop_reason="server_timeout",
    )
    async with AsyncClient(
        transport=ASGITransport(app=application), base_url="http://test"
    ) as client:
        response = await client.post(
            "/v1/messages",
            json={
                "model": "daari",
                "max_tokens": 64,
                "messages": [{"role": "user", "content": "continue"}],
            },
            headers={"anthropic-version": "2023-06-01", "x-api-key": "test", **META_HEADERS},
        )
    assert response.status_code == 200, response.text
    body = response.json()
    assert _THINKING_LEAK not in response.text
    assert "<aws_key>" in str(body.get("content"))
    incomplete = body.get("incomplete_content") or []
    assert "<aws_key>" in str(incomplete)


_TOOL_LEAK = "AKIAIOSFODNN7EXAMPLE"


def _tool_call_with_secret() -> dict:
    return {
        "id": "call_leak",
        "type": "function",
        "function": {
            "name": "read_file",
            "arguments": json.dumps({"token": _TOOL_LEAK, "path": "a.py"}),
        },
    }


@pytest.mark.asyncio
async def test_nonstream_chat_redacts_tool_call_secret(settings, monkeypatch):
    """Non-stream /v1/chat/completions must scan tool-call arguments (#2837)."""
    from daari.config.settings import GuardrailRuleSettings, GuardrailSettings

    settings.guardrails = GuardrailSettings(
        enabled=True,
        output_rules=[GuardrailRuleSettings(name="secrets", kind="secret", action="redact")],
    )
    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)

    async def fake_execute(request: InternalRequest) -> InternalResponse:
        return InternalResponse(
            content="",
            model="llama3.2:3b",
            finish_reason="tool_calls",
            tool_calls=[_tool_call_with_secret()],
            daari_meta=DaariMeta(tier="L3", executor="ollama", provider_id="ollama"),
        )

    mock_all_ollama_executors(monkeypatch, application.state.ctx.router, fake_execute)
    async with AsyncClient(
        transport=ASGITransport(app=application), base_url="http://test"
    ) as client:
        response = await client.post(
            "/v1/chat/completions",
            json={
                "model": "daari",
                "messages": _agent_history_messages(),
                "tools": _demo_tools(),
            },
            headers=META_HEADERS,
        )
    assert response.status_code == 200, response.text
    body = response.json()
    blob = json.dumps(body)
    assert _TOOL_LEAK not in blob
    assert "<aws_key>" in blob
    args = body["choices"][0]["message"]["tool_calls"][0]["function"]["arguments"]
    parsed = json.loads(args)
    assert parsed["path"] == "a.py"
    assert parsed["token"] == "<aws_key>"


@pytest.mark.asyncio
async def test_nonstream_messages_redacts_tool_use_input(settings, monkeypatch):
    """Non-stream /v1/messages must scan L6 tool_use.input (#2837)."""
    application = _l6_thinking_app(
        settings,
        monkeypatch,
        content=[
            {"type": "thinking", "thinking": "plan the call", "signature": "sig_tool"},
            {
                "type": "tool_use",
                "id": "toolu_1",
                "name": "read_file",
                "input": {"token": _TOOL_LEAK},
            },
        ],
        stop_reason="tool_use",
    )
    async with AsyncClient(
        transport=ASGITransport(app=application), base_url="http://test"
    ) as client:
        response = await client.post(
            "/v1/messages",
            json={
                "model": "daari",
                "max_tokens": 64,
                "messages": [{"role": "user", "content": "read a.py"}],
                "tools": [
                    {
                        "name": "read_file",
                        "description": "demo",
                        "input_schema": {"type": "object", "properties": {}},
                    }
                ],
            },
            headers={"anthropic-version": "2023-06-01", "x-api-key": "test", **META_HEADERS},
        )
    assert response.status_code == 200, response.text
    assert _TOOL_LEAK not in response.text
    assert "<aws_key>" in response.text
    tool = next(block for block in response.json()["content"] if block.get("type") == "tool_use")
    assert tool["input"]["token"] == "<aws_key>"


@pytest.mark.asyncio
@pytest.mark.parametrize("stream_mode", ["buffered", "incremental"])
async def test_streamed_tool_call_secret_is_scanned(settings, monkeypatch, stream_mode):
    """Streamed tool-call arguments must be scanned before the client sees them (#2837)."""
    from daari.config.settings import GuardrailRuleSettings, GuardrailSettings

    settings.guardrails = GuardrailSettings(
        enabled=True,
        stream_mode=stream_mode,
        output_rules=[GuardrailRuleSettings(name="secrets", kind="secret", action="redact")],
    )
    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)
    router = application.state.ctx.router

    async def fake_stream(request: InternalRequest):
        yield {
            "message": {
                "content": "",
                "tool_calls": [
                    {
                        "function": {
                            "name": "read_file",
                            "arguments": {"token": _TOOL_LEAK, "path": "a.py"},
                        }
                    }
                ],
            }
        }
        yield {"done": True}

    async def fake_execute(request: InternalRequest) -> InternalResponse:
        return InternalResponse(
            content=MOCK_MODEL_CONTENT,
            model="llama3.2:3b",
            daari_meta=DaariMeta(tier="L3", executor="ollama", provider_id="ollama"),
        )

    mock_all_ollama_executors(monkeypatch, router, fake_execute)
    for attr in ("ollama", "ollama_l3", "ollama_l4", "ollama_l5"):
        monkeypatch.setattr(getattr(router, attr), "stream", fake_stream)

    async with AsyncClient(
        transport=ASGITransport(app=application), base_url="http://test"
    ) as client:
        response = await client.post(
            "/v1/chat/completions",
            json={
                "model": "daari",
                "stream": True,
                "messages": _agent_history_messages(),
                "tools": _demo_tools(),
            },
            headers=META_HEADERS,
        )
    assert response.status_code == 200, response.text
    assert _TOOL_LEAK not in response.text
    assert "<aws_key>" in response.text


@pytest.mark.asyncio
async def test_reasoning_content_secret_is_redacted(settings, monkeypatch):
    """reasoning_content on a non-stream chat turn must pass through output rules (#2837)."""
    from daari.config.settings import GuardrailRuleSettings, GuardrailSettings

    settings.guardrails = GuardrailSettings(
        enabled=True,
        output_rules=[GuardrailRuleSettings(name="secrets", kind="secret", action="redact")],
    )
    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)

    async def fake_execute(request: InternalRequest) -> InternalResponse:
        return InternalResponse(
            content="ok",
            model="llama3.2:3b",
            reasoning_content=f"the key is {_TOOL_LEAK}",
            daari_meta=DaariMeta(tier="L3", executor="ollama", provider_id="ollama"),
        )

    mock_all_ollama_executors(monkeypatch, application.state.ctx.router, fake_execute)
    async with AsyncClient(
        transport=ASGITransport(app=application), base_url="http://test"
    ) as client:
        response = await client.post(
            "/v1/chat/completions",
            json={"model": "daari", "messages": [{"role": "user", "content": "think"}]},
            headers=META_HEADERS,
        )
    assert response.status_code == 200, response.text
    message = response.json()["choices"][0]["message"]
    blob = json.dumps(message)
    assert _TOOL_LEAK not in blob
    assert "<aws_key>" in blob
    assert "<aws_key>" in (message.get("reasoning_content") or "")


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["/v1/messages", "/v1/chat/completions"])
async def test_l6_anthropic_payload_keeps_tool_strict(settings, monkeypatch, path):
    """Messages and Chat Completions must forward tool strict to Anthropic L6 (#2838)."""
    import httpx

    from daari.router.frontier import FrontierExecutor

    settings.frontier.enabled = True
    settings.frontier.confidence_threshold = 0.99
    settings.frontier.provider = "anthropic"
    settings.frontier.model = "claude-sonnet-5-6"
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")
    seen: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "id": "msg_1",
                "type": "message",
                "role": "assistant",
                "model": "claude-sonnet-5-6",
                "content": [{"type": "text", "text": "Frontier answer with enough detail."}],
                "stop_reason": "end_turn",
                "usage": {"input_tokens": 5, "output_tokens": 7},
            },
        )

    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)
    application.state.ctx.router.frontier = FrontierExecutor(
        base_url="https://api.anthropic.com",
        default_model="claude-sonnet-5-6",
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

    mock_all_ollama_executors(monkeypatch, application.state.ctx.router, short_local)

    if path == "/v1/messages":
        body = {
            "model": "daari",
            "max_tokens": 64,
            "messages": [{"role": "user", "content": "read a.py"}],
            "tools": [
                {
                    "name": "read_file",
                    "description": "demo",
                    "input_schema": {"type": "object", "properties": {}},
                    "strict": True,
                }
            ],
        }
        headers = {"anthropic-version": "2023-06-01", "x-api-key": "test", **META_HEADERS}
    else:
        body = {
            "model": "daari",
            "messages": [{"role": "user", "content": "read a.py"}],
            "tools": [
                {
                    "type": "function",
                    "function": {
                        "name": "read_file",
                        "parameters": {"type": "object", "properties": {}},
                        "strict": True,
                    },
                }
            ],
        }
        headers = {**META_HEADERS, "X-Daari-No-Cache": "true", "X-Daari-Tools": "passthrough"}

    async with AsyncClient(
        transport=ASGITransport(app=application), base_url="http://test"
    ) as client:
        response = await client.post(path, json=body, headers=headers)
    assert response.status_code == 200, response.text
    assert seen, "expected an Anthropic L6 request"
    assert seen[0]["tools"][0]["strict"] is True


@pytest.mark.asyncio
async def test_usage_ledger_queue_flushes_cache_hit_before_report(settings, monkeypatch):
    """#2833: serving queues ledger writes; /report flushes them."""
    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)

    async def fake_execute(request: InternalRequest) -> InternalResponse:
        return InternalResponse(
            content="from-ollama",
            model="llama3.2:3b",
            daari_meta=DaariMeta(
                tier="L3",
                executor="ollama",
                provider_id="ollama",
                latency_ms=5,
            ),
        )

    mock_all_ollama_executors(monkeypatch, application.state.ctx.router, fake_execute)
    ledger = application.state.ctx.router.usage_ledger
    ledger.hold_drain()
    payload = {
        "model": "llama3.2:3b",
        "messages": [{"role": "user", "content": "queued ledger integration"}],
    }
    transport = ASGITransport(app=application)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        first = await client.post("/v1/chat/completions", json=payload, headers=META_HEADERS)
        second = await client.post("/v1/chat/completions", json=payload, headers=META_HEADERS)
        report = (await client.get("/v1/daari/report?days=7")).json()

    assert first.status_code == 200
    assert second.json()["daari_meta"]["tier"] == "L0"
    assert report["enabled"] is True
    assert report["totals"]["requests"] == 2
    assert report["totals"]["cache_hits"] == 1
    ledger.close()
