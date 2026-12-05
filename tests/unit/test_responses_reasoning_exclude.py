"""Honor reasoning.exclude on POST /v1/responses (#2434)."""

from __future__ import annotations

import json

import pytest
from httpx import ASGITransport, AsyncClient

from daari.gateway.internal import DaariMeta, InternalRequest, InternalResponse
from daari.gateway.responses import (
    _apply_reasoning_exclude_to_response,
    _output_items_from_result,
)
from daari.gateway.sampling import SamplingParams
from daari.router.router import AppContext
from daari.server.app import create_app


def test_responses_body_parses_reasoning_exclude():
    params = SamplingParams.from_responses_body(
        {"model": "daari", "input": "hi", "reasoning": {"effort": "high", "exclude": True}}
    )
    assert params.reasoning_exclude is True


def test_apply_reasoning_exclude_strips_summary_and_encrypted():
    body = {
        "id": "resp_1",
        "output": [
            {
                "type": "reasoning",
                "id": "rs_1",
                "summary": [{"type": "summary_text", "text": "secret"}],
                "encrypted_content": "enc-blob",
            },
            {
                "type": "message",
                "id": "msg_1",
                "role": "assistant",
                "content": [{"type": "output_text", "text": "hi", "annotations": []}],
            },
        ],
        "usage": {"input_tokens": 10, "output_tokens": 50, "total_tokens": 60},
    }
    stripped = _apply_reasoning_exclude_to_response(body, exclude=True)
    assert [item["type"] for item in stripped["output"]] == ["message"]
    assert stripped["usage"] == body["usage"]
    # Original unchanged (store keeps reasoning).
    assert body["output"][0]["type"] == "reasoning"
    kept = _apply_reasoning_exclude_to_response(body, exclude=False)
    assert kept["output"][0]["type"] == "reasoning"


def test_output_items_still_include_reasoning_when_exclude_not_applied():
    result = InternalResponse(
        content="answer",
        model="m",
        daari_meta=DaariMeta(tier="L3", executor="ollama", latency_ms=1),
        reasoning_content="chain",
        reasoning_encrypted="enc",
    )
    items = _output_items_from_result(result, include_encrypted=True)
    assert items[0]["type"] == "reasoning"
    assert items[0]["encrypted_content"] == "enc"


@pytest.mark.asyncio
async def test_nonstream_exclude_strips_reasoning_preserves_usage(settings):
    app = create_app(settings)
    app.state.ctx = AppContext.from_settings(settings)

    async def fake_route(request: InternalRequest) -> InternalResponse:
        assert request.sampling.reasoning_exclude is True
        return InternalResponse(
            content="answer",
            model="m",
            daari_meta=DaariMeta(
                tier="L3",
                executor="ollama",
                latency_ms=1,
                input_tokens=10,
                output_tokens=50,
                usage_estimated=False,
            ),
            reasoning_content="secret chain",
        )

    app.state.ctx.router.route = fake_route
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/v1/responses",
            json={
                "model": "daari",
                "input": "hi",
                "store": True,
                "reasoning": {"effort": "high", "exclude": True},
            },
        )
    assert response.status_code == 200, response.text
    payload = response.json()
    assert all(item.get("type") != "reasoning" for item in payload["output"])
    assert payload["output"][-1]["content"][0]["text"] == "answer"
    # Usage must match a non-exclude twin shape (chars/4 estimate path today).
    assert payload["usage"]["output_tokens"] >= 1
    usage_without_strip = payload["usage"]

    # Re-run without exclude to compare usage identity for same content length.
    async def fake_route_keep(request: InternalRequest) -> InternalResponse:
        return InternalResponse(
            content="answer",
            model="m",
            daari_meta=DaariMeta(
                tier="L3",
                executor="ollama",
                latency_ms=1,
                input_tokens=10,
                output_tokens=50,
                usage_estimated=False,
            ),
            reasoning_content="secret chain",
        )

    app.state.ctx.router.route = fake_route_keep
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        kept = await client.post(
            "/v1/responses",
            json={"model": "daari", "input": "hi", "reasoning": {"effort": "high"}},
        )
    assert kept.status_code == 200
    assert kept.json()["usage"] == usage_without_strip
    assert any(i.get("type") == "reasoning" for i in kept.json()["output"])


