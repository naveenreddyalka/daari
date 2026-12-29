"""Messages context_management, compaction, and fallbacks passthrough (#2803)."""

from __future__ import annotations

import httpx
import pytest

from daari.gateway.anthropic import AnthropicRequest
from daari.gateway.internal import DaariMeta, InternalRequest, InternalResponse, Message, RequestMeta
from daari.router.anthropic_messages import anthropic_passthrough_fields, to_anthropic_payload
from daari.router.frontier import FrontierExecutor
from daari.router.router import _cacheable_turn

FIELDS = {
    "context_management": {"edits": [{"type": "clear_tool_uses_20250919"}]},
    "compaction": {"type": "enabled"},
    "fallbacks": [{"model": "claude-sonnet-4-0"}],
}
COMPACTION = {"type": "compaction", "content": "summary of the session"}


def _request(**meta) -> InternalRequest:
    return InternalRequest(
        model="daari", messages=[Message(role="user", content="hi")], meta=RequestMeta(**meta)
    )


@pytest.mark.parametrize("name", sorted(FIELDS))
def test_field_is_accepted_and_forwarded_verbatim(name):
    body = AnthropicRequest.model_validate(
        {"model": "daari", "messages": [{"role": "user", "content": "hi"}], name: FIELDS[name]}
    )
    fields = anthropic_passthrough_fields(body)
    assert fields == {name: FIELDS[name]}
    payload = to_anthropic_payload(
        _request(anthropic_passthrough=fields), model="claude-sonnet-4-0"
    )
    assert payload[name] == FIELDS[name]


def test_absent_fields_are_not_emitted():
    payload = to_anthropic_payload(_request(), model="claude-sonnet-4-0")
    assert not set(FIELDS) & set(payload)


@pytest.mark.asyncio
async def test_frontier_keeps_compaction_and_context_management():
    managed = {"applied_edits": [{"type": "clear_tool_uses_20250919"}]}
    iterations = [{"type": "compaction", "input_tokens": 10, "output_tokens": 2}]

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "content": [COMPACTION, {"type": "text", "text": "done"}],
                "stop_reason": "end_turn",
                "context_management": managed,
                "usage": {"input_tokens": 5, "output_tokens": 2, "iterations": iterations},
            },
        )

    executor = FrontierExecutor(
        base_url="https://api.anthropic.com",
        default_model="claude-sonnet-4-0",
        api_key="sk-ant-test",
        provider="anthropic",
        transport=httpx.MockTransport(handler),
    )
    response = await executor.execute(_request(), escalated_from="L3", local_confidence=0.1)
    assert response.anthropic_content[0] == COMPACTION
    assert response.anthropic_context_management == managed
    assert response.anthropic_usage_iterations == iterations


def test_compaction_turn_is_not_cacheable():
    response = InternalResponse(
        content="done",
        model="m",
        daari_meta=DaariMeta(tier="L3", executor="ollama"),
        anthropic_content=[COMPACTION],
    )
    assert _cacheable_turn(response) is False
