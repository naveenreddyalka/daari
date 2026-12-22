"""Hermetic gateway fence for the 2026-11-12/13 overnight wave (#2269).

Pins PATCH of ``guardrails.log_blocked_content`` taking effect on blocked
forensics, Claude 5.5 ``reasoning_effort=none`` disabling thinking, billed
requests moving Prometheus input/output cost counters, and default
``drop_block`` thinking binding on preserved-thinking Claude. Same
convention as other non-@integration modules under ``tests/integration/``.
"""

from __future__ import annotations

import json

import httpx
import pytest
import yaml
from httpx import ASGITransport, AsyncClient

from daari.config.settings import GuardrailRuleSettings
from daari.gateway.internal import DaariMeta, InternalRequest, InternalResponse
from daari.router.anthropic_messages import THINKING_BINDING_BETA
from daari.router.frontier import FrontierExecutor
from daari.router.frontier_pool import FrontierPool
from daari.router.retry import RetryPolicy
from daari.router.router import AppContext
from daari.server.app import create_app
from tests.conftest import META_HEADERS, mock_all_ollama_executors

CLAUDE_55 = "claude-sonnet-5-5"
THINKING_BLOCK = {
    "type": "thinking",
    "thinking": "scratch",
    "signature": "sig_test",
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
        daari_meta=DaariMeta(
            tier="L3",
            executor="ollama",
            latency_ms=1,
            confidence=0.1,
        ),
    )


def _anthropic_ok(model: str = CLAUDE_55) -> dict:
    return {
        "id": "msg_1",
        "type": "message",
        "role": "assistant",
        "model": model,
        "content": [
            {"type": "text", "text": "Anthropic frontier answer with enough detail."}
        ],
        "stop_reason": "end_turn",
        "usage": {"input_tokens": 1000, "output_tokens": 200},
    }


def _bind_anthropic(application, handler, *, drop_block: bool = True):
    executor = FrontierExecutor(
        base_url="https://api.anthropic.com/v1",
        default_model=CLAUDE_55,
        api_key="sk-ant-test",
        provider="anthropic",
        prompt_cache=False,
        thinking_binding_drop_block=drop_block,
        transport=httpx.MockTransport(handler),
        retry=_zero_retry(),
    )
    application.state.ctx.router.frontier = FrontierPool.from_single(executor)
    application.state.ctx.router.frontier_enabled = True


@pytest.mark.asyncio
async def test_patch_log_blocked_content_toggles_forensics_payload(
    settings, tmp_path, monkeypatch
):
    """#2261: PATCHing log_blocked_content changes blocked-content forensics live."""
    settings.observability.config_editor = True
    settings.guardrails.enabled = True
    settings.guardrails.log_blocked_content = False
    settings.guardrails.input_rules = [
        GuardrailRuleSettings(name="deny-secret", pattern="SECRETWORD", action="block")
    ]
    monkeypatch.setenv("HOME", str(tmp_path))
    daari_dir = tmp_path / ".daari"
    daari_dir.mkdir()
    (daari_dir / "config.yaml").write_text(
        yaml.safe_dump({"guardrails": {"log_blocked_content": False}}),
        encoding="utf-8",
    )

    events: list[tuple[str, dict]] = []
    monkeypatch.setattr(
        "daari.gateway.request_log.log_gateway_event",
        lambda event, payload=None, **kwargs: events.append((event, dict(payload or kwargs))),
    )

    app = _app(settings)

    async def boom(request: InternalRequest) -> InternalResponse:
        raise AssertionError("model must not run on guardrail block")

    mock_all_ollama_executors(monkeypatch, app.state.ctx.router, boom)

    async def _blocked(client):
        events.clear()
        return await client.post(
            "/v1/chat/completions",
            json={
                "model": "llama3.2:3b",
                "messages": [{"role": "user", "content": "please SECRETWORD now"}],
            },
            headers=META_HEADERS,
        )

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        off = await _blocked(client)
        assert off.status_code == 200, off.text
        assert off.json()["daari_meta"]["tier"] == "guardrail"
        off_hits = [payload for event, payload in events if event == "guardrail"]
        assert all("content" not in payload for payload in off_hits)

        patched = await client.patch(
            "/v1/daari/config",
            json={"guardrails": {"log_blocked_content": True}},
        )
        assert patched.status_code == 200, patched.text
        assert patched.json()["guardrails"]["log_blocked_content"] is True

        on = await _blocked(client)
        assert on.status_code == 200, on.text
        assert on.json()["daari_meta"]["tier"] == "guardrail"
        on_hits = [payload for event, payload in events if event == "guardrail"]
        assert on_hits
        assert "SECRETWORD" in on_hits[0].get("content", "")


