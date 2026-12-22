"""Hermetic gateway fence for the 2026-11-14/15 overnight wave (#2300).

Pins Fable/Mythos 5.2 thinking strip on model-switch failover, the
``computer_toolset_20260801`` gate (Bedrock exception), PATCH hot-apply of
``routing.baggage_to_tags``, and OpenAI encrypted-reasoning round-trip on
``/v1/messages`` stream and non-stream. Same convention as other
non-@integration modules under ``tests/integration/``.
"""

from __future__ import annotations

import json

import httpx
import pytest
import yaml
from httpx import ASGITransport, AsyncClient

from daari.gateway.internal import DaariMeta, InternalRequest, InternalResponse
from daari.router.frontier import FrontierExecutor
from daari.router.frontier_pool import FrontierPool, ProviderSlot
from daari.router.openai_encrypted_reasoning import unpack_encrypted_reasoning
from daari.router.retry import RetryPolicy
from daari.router.router import AppContext
from daari.server.app import create_app
from tests.conftest import META_HEADERS, MOCK_MODEL_CONTENT, mock_all_ollama_executors

FABLE_52 = "claude-fable-5-2"
OPUS_55 = "claude-opus-5-5"
THINKING_BLOCK = {
    "type": "thinking",
    "thinking": "52 chain",
    "signature": "sig_52",
}
REDACTED_BLOCK = {"type": "redacted_thinking", "data": "opaque_52"}
LEGACY_COMPUTER = {
    "type": "computer_20251124",
    "name": "computer",
    "display_width_px": 800,
}


def _app(settings):
    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)
    return application


def _zero_retry() -> RetryPolicy:
    return RetryPolicy(attempts=1, base_delay=0.0, max_delay=0.0, jitter=0.0)


async def _short_local(_request: InternalRequest) -> InternalResponse:
    return InternalResponse(
        content="no",
        model="llama3.2:3b",
        daari_meta=DaariMeta(tier="L3", executor="ollama", latency_ms=1, confidence=0.1),
    )


def _anthropic_ok(model: str) -> dict:
    return {
        "id": "msg_1",
        "type": "message",
        "role": "assistant",
        "model": model,
        "content": [
            {"type": "text", "text": "Anthropic frontier answer with enough detail."}
        ],
        "stop_reason": "end_turn",
        "usage": {"input_tokens": 10, "output_tokens": 8},
    }


def _thinking_types(payload: dict) -> list[str]:
    found: list[str] = []
    for message in payload.get("messages") or []:
        content = message.get("content")
        if not isinstance(content, list):
            continue
        for block in content:
            if isinstance(block, dict) and block.get("type") in {
                "thinking",
                "redacted_thinking",
            }:
                found.append(block["type"])
    return found


@pytest.mark.asyncio
async def test_52_to_opus_failover_strips_thinking_blocks(settings, monkeypatch):
    """#2205: 5.2 failover to a non-5.2 Claude drops thinking from the replayed prefix."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")
    settings.frontier.enabled = True
    settings.frontier.provider = "anthropic"
    settings.frontier.model = FABLE_52
    settings.frontier.base_url = "https://api.anthropic.com/v1"
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    app = _app(settings)
    captured: dict = {}

    def fail_52(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, json={"error": {"message": "5.2 down"}})

    def opus_ok(request: httpx.Request) -> httpx.Response:
        captured.update(json.loads(request.content))
        return httpx.Response(200, json=_anthropic_ok(OPUS_55))

    primary = FrontierExecutor(
        base_url="https://api.anthropic.com/v1",
        default_model=FABLE_52,
        api_key="sk-ant-test",
        provider="anthropic",
        prompt_cache=False,
        transport=httpx.MockTransport(fail_52),
        retry=_zero_retry(),
    )
    secondary = FrontierExecutor(
        base_url="https://api.anthropic.com/v1",
        default_model=OPUS_55,
        api_key="sk-ant-test",
        provider="anthropic",
        prompt_cache=False,
        transport=httpx.MockTransport(opus_ok),
        retry=_zero_retry(),
    )
    app.state.ctx.router.frontier = FrontierPool(
        slots=[
            ProviderSlot(id="fable", executor=primary, keys=["sk-ant-test"]),
            ProviderSlot(id="opus", executor=secondary, keys=["sk-ant-test"]),
        ],
        base_url=primary.base_url,
        default_model=FABLE_52,
        api_key="sk-ant-test",
        provider="anthropic",
    )
    app.state.ctx.router.frontier_enabled = True
    mock_all_ollama_executors(monkeypatch, app.state.ctx.router, _short_local)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/v1/messages",
            json={
                "model": FABLE_52,
                "max_tokens": 32,
                "messages": [
                    {"role": "user", "content": "hi"},
                    {
                        "role": "assistant",
                        "content": [
                            THINKING_BLOCK,
                            REDACTED_BLOCK,
                            {"type": "text", "text": "ok"},
                        ],
                    },
                    {"role": "user", "content": "again"},
                ],
            },
            headers={
                "anthropic-version": "2023-06-01",
                "x-api-key": "test",
                **META_HEADERS,
                "X-Daari-No-Cache": "true",
                "X-Daari-Tier-Override": "L6",
            },
        )

    assert response.status_code == 200, response.text
    assert captured, "opus failover hop never reached the stub"
    assert captured.get("model") == OPUS_55
    assert _thinking_types(captured) == [], captured


async def _messages_computer(settings, monkeypatch, *, base_url: str):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")
    settings.frontier.enabled = True
    settings.frontier.provider = "anthropic"
    settings.frontier.model = FABLE_52
    settings.frontier.base_url = base_url
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    app = _app(settings)
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=_anthropic_ok(FABLE_52))

    executor = FrontierExecutor(
        base_url=base_url,
        default_model=FABLE_52,
        api_key="sk-ant-test",
        provider="anthropic",
        prompt_cache=False,
        transport=httpx.MockTransport(handler),
        retry=_zero_retry(),
    )
    app.state.ctx.router.frontier = FrontierPool.from_single(executor)
    app.state.ctx.router.frontier_enabled = True
    mock_all_ollama_executors(monkeypatch, app.state.ctx.router, _short_local)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/v1/messages",
            json={
                "model": FABLE_52,
                "max_tokens": 32,
                "messages": [{"role": "user", "content": "click the button"}],
                "tools": [LEGACY_COMPUTER],
            },
            headers={
                "anthropic-version": "2023-06-01",
                "x-api-key": "test",
                **META_HEADERS,
                "X-Daari-No-Cache": "true",
                "X-Daari-Tier-Override": "L6",
            },
        )
    return response, seen


@pytest.mark.asyncio
async def test_52_legacy_computer_tool_fails_fast(settings, monkeypatch):
    """#2206: Fable 5.2 + computer_20251124 fails fast with the toolset error."""
    response, seen = await _messages_computer(
        settings, monkeypatch, base_url="https://api.anthropic.com/v1"
    )
    assert response.status_code == 400, response.text
    detail = response.json()
    blob = json.dumps(detail)
    assert "computer_toolset_20260801" in blob
    assert "computer_20251124" in blob
    assert seen == []


