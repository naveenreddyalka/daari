"""Hermetic gateway fence for the 2026-11-18/19 overnight wave (#2371).

Pins per-model daily rpd/tpd virtual-model skip-and-walk, and frontier
streams that abort or omit ``finish_reason`` failing visibly. Same
convention as other non-@integration modules under ``tests/integration/``.
"""

from __future__ import annotations

import json

import pytest
from httpx import ASGITransport, AsyncClient

from daari.config.settings import ModelRateLimitSettings
from daari.gateway.internal import DaariMeta, InternalRequest, InternalResponse
from daari.router.router import AppContext
from daari.router.frontier import FrontierExecutor
from daari.server.app import create_app
from tests.conftest import META_HEADERS, mock_all_ollama_executors

FRONTIER_STUB = "openai/gpt-4o-mini"
CHAT = {
    "model": "chat-default",
    "messages": [{"role": "user", "content": "failover please"}],
}


def _app(settings):
    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)
    application.state.ctx.rate_limiter = application.state.rate_limiter
    application.state.ctx.router.rate_limiter = application.state.rate_limiter
    return application


async def _fake_local(_request: InternalRequest) -> InternalResponse:
    return InternalResponse(
        content="from-l3 with enough length for a complete answer",
        model="llama3.2:3b",
        daari_meta=DaariMeta(
            tier="L3",
            executor="ollama",
            provider_id="ollama:l3",
            latency_ms=1,
        ),
    )


def _stream_finish_and_errors(body: str) -> tuple[list[str], list[dict]]:
    finish_reasons: list[str] = []
    errors: list[dict] = []
    for line in body.splitlines():
        if not line.startswith("data: ") or line == "data: [DONE]":
            continue
        payload = json.loads(line[len("data: ") :])
        if "error" in payload:
            err = payload["error"]
            errors.append(err if isinstance(err, dict) else {"type": str(err), "raw": payload})
        for choice in payload.get("choices") or []:
            if choice.get("finish_reason"):
                finish_reasons.append(choice["finish_reason"])
    return finish_reasons, errors


def _enable_virtual_daily(settings, *, rpd: int = 0, tpd: int = 0) -> None:
    settings.routing.virtual_models = {"chat-default": [FRONTIER_STUB, "L3"]}
    settings.frontier.enabled = True
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    settings.rate_limit.models = {
        FRONTIER_STUB: ModelRateLimitSettings(rpd=rpd, tpd=tpd),
    }


@pytest.mark.asyncio
async def test_exhausted_model_rpd_skips_and_walks_virtual_model(settings, monkeypatch):
    """#2240: exhausted per-model rpd skips the candidate; limiter metadata stays honest."""
    monkeypatch.setattr("daari.auth.rate_limit._wall_time", lambda: 1_700_000_000.0)
    _enable_virtual_daily(settings, rpd=1)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    app = _app(settings)

    limiter = app.state.rate_limiter
    assert limiter.check(key_id="master", model=FRONTIER_STUB, tokens=1).allowed
    assert limiter.model_daily_exhausted(key_id="master", model=FRONTIER_STUB, tokens=1)

    frontier_calls: list[int] = []

    async def fake_frontier(*_args, **_kwargs):
        frontier_calls.append(1)
        raise AssertionError("exhausted frontier candidate must be skipped")

    monkeypatch.setattr(app.state.ctx.router.frontier, "execute", fake_frontier)
    mock_all_ollama_executors(monkeypatch, app.state.ctx.router, _fake_local)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/v1/chat/completions",
            json=CHAT,
            headers={**META_HEADERS, "Authorization": "Bearer master"},
        )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["daari_meta"]["virtual_candidate"] == "L3"
    assert body["daari_meta"]["tier"] == "L3"
    assert frontier_calls == []
    assert app.state.ctx.metrics.virtual_model_daily_quota_skip >= 1
    assert app.state.ctx.metrics.rejects.get("rate_limit_rpd", 0) == 0
    assert body["daari_meta"]["virtual_model"] == "chat-default"