@pytest.mark.asyncio
async def test_claude_55_effort_none_disables_thinking_on_stub(settings, monkeypatch):
    """#2262: reasoning_effort=none reaches the Claude 5.5 stub as thinking disabled."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")
    settings.frontier.enabled = True
    settings.frontier.provider = "anthropic"
    settings.frontier.model = CLAUDE_55
    settings.frontier.base_url = "https://api.anthropic.com/v1"
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    application = _app(settings)
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured.update(json.loads(request.content))
        return httpx.Response(200, json=_anthropic_ok())

    _bind_anthropic(application, handler)
    mock_all_ollama_executors(monkeypatch, application.state.ctx.router, _short_local)

    async with AsyncClient(
        transport=ASGITransport(app=application), base_url="http://test"
    ) as client:
        response = await client.post(
            "/v1/chat/completions",
            json={
                "model": CLAUDE_55,
                "messages": [{"role": "user", "content": "hard question"}],
                "reasoning_effort": "none",
            },
            headers={
                **META_HEADERS,
                "X-Daari-No-Cache": "true",
                "X-Daari-Tier-Override": "L6",
            },
        )

    assert response.status_code == 200, response.text
    assert response.json()["daari_meta"]["tier"] == "L6"
    assert captured.get("thinking") == {"type": "disabled"}


@pytest.mark.asyncio
async def test_billed_request_moves_prometheus_cost_split_counters(settings, monkeypatch):
    """#2263: a completed billed request increments daari_cost_*_usd_total."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")
    settings.frontier.enabled = True
    settings.frontier.provider = "anthropic"
    settings.frontier.model = CLAUDE_55
    settings.frontier.base_url = "https://api.anthropic.com/v1"
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    settings.observability.prometheus = True
    application = _app(settings)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=_anthropic_ok())

    _bind_anthropic(application, handler)
    mock_all_ollama_executors(monkeypatch, application.state.ctx.router, _short_local)

    async with AsyncClient(
        transport=ASGITransport(app=application), base_url="http://test"
    ) as client:
        before = await client.get("/metrics")
        assert before.status_code == 200, before.text
        assert "daari_cost_input_usd_total 0" in before.text
        assert "daari_cost_output_usd_total 0" in before.text

        response = await client.post(
            "/v1/chat/completions",
            json={
                "model": CLAUDE_55,
                "messages": [{"role": "user", "content": "hard question"}],
            },
            headers={
                **META_HEADERS,
                "X-Daari-No-Cache": "true",
                "X-Daari-Tier-Override": "L6",
            },
        )
        after = await client.get("/metrics")

    assert response.status_code == 200, response.text
    meta = response.json()["daari_meta"]
    assert meta["tier"] == "L6"
    assert after.status_code == 200, after.text
    input_line = next(
        line
        for line in after.text.splitlines()
        if line.startswith("daari_cost_input_usd_total ")
    )
    output_line = next(
        line
        for line in after.text.splitlines()
        if line.startswith("daari_cost_output_usd_total ")
    )
    assert float(input_line.split()[-1]) > 0
    assert float(output_line.split()[-1]) > 0


async def _thinking_replay(settings, monkeypatch, *, drop_block: bool):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")
    settings.frontier.enabled = True
    settings.frontier.provider = "anthropic"
    settings.frontier.model = CLAUDE_55
    settings.frontier.base_url = "https://api.anthropic.com/v1"
    settings.frontier.thinking_binding_drop_block = drop_block
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    application = _app(settings)
    captured: dict = {"headers": {}, "payload": {}}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["headers"] = {k.lower(): v for k, v in request.headers.items()}
        captured["payload"] = json.loads(request.content)
        return httpx.Response(200, json=_anthropic_ok())

    _bind_anthropic(application, handler, drop_block=drop_block)
    mock_all_ollama_executors(monkeypatch, application.state.ctx.router, _short_local)

    async with AsyncClient(
        transport=ASGITransport(app=application), base_url="http://test"
    ) as client:
        response = await client.post(
            "/v1/messages",
            json={
                "model": CLAUDE_55,
                "max_tokens": 32,
                "messages": [
                    {"role": "user", "content": "hi"},
                    {
                        "role": "assistant",
                        "content": [THINKING_BLOCK, {"type": "text", "text": "ok"}],
                    },
                    {"role": "user", "content": "again"},
                ],
            },
            headers={
                "anthropic-version": "2023-06-01",
                "x-api-key": "daari-local",
                "X-Daari-Meta": "true",
                "X-Daari-No-Cache": "true",
                "X-Daari-Tier-Override": "L6",
            },
        )
    return response, captured


@pytest.mark.asyncio
async def test_preserved_thinking_claude_gets_drop_block_by_default(settings, monkeypatch):
    """#2264: default outgoing Claude 5.5 replay carries drop_block + binding beta."""
    response, captured = await _thinking_replay(settings, monkeypatch, drop_block=True)
    assert response.status_code == 200, response.text
    assert response.json()["daari_meta"]["tier"] == "L6"
    thinking = captured["payload"].get("thinking") or {}
    assert thinking.get("block_binding") == {"prefix_mismatch_behavior": "drop_block"}
    beta = captured["headers"].get("anthropic-beta", "")
    assert THINKING_BINDING_BETA in beta


@pytest.mark.asyncio
async def test_thinking_binding_opt_out_omits_drop_block(settings, monkeypatch):
    """#2264: frontier.thinking_binding_drop_block=false leaves replay unbound."""
    response, captured = await _thinking_replay(settings, monkeypatch, drop_block=False)
    assert response.status_code == 200, response.text
    thinking = captured["payload"].get("thinking") or {}
    assert "block_binding" not in thinking
    beta = captured["headers"].get("anthropic-beta", "")
    assert THINKING_BINDING_BETA not in beta
