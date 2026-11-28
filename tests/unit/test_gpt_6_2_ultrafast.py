"""GPT-6.2 Ultrafast allowlist + 3× promo through 2027-02-28 PT (#2375)."""

from __future__ import annotations

from datetime import date

import pytest
from httpx import ASGITransport, AsyncClient

from daari.config.settings import Settings
from daari.pricing import (
    cost_usd,
    resolve_service_tier_for_request,
    service_tier_factor,
)
from daari.router.capabilities import openai_model_cards, openai_ultrafast_capability
from daari.router.router import AppContext
from daari.server.app import create_app


@pytest.mark.parametrize("model", ("gpt-6.2-astra", "gpt-6.2-sol"))
def test_ultrafast_policy_allows_gpt_6_2_us(model: str):
    decision = resolve_service_tier_for_request(
        model=model, service_tier="ultrafast", region_pin="us"
    )
    assert decision.service_tier == "ultrafast"
    assert decision.warning is None


def test_ultrafast_policy_allows_gpt_6_2_sol_on_eu():
    decision = resolve_service_tier_for_request(
        model="gpt-6.2-sol", service_tier="ultrafast", region_pin="eu"
    )
    assert decision.service_tier == "ultrafast"
    assert decision.warning is None


def test_ultrafast_policy_downgrades_gpt_6_2_astra_on_eu():
    decision = resolve_service_tier_for_request(
        model="gpt-6.2-astra", service_tier="ultrafast", region_pin="eu"
    )
    assert decision.service_tier is None
    assert decision.warning == "ultrafast_eu_unsupported"


@pytest.mark.parametrize("model", ("gpt-6.2-astra", "gpt-6.2-sol"))
def test_gpt_6_2_ultrafast_promo_is_three_x_before_cutover(model: str):
    settings = Settings.model_validate(
        {"models": {"speed_lifecycle_as_of": "2027-02-28"}}
    )
    assert service_tier_factor("ultrafast", model, settings=settings) == 3.0
    standard = cost_usd(
        model, 1_000_000, 0, settings.pricing, fallback_per_1k=0.002
    )
    ultra = cost_usd(
        model,
        1_000_000,
        0,
        settings.pricing,
        fallback_per_1k=0.002,
        service_tier="ultrafast",
        now=date(2027, 2, 28),
    )
    assert ultra == pytest.approx(standard * 3.0)


@pytest.mark.parametrize("model", ("gpt-6.2-astra", "gpt-6.2-sol"))
def test_gpt_6_2_ultrafast_steps_up_to_six_x_on_cutover(model: str):
    settings = Settings.model_validate(
        {"models": {"speed_lifecycle_as_of": "2027-03-01"}}
    )
    assert service_tier_factor("ultrafast", model, settings=settings) == 6.0
    standard = cost_usd(
        model, 1_000_000, 0, settings.pricing, fallback_per_1k=0.002
    )
    ultra = cost_usd(
        model,
        1_000_000,
        0,
        settings.pricing,
        fallback_per_1k=0.002,
        service_tier="ultrafast",
        now=date(2027, 3, 1),
    )
    assert ultra == pytest.approx(standard * 6.0)


def test_legacy_ultrafast_models_stay_six_x_during_promo():
    settings = Settings.model_validate(
        {"models": {"speed_lifecycle_as_of": "2027-02-28"}}
    )
    for model in ("gpt-6.1-sol", "gpt-6-astra"):
        assert service_tier_factor("ultrafast", model, settings=settings) == 6.0


def test_catalog_advertises_ultrafast_for_gpt_6_2():
    for model in ("gpt-6.2-astra", "gpt-6.2-sol"):
        card = openai_ultrafast_capability(
            model, settings=Settings.model_validate(
                {"models": {"speed_lifecycle_as_of": "2027-02-28"}}
            )
        )
        assert card is not None
        ultra = card["ultrafast"]
        assert ultra["supported"] is True
        assert ultra["factor"] == pytest.approx(3.0)
    astra = openai_ultrafast_capability("gpt-6.2-astra")
    assert astra is not None
    assert astra["ultrafast"]["eu_supported"] is False
    sol = openai_ultrafast_capability("gpt-6.2-sol")
    assert sol is not None
    assert sol["ultrafast"]["eu_supported"] is True
    assert openai_ultrafast_capability("gpt-4o-mini") is None


def test_openai_model_cards_include_ultrafast_service_tier():
    settings = Settings.model_validate(
        {
            "models": {"speed_lifecycle_as_of": "2027-02-28"},
            "frontier": {
                "enabled": True,
                "providers": [
                    {"id": "openai", "model": "gpt-6.2-astra"},
                    {"id": "openai", "model": "gpt-6.2-sol"},
                    {"id": "openai", "model": "gpt-4o-mini"},
                ],
            },
        }
    )
    by_id = {card["id"]: card for card in openai_model_cards(settings)}
    assert by_id["gpt-6.2-astra"]["service_tier"]["ultrafast"]["supported"] is True
    assert by_id["gpt-6.2-astra"]["service_tier"]["ultrafast"]["eu_supported"] is False
    assert by_id["gpt-6.2-astra"]["service_tier"]["ultrafast"]["factor"] == pytest.approx(
        3.0
    )
    assert by_id["gpt-6.2-sol"]["service_tier"]["ultrafast"]["eu_supported"] is True
    assert "service_tier" not in by_id["gpt-4o-mini"]


@pytest.mark.asyncio
async def test_retrieve_does_not_advertise_ultrafast_on_unsupported_model():
    settings = Settings.model_validate({"frontier": {"enabled": False}})
    app = create_app(settings)
    app.state.ctx = AppContext.from_settings(settings)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        unsupported = await client.get("/v1/models/gpt-4o-mini")
        supported = await client.get("/v1/models/gpt-6.2-sol")
    assert unsupported.status_code == 200
    assert "service_tier" not in unsupported.json()
    assert supported.status_code == 200
    body = supported.json()
    assert body["service_tier"]["ultrafast"]["supported"] is True
