"""gpt-6.3-astra catalog rates, capability doors, and healthcare configs (#2755)."""

from __future__ import annotations

import base64
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient

from daari.config.settings import Settings, _DEFAULT_MODEL_PRICES
from daari.pricing import (
    cost_usd,
    matching_model_key,
    model_supports_flex,
    resolve_price,
    resolve_service_tier_for_request,
    service_tier_factor,
)
from daari.router.capabilities import (
    is_healthcare_model,
    known_model_capabilities,
    openai_model_cards,
    openai_ultrafast_capability,
)
from daari.router.param_compat import lookup_frontier_param_compat
from daari.router.router import AppContext
from daari.server.app import create_app
from tests.conftest import META_HEADERS

BUDGETS = Path("docs/developer/guides/configuration/budgets-frontier.md")
TINY_WAV = base64.b64encode(b"RIFF" + b"\x00" * 36 + b"data" + b"\x00" * 8).decode()
HEALTHCARE_NEW = (
    "gpt-6.3-astra-healthcare",
    "gpt-6.1-terra-healthcare",
    "gpt-6-luna-healthcare",
)


def test_gpt_6_3_astra_short_and_long_context_rates():
    settings = Settings()
    price = resolve_price("gpt-6.3-astra", settings.pricing, fallback_per_1k=0.002)
    assert price.is_fallback is False
    assert price.input_per_1m == pytest.approx(8.0)
    assert price.output_per_1m == pytest.approx(40.0)
    assert price.cached_input_per_1m == pytest.approx(0.40)
    assert price.cache_write_30m_per_1m == pytest.approx(10.0)
    assert price.cache_write_12h_per_1m == pytest.approx(20.0)
    catalog = settings.pricing.models["gpt-6.3-astra"]
    assert catalog.input_threshold_tokens == 272_000
    assert catalog.above_input_per_1m == pytest.approx(16.0)
    assert catalog.above_output_per_1m == pytest.approx(60.0)
    assert catalog.launched == "2026-12-11"
    assert catalog.supports_flex is False

    below = cost_usd(
        "gpt-6.3-astra",
        271_999,
        1000,
        settings.pricing,
        fallback_per_1k=0.002,
    )
    assert below == pytest.approx(271_999 / 1_000_000 * 8.0 + 1000 / 1_000_000 * 40.0)

    above = cost_usd(
        "gpt-6.3-astra",
        272_000,
        1000,
        settings.pricing,
        fallback_per_1k=0.002,
    )
    assert above == pytest.approx(272_000 / 1_000_000 * 16.0 + 1000 / 1_000_000 * 60.0)

    long_price = resolve_price(
        "gpt-6.3-astra",
        settings.pricing,
        fallback_per_1k=0.002,
        input_tokens=272_000,
    )
    assert long_price.input_per_1m == pytest.approx(16.0)
    assert long_price.output_per_1m == pytest.approx(60.0)
    assert long_price.cached_input_per_1m == pytest.approx(0.80)
    assert long_price.cache_write_30m_per_1m == pytest.approx(20.0)
    assert long_price.cache_write_12h_per_1m == pytest.approx(40.0)


def test_gpt_6_3_astra_does_not_collide_with_prior_astra_keys():
    settings = Settings()
    table = settings.pricing.models
    assert matching_model_key("gpt-6.3-astra", table) == "gpt-6.3-astra"
    assert matching_model_key("gpt-6.3-astra", table) != "gpt-6-astra"
    assert matching_model_key("gpt-6.3-astra", table) != "gpt-6.2-astra"
    assert matching_model_key("gpt-6.3-astra-2026-12-11", table) == "gpt-6.3-astra"
    assert matching_model_key("openai.gpt-6.3-astra", table) == "gpt-6.3-astra"
    assert matching_model_key("gpt-6.2-astra", table) == "gpt-6.2-astra"
    assert matching_model_key("gpt-6-astra", table) == "gpt-6-astra"


def test_gpt_6_3_astra_refuses_ultrafast_and_keeps_fast_factor():
    decision = resolve_service_tier_for_request(
        model="gpt-6.3-astra", service_tier="ultrafast", region_pin="us"
    )
    assert decision.service_tier is None
    assert decision.warning == "ultrafast_unsupported_model"
    assert openai_ultrafast_capability("gpt-6.3-astra") is None

    settings = Settings()
    standard = cost_usd(
        "gpt-6.3-astra",
        1_000_000,
        1_000_000,
        settings.pricing,
        fallback_per_1k=0.002,
    )
    fast = cost_usd(
        "gpt-6.3-astra",
        1_000_000,
        1_000_000,
        settings.pricing,
        fallback_per_1k=0.002,
        service_tier="fast",
    )
    assert fast == pytest.approx(standard * 2.0)
    assert service_tier_factor("fast", "gpt-6.3-astra") == 2.0
    assert model_supports_flex("gpt-6.3-astra", pricing=settings.pricing) is False


