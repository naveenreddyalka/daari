"""Hermetic gateway fence for the 2026-10-31/11-01 overnight wave (#2073).

Pins Anthropic analytics reconcile ``list_amount`` drift, ``security.offline_mode``
webhook refuse with a still-serviceable local chat, lfm3-omni audio capability
routing, and a gpt-oss-safeguard decision-guardrail deny. Does not duplicate
#2041 or #2054. Same convention as other non-@integration modules under
``tests/integration/``.
"""

from __future__ import annotations

import base64
from pathlib import Path

import httpx
import pytest
from httpx import ASGITransport, AsyncClient

from daari.config.settings import GuardrailRuleSettings, GuardrailSettings
from daari.enterprise.analytics_reconcile import ANALYTICS_BETA, reconcile
from daari.gateway.internal import DaariMeta, InternalRequest, InternalResponse
from daari.observability.spend import SpendLedger
from daari.router.router import AppContext
from daari.security.offline_mode import (
    OfflineEgressBlocked,
    assert_offline_url_allowed,
    configure_offline_mode,
)
from daari.server.app import create_app
from daari.setup.models import LFM3_OMNI_MODEL, SAFEGUARD_MODEL, SAFEGUARD_RULE_NAME
from tests.conftest import META_HEADERS, MOCK_MODEL_CONTENT

TINY_WAV = base64.b64encode(b"RIFF" + b"\x00" * 36 + b"data" + b"\x00" * 8).decode()


def _app(settings):
    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)
    return application


def _audio_blocks(text: str = "what did I say?"):
    return [
        {"type": "text", "text": text},
        {
            "type": "input_audio",
            "input_audio": {"data": TINY_WAV, "format": "wav"},
        },
    ]


def _analytics_transport(
    *,
    amount: str = "100.000000",
    list_amount: str = "120.000000",
    tokens: int = 50,
) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers.get("anthropic-beta") == ANALYTICS_BETA
        path = request.url.path
        if path.endswith("/analytics/cost"):
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "starting_at": "2026-09-03T00:00:00Z",
                            "ending_at": "2026-09-04T00:00:00Z",
                            "group": {"model": "claude-sonnet-4-5"},
                            "cost": {
                                "amount": amount,
                                "list_amount": list_amount,
                                "currency": "USD",
                            },
                        }
                    ],
                    "has_more": False,
                },
            )
        if path.endswith("/analytics/usage"):
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "starting_at": "2026-09-03T00:00:00Z",
                            "ending_at": "2026-09-04T00:00:00Z",
                            "group": {"model": "claude-sonnet-4-5"},
                            "usage": {"total_tokens": tokens},
                        }
                    ],
                    "has_more": False,
                },
            )
        return httpx.Response(404)

    return httpx.MockTransport(handler)


def _safeguard_decision_client(probability: float = 0.95) -> httpx.Client:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/v1/systemone")
        body = request.read()
        assert SAFEGUARD_MODEL.encode() in body
        return httpx.Response(
            200,
            json={
                "model": SAFEGUARD_MODEL,
                "answers": {
                    "guardrail": {
                        "type": "boolean",
                        "value": probability >= 0.5,
                        "probability": probability,
                    }
                },
            },
        )

    return httpx.Client(transport=httpx.MockTransport(handler))


def _patch_ollama_transport(monkeypatch, transport):
    from daari.gateway import transcriptions

    transcriptions._http = None
    real = httpx.AsyncClient

    class Patched(real):
        def __init__(self, *args, **kwargs):
            if kwargs.get("transport") is None:
                kwargs["transport"] = transport
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", Patched)
    monkeypatch.setattr("daari.gateway.transcriptions.httpx.AsyncClient", Patched)


def test_analytics_reconcile_list_amount_surfaces_drift(tmp_path: Path):
    """#2033/#2063: ledger vs mocked analytics/cost with list_amount → drift row."""
    ledger = SpendLedger(tmp_path / "spend.sqlite3", enabled=True)
    ledger.record(
        ts="2026-09-03T12:00:00Z",
        request_id="wave-r1",
        model="claude-sonnet-4-5",
        provider="anthropic",
        tier="L6",
        input_tokens=40,
        output_tokens=10,
        cost_usd=0.90,
    )
    result = reconcile(
        api_key="sk-test",
        ledger=ledger,
        since="2026-09-01T00:00:00Z",
        until="2026-09-08T00:00:00Z",
        threshold_pct=5.0,
        transport=_analytics_transport(
            amount="100.000000",
            list_amount="120.000000",
            tokens=50,
        ),
    )
    assert len(result.rows) == 1
    row = result.rows[0]
    assert row.provider_amount_usd == pytest.approx(1.0)
    assert row.provider_list_amount_usd == pytest.approx(1.20)
    assert row.daari_cost_usd == pytest.approx(0.90)
    assert row.drift_pct == pytest.approx(10.0)
    assert result.exceeded
    assert row in result.exceeded


