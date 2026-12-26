"""Hermetic gateway fence for the 2026-11-24/11-25 overnight wave (#2466).

Pins expired ``effective_to`` catalog billing at the baseline rate, Responses
interleaved reasoning output order across a mocked L6 escalation, local-tier
thinking on chat / Responses / Messages, and the Grafana
``stream_fallback_continue`` panel. Same convention as other non-@integration
modules under ``tests/integration/``.
"""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
from httpx import ASGITransport, AsyncClient

from daari.config.settings import ModelPrice, ModelPriceBaseline, Settings
from daari.gateway.cost_headers import COST_HEADER
from daari.gateway.internal import DaariMeta, InternalRequest, InternalResponse
from daari.pricing import cost_usd
from daari.router.frontier import FrontierExecutor
from daari.router.openai_encrypted_reasoning import output_items_from_responses_output
from daari.router.router import AppContext
from daari.server.app import create_app
from tests.conftest import META_HEADERS
from tests.unit.test_grafana_dashboard import (
    test_grafana_dashboard_includes_stream_fallback_continue_panel as _grafana_stream_fallback_panel_pin,
)

ROOT = Path(__file__).resolve().parents[2]
DASHBOARD = ROOT / "deploy" / "grafana" / "daari-dashboard.json"
PROMO_MODEL = "promo-fence-1125"
TOKENS = (1_000_000, 1_000_000)


def _app(settings: Settings):
    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)
    return application


async def _short_local(request: InternalRequest, **kwargs) -> InternalResponse:
    return InternalResponse(
        content="no",
        model="llama3.2:3b",
        daari_meta=DaariMeta(tier="L3", executor="ollama", provider_id="ollama", latency_ms=1),
    )


def _expired_promo() -> ModelPrice:
    return ModelPrice(
        input_per_1m=4.0,
        output_per_1m=20.0,
        cached_input_per_1m=0.40,
        cache_write_30m_per_1m=5.0,
        cache_write_12h_per_1m=10.0,
        effective_to="2020-01-01",
        baseline=ModelPriceBaseline(
            input_per_1m=5.0,
            output_per_1m=30.0,
            cached_input_per_1m=0.50,
            cache_write_30m_per_1m=6.25,
            cache_write_12h_per_1m=12.50,
        ),
    )


def _interleaved_upstream() -> list[dict]:
    return [
        {
            "type": "reasoning",
            "id": "rs_1",
            "summary": [{"type": "summary_text", "text": "think about tool A"}],
            "encrypted_content": "enc-a",
        },
        {
            "type": "function_call",
            "id": "fc_1",
            "call_id": "call_a",
            "name": "tool_a",
            "arguments": "{}",
            "status": "completed",
        },
        {
            "type": "reasoning",
            "id": "rs_2",
            "summary": [{"type": "summary_text", "text": "think about tool B"}],
            "encrypted_content": "enc-b",
        },
        {
            "type": "function_call",
            "id": "fc_2",
            "call_id": "call_b",
            "name": "tool_b",
            "arguments": '{"x": 1}',
            "status": "completed",
        },
        {
            "type": "message",
            "id": "msg_1",
            "status": "completed",
            "role": "assistant",
            "content": [{"type": "output_text", "text": "done", "annotations": []}],
        },
    ]


@pytest.mark.asyncio
async def test_expired_effective_to_l6_chat_bills_baseline_rate(settings, monkeypatch):
    """A catalog rate whose promo window lapsed bills at the baseline (#2459)."""
    settings.pricing.models[PROMO_MODEL] = _expired_promo()
    settings.frontier.enabled = True
    settings.frontier.confidence_threshold = 0.99
    settings.frontier.provider = "openai"
    settings.frontier.model = PROMO_MODEL
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "id": "chatcmpl-1",
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": "billed"},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {
                    "prompt_tokens": TOKENS[0],
                    "completion_tokens": TOKENS[1],
                    "total_tokens": TOKENS[0] + TOKENS[1],
                },
            },
        )

    application = _app(settings)
    application.state.ctx.router.frontier = FrontierExecutor(
        base_url="https://api.openai.com/v1",
        default_model=PROMO_MODEL,
        api_key="sk-test",
        provider="openai",
        transport=httpx.MockTransport(handler),
    )
    application.state.ctx.router.frontier_enabled = True
    for tier in ("ollama", "ollama_l3", "ollama_l4", "ollama_l5"):
        monkeypatch.setattr(getattr(application.state.ctx.router, tier), "execute", _short_local)

    fallback = float(settings.usage.frontier_price_per_1k_tokens or 0.002)
    expected = cost_usd(
        PROMO_MODEL, TOKENS[0], TOKENS[1], settings.pricing, fallback_per_1k=fallback
    )
    promo = 4.0 + 20.0
    baseline = 5.0 + 30.0
    assert expected == pytest.approx(baseline)
    assert expected != pytest.approx(promo)

    async with AsyncClient(
        transport=ASGITransport(app=application), base_url="http://test"
    ) as client:
        response = await client.post(
            "/v1/chat/completions",
            json={
                "model": PROMO_MODEL,
                "messages": [{"role": "user", "content": "bill the expired promo"}],
            },
            headers={**META_HEADERS, "X-Daari-No-Cache": "true"},
        )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["daari_meta"]["tier"] == "L6"
    assert float(body["daari_meta"]["cost_usd"]) == pytest.approx(expected)
    assert float(response.headers[COST_HEADER]) == pytest.approx(expected)


