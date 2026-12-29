"""Hoist trailing system only on local Ollama; preserve on Anthropic egress (#1154)."""

from __future__ import annotations

from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient

from daari.gateway.anthropic import hoist_system_messages
from daari.gateway.internal import DaariMeta, InternalRequest, InternalResponse, Message
from daari.router.router import AppContext, OllamaExecutor
from daari.server.app import create_app

DOC = Path(__file__).resolve().parents[2] / "docs/developer/concepts/clients-and-gateways.md"


def test_docs_mention_hoist_local_only():
    text = DOC.read_text(encoding="utf-8")
    assert "hoist" in text.lower() or "mid-conversation system" in text.lower()


def test_ollama_payload_hoists_trailing_system():
    executor = OllamaExecutor(base_url="http://127.0.0.1:9", default_model="m", tier="L3")
    request = InternalRequest(
        messages=[
            Message(role="system", content="base"),
            Message(role="user", content="q"),
            Message(role="system", content="hook"),
        ],
        model="m",
    )
    payload = executor._payload(request, "m", stream=False)
    assert [m["role"] for m in payload["messages"]] == ["system", "system", "user"]
    assert payload["messages"][1]["content"] == "hook"


@pytest.mark.asyncio
async def test_messages_gateway_does_not_hoist_before_route(settings):
    app = create_app(settings)
    app.state.ctx = AppContext.from_settings(settings)
    seen: dict = {}

    async def fake_route(request: InternalRequest) -> InternalResponse:
        seen["roles"] = [m.role for m in request.messages]
        seen["contents"] = [m.content for m in request.messages]
        return InternalResponse(
            content="ok",
            model="m",
            daari_meta=DaariMeta(tier="L6", executor="frontier", latency_ms=1),
        )

    app.state.ctx.router.route = fake_route
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/v1/messages",
            json={
                "model": "claude-sonnet-5",
                "max_tokens": 64,
                "system": "base system",
                "messages": [
                    {"role": "user", "content": "question"},
                    {"role": "system", "content": "SessionStart hook"},
                ],
            },
            headers={"X-Daari-Tier-Override": "L6"},
        )
    assert response.status_code == 200
    # top-level system, user, trailing system — not hoisted at gateway
    assert seen["roles"] == ["system", "user", "system"]
    assert seen["contents"][-1] == "SessionStart hook"
    # pure helper still hoists when called directly (local path)
    hoisted = hoist_system_messages(
        [
            Message(role="system", content="base system"),
            Message(role="user", content="question"),
            Message(role="system", content="SessionStart hook"),
        ]
    )
    assert [m.role for m in hoisted] == ["system", "system", "user"]


def _body(messages, model="claude-opus-5-6", **kwargs):
    from daari.router.anthropic_messages import to_anthropic_payload

    return to_anthropic_payload(InternalRequest(messages=messages, model=model), model=model, **kwargs)


def _turns(*pairs):
    return [Message(role=role, content=content) for role, content in pairs]


def _internal(raw: dict) -> Message:
    from daari.gateway.anthropic import AnthropicMessageIn, anthropic_message_to_internal

    (message,) = anthropic_message_to_internal(AnthropicMessageIn(**raw))
    return message


_TOOL_REMOVAL = {"type": "tool_removal", "tool": {"type": "tool_reference", "name": "lookup"}}
_TOOL_ADDITION = {
    "type": "tool_addition",
    "tool": {
        "type": "tool_definition",
        "definition": {"name": "query", "input_schema": {"type": "object"}},
    },
}


@pytest.mark.parametrize("stream", (False, True))
@pytest.mark.parametrize(
    "model",
    (
        "claude-opus-4-8",
        "claude-opus-5-20261101",
        "claude-sonnet-5-5",
        "claude-haiku-5-5",
        "anthropic.claude-sonnet-5-6",
        "claude-fable-5",
        "claude-mythos-5-2",
    ),
)
def test_l6_keeps_mid_conversation_system_in_place(model, stream):
    payload = _body(
        _turns(
            ("system", "base"),
            ("system", "more"),
            ("user", "q"),
            ("system", "mid"),
            ("assistant", "a"),
            ("user", "q2"),
            ("system", "hook"),
        ),
        model=model,
        stream=stream,
    )
    assert [block["text"] for block in payload["system"]] == ["base", "more"]
    assert [(m["role"], m["content"]) for m in payload["messages"]] == [
        ("user", "q"),
        ("system", "mid"),
        ("assistant", "a"),
        ("user", "q2"),
        ("system", "hook"),
    ]


