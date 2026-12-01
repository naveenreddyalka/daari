"""Ollama facade /api/chat tool calling — 0.40.17 parity (#2405).

Hermetic: mocked local backend, no live Ollama. Runs under
``pytest -m "not integration and not benchmark"``.
"""

from __future__ import annotations

import json

import pytest
from httpx import ASGITransport, AsyncClient

from daari.auth.virtual_keys import VirtualKeyStore
from daari.gateway.internal import DaariMeta, InternalRequest, InternalResponse
from daari.router.router import AppContext
from daari.server.app import create_app

# Keywords Ollama's modeled ToolProperty / ToolFunctionParameters structs drop
# unless preserved verbatim (0.40.17). $defs is modeled; the rest are not.
WEATHER_PARAMETERS = {
    "type": "object",
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "additionalProperties": False,
    "unevaluatedProperties": False,
    "required": ["city"],
    "$defs": {"City": {"const": "Paris"}},
    "properties": {
        "city": {
            "type": "string",
            "description": "City name",
            "pattern": "^[A-Za-z .]+$",
            "minLength": 1,
            "default": "Paris",
        }
    },
}

WEATHER_TOOL = {
    "type": "function",
    "function": {
        "name": "get_weather",
        "description": "Weather for a city",
        "parameters": WEATHER_PARAMETERS,
    },
}

LOOKUP_TOOL = {
    "type": "function",
    "function": {"name": "lookup", "parameters": {"type": "object", "properties": {}}},
}
BLOCKED_TOOL = {
    "type": "function",
    "function": {"name": "blocked_tool", "parameters": {"type": "object", "properties": {}}},
}

FINAL_ANSWER = "It is 22C in Paris today, which is plenty of length."


def _meta() -> DaariMeta:
    return DaariMeta(tier="L3", executor="ollama", provider_id="ollama:l3", latency_ms=4)


def _mock_executors(monkeypatch, router, execute, stream) -> None:
    seen: set[int] = set()
    for attr in ("ollama_l3", "ollama_l4", "ollama_l5", "ollama"):
        executor = getattr(router, attr, None)
        if executor is None or id(executor) in seen:
            continue
        seen.add(id(executor))
        monkeypatch.setattr(executor, "execute", execute)
        monkeypatch.setattr(executor, "stream", stream)


def _ndjson(text: str) -> list[dict]:
    return [json.loads(line) for line in text.splitlines() if line.strip()]


def _tool_names(payload: dict) -> list[str]:
    names: list[str] = []
    for tool in payload.get("tools") or []:
        function = tool.get("function") if isinstance(tool, dict) else None
        if isinstance(function, dict) and function.get("name"):
            names.append(function["name"])
    return names


@pytest.fixture
def app(settings):
    settings.cache.l0.enabled = False
    settings.routing.confidence_threshold = 0.0
    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)
    return application


@pytest.mark.asyncio
async def test_chat_tool_round_trip_preserves_schema_keywords(app, monkeypatch):
    """Request tools → tool_calls out → tool result in → final answer.

    Unmodeled JSON Schema keywords survive onto the local Ollama payload.
    Non-stream responses use Ollama wire tool_calls (arguments object) and
    done_reason stop, which is Ollama's tool stop.
    """
    captured: list[dict] = []

    async def execute(request: InternalRequest) -> InternalResponse:
        captured.append(
            app.state.ctx.router.ollama._payload(
                request, request.model or "llama3.2:3b", stream=False
            )
        )
        followup = any(message.role == "tool" for message in request.messages)
        if followup:
            return InternalResponse(
                content=FINAL_ANSWER,
                model="llama3.2:3b",
                finish_reason="stop",
                daari_meta=_meta(),
            )
        return InternalResponse(
            content="",
            model="llama3.2:3b",
            finish_reason="tool_calls",
            tool_calls=[
                {
                    "id": "call_weather",
                    "type": "function",
                    "function": {
                        "name": "get_weather",
                        "arguments": json.dumps({"city": "Paris"}),
                    },
                }
            ],
            daari_meta=_meta(),
        )

    async def stream(request: InternalRequest):
        if False and request:
            yield {}

    _mock_executors(monkeypatch, app.state.ctx.router, execute, stream)
    body = {
        "model": "llama3.2:3b",
        "stream": False,
        "tools": [WEATHER_TOOL],
        "messages": [{"role": "user", "content": "What is the weather in Paris?"}],
    }
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        first = await client.post("/api/chat", json=body)
        assert first.status_code == 200, first.text
        first_body = first.json()
        calls = first_body["message"]["tool_calls"]
        second = await client.post(
            "/api/chat",
            json={
                "model": "llama3.2:3b",
                "stream": False,
                "tools": [WEATHER_TOOL],
                "messages": [
                    {"role": "user", "content": "What is the weather in Paris?"},
                    {"role": "assistant", "content": "", "tool_calls": calls},
                    {"role": "tool", "tool_name": "get_weather", "content": "22C"},
                ],
            },
        )

    assert first_body["done"] is True
    assert first_body["done_reason"] == "stop"
    assert calls[0]["function"]["name"] == "get_weather"
    assert calls[0]["function"]["arguments"] == {"city": "Paris"}
    assert isinstance(calls[0]["function"]["arguments"], dict)

    assert captured, "local backend must see the tool request"
    outbound = captured[0]["tools"][0]["function"]["parameters"]
    assert outbound == WEATHER_PARAMETERS

    assert second.status_code == 200, second.text
    second_body = second.json()
    assert second_body["message"]["content"] == FINAL_ANSWER
    assert second_body["done_reason"] == "stop"
    assert "tool_calls" not in second_body["message"]
    follow = next(
        item
        for item in captured
        if any(message.get("role") == "tool" for message in item["messages"])
    )
    tool_message = next(message for message in follow["messages"] if message["role"] == "tool")
    assert tool_message["content"] == "22C"
    assert tool_message["tool_name"] == "get_weather"
    replay = next(message for message in follow["messages"] if message.get("tool_calls"))
    replay_args = replay["tool_calls"][0]["function"]["arguments"]
    if isinstance(replay_args, str):
        replay_args = json.loads(replay_args)
    assert replay_args == {"city": "Paris"}
    assert follow["tools"][0]["function"]["parameters"] == WEATHER_PARAMETERS


