"""Local-engine prompt-cache tokens and non-stream usage emission (#2839)."""

from __future__ import annotations

import httpx
import pytest
from httpx import ASGITransport, AsyncClient

from daari.gateway.internal import DaariMeta, InternalRequest, InternalResponse, Message
from daari.gateway.openai import build_chat_completion_payload
from daari.router.openai_executor import OpenAICompatExecutor
from daari.router.router import AppContext, OllamaExecutor
from daari.server.app import create_app
from tests.conftest import mock_all_ollama_executors


def _request() -> InternalRequest:
    return InternalRequest(messages=[Message(role="user", content="hello")], model="daari")


def test_ollama_cached_tokens_reads_prompt_eval_cached_count():
    from daari.observability.tokens import ollama_cached_tokens

    assert ollama_cached_tokens({"prompt_eval_cached_count": 17}) == 17
    assert ollama_cached_tokens({}) is None


def test_openai_cached_tokens_reads_prompt_tokens_details():
    from daari.observability.tokens import openai_cached_tokens

    assert (
        openai_cached_tokens({"usage": {"prompt_tokens_details": {"cached_tokens": 9}}}) == 9
    )
    assert openai_cached_tokens({"usage": {"prompt_tokens": 9}}) is None


@pytest.mark.asyncio
async def test_ollama_execute_sets_cached_tokens(monkeypatch):
    captured = {
        "message": {"content": "hi there"},
        "prompt_eval_count": 41,
        "eval_count": 7,
        "prompt_eval_cached_count": 17,
    }

    class _Response:
        status_code = 200

        def json(self):
            return captured

    class _Client:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def post(self, *args, **kwargs):
            return _Response()

    monkeypatch.setattr("daari.router.router.httpx.AsyncClient", lambda **kw: _Client())
    executor = OllamaExecutor(base_url="http://test", default_model="llama3.2:3b")
    response = await executor.execute(_request())
    assert response.daari_meta.cached_tokens == 17


@pytest.mark.asyncio
async def test_openai_compat_execute_sets_cached_tokens():
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"role": "assistant", "content": "ok"}, "finish_reason": "stop"}],
                "usage": {
                    "prompt_tokens": 20,
                    "completion_tokens": 3,
                    "prompt_tokens_details": {"cached_tokens": 11},
                },
            },
        )

    executor = OpenAICompatExecutor(
        base_url="http://local.test/v1",
        default_model="local",
        tier="L3",
    )
    executor._http = httpx.AsyncClient(
        transport=httpx.MockTransport(handler), base_url="http://local.test/v1"
    )
    response = await executor.execute(_request())
    assert response.daari_meta.cached_tokens == 11


def test_nonstream_chat_usage_emits_cached_tokens():
    unknown = InternalResponse(
        content="hi", model="m", daari_meta=DaariMeta(tier="L3", executor="ollama")
    )
    payload = build_chat_completion_payload(unknown, prompt_chars=8, include_daari_meta=False)
    assert payload["usage"]["prompt_tokens_details"] == {"cached_tokens": 0}

    local = InternalResponse(
        content="hi",
        model="m",
        daari_meta=DaariMeta(
            tier="L3", executor="ollama", input_tokens=20, output_tokens=2, cached_tokens=11
        ),
    )
    payload = build_chat_completion_payload(local, prompt_chars=8, include_daari_meta=False)
    assert payload["usage"]["prompt_tokens_details"]["cached_tokens"] == 11

    cached = InternalResponse(
        content="hi",
        model="m",
        daari_meta=DaariMeta(
            tier="L0", executor="cache", cache_hit=True, input_tokens=20, output_tokens=2
        ),
    )
    payload = build_chat_completion_payload(cached, prompt_chars=8, include_daari_meta=False)
    assert payload["usage"]["prompt_tokens_details"]["cached_tokens"] == 20


@pytest.mark.asyncio
async def test_nonstream_messages_emits_cache_read_when_known(settings, monkeypatch):
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    app = create_app(settings)
    app.state.ctx = AppContext.from_settings(settings)

    async def fake_execute(request: InternalRequest) -> InternalResponse:
        return InternalResponse(
            content="cached prefix answer long enough",
            model="llama3.2:3b",
            daari_meta=DaariMeta(
                tier="L3",
                executor="ollama",
                provider_id="ollama",
                latency_ms=1,
                input_tokens=30,
                output_tokens=4,
                cached_tokens=12,
            ),
        )

    mock_all_ollama_executors(monkeypatch, app.state.ctx.router, fake_execute)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        known = await client.post(
            "/v1/messages",
            json={
                "model": "daari",
                "max_tokens": 32,
                "messages": [{"role": "user", "content": "hello cache"}],
            },
        )

    assert known.status_code == 200, known.text
    assert known.json()["usage"]["cache_read_input_tokens"] == 12

    async def cold_execute(request: InternalRequest) -> InternalResponse:
        return InternalResponse(
            content="cold generate answer long enough",
            model="llama3.2:3b",
            daari_meta=DaariMeta(
                tier="L3", executor="ollama", provider_id="ollama", latency_ms=1
            ),
        )

    mock_all_ollama_executors(monkeypatch, app.state.ctx.router, cold_execute)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        cold = await client.post(
            "/v1/messages",
            json={
                "model": "daari",
                "max_tokens": 32,
                "messages": [{"role": "user", "content": "hello cold"}],
            },
        )
    assert cold.status_code == 200, cold.text
    assert "cache_read_input_tokens" not in cold.json()["usage"]