@pytest.mark.asyncio
async def test_52_legacy_computer_tool_passes_on_bedrock(settings, monkeypatch):
    """#2206: Bedrock-flavored 5.2 requests still accept computer_20251124."""
    response, seen = await _messages_computer(
        settings,
        monkeypatch,
        base_url="https://bedrock-runtime.us-east-1.amazonaws.com",
    )
    assert response.status_code == 200, response.text
    assert seen, "Bedrock 5.2 hop should reach the stub"


@pytest.mark.asyncio
async def test_patch_baggage_to_tags_hot_applies_to_next_request(
    settings, tmp_path, monkeypatch
):
    """#2207: PATCH routing.baggage_to_tags is live on the next chat request."""
    settings.observability.config_editor = True
    settings.routing.baggage_to_tags = False
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    monkeypatch.setenv("HOME", str(tmp_path))
    daari_dir = tmp_path / ".daari"
    daari_dir.mkdir()
    (daari_dir / "config.yaml").write_text(
        yaml.safe_dump({"routing": {"baggage_to_tags": False}}),
        encoding="utf-8",
    )
    app = _app(settings)
    seen: list[InternalRequest] = []

    async def fake_execute(request: InternalRequest) -> InternalResponse:
        seen.append(request)
        return InternalResponse(
            content=MOCK_MODEL_CONTENT,
            model="llama3.2:3b",
            daari_meta=DaariMeta(
                tier="L3",
                executor="ollama",
                provider_id="ollama:l3",
                latency_ms=1,
            ),
        )

    mock_all_ollama_executors(monkeypatch, app.state.ctx.router, fake_execute)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        before = await client.post(
            "/v1/chat/completions",
            json={
                "model": "llama3.2:3b",
                "messages": [{"role": "user", "content": "hi"}],
            },
            headers={"baggage": "team=eng,env=prod"},
        )
        assert before.status_code == 200, before.text
        assert seen[-1].meta.tags == []

        patched = await client.patch(
            "/v1/daari/config",
            json={"routing": {"baggage_to_tags": True}},
        )
        assert patched.status_code == 200, patched.text
        assert patched.json()["routing"]["baggage_to_tags"] is True
        assert settings.routing.baggage_to_tags is True

        after = await client.post(
            "/v1/chat/completions",
            json={
                "model": "llama3.2:3b",
                "messages": [{"role": "user", "content": "hi again"}],
            },
            headers={"baggage": "team=eng,env=prod"},
        )

    assert after.status_code == 200, after.text
    assert seen[-1].meta.tags == ["baggage:env", "baggage:team"]


