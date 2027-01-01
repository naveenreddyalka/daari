"""Preserve Anthropic and OpenAI tool `strict` through conversion and L6 (#2838)."""

from __future__ import annotations

from daari.gateway.anthropic import anthropic_tools_to_openai
from daari.gateway.internal import InternalRequest, Message
from daari.router.anthropic_messages import openai_tools_to_anthropic, to_anthropic_payload


def test_anthropic_strict_true_lands_on_openai_function():
    converted = anthropic_tools_to_openai(
        [
            {
                "name": "read_file",
                "description": "demo",
                "input_schema": {"type": "object", "properties": {}},
                "strict": True,
            }
        ]
    )
    assert converted[0]["function"]["strict"] is True


def test_anthropic_strict_false_is_preserved():
    converted = anthropic_tools_to_openai(
        [{"name": "read_file", "input_schema": {"type": "object"}, "strict": False}]
    )
    assert converted[0]["function"]["strict"] is False


def test_anthropic_omitted_strict_stays_omitted():
    converted = anthropic_tools_to_openai(
        [{"name": "read_file", "input_schema": {"type": "object"}}]
    )
    assert "strict" not in converted[0]["function"]
    assert "strict" not in converted[0]


def test_openai_function_strict_lands_on_anthropic_tool():
    converted = openai_tools_to_anthropic(
        [
            {
                "type": "function",
                "function": {
                    "name": "read_file",
                    "description": "demo",
                    "parameters": {"type": "object"},
                    "strict": True,
                },
            }
        ]
    )
    assert converted[0]["strict"] is True


def test_openai_strict_false_and_omitted():
    false_tool = openai_tools_to_anthropic(
        [
            {
                "type": "function",
                "function": {"name": "a", "parameters": {"type": "object"}, "strict": False},
            }
        ]
    )
    omitted = openai_tools_to_anthropic(
        [{"type": "function", "function": {"name": "b", "parameters": {"type": "object"}}}]
    )
    assert false_tool[0]["strict"] is False
    assert "strict" not in omitted[0]


def test_strict_does_not_drop_cache_control_or_advisor_model():
    converted = anthropic_tools_to_openai(
        [
            {
                "name": "advisor",
                "type": "advisor_20260301",
                "model": "claude-sonnet-5-6",
                "input_schema": {"type": "object"},
                "cache_control": {"type": "ephemeral"},
                "strict": True,
            }
        ]
    )
    assert converted[0]["function"]["strict"] is True
    assert converted[0]["anthropic_type"] == "advisor_20260301"
    assert converted[0]["model"] == "claude-sonnet-5-6"
    assert converted[0]["cache_control"] == {"type": "ephemeral"}
    back = openai_tools_to_anthropic(converted)
    assert back[0]["strict"] is True
    assert back[0]["cache_control"] == {"type": "ephemeral"}


def test_responses_flatten_roundtrip_keeps_strict():
    from daari.gateway.responses import responses_tools_to_openai

    converted = responses_tools_to_openai(
        [
            {
                "type": "function",
                "name": "read_file",
                "parameters": {"type": "object"},
                "strict": True,
                "cache_control": {"type": "ephemeral"},
            }
        ]
    )
    assert converted[0]["function"]["strict"] is True
    assert converted[0]["cache_control"] == {"type": "ephemeral"}


def test_l6_payload_keeps_strict_from_openai_tools():
    payload = to_anthropic_payload(
        InternalRequest(
            messages=[Message(role="user", content="read")],
            model="daari",
            tools=[
                {
                    "type": "function",
                    "function": {
                        "name": "read_file",
                        "parameters": {"type": "object"},
                        "strict": True,
                    },
                }
            ],
        ),
        model="claude-sonnet-5-6",
    )
    assert payload["tools"][0]["strict"] is True