@pytest.mark.asyncio
async def test_include_encrypted_does_not_override_exclude(settings):
    """``include: [reasoning.encrypted_content]`` does not override exclude (#2434)."""
    app = create_app(settings)
    app.state.ctx = AppContext.from_settings(settings)

    async def fake_route(request: InternalRequest) -> InternalResponse:
        return InternalResponse(
            content="answer",
            model="m",
            daari_meta=DaariMeta(tier="L6", executor="openai", latency_ms=1),
            reasoning_content="secret",
            reasoning_encrypted="enc-blob",
        )

    app.state.ctx.router.route = fake_route
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/v1/responses",
            json={
                "model": "daari",
                "input": "hi",
                "include": ["reasoning.encrypted_content"],
                "reasoning": {"exclude": True},
            },
        )
    assert response.status_code == 200, response.text
    assert all(item.get("type") != "reasoning" for item in response.json()["output"])


@pytest.mark.asyncio
async def test_store_keeps_reasoning_when_exclude(settings):
    app = create_app(settings)
    app.state.ctx = AppContext.from_settings(settings)

    async def fake_route(request: InternalRequest) -> InternalResponse:
        return InternalResponse(
            content="answer",
            model="m",
            daari_meta=DaariMeta(tier="L3", executor="ollama", latency_ms=1),
            reasoning_content="keep me in store",
        )

    app.state.ctx.router.route = fake_route
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        created = await client.post(
            "/v1/responses",
            json={
                "model": "daari",
                "input": "hi",
                "store": True,
                "reasoning": {"exclude": True},
            },
        )
        assert created.status_code == 200, created.text
        response_id = created.json()["id"]
        assert all(i.get("type") != "reasoning" for i in created.json()["output"])
        stored = await client.get(f"/v1/responses/{response_id}")
    assert stored.status_code == 200, stored.text
    assert any(i.get("type") == "reasoning" for i in stored.json()["output"])
    reasoning = next(i for i in stored.json()["output"] if i["type"] == "reasoning")
    assert reasoning["summary"][0]["text"] == "keep me in store"


@pytest.mark.asyncio
async def test_stream_exclude_emits_no_reasoning_events(settings):
    app = create_app(settings)
    app.state.ctx = AppContext.from_settings(settings)

    async def fake_chunks(request: InternalRequest):
        yield (
            "data: "
            + json.dumps(
                {
                    "id": "chatcmpl-1",
                    "object": "chat.completion.chunk",
                    "choices": [
                        {
                            "index": 0,
                            "delta": {"role": "assistant", "reasoning": "leak?"},
                        }
                    ],
                }
            )
            + "\n\n"
        )
        yield (
            "data: "
            + json.dumps(
                {
                    "id": "chatcmpl-1",
                    "object": "chat.completion.chunk",
                    "choices": [{"index": 0, "delta": {"content": "hi"}}],
                }
            )
            + "\n\n"
        )
        yield (
            "data: "
            + json.dumps(
                {
                    "id": "chatcmpl-1",
                    "object": "chat.completion.chunk",
                    "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
                }
            )
            + "\n\n"
        )
        yield "data: [DONE]\n\n"

    app.state.ctx.router.stream_openai_chunks = fake_chunks
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/v1/responses",
            json={
                "model": "daari",
                "input": "hi",
                "stream": True,
                "reasoning": {"exclude": True},
            },
        )
    assert response.status_code == 200, response.text
    events = []
    for block in response.text.split("\n\n"):
        if "data: " not in block:
            continue
        data_line = next(
            (line for line in block.splitlines() if line.startswith("data: ")),
            None,
        )
        if data_line is None:
            continue
        payload = json.loads(data_line[len("data: ") :])
        events.append(payload)
        if payload.get("type") == "response.output_item.added":
            assert payload["item"].get("type") != "reasoning"
        if payload.get("type") == "response.completed":
            assert all(i.get("type") != "reasoning" for i in payload["response"]["output"])
    assert any(e.get("type") == "response.completed" for e in events)