@pytest.mark.asyncio
async def test_exhausted_model_tpd_skips_and_walks_virtual_model(settings, monkeypatch):
    """#2240: exhausted per-model tpd skips the candidate and continues the walk."""
    monkeypatch.setattr("daari.auth.rate_limit._wall_time", lambda: 1_700_000_000.0)
    _enable_virtual_daily(settings, tpd=10)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    app = _app(settings)

    limiter = app.state.rate_limiter
    assert limiter.check(key_id="master", model=FRONTIER_STUB, tokens=10).allowed
    assert limiter.model_daily_exhausted(key_id="master", model=FRONTIER_STUB, tokens=1)

    frontier_calls: list[int] = []

    async def fake_frontier(*_args, **_kwargs):
        frontier_calls.append(1)
        raise AssertionError("tpd-exhausted frontier candidate must be skipped")

    monkeypatch.setattr(app.state.ctx.router.frontier, "execute", fake_frontier)
    mock_all_ollama_executors(monkeypatch, app.state.ctx.router, _fake_local)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/v1/chat/completions",
            json=CHAT,
            headers={**META_HEADERS, "Authorization": "Bearer master"},
        )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["daari_meta"]["virtual_candidate"] == "L3"
    assert body["daari_meta"]["tier"] == "L3"
    assert frontier_calls == []
    assert app.state.ctx.metrics.virtual_model_daily_quota_skip >= 1
    assert app.state.ctx.metrics.rejects.get("rate_limit_tpd", 0) == 0
    assert body["daari_meta"]["virtual_model"] == "chat-default"


def _openai_sse(*, finish_reason: str | None) -> bytes:
    lines = [
        'data: {"choices":[{"delta":{"content":"partial frontier text"},'
        '"finish_reason":null}]}',
    ]
    if finish_reason is not None:
        lines.append(
            'data: {"choices":[{"delta":{},"finish_reason":"'
            + finish_reason
            + '"}]}'
        )
    lines.append("data: [DONE]")
    return ("\n".join(lines) + "\n").encode()


def _wire_frontier_stream(settings, monkeypatch, *, finish_reason: str | None):
    import httpx

    settings.frontier.enabled = True
    settings.frontier.confidence_threshold = 0.99
    settings.frontier.model = "gpt-4o-mini"
    settings.frontier.provider = "openai"
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    settings.server.sse_keepalive_seconds = 0
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    app = _app(settings)

    sse_body = _openai_sse(finish_reason=finish_reason)

    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        if payload.get("stream"):
            return httpx.Response(
                200,
                content=sse_body,
                headers={"content-type": "text/event-stream"},
            )
        return httpx.Response(
            200,
            json={
                "id": "chatcmpl-1",
                "choices": [
                    {
                        "message": {"role": "assistant", "content": "partial frontier text"},
                        "finish_reason": finish_reason or "stop",
                    }
                ],
            },
        )

    app.state.ctx.router.frontier = FrontierExecutor(
        base_url="https://api.openai.com/v1",
        default_model="gpt-4o-mini",
        api_key="sk-test",
        provider="openai",
        transport=httpx.MockTransport(handler),
    )
    app.state.ctx.router.frontier_enabled = True

    async def short_local(_request: InternalRequest, **_kwargs) -> InternalResponse:
        return InternalResponse(
            content="no",
            model="llama3.2:3b",
            daari_meta=DaariMeta(
                tier="L3",
                executor="ollama",
                provider_id="ollama",
                latency_ms=1,
                confidence=0.1,
            ),
        )

    async def short_stream(_request: InternalRequest, **_kwargs):
        yield {"message": {"content": "no"}}
        yield {"done": True, "done_reason": "stop"}

    mock_all_ollama_executors(monkeypatch, app.state.ctx.router, short_local)
    for attr in ("ollama", "ollama_l3", "ollama_l4", "ollama_l5"):
        executor = getattr(app.state.ctx.router, attr, None)
        if executor is not None:
            monkeypatch.setattr(executor, "stream", short_stream)
    return app


@pytest.mark.asyncio
@pytest.mark.parametrize("finish_reason", ["abort", None])
async def test_frontier_abort_or_missing_finish_is_stream_incomplete(
    settings, monkeypatch, finish_reason: str | None
):
    """#2241: frontier abort / missing finish_reason must not look like a clean stop."""
    app = _wire_frontier_stream(settings, monkeypatch, finish_reason=finish_reason)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/v1/chat/completions",
            json={
                "model": "daari",
                "messages": [{"role": "user", "content": "hard question"}],
                "stream": True,
            },
            headers={"X-Daari-No-Cache": "true"},
        )

    assert response.status_code == 200, response.text
    finish_reasons, errors = _stream_finish_and_errors(response.text)
    assert errors, f"expected stream_incomplete, got: {response.text}"
    assert errors[-1].get("type") == "stream_incomplete"
    assert "stop" not in finish_reasons
    assert "partial frontier text" in response.text