def _bind_openai(app, handler, *, model: str = "gpt-6.1-sol"):
    executor = FrontierExecutor(
        base_url="https://api.openai.com/v1",
        default_model=model,
        api_key="sk-test",
        provider="openai",
        transport=httpx.MockTransport(handler),
        retry=_zero_retry(),
    )
    app.state.ctx.router.frontier = FrontierPool.from_single(executor)
    app.state.ctx.router.frontier_enabled = True


@pytest.mark.asyncio
async def test_messages_openai_encrypted_reasoning_round_trip_nonstream(
    settings, monkeypatch
):
    """#2214: /v1/messages OpenAI hop returns a packed encrypted-reasoning block."""
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    settings.frontier.enabled = True
    settings.frontier.provider = "openai"
    settings.frontier.model = "gpt-6.1-sol"
    settings.frontier.base_url = "https://api.openai.com/v1"
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    app = _app(settings)
    captured: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode())
        captured.append(body)
        assert request.url.path.endswith("/responses")
        return httpx.Response(
            200,
            json={
                "id": "resp_1",
                "output": [
                    {
                        "type": "reasoning",
                        "id": "rs_1",
                        "summary": [{"type": "summary_text", "text": "think"}],
                        "encrypted_content": "enc-from-openai",
                    },
                    {
                        "type": "message",
                        "role": "assistant",
                        "content": [{"type": "output_text", "text": "hello from openai"}],
                    },
                ],
                "usage": {"input_tokens": 3, "output_tokens": 2},
            },
        )

    _bind_openai(app, handler)
    mock_all_ollama_executors(monkeypatch, app.state.ctx.router, _short_local)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/v1/messages",
            json={
                "model": "gpt-6.1-sol",
                "max_tokens": 32,
                "thinking": {"type": "enabled", "budget_tokens": 1024},
                "messages": [{"role": "user", "content": "hi"}],
            },
            headers={
                "anthropic-version": "2023-06-01",
                "x-api-key": "test",
                **META_HEADERS,
                "X-Daari-No-Cache": "true",
                "X-Daari-Tier-Override": "L6",
            },
        )

    assert response.status_code == 200, response.text
    assert captured
    assert "reasoning.encrypted_content" in (captured[0].get("include") or [])
    content = response.json()["content"]
    assert content[0]["type"] == "redacted_thinking"
    assert unpack_encrypted_reasoning(content[0]) == "enc-from-openai"


@pytest.mark.asyncio
async def test_messages_openai_encrypted_reasoning_round_trip_stream(
    settings, monkeypatch
):
    """#2214: streamed /v1/messages OpenAI hop emits the packed reasoning block."""
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    settings.frontier.enabled = True
    settings.frontier.provider = "openai"
    settings.frontier.model = "gpt-6.1-sol"
    settings.frontier.base_url = "https://api.openai.com/v1"
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    app = _app(settings)
    captured: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode())
        captured.append(body)
        if body.get("stream"):
            frames = [
                {
                    "type": "response.output_item.done",
                    "item": {
                        "type": "reasoning",
                        "id": "rs_s",
                        "encrypted_content": "enc-sse",
                        "summary": [],
                    },
                },
                {"type": "response.output_text.delta", "delta": "hi from stream"},
                {"type": "response.completed"},
            ]
            lines = "".join(f"data: {json.dumps(frame)}\n\n" for frame in frames)
            return httpx.Response(
                200,
                headers={"content-type": "text/event-stream"},
                content=lines.encode(),
            )
        return httpx.Response(
            200,
            json={
                "id": "resp_s",
                "output": [
                    {
                        "type": "reasoning",
                        "id": "rs_s",
                        "summary": [],
                        "encrypted_content": "enc-sse",
                    },
                    {
                        "type": "message",
                        "role": "assistant",
                        "content": [{"type": "output_text", "text": "hi from stream"}],
                    },
                ],
                "usage": {"input_tokens": 3, "output_tokens": 2},
            },
        )

    async def fake_local_stream(_request: InternalRequest):
        yield {"message": {"role": "assistant", "content": "no"}, "done": False}
        yield {"message": {"role": "assistant", "content": ""}, "done": True}

    _bind_openai(app, handler)
    mock_all_ollama_executors(monkeypatch, app.state.ctx.router, _short_local)
    for attr in ("ollama", "ollama_l3", "ollama_l4", "ollama_l5"):
        executor = getattr(app.state.ctx.router, attr, None)
        if executor is not None:
            monkeypatch.setattr(executor, "stream", fake_local_stream)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/v1/messages",
            json={
                "model": "gpt-6.1-sol",
                "max_tokens": 32,
                "stream": True,
                "thinking": {"type": "enabled", "budget_tokens": 256},
                "messages": [{"role": "user", "content": "hi"}],
            },
            headers={
                "anthropic-version": "2023-06-01",
                "x-api-key": "test",
                "X-Daari-No-Cache": "true",
                "X-Daari-Tier-Override": "L6",
            },
        )

    assert response.status_code == 200, response.text
    assert captured
    assert "reasoning.encrypted_content" in (captured[0].get("include") or [])
    assert "redacted_thinking" in response.text
    assert "enc-sse" in response.text