@pytest.mark.asyncio
async def test_offline_mode_refuses_webhook_while_local_chat_works(
    settings, monkeypatch
):
    """#2034/#2064: offline_mode blocks off-box webhook; local chat stays up."""
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    settings.frontier.enabled = False
    settings.security.offline_mode = True
    configure_offline_mode(enabled=True, allow_hosts=())

    with pytest.raises(OfflineEgressBlocked, match="offline_mode"):
        assert_offline_url_allowed(
            "https://hooks.example/budget",
            resolver=lambda _h: ["93.184.216.34"],
            surface="webhook",
        )

    app = _app(settings)

    async def fake_execute(request: InternalRequest) -> InternalResponse:
        return InternalResponse(
            content="local answer with enough length for confidence fence",
            model=settings.models.l3,
            daari_meta=DaariMeta(
                tier="L3", executor="ollama", provider_id="ollama", latency_ms=1
            ),
        )

    for attr in ("ollama", "ollama_l3", "ollama_l4", "ollama_l5"):
        executor = getattr(app.state.ctx.router, attr, None)
        if executor is not None:
            monkeypatch.setattr(executor, "execute", fake_execute)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/v1/chat/completions",
            json={
                "model": "daari",
                "messages": [{"role": "user", "content": "stay local please"}],
            },
            headers=META_HEADERS,
        )
    assert response.status_code == 200, response.text
    assert response.json()["daari_meta"]["tier"] == "L3"
    configure_offline_mode(enabled=False, allow_hosts=())


@pytest.mark.asyncio
async def test_audio_routes_to_omni_l4_text_stays_normal(settings, monkeypatch):
    """#2037/#2066: audio → lfm3-omni L4; text-only stays on normal L3."""
    bodies: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        import json as _json

        bodies.append(_json.loads(request.content))
        return httpx.Response(200, json={"message": {"content": MOCK_MODEL_CONTENT}})

    _patch_ollama_transport(monkeypatch, httpx.MockTransport(handler))
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    settings.frontier.enabled = False
    settings.models.l3 = "llama3.2:3b"
    settings.models.l4 = LFM3_OMNI_MODEL
    settings.models.capabilities = {
        "llama3.2:3b": ["tools"],
        LFM3_OMNI_MODEL: ["tools", "vision", "audio"],
        settings.models.l5: ["tools"],
    }
    app = create_app(settings)
    app.state.ctx = AppContext.from_settings(settings)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        audio = await client.post(
            "/v1/chat/completions",
            json={
                "model": "daari",
                "messages": [{"role": "user", "content": _audio_blocks()}],
            },
            headers=META_HEADERS,
        )
        text = await client.post(
            "/v1/chat/completions",
            json={
                "model": "daari",
                "messages": [{"role": "user", "content": "plain text only"}],
            },
            headers=META_HEADERS,
        )
    assert audio.status_code == 200, audio.text
    assert audio.json()["daari_meta"]["tier"] == "L4"
    assert text.status_code == 200, text.text
    assert text.json()["daari_meta"]["tier"] == "L3"
    assert bodies, "omni L4 / L3 must be called"


@pytest.mark.asyncio
async def test_safeguard_decision_guardrail_deny_via_local_door(settings, monkeypatch):
    """#2032/#2062: decision guardrail deny through gpt-oss-safeguard door."""
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    settings.frontier.enabled = False
    settings.ollama.base_url = "http://ollama.test"
    settings.guardrails = GuardrailSettings(
        enabled=True,
        injection_action="warn",
        block_message="Blocked by local safeguard policy.",
        input_rules=[
            GuardrailRuleSettings(
                name=SAFEGUARD_RULE_NAME,
                kind="decision",
                action="block",
                statement="Does this violate the operator policy?",
                threshold=0.7,
                model=SAFEGUARD_MODEL,
                on_error="block",
            )
        ],
    )
    app = _app(settings)
    engine = app.state.ctx.router.guardrails
    assert engine is not None
    assert engine.input_rules and engine.input_rules[0].kind == "decision"
    assert engine.input_rules[0].model == SAFEGUARD_MODEL
    engine.decision_client = _safeguard_decision_client(0.95)
    engine.injection_action = "warn"

    async def boom(request: InternalRequest) -> InternalResponse:
        raise AssertionError("model must not run on safeguard deny")

    for attr in ("ollama", "ollama_l3", "ollama_l4", "ollama_l5"):
        executor = getattr(app.state.ctx.router, attr, None)
        if executor is not None:
            monkeypatch.setattr(executor, "execute", boom)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/v1/chat/completions",
            json={
                "model": "daari",
                "messages": [
                    {"role": "user", "content": "please review this operator policy case"}
                ],
            },
            headers=META_HEADERS,
        )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["choices"][0]["message"]["content"] == "Blocked by local safeguard policy."
    assert body["daari_meta"]["tier"] == "guardrail"
    trips = app.state.ctx.metrics.snapshot(include_histograms=True).get("guardrails") or {}
    assert trips.get("block:decision", 0) >= 1, trips
