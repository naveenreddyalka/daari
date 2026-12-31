"""OpenAI ``message.refusal`` / ``delta.refusal`` passthrough (#2816)."""

from __future__ import annotations

import json

import httpx
import pytest

from daari.cache.exact import ExactCache
from daari.cache.semantic import SemanticCache
from daari.gateway.guardrails import GuardrailEngine, GuardrailRule
from daari.gateway.internal import InternalRequest, Message
from daari.gateway.openai import build_chat_completion_payload
from daari.observability.metrics import Metrics
from daari.router.frontier import FrontierExecutor
from daari.router.openai_executor import OpenAICompatExecutor
from daari.router.router import Router, _cacheable_turn
from tests.conftest import NoopEmbedder
from tests.unit.test_stream_frontier_finish_reason import (
    _collect,
    _finish_reasons,
    _relay_router,
)

PARTS = ["I can't ", "help with that."]
REFUSAL = "".join(PARTS)


def _request() -> InternalRequest:
    return InternalRequest(
        messages=[Message(role="user", content="explain quantum decoherence")], model="daari"
    )


def _transport(content=None, finish="stop", parts=PARTS, calls=None):
    def handler(request: httpx.Request) -> httpx.Response:
        if calls is not None:
            calls.append(request)
        refusal = "".join(parts) or None
        if json.loads(request.content).get("stream"):
            deltas = [{"role": "assistant", "content": "", "refusal": None}]
            if content:
                deltas.append({"content": content})
            deltas += [{"refusal": part} for part in parts]
            chunks = [{"choices": [{"delta": d, "finish_reason": None}]} for d in deltas]
            chunks.append({"choices": [{"delta": {}, "finish_reason": finish}]})
            body = "".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n"
            return httpx.Response(
                200, content=body.encode(), headers={"content-type": "text/event-stream"}
            )
        message = {"role": "assistant", "content": content, "refusal": refusal}
        return httpx.Response(
            200, json={"choices": [{"message": message, "finish_reason": finish}]}
        )

    return httpx.MockTransport(handler)


def _local(**kwargs) -> OpenAICompatExecutor:
    executor = OpenAICompatExecutor(base_url="http://local.test", default_model="m")
    executor._http = httpx.AsyncClient(
        base_url="http://local.test", transport=_transport(**kwargs)
    )
    return executor


def _frontier(**kwargs) -> FrontierExecutor:
    return FrontierExecutor(
        base_url="http://frontier.test",
        default_model="gpt-4o",
        api_key="sk-test",
        transport=_transport(**kwargs),
    )


def _router(tmp_path, executor, **kwargs) -> Router:
    return Router(
        cache=ExactCache(str(tmp_path / "l0"), enabled=True),
        semantic_cache=SemanticCache(str(tmp_path / "l1"), NoopEmbedder(), enabled=True),
        ollama=executor,
        ollama_l3=executor,
        ollama_l4=executor,
        ollama_l5=executor,
        metrics=Metrics(),
        **kwargs,
    )


def _frames(body):
    return [
        json.loads(line[6:])
        for line in body.splitlines()
        if line.startswith("data: ") and line != "data: [DONE]"
    ]


def _deltas(body, key):
    return [
        c["delta"][key]
        for f in _frames(body)
        for c in f.get("choices") or []
        if (c.get("delta") or {}).get(key)
    ]


def _anthropic(body):
    frames = _frames(body)
    text = "".join((f.get("delta") or {}).get("text") or "" for f in frames)
    stops = [f["delta"]["stop_reason"] for f in frames if f.get("type") == "message_delta"]
    assert frames[-1]["type"] == "message_stop"
    return text, stops