@pytest.mark.parametrize(
    "model",
    ("claude-sonnet-5", "claude-opus-4-7", "claude-opus-4-20250514", "claude-haiku-4-5", "custom"),
)
def test_l6_hoists_on_unsupported_models(model):
    payload = _body(_turns(("user", "q"), ("system", "hook")), model=model)
    assert payload["system"] == [{"type": "text", "text": "hook"}]
    assert [m["role"] for m in payload["messages"]] == ["user"]


@pytest.mark.parametrize(
    "pairs",
    (
        (("user", "q"), ("assistant", "a"), ("system", "x"), ("user", "q2")),
        (("user", "q"), ("assistant", "a"), ("system", "x")),
        (("user", "q"), ("system", "x"), ("user", "q2")),
    ),
)
def test_l6_hoists_invalid_placements(pairs):
    payload = _body(_turns(*pairs))
    assert payload["system"] == [{"type": "text", "text": "x"}]
    assert all(m["role"] != "system" for m in payload["messages"])


def test_l6_system_after_tool_results_and_consecutive_group():
    messages = [
        Message(role="user", content="q"),
        Message(
            role="assistant",
            tool_calls=[
                {"id": "t1", "type": "function", "function": {"name": "f", "arguments": "{}"}}
            ],
        ),
        Message(role="tool", content="r", tool_call_id="t1"),
        Message(role="system", content="one"),
        Message(role="system", content="two"),
    ]
    payload = _body(messages)
    assert "system" not in payload
    assert [m["role"] for m in payload["messages"]] == [
        "user",
        "assistant",
        "user",
        "system",
        "system",
    ]


def test_l6_preserves_clear_at():
    system = _internal({"role": "system", "content": "be brief", "clear_at": "next_user_message"})
    payload = _body([Message(role="user", content="q"), system])
    assert payload["messages"][-1] == {
        "role": "system",
        "content": "be brief",
        "clear_at": "next_user_message",
    }


def test_l6_preserves_tool_change_blocks():
    only = _internal({"role": "system", "content": [_TOOL_REMOVAL]})
    mixed = _internal(
        {
            "role": "system",
            "content": [_TOOL_REMOVAL, {"type": "text", "text": "now query"}, _TOOL_ADDITION],
        }
    )
    payload = _body([Message(role="user", content="q"), only, mixed])
    assert payload["messages"][1] == {"role": "system", "content": [_TOOL_REMOVAL]}
    assert payload["messages"][2] == {
        "role": "system",
        "content": [_TOOL_REMOVAL, {"type": "text", "text": "now query"}, _TOOL_ADDITION],
    }

    unsupported = _body([Message(role="user", content="q"), only], model="claude-sonnet-5")
    assert "system" not in unsupported
    assert [m["role"] for m in unsupported["messages"]] == ["user"]


def test_l6_keeps_cache_control_on_in_message_system():
    marker = {"type": "ephemeral", "ttl": "1h"}
    system = _internal(
        {"role": "system", "content": [{"type": "text", "text": "hook", "cache_control": marker}]}
    )
    payload = _body(
        [Message(role="system", content="base"), Message(role="user", content="q"), system],
        prompt_cache=True,
    )
    assert payload["system"] == [
        {"type": "text", "text": "base", "cache_control": {"type": "ephemeral"}}
    ]
    assert payload["messages"][-1]["content"] == [
        {"type": "text", "text": "hook", "cache_control": marker}
    ]

    plain = _body(
        _turns(("system", "base"), ("user", "q"), ("system", "hook")), prompt_cache=True
    )
    assert "cache_control" in plain["system"][-1]
    assert plain["messages"][-1]["content"] == "hook"


def test_ollama_payload_omits_mid_conversation_extras():
    import json

    executor = OllamaExecutor(base_url="http://127.0.0.1:9", default_model="m", tier="L3")
    scoped = _internal({"role": "system", "content": "hook", "clear_at": "next_user_message"})
    changed = _internal(
        {"role": "system", "content": [{"type": "text", "text": "switch"}, _TOOL_ADDITION]}
    )
    only = _internal({"role": "system", "content": [_TOOL_REMOVAL]})
    request = InternalRequest(
        messages=[Message(role="user", content="q"), scoped, changed, only], model="m"
    )
    payload = executor._payload(request, "m", stream=False)
    assert [m["role"] for m in payload["messages"]] == ["system", "system", "user"]
    dumped = json.dumps(payload)
    for field in ("clear_at", "tool_addition", "tool_removal"):
        assert field not in dumped
