"""Honor OpenRouter context_management on /v1/responses (#2464)."""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient

from daari.gateway.internal import DaariMeta, InternalRequest, InternalResponse, Message
from daari.gateway.responses import ResponsesRequest
from daari.gateway.sampling import SamplingParams
from daari.router.frontier import FrontierExecutor
from daari.router.router import AppContext
from daari.server.app import create_app


def _app(settings):
    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)
    return application


def _mock_route(app, *, tier="L3", executor="ollama", content="ok"):
    async def fake_route(request: InternalRequest) -> InternalResponse:
        fake_route.last_request = request
        meta = DaariMeta(tier=tier, executor=executor, latency_ms=1)
        if request.meta.compact_to_fit:
            meta.compact_to_fit = dict(request.meta.compact_to_fit)
        if request.meta.context_management_warning:
            meta.warning = request.meta.context_management_warning
        return InternalResponse(content=content, model="m", daari_meta=meta)

    app.state.ctx.router.route = fake_route
    return fake_route


def test_responses_request_parses_context_management():
    body = ResponsesRequest.model_validate(
        {
            "model": "daari",
            "input": "hi",
            "context_management": [{"type": "compaction", "compact_threshold": 40}],
        }
    )
    assert body.context_management == [
        {"type": "compaction", "compact_threshold": 40}
    ]
    params = SamplingParams.from_responses_body(body.model_dump())
    assert params.context_management == body.context_management


def test_context_management_absent_by_default():
    body = ResponsesRequest.model_validate({"model": "daari", "input": "hi"})
    assert body.context_management is None
    params = SamplingParams.from_responses_body(body.model_dump())
    assert params.context_management is None


def test_openai_responses_payload_forwards_context_management():
    request = InternalRequest(
        messages=[Message(role="user", content="continue")],
        model="gpt-5.4",
        sampling=SamplingParams(
            context_management=[{"type": "compaction", "compact_threshold": 200000}],
            max_tokens=32,
        ),
    )
    executor = FrontierExecutor(
        api_key="sk-test",
        base_url="https://openrouter.ai/api/v1",
        default_model="openai/gpt-5-mini",
        provider="openrouter",
    )
    payload = executor._openai_responses_payload(request, stream=False)
    assert payload["context_management"] == [
        {"type": "compaction", "compact_threshold": 200000}
    ]


@pytest.mark.asyncio
async def test_local_compaction_engages_compact_to_fit(settings):
    app = _app(settings)
    # Keep global compact_to_fit off so only the per-request override fires.
    app.state.ctx.router.compact_to_fit_enabled = False
    fake = _mock_route(app)
    turns = [{"role": "user", "content": f"turn-{i} " + ("y" * 80)} for i in range(8)]
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/v1/responses",
            json={
                "model": "daari",
                "input": turns,
                "context_management": [{"type": "compaction", "compact_threshold": 40}],
            },
            headers={"X-Daari-Meta": "true"},
        )
    assert response.status_code == 200, response.text
    body = response.json()
    compact = body["daari_meta"]["compact_to_fit"]
    assert compact["messages_after"] < compact["messages_before"]
    assert len(fake.last_request.messages) == compact["messages_after"]


@pytest.mark.asyncio
async def test_unknown_context_management_warns_locally_without_500(settings):
    app = _app(settings)
    fake = _mock_route(app)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/v1/responses",
            json={
                "model": "daari",
                "input": "short",
                "context_management": [{"type": "future_trim", "limit": 1}],
            },
            headers={"X-Daari-Meta": "true"},
        )
    assert response.status_code == 200, response.text
    warning = response.json()["daari_meta"].get("warning") or ""
    assert "context_management" in warning
    assert "future_trim" in warning
    assert fake.last_request.sampling.context_management == [
        {"type": "future_trim", "limit": 1}
    ]


def test_unknown_shape_still_forwards_on_l6():
    request = InternalRequest(
        messages=[Message(role="user", content="hi")],
        model="gpt-5.4",
        sampling=SamplingParams(
            context_management=[{"type": "future_trim", "limit": 1}],
        ),
    )
    executor = FrontierExecutor(
        api_key="sk-test",
        base_url="https://openrouter.ai/api/v1",
        default_model="openai/gpt-5-mini",
        provider="openrouter",
    )
    payload = executor._openai_responses_payload(request, stream=False)
    assert payload["context_management"] == [{"type": "future_trim", "limit": 1}]
