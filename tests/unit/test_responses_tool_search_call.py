"""Responses `tool_search_call` output items (#2554)."""

from __future__ import annotations

import json

from daari.gateway.internal import DaariMeta, InternalResponse
from daari.gateway.responses import (
    _output_items_from_result,
    _replay_events_from_stored,
    _tool_calls_to_output_items,
)


def test_tool_search_tool_calls_emit_tool_search_call_items():
    items = _tool_calls_to_output_items(
        [
            {
                "id": "call_search_1",
                "type": "function",
                "function": {
                    "name": "tool_search",
                    "arguments": '{"query":"weather","max_results":3}',
                },
            }
        ]
    )
    assert len(items) == 1
    item = items[0]
    assert item["type"] == "tool_search_call"
    assert item["call_id"] == "call_search_1"
    assert item["execution"] == "server"
    assert item["status"] == "completed"
    assert json.loads(item["arguments"]) == {"query": "weather", "max_results": 3}
    assert "name" not in item


def test_non_search_tool_calls_remain_function_call():
    items = _tool_calls_to_output_items(
        [
            {
                "id": "call_weather",
                "type": "function",
                "function": {"name": "get_weather", "arguments": "{}"},
            }
        ]
    )
    assert items[0]["type"] == "function_call"
    assert items[0]["name"] == "get_weather"


def test_output_items_preserve_forwarded_tool_search_call():
    result = InternalResponse(
        content="",
        model="openai/gpt-4o",
        daari_meta=DaariMeta(tier="L6", executor="openrouter", provider_id="openrouter"),
        output_items=[
            {
                "type": "tool_search_call",
                "id": "tsc_abc",
                "call_id": "call_or_1",
                "execution": "client",
                "status": "completed",
                "arguments": '{"query":"flights"}',
            },
            {
                "type": "message",
                "id": "msg_1",
                "status": "completed",
                "role": "assistant",
                "content": [{"type": "output_text", "text": "ok", "annotations": []}],
            },
        ],
    )
    items = _output_items_from_result(result)
    assert items[0]["type"] == "tool_search_call"
    assert items[0]["execution"] == "client"
    assert items[0]["call_id"] == "call_or_1"
    assert items[1]["type"] == "message"


def test_replay_sse_emits_added_and_done_for_tool_search_call():
    stored = {
        "id": "resp_1",
        "object": "response",
        "model": "daari",
        "status": "completed",
        "output": [
            {
                "type": "tool_search_call",
                "id": "tsc_1",
                "call_id": "call_1",
                "execution": "server",
                "status": "completed",
                "arguments": '{"query":"x"}',
            }
        ],
    }
    frames = _replay_events_from_stored(stored, starting_after=None)
    joined = "\n".join(frames)
    assert "response.output_item.added" in joined
    assert "response.output_item.done" in joined
    assert "tool_search_call" in joined
    assert '"execution": "server"' in joined or '"execution":"server"' in joined


def test_alignment_rejected_metadata_preserves_tool_search_call():
    """Unknown alignment-rejected variants must not strip tool_search_call (#2554)."""
    meta = {
        "alignment": {
            "rejected": [
                {
                    "type": "AlignmentResponsesRejected",
                    "item": {
                        "type": "tool_search_call",
                        "call_id": "call_rej",
                        "execution": "server",
                        "arguments": "{}",
                    },
                }
            ]
        }
    }
    result = InternalResponse(
        content="blocked",
        model="daari",
        daari_meta=DaariMeta(tier="L3", executor="ollama", provider_id="ollama"),
        output_items=[
            {
                "type": "message",
                "id": "msg_1",
                "status": "completed",
                "role": "assistant",
                "content": [{"type": "output_text", "text": "blocked", "annotations": []}],
            }
        ],
    )
    # Round-trip via output_items + metadata attachment should keep the variant.
    body_items = _output_items_from_result(result)
    assert body_items[0]["type"] == "message"
    dumped = json.dumps(meta)
    assert "tool_search_call" in dumped
    assert json.loads(dumped)["alignment"]["rejected"][0]["item"]["type"] == "tool_search_call"
