"""Anthropic Messages async tools: tool_result status, wait tool, discovery (#2767)."""

from __future__ import annotations

import json

import pytest

from daari.gateway.anthropic import AnthropicMessageIn, anthropic_message_to_internal
from daari.gateway.internal import InternalRequest, Message
from daari.router.anthropic_messages import (
    has_running_tool_results,
    split_async_wait_tools,
    to_anthropic_payload,
)
from daari.router.capabilities import anthropic_capabilities

RUNNING = {
    "type": "tool_result",
    "tool_use_id": "toolu_run",
    "status": "running",
    "content": [{"type": "text", "text": "job 42 started"}],
}
COMPLETE = {
    "type": "tool_result",
    "tool_use_id": "toolu_done",
    "status": "complete",
    "content": "done: 7 rows",
}
WAIT_TOOL = {"type": "wait_20261209", "name": "wait"}


def _turn(*blocks: dict) -> list[Message]:
    assistant = AnthropicMessageIn(
        role="assistant",
        content=[
            {"type": "tool_use", "id": "toolu_run", "name": "job", "input": {}},
            {"type": "tool_use", "id": "toolu_done", "name": "query", "input": {}},
        ],
    )
    user = AnthropicMessageIn(role="user", content=list(blocks))
    return [
        Message(role="user", content="run both"),
        *anthropic_message_to_internal(assistant),
        *anthropic_message_to_internal(user),
    ]


@pytest.mark.parametrize("stream", [False, True])
def test_status_tool_results_round_trip_byte_identical(stream: bool) -> None:
    request = InternalRequest(messages=_turn(RUNNING, COMPLETE), model="claude-sonnet-5-6")
    payload = to_anthropic_payload(request, model="claude-sonnet-5-6", stream=stream)
    results = payload["messages"][-1]["content"]
    assert json.dumps(results[0], sort_keys=False) == json.dumps(RUNNING, sort_keys=False)
    assert json.dumps(results[1], sort_keys=False) == json.dumps(COMPLETE, sort_keys=False)


def test_status_less_tool_result_keeps_existing_shape() -> None:
    plain = {"type": "tool_result", "tool_use_id": "toolu_run", "content": "ok"}
    messages = _turn(plain)
    assert messages[-1].anthropic_tool_result is None
    request = InternalRequest(messages=messages, model="claude-sonnet-5-6")
    payload = to_anthropic_payload(request, model="claude-sonnet-5-6")
    assert payload["messages"][-1]["content"] == [
        {"type": "tool_result", "tool_use_id": "toolu_run", "content": "ok"}
    ]


def test_running_tool_result_detected() -> None:
    assert has_running_tool_results(_turn(RUNNING, COMPLETE)) is True
    assert has_running_tool_results(_turn(COMPLETE)) is False
    assert has_running_tool_results([Message(role="user", content="hi")]) is False


def test_split_async_wait_tools_keeps_raw_wait_tool() -> None:
    custom = {"name": "lookup", "input_schema": {"type": "object"}}
    rest, waits = split_async_wait_tools([custom, dict(WAIT_TOOL)])
    assert rest == [custom]
    assert waits == [WAIT_TOOL]
    assert split_async_wait_tools([{"type": "custom", "name": "wait"}])[1] == []


def test_wait_tool_appended_verbatim_on_l6_egress() -> None:
    request = InternalRequest(
        messages=[Message(role="user", content="hi")],
        model="claude-sonnet-5-6",
        tools=[
            {
                "type": "function",
                "function": {"name": "lookup", "description": "", "parameters": {}},
            }
        ],
    )
    request.meta.anthropic_async_wait_tools = [dict(WAIT_TOOL)]
    payload = to_anthropic_payload(request, model="claude-sonnet-5-6")
    assert payload["tools"][-1] == WAIT_TOOL
    assert payload["tools"][0]["name"] == "lookup"


def test_async_tools_capability_only_on_claude_5x() -> None:
    assert anthropic_capabilities("claude-sonnet-5-6")["async_tools"] == {"supported": True}
    assert anthropic_capabilities("llama3.2:3b")["async_tools"] == {"supported": False}