def test_gpt_6_3_astra_capabilities_and_discovery_doors():
    caps = known_model_capabilities("gpt-6.3-astra")
    assert {"tools", "json", "vision", "audio", "long_context"} <= set(caps)
    entry = lookup_frontier_param_compat("gpt-6.3-astra")
    assert entry is not None
    assert {"temperature", "top_p", "logprobs"} <= set(entry.unsupported_params)
    assert entry.tools_transport == "responses"

    settings = Settings.model_validate(
        {
            "frontier": {
                "enabled": True,
                "providers": [{"id": "openai", "model": "gpt-6.3-astra"}],
            }
        }
    )
    cards = {card["id"]: card for card in openai_model_cards(settings)}
    card = cards["gpt-6.3-astra"]
    assert {"vision", "audio"} <= set(card.get("capabilities") or [])
    reasoning = card.get("reasoning") or {}
    assert reasoning.get("persistent") is True
    modalities = card.get("modalities") or {}
    inputs = set(modalities.get("input") or [])
    assert {"image", "audio", "video"} <= inputs


@pytest.mark.asyncio
async def test_input_audio_on_gpt_6_3_astra_does_not_stay_on_text_local_tier(
    settings, monkeypatch
):
    """Wrong-door: input_audio must not silently land on a text-only local tier."""
    from daari.gateway.internal import DaariMeta, InternalResponse

    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    settings.frontier.enabled = True
    settings.frontier.model = "gpt-6.3-astra"
    settings.frontier.base_url = "http://frontier.test/v1"
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    settings.models.capabilities = {
        settings.models.l3: ["tools"],
        settings.models.l4: ["tools"],
        settings.models.l5: ["tools"],
    }
    app = create_app(settings)
    app.state.ctx = AppContext.from_settings(settings)

    async def fake_l6(request, *, escalated_from: str, local_confidence: float):
        return InternalResponse(
            content="Frontier heard the audio turn.",
            model="gpt-6.3-astra",
            daari_meta=DaariMeta(
                tier="L6",
                executor="frontier",
                provider_id="openai",
                latency_ms=10,
                escalated_from=escalated_from,
                confidence=local_confidence,
            ),
        )

    monkeypatch.setattr(app.state.ctx.router.frontier, "execute", fake_l6)

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.post(
            "/v1/chat/completions",
            json={
                "model": "daari",
                "messages": [
                    {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": "what did I say?"},
                            {
                                "type": "input_audio",
                                "input_audio": {"data": TINY_WAV, "format": "wav"},
                            },
                        ],
                    }
                ],
            },
            headers=META_HEADERS,
        )
    assert response.status_code == 200, response.text
    assert response.json()["daari_meta"]["tier"] == "L6"


@pytest.mark.parametrize(
    "model,parent,input_rate,output_rate,cached,write_30m,write_12h",
    [
        ("gpt-6.3-astra-healthcare", "gpt-6.3-astra", 8.0, 40.0, 0.40, 10.0, 20.0),
        ("gpt-6.1-terra-healthcare", "gpt-6.1-terra", 1.0, 5.0, 0.05, 1.25, 2.50),
        ("gpt-6-luna-healthcare", "gpt-6-luna", 0.10, 0.50, 0.01, 0.125, 0.25),
    ],
)
def test_new_healthcare_configs_follow_parent_rates(
    model: str,
    parent: str,
    input_rate: float,
    output_rate: float,
    cached: float,
    write_30m: float,
    write_12h: float,
):
    settings = Settings()
    price = resolve_price(model, settings.pricing, fallback_per_1k=0.002)
    parent_price = resolve_price(parent, settings.pricing, fallback_per_1k=0.002)
    assert price.is_fallback is False
    assert price.input_per_1m == pytest.approx(input_rate)
    assert price.output_per_1m == pytest.approx(output_rate)
    assert price.cached_input_per_1m == pytest.approx(cached)
    assert price.cache_write_30m_per_1m == pytest.approx(write_30m)
    assert price.cache_write_12h_per_1m == pytest.approx(write_12h)
    assert price.input_per_1m == pytest.approx(parent_price.input_per_1m)
    assert price.output_per_1m == pytest.approx(parent_price.output_per_1m)
    assert matching_model_key(model, settings.pricing.models) == model
    assert matching_model_key(model, settings.pricing.models) != parent
    assert is_healthcare_model(model) is True
    assert model_supports_flex(model, pricing=settings.pricing) is False
    assert "baseline" not in _DEFAULT_MODEL_PRICES[model]


def test_new_healthcare_ids_listed_on_model_cards_and_docs():
    settings = Settings()
    cards = {card["id"]: card for card in openai_model_cards(settings)}
    budgets = BUDGETS.read_text(encoding="utf-8")
    for model in HEALTHCARE_NEW:
        assert model in cards, f"{model} missing from /v1/models cards"
        assert is_healthcare_model(model) is True
        assert model in budgets
        caps = known_model_capabilities(model)
        assert {"tools", "json", "vision", "audio", "long_context"} <= set(caps)
    assert "gpt-6.3-astra" in budgets
