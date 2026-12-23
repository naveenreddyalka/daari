"""Hermetic gateway fence for the 2026-11-16/17 overnight wave (#2334).

Pins opt-in ``failover_on_http_5xx`` for 501/522, the Fable/Mythos 5.2
advisor gate, and honest Anthropic ``stop_reason`` round-trips on chat and
``/v1/messages``. Same convention as other non-@integration modules under
``tests/integration/``.
"""

from __future__ import annotations

import httpx
import pytest
from httpx import ASGITransport, AsyncClient

from daari.gateway.internal import DaariMeta, InternalRequest, InternalResponse
from daari.router.anthropic_messages import ADVISOR_TOOL_TYPE
from daari.router.frontier import FrontierExecutor
from daari.router.frontier_pool import FrontierPool, ProviderSlot
from daari.router.retry import RetryPolicy
from daari.router.router import AppContext
from daari.server.app import create_app
from tests.conftest import META_HEADERS, mock_all_ollama_executors

CHAT = {
    "model": "daari",
    "messages": [{"role": "user", "content": "hard question"}],
}
ADVISOR_ERROR = (
    "advisor model {advisor} is not compatible with executor {executor}; "
    "set the advisor tool model to claude-fable-5-2 or claude-mythos-5-2"
)


def _app(settings):
    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)
    return application


async def _short_local(_request: InternalRequest) -> InternalResponse:
    return InternalResponse(
        content="no",
        model="llama3.2:3b",
        daari_meta=DaariMeta(
            tier="L3",
            executor="ollama",
            latency_ms=1,
            confidence=0.1,
        ),
    )


def _zero_retry(*, failover_on_http_5xx: bool = False) -> RetryPolicy:
    return RetryPolicy(
        attempts=2,
        base_delay=0.0,
        max_delay=0.0,
        jitter=0.0,
        failover_on_http_5xx=failover_on_http_5xx,
    )


def _openai_ok() -> dict:
    return {
        "choices": [
            {"message": {"content": "Recovered frontier answer with enough detail."}}
        ],
        "usage": {"prompt_tokens": 4, "completion_tokens": 6},
    }


def _anthropic_ok(*, stop_reason: str = "end_turn", text: str = "ok") -> dict:
    return {
        "content": [{"type": "text", "text": text}],
        "stop_reason": stop_reason,
        "usage": {"input_tokens": 8, "output_tokens": 6},
    }


def _enable_l6(settings):
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    settings.frontier.enabled = True
    settings.frontier.confidence_threshold = 0.99


@pytest.mark.asyncio
@pytest.mark.parametrize("code", [501, 522])
async def test_dial_on_fails_over_501_or_522(settings, monkeypatch, code):
    """#2222: dial on retries 501/522 and serves the later success."""
    _enable_l6(settings)
    settings.upstream.retry.failover_on_http_5xx = True
    application = _app(settings)
    hits = {"n": 0}

    def handler(_request: httpx.Request) -> httpx.Response:
        hits["n"] += 1
        if hits["n"] == 1:
            return httpx.Response(code, json={"error": {"message": "unavailable"}})
        return httpx.Response(200, json=_openai_ok())

    executor = FrontierExecutor(
        base_url="https://api.openai.com/v1",
        default_model="gpt-4o-mini",
        api_key="sk-test",
        provider="openai",
        transport=httpx.MockTransport(handler),
        retry=_zero_retry(failover_on_http_5xx=True),
    )
    application.state.ctx.router.frontier = FrontierPool.from_single(executor)
    application.state.ctx.router.frontier_enabled = True
    mock_all_ollama_executors(monkeypatch, application.state.ctx.router, _short_local)

    async with AsyncClient(
        transport=ASGITransport(app=application), base_url="http://test"
    ) as client:
        response = await client.post(
            "/v1/chat/completions",
            json=CHAT,
            headers={**META_HEADERS, "X-Daari-No-Cache": "true"},
        )
    assert response.status_code == 200, response.text
    assert response.json()["daari_meta"]["tier"] == "L6"
    assert hits["n"] == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("code", [501, 522])
async def test_dial_off_does_not_retry_501_or_522(settings, monkeypatch, code):
    """#2222: dial off leaves 501/522 unretried; chat keeps the local L3 answer."""
    _enable_l6(settings)
    settings.upstream.retry.failover_on_http_5xx = False
    application = _app(settings)
    hits = {"n": 0}

    def handler(_request: httpx.Request) -> httpx.Response:
        hits["n"] += 1
        return httpx.Response(code, json={"error": {"message": "unavailable"}})

    executor = FrontierExecutor(
        base_url="https://api.openai.com/v1",
        default_model="gpt-4o-mini",
        api_key="sk-test",
        provider="openai",
        transport=httpx.MockTransport(handler),
        retry=_zero_retry(failover_on_http_5xx=False),
    )
    application.state.ctx.router.frontier = FrontierPool.from_single(executor)
    application.state.ctx.router.frontier_enabled = True
    mock_all_ollama_executors(monkeypatch, application.state.ctx.router, _short_local)

    async with AsyncClient(
        transport=ASGITransport(app=application), base_url="http://test"
    ) as client:
        response = await client.post(
            "/v1/chat/completions",
            json=CHAT,
            headers={**META_HEADERS, "X-Daari-No-Cache": "true"},
        )
    assert hits["n"] == 1
    assert response.status_code == 200, response.text
    assert response.json()["daari_meta"]["tier"] == "L3"