@pytest.mark.asyncio
async def test_chat_stream_emits_ollama_tool_calls_and_final_answer(app, monkeypatch):
    """Streaming NDJSON carries tool_calls, then the answer after the tool result."""

    async def execute(request: InternalRequest) -> InternalResponse:
        return InternalResponse(content="unused", model="llama3.2:3b", daari_meta=_meta())

    async def stream(request: InternalRequest):
        followup = any(message.role == "tool" for message in request.messages)
        if followup:
            yield {"message": {"role": "assistant", "content": "It is 22C"}, "done": False}
            yield {"message": {"role": "assistant", "content": " in Paris."}, "done": False}
            yield {
                "message": {"role": "assistant", "content": ""},
                "done": True,
                "done_reason": "stop",
                "prompt_eval_count": 12,
                "eval_count": 6,
            }
            return
        yield {
            "message": {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {"function": {"name": "get_weather", "arguments": {"city": "Paris"}}}
                ],
            },
            "done": False,
        }
        yield {
            "message": {"role": "assistant", "content": ""},
            "done": True,
            "done_reason": "stop",
            "prompt_eval_count": 20,
            "eval_count": 4,
        }

    _mock_executors(monkeypatch, app.state.ctx.router, execute, stream)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        first = await client.post(
            "/api/chat",
            json={
                "model": "llama3.2:3b",
                "stream": True,
                "tools": [WEATHER_TOOL],
                "messages": [{"role": "user", "content": "Weather in Paris?"}],
            },
        )
        assert first.status_code == 200, first.text
        lines = _ndjson(first.text)
        calls = []
        for line in lines:
            calls.extend((line.get("message") or {}).get("tool_calls") or [])
        done = lines[-1]
        second = await client.post(
            "/api/chat",
            json={
                "model": "llama3.2:3b",
                "stream": True,
                "tools": [WEATHER_TOOL],
                "messages": [
                    {"role": "user", "content": "Weather in Paris?"},
                    {"role": "assistant", "content": "", "tool_calls": calls},
                    {"role": "tool", "tool_name": "get_weather", "content": "22C"},
                ],
            },
        )

    assert calls, lines
    assert calls[0]["function"]["name"] == "get_weather"
    assert calls[0]["function"]["arguments"] == {"city": "Paris"}
    assert isinstance(calls[0]["function"]["arguments"], dict)
    assert done["done"] is True
    assert done["done_reason"] == "stop"
    assert second.status_code == 200, second.text
    answer = "".join(
        (line.get("message") or {}).get("content") or "" for line in _ndjson(second.text)
    )
    assert answer == "It is 22C in Paris."
    assert _ndjson(second.text)[-1]["done_reason"] == "stop"