@pytest.mark.asyncio
async def test_responses_l6_keeps_interleaved_reasoning_order(settings, monkeypatch):
    """Escalated Responses turns keep reasoning / function_call / message order (#2460)."""
    settings.frontier.enabled = True
    settings.frontier.confidence_threshold = 0.99
    settings.frontier.provider = "openai"
    settings.frontier.model = "gpt-5.6"
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")

    ordered = output_items_from_responses_output(_interleaved_upstream())

    async def fake_l6(request: InternalRequest, **kwargs) -> InternalResponse:
        return InternalResponse(
            content="done",
            model="gpt-5.6",
            finish_reason="tool_calls",
            tool_calls=[
                {
                    "id": "call_a",
                    "type": "function",
                    "function": {"name": "tool_a", "arguments": "{}"},
                },
                {
                    "id": "call_b",
                    "type": "function",
                    "function": {"name": "tool_b", "arguments": '{"x": 1}'},
                },
            ],
            output_items=ordered,
            daari_meta=DaariMeta(
                tier="L6",
                executor="frontier",
                provider_id="openai",
                latency_ms=8,
            ),
        )

    application = _app(settings)
    application.state.ctx.router.frontier_enabled = True
    monkeypatch.setattr(application.state.ctx.router.frontier, "execute", fake_l6)
    for tier in ("ollama", "ollama_l3", "ollama_l4", "ollama_l5"):
        monkeypatch.setattr(getattr(application.state.ctx.router, tier), "execute", _short_local)

    async with AsyncClient(
        transport=ASGITransport(app=application), base_url="http://test"
    ) as client:
        response = await client.post(
            "/v1/responses",
            json={
                "model": "gpt-5.6",
                "input": "use both tools",
                "include": ["reasoning.encrypted_content"],
            },
            headers={**META_HEADERS, "X-Daari-No-Cache": "true"},
        )
    assert response.status_code == 200, response.text
    output = response.json()["output"]
    assert [item["type"] for item in output] == [
        "reasoning",
        "function_call",
        "reasoning",
        "function_call",
        "message",
    ]
    assert output[0]["encrypted_content"] == "enc-a"
    assert output[2]["encrypted_content"] == "enc-b"
    assert output[1]["name"] == "tool_a"
    assert output[3]["name"] == "tool_b"
    assert output[4]["content"][0]["text"] == "done"


@pytest.mark.asyncio
async def test_local_tier_thinking_on_chat_responses_and_messages(settings, monkeypatch):
    """Local-tier thinking is visible on all three public doors (#2461)."""

    async def thinking_local(request: InternalRequest, **kwargs) -> InternalResponse:
        return InternalResponse(
            content="42",
            model="deepseek-r1:8b",
            reasoning_content="because math",
            daari_meta=DaariMeta(
                tier="L3", executor="ollama", provider_id="ollama", latency_ms=1
            ),
        )

    application = _app(settings)
    for tier in ("ollama", "ollama_l3", "ollama_l4", "ollama_l5"):
        monkeypatch.setattr(getattr(application.state.ctx.router, tier), "execute", thinking_local)

    async with AsyncClient(
        transport=ASGITransport(app=application), base_url="http://test"
    ) as client:
        chat = await client.post(
            "/v1/chat/completions",
            json={
                "model": "deepseek-r1:8b",
                "messages": [{"role": "user", "content": "what?"}],
            },
            headers=META_HEADERS,
        )
        responses = await client.post(
            "/v1/responses",
            json={"model": "deepseek-r1:8b", "input": "what?"},
            headers=META_HEADERS,
        )
        messages = await client.post(
            "/v1/messages",
            json={
                "model": "deepseek-r1:8b",
                "max_tokens": 64,
                "messages": [{"role": "user", "content": "what?"}],
            },
            headers=META_HEADERS,
        )
    assert chat.status_code == 200, chat.text
    assert chat.json()["choices"][0]["message"]["reasoning_content"] == "because math"
    assert responses.status_code == 200, responses.text
    out = responses.json()["output"]
    assert out[0]["type"] == "reasoning"
    assert out[0]["summary"][0]["text"] == "because math"
    assert messages.status_code == 200, messages.text
    content = messages.json()["content"]
    assert content[0]["type"] == "thinking"
    assert content[0]["thinking"] == "because math"
    assert content[1]["type"] == "text"
    assert content[1]["text"] == "42"


def test_grafana_dashboard_json_contains_stream_fallback_continue_panel():
    """Overview dashboard JSON still charts midstream continue hops (#2462)."""
    payload = json.loads(DASHBOARD.read_text(encoding="utf-8"))
    exprs = [
        target.get("expr", "")
        for panel in payload["panels"]
        for target in panel.get("targets", [])
    ]
    assert any("daari_stream_fallback_continue_total" in expr for expr in exprs)
    _grafana_stream_fallback_panel_pin()