def _wire_fable_52(application, monkeypatch, handler):
    executor = FrontierExecutor(
        base_url="https://api.anthropic.com/v1",
        default_model="claude-fable-5-2",
        api_key="sk-ant-test",
        provider="anthropic",
        transport=httpx.MockTransport(handler),
        retry=_zero_retry(),
    )
    application.state.ctx.router.frontier = FrontierPool(
        slots=[ProviderSlot(id="anthropic", executor=executor, keys=["sk-ant-test"])],
        base_url=executor.base_url,
        default_model=executor.default_model,
        api_key=executor.api_key,
        provider="anthropic",
    )
    application.state.ctx.router.frontier_enabled = True
    mock_all_ollama_executors(monkeypatch, application.state.ctx.router, _short_local)


def _advisor_body(advisor_model: str) -> dict:
    return {
        "model": "daari",
        "max_tokens": 32,
        "messages": [{"role": "user", "content": "plan"}],
        "tools": [
            {
                "type": ADVISOR_TOOL_TYPE,
                "name": "advisor",
                "model": advisor_model,
            }
        ],
    }


@pytest.mark.asyncio
async def test_non_52_advisor_rejected_with_shipped_error_copy(settings, monkeypatch):
    """#2223: Fable 5.2 + weaker advisor is HTTP 400 with the shipped copy."""
    _enable_l6(settings)
    application = _app(settings)
    hits = {"n": 0}

    def handler(_request: httpx.Request) -> httpx.Response:
        hits["n"] += 1
        return httpx.Response(200, json=_anthropic_ok(text="should not be reached"))

    _wire_fable_52(application, monkeypatch, handler)

    async with AsyncClient(
        transport=ASGITransport(app=application), base_url="http://test"
    ) as client:
        response = await client.post(
            "/v1/messages",
            json=_advisor_body("claude-opus-5-5"),
            headers={**META_HEADERS, "X-Daari-No-Cache": "true"},
        )
    assert response.status_code == 400, response.text
    assert hits["n"] == 0
    detail = str(response.json().get("detail") or response.text)
    assert ADVISOR_ERROR.format(
        advisor="claude-opus-5-5", executor="claude-fable-5-2"
    ) in detail


@pytest.mark.asyncio
async def test_52_compatible_advisor_passes_to_l6(settings, monkeypatch):
    """#2223: Fable 5.2 + 5.2 advisor reaches L6."""
    _enable_l6(settings)
    application = _app(settings)
    hits = {"n": 0}

    def handler(_request: httpx.Request) -> httpx.Response:
        hits["n"] += 1
        return httpx.Response(
            200, json=_anthropic_ok(text="Advisor-compatible frontier answer.")
        )

    _wire_fable_52(application, monkeypatch, handler)

    async with AsyncClient(
        transport=ASGITransport(app=application), base_url="http://test"
    ) as client:
        response = await client.post(
            "/v1/messages",
            json=_advisor_body("claude-fable-5-2"),
            headers={**META_HEADERS, "X-Daari-No-Cache": "true"},
        )
    assert response.status_code == 200, response.text
    assert hits["n"] == 1
    assert response.json()["daari_meta"]["tier"] == "L6"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("upstream_stop", "chat_finish", "messages_stop"),
    [
        ("max_tokens", "length", "max_tokens"),
        ("pause_turn", "pause_turn", "pause_turn"),
        ("refusal", "refusal", "refusal"),
    ],
)
async def test_anthropic_stop_reason_round_trips_on_chat_and_messages(
    settings, monkeypatch, upstream_stop, chat_finish, messages_stop
):
    """#2232: Anthropic stop_reason maps honestly on chat and /v1/messages."""
    _enable_l6(settings)
    application = _app(settings)

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json=_anthropic_ok(
                stop_reason=upstream_stop,
                text="Partial or refused frontier answer with enough detail.",
            ),
        )

    executor = FrontierExecutor(
        base_url="https://api.anthropic.com/v1",
        default_model="claude-sonnet-5-5",
        api_key="sk-ant-test",
        provider="anthropic",
        transport=httpx.MockTransport(handler),
        retry=_zero_retry(),
    )
    application.state.ctx.router.frontier = FrontierPool.from_single(executor)
    application.state.ctx.router.frontier_enabled = True
    mock_all_ollama_executors(monkeypatch, application.state.ctx.router, _short_local)

    headers = {**META_HEADERS, "X-Daari-No-Cache": "true"}
    async with AsyncClient(
        transport=ASGITransport(app=application), base_url="http://test"
    ) as client:
        chat = await client.post("/v1/chat/completions", json=CHAT, headers=headers)
        messages = await client.post(
            "/v1/messages",
            json={
                "model": "daari",
                "max_tokens": 32,
                "messages": [{"role": "user", "content": "hard question"}],
            },
            headers=headers,
        )
    assert chat.status_code == 200, chat.text
    assert chat.json()["daari_meta"]["tier"] == "L6"
    assert chat.json()["choices"][0]["finish_reason"] == chat_finish
    assert messages.status_code == 200, messages.text
    assert messages.json()["stop_reason"] == messages_stop