@pytest.mark.asyncio
async def test_facade_tool_governance_matches_chat_completions(app, settings, monkeypatch):
    """allowed_tools, X-Daari-Tools strip, and per-key/team server-tool subsets.

    The facade applies the same filters and the same key→team subset stamp as
    ``/v1/chat/completions``.
    """
    settings.server.virtual_keys.enabled = True
    settings.integrations.mcp_policy.server_tools = {"demo": ["lookup", "global_only"]}
    settings.integrations.mcp_team_policies = {
        "platform": {"server_tools": {"demo": ["lookup", "team_only"]}}
    }
    # Rebuild so auth middleware and the team policy are live.
    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)
    store = VirtualKeyStore(settings.virtual_keys_path)
    created = store.create(
        "agent",
        client_id="agent",
        team="platform",
        metadata={"mcp": {"server_tools": {"demo": ["lookup"]}}},
    )
    application.state.virtual_key_store = store
    application.state.ctx.virtual_key_store = store
    headers = {"Authorization": f"Bearer {created.plaintext}"}

    captured: list[tuple[str, dict, object]] = []

    async def execute(request: InternalRequest) -> InternalResponse:
        payload = application.state.ctx.router.ollama._payload(
            request, request.model or "llama3.2:3b", stream=False
        )
        captured.append(
            (request.messages[-1].content or "", payload, request.meta.mcp_server_tools)
        )
        return InternalResponse(
            content="Governance answer with enough length to stand alone.",
            model="llama3.2:3b",
            finish_reason="stop",
            daari_meta=_meta(),
        )

    async def stream(request: InternalRequest):
        if False and request:
            yield {}

    _mock_executors(monkeypatch, application.state.ctx.router, execute, stream)
    choice = {
        "type": "allowed_tools",
        "allowed_tools": {
            "mode": "auto",
            "tools": [{"type": "function", "function": {"name": "lookup"}}],
        },
    }
    tools = [LOOKUP_TOOL, BLOCKED_TOOL]
    async with AsyncClient(
        transport=ASGITransport(app=application), base_url="http://test"
    ) as client:
        chat = await client.post(
            "/v1/chat/completions",
            headers={**headers, "X-Daari-Tools": "passthrough"},
            json={
                "model": "llama3.2:3b",
                "stream": False,
                "messages": [{"role": "user", "content": "chat-allowed"}],
                "tools": tools,
                "tool_choice": choice,
            },
        )
        facade = await client.post(
            "/api/chat",
            headers=headers,
            json={
                "model": "llama3.2:3b",
                "stream": False,
                "messages": [{"role": "user", "content": "facade-allowed"}],
                "tools": tools,
                "tool_choice": choice,
            },
        )
        stripped = await client.post(
            "/api/chat",
            headers={**headers, "X-Daari-Tools": "strip"},
            json={
                "model": "llama3.2:3b",
                "stream": False,
                "messages": [{"role": "user", "content": "facade-strip"}],
                "tools": tools,
            },
        )

    assert chat.status_code == 200, chat.text
    assert facade.status_code == 200, facade.text
    assert stripped.status_code == 200, stripped.text
    by_prompt = {item[0]: item for item in captured}
    chat_names = _tool_names(by_prompt["chat-allowed"][1])
    facade_names = _tool_names(by_prompt["facade-allowed"][1])
    assert chat_names == ["lookup"]
    assert facade_names == chat_names
    assert by_prompt["chat-allowed"][2] == {"demo": ["lookup"]}
    assert by_prompt["facade-allowed"][2] == by_prompt["chat-allowed"][2]
    assert "tools" not in by_prompt["facade-strip"][1]
    assert "NO tools available" in by_prompt["facade-strip"][1]["messages"][0]["content"]


def test_show_advertises_tools_only_for_capable_tiers(settings):
    """``/api/show`` lists tools only where the underlying tier declares them."""
    settings.models.l3 = "tools-model:1b"
    settings.models.l4 = "plain-chat:1b"
    settings.models.l5 = "plain-chat:1b"
    settings.models.capabilities = {
        "tools-model:1b": ["tools"],
        "plain-chat:1b": [],
    }
    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)
    from fastapi.testclient import TestClient

    client = TestClient(application)
    tools_show = client.post("/api/show", json={"model": "tools-model:1b"})
    plain_show = client.post("/api/show", json={"model": "plain-chat:1b"})
    tags = client.get("/api/tags")
    assert tools_show.status_code == 200
    assert plain_show.status_code == 200
    assert tools_show.json()["capabilities"] == ["completion", "tools"]
    assert plain_show.json()["capabilities"] == ["completion"]
    by_name = {entry["name"]: entry for entry in tags.json()["models"]}
    assert by_name["tools-model:1b"]["capabilities"] == ["completion", "tools"]
    assert by_name["plain-chat:1b"]["capabilities"] == ["completion"]
    assert "tools" in by_name["daari"]["capabilities"]