def _guard(mode="buffered", action="redact"):
    return GuardrailEngine(
        enabled=True,
        output_rules=[GuardrailRule(name="nope", pattern="help", action=action)],
        block_message="BLOCKED",
        stream_mode=mode,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("finish", ["stop", "content_filter"])
async def test_non_stream_refusal_carried_and_emitted(finish):
    local = await _local(finish=finish).execute(_request())
    remote = await _frontier(finish=finish).execute(
        _request(), escalated_from="L3", local_confidence=0.1
    )
    for response in (local, remote):
        assert response.refusal == REFUSAL
        assert response.content == ""
        assert response.finish_reason == finish
        payload = build_chat_completion_payload(response, prompt_chars=10, include_daari_meta=False)
        assert payload["choices"][0]["message"]["refusal"] == REFUSAL
        assert payload["choices"][0]["finish_reason"] == finish


@pytest.mark.asyncio
async def test_null_refusal_is_omitted():
    response = await _local(content="fine", parts=[]).execute(_request())
    assert response.refusal is None
    payload = build_chat_completion_payload(response, prompt_chars=10, include_daari_meta=False)
    assert "refusal" not in payload["choices"][0]["message"]


@pytest.mark.asyncio
async def test_local_stream_relays_refusal_deltas(tmp_path):
    calls = []
    router = _router(tmp_path, _local(calls=calls))
    request = _request()
    request.meta.tier_override = "L4"
    body = await _collect(router.stream_openai_chunks(request))
    assert len(calls) == 1, "a refusal is not an empty response"
    assert _deltas(body, "refusal") == PARTS
    assert _deltas(body, "role") == ["assistant"]
    assert _finish_reasons(body) == ["stop"]


@pytest.mark.asyncio
async def test_frontier_relay_keeps_refusal_deltas(tmp_path):
    router = _relay_router(tmp_path, _frontier())
    body = await _collect(router.stream_openai_chunks(_request()))
    assert _deltas(body, "refusal") == PARTS
    assert _finish_reasons(body) == ["stop"]


@pytest.mark.asyncio
async def test_buffered_frontier_escalation_emits_refusal(tmp_path):
    frontier = _frontier()
    frontier.stream = None
    router = _relay_router(tmp_path, frontier)
    body = await _collect(router.stream_openai_chunks(_request()))
    assert _deltas(body, "refusal") == [REFUSAL]
    assert not _deltas(body, "content")
    assert _finish_reasons(body) == ["stop"]


@pytest.mark.asyncio
async def test_web_search_stream_emits_refusal(tmp_path):
    router = _relay_router(tmp_path, _frontier())
    request = _request()
    request.sampling.web_search_options = {"search_context_size": "low"}
    body = await _collect(router.stream_openai_chunks(request))
    assert _deltas(body, "refusal") == [REFUSAL]


@pytest.mark.asyncio
@pytest.mark.parametrize("content", [None, "a long enough answer to be cached normally"])
async def test_refusal_turn_is_not_cached(tmp_path, monkeypatch, content):
    router = _router(tmp_path, _local(content=content), confidence_threshold=0.0)
    puts = []
    monkeypatch.setattr(router.cache, "put", lambda *a, **k: puts.append(a))

    async def l1_put(*a, **k):
        puts.append(a)

    monkeypatch.setattr(router.semantic_cache, "put", l1_put)
    response = await router.route(_request())
    assert response.refusal == REFUSAL
    assert not _cacheable_turn(response)
    await _collect(router.stream_openai_chunks(_request()))
    await _collect(router.stream_anthropic_events(_request()))
    assert puts == []


@pytest.mark.asyncio
async def test_anthropic_stream_maps_local_refusal(tmp_path):
    router = _router(tmp_path, _local())
    body = await _collect(router.stream_anthropic_events(_request()))
    assert _anthropic(body) == (REFUSAL, ["refusal"])


@pytest.mark.asyncio
async def test_anthropic_stream_maps_frontier_refusal(tmp_path):
    router = _relay_router(tmp_path, _frontier())
    body = await _collect(router.stream_anthropic_events(_request()))
    assert _anthropic(body) == (REFUSAL, ["refusal"])


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["buffered", "incremental"])
@pytest.mark.parametrize("content", [None, "some preamble text here"])
async def test_output_guardrails_cover_refusal_text(tmp_path, mode, content):
    router = _router(tmp_path, _local(content=content), guardrails=_guard(mode))
    response = await router.route(_request())
    assert response.refusal == "I can't <redacted> with that."
    body = await _collect(router.stream_openai_chunks(_request()))
    assert "".join(_deltas(body, "refusal")) == "I can't <redacted> with that."
    if content:
        assert "".join(_deltas(body, "content")) == content
    relay = _relay_router(tmp_path / "r", _frontier(), guardrails=_guard(mode))
    body = await _collect(relay.stream_openai_chunks(_request()))
    assert "".join(_deltas(body, "refusal")) == "I can't <redacted> with that."
