"""Codex compaction_trigger on chat-completions / Messages / Responses bridge (#2514)."""

from __future__ import annotations

import json

import httpx
import pytest

from daari.gateway.internal import InternalRequest, Message
from daari.gateway.sampling import SamplingParams, compaction_trigger_threshold
from daari.observability.metrics import Metrics
from daari.router.frontier import FrontierExecutor
from daari.router.router import Router


def test_sampling_parses_compaction_trigger_shapes():
    assert SamplingParams.from_openai_body({}).compaction_trigger is None
    assert SamplingParams.from_openai_body({"compaction_trigger": 8000}).compaction_trigger == 8000
    assert SamplingParams.from_openai_body({"compaction_trigger": "auto"}).compaction_trigger == "auto"
    assert SamplingParams.from_openai_body({"compaction_trigger": True}).compaction_trigger is True
    assert SamplingParams.from_openai_body(
        {"compaction_trigger": {"type": "compaction", "compact_threshold": 4096}}
    ).compaction_trigger == {"type": "compaction", "compact_threshold": 4096}
    assert SamplingParams.from_anthropic_body({"compaction_trigger": 4096}).compaction_trigger == 4096
    assert SamplingParams.from_responses_body({"compaction_trigger": 4096}).compaction_trigger == 4096


@pytest.mark.parametrize("bad", [None, False, 0, -5, "", "   ", {}, [], 3.14])
def test_sampling_ignores_benign_or_empty_compaction_trigger(bad):
    params = SamplingParams.from_openai_body({"compaction_trigger": bad})
    assert params.compaction_trigger is None
    assert "compaction_trigger" not in params.dropped_param_names()


def test_compaction_trigger_threshold_extraction():
    assert compaction_trigger_threshold(4096) == 4096
    assert compaction_trigger_threshold({"compact_threshold": 2048}) == 2048
    assert compaction_trigger_threshold({"threshold": 1024}) == 1024
    assert compaction_trigger_threshold({"tokens": 512}) == 512
    assert compaction_trigger_threshold("auto") is None
    assert compaction_trigger_threshold(True) is None
    assert compaction_trigger_threshold(None) is None


def test_compaction_trigger_dropped_locally_when_unhonored():
    params = SamplingParams.from_openai_body({"compaction_trigger": 4096})
    assert "compaction_trigger" in params.dropped_param_names()
    assert any("compaction_trigger" in note for note in params.unsupported_locally())

    default_params = SamplingParams.from_openai_body({})
    assert "compaction_trigger" not in default_params.dropped_param_names()
    assert not any("compaction_trigger" in note for note in default_params.unsupported_locally())


def test_router_apply_compaction_trigger_compacts_when_enabled():
    metrics = Metrics()
    router = Router(
        cache=None,
        semantic_cache=None,
        metrics=metrics,
        compact_to_fit_enabled=True,
        compact_to_fit_max_messages=20,
        compact_to_fit_max_tokens=0,
    )
    messages = [
        Message(role="system", content="You are helpful."),
        Message(role="user", content="a" * 200),
        Message(role="assistant", content="b" * 200),
        Message(role="user", content="c" * 200),
        Message(role="assistant", content="d" * 200),
        Message(role="user", content="latest question"),
    ]
    req = InternalRequest(
        messages=messages,
        model="daari",
        sampling=SamplingParams(compaction_trigger=120),
    )
    compacted = router._apply_compaction_trigger(req)
    assert len(compacted.messages) < len(messages)
    assert compacted.meta.compact_to_fit is not None
    assert compacted.meta.compact_to_fit["messages_before"] == len(messages)
    assert compacted.meta.compact_to_fit["messages_after"] == len(compacted.messages)
    assert metrics.compact_to_fit_applied == 1
    assert metrics.compact_to_fit_tokens_dropped > 0


def test_router_apply_compaction_trigger_noop_when_disabled():
    metrics = Metrics()
    router = Router(
        cache=None,
        semantic_cache=None,
        metrics=metrics,
        compact_to_fit_enabled=False,
    )
    messages = [
        Message(role="user", content="a" * 200),
        Message(role="assistant", content="b" * 200),
        Message(role="user", content="latest"),
    ]
    req = InternalRequest(
        messages=messages,
        model="daari",
        sampling=SamplingParams(compaction_trigger=20),
    )
    out = router._apply_compaction_trigger(req)
    assert out is req
    assert metrics.compact_to_fit_applied == 0


def test_frontier_openai_and_responses_forward_compaction_trigger():
    exe = FrontierExecutor(
        base_url="https://api.openai.com/v1",
        default_model="gpt-5",
        api_key="sk-test",
        provider="openai",
    )
    req_with = InternalRequest(
        messages=[Message(role="user", content="hello")],
        model="gpt-5",
        sampling=SamplingParams(compaction_trigger=8000),
    )
    chat_payload = exe._openai_payload(req_with, stream=False)
    assert chat_payload["compaction_trigger"] == 8000

    resp_payload = exe._openai_responses_payload(req_with, stream=False)
    assert resp_payload["compaction_trigger"] == 8000

    req_without = InternalRequest(
        messages=[Message(role="user", content="hello")],
        model="gpt-5",
        sampling=SamplingParams(),
    )
    assert "compaction_trigger" not in exe._openai_payload(req_without, stream=False)
    assert "compaction_trigger" not in exe._openai_responses_payload(req_without, stream=False)


@pytest.mark.asyncio
async def test_frontier_anthropic_omits_compaction_trigger_and_reports_dropped():
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["body"] = json.loads(request.content)
        return httpx.Response(
            200,
            json={
                "id": "msg_1",
                "type": "message",
                "role": "assistant",
                "model": "claude-sonnet-4-5",
                "content": [{"type": "text", "text": "ok"}],
                "stop_reason": "end_turn",
                "usage": {"input_tokens": 5, "output_tokens": 2},
            },
        )

    exe = FrontierExecutor(
        base_url="https://api.anthropic.com/v1",
        default_model="claude-sonnet-4-5",
        api_key="sk-ant-test",
        provider="anthropic",
        transport=httpx.MockTransport(handler),
    )
    req = InternalRequest(
        messages=[Message(role="user", content="hello")],
        model="claude-sonnet-4-5",
        sampling=SamplingParams(compaction_trigger=8000),
    )
    resp = await exe.execute(req, escalated_from="L3", local_confidence=0.2)
    assert "compaction_trigger" not in captured["body"]
    assert "compaction_trigger" in (resp.daari_meta.dropped_params or [])
