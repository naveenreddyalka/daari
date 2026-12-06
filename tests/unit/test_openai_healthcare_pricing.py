"""OpenAI healthcare model configuration catalog rates and capabilities (#2453)."""

from __future__ import annotations

from pathlib import Path

import pytest

from daari.config.settings import Settings, _DEFAULT_MODEL_PRICES
from daari.pricing import cost_usd, matching_model_key, model_supports_flex, resolve_price
from daari.router.capabilities import known_model_capabilities, openai_model_cards
from daari.router.param_compat import lookup_frontier_param_compat

BUDGETS = Path("docs/developer/guides/configuration/budgets-frontier.md")

HEALTHCARE_IDS = (
    "gpt-6.2-astra-healthcare",
    "gpt-6.2-sol-healthcare",
    "gpt-6-astra-healthcare",
    "gpt-6.1-sol-healthcare",
)

# Older healthcare ids publish ``-`` for cache writes — do not invent fields.
_NO_CACHE_WRITE_IDS = ("gpt-6-astra-healthcare", "gpt-6.1-sol-healthcare")


@pytest.mark.parametrize(
    "model,input_rate,output_rate,cached,write_30m,write_12h,above_in,above_out",
    [
        ("gpt-6.2-astra-healthcare", 8.0, 40.0, 0.40, 10.0, 20.0, 16.0, 60.0),
        ("gpt-6.2-sol-healthcare", 2.0, 10.0, 0.10, 2.50, 5.0, 4.0, 15.0),
        ("gpt-6-astra-healthcare", 10.0, 50.0, 1.00, None, None, 20.0, 75.0),
        ("gpt-6.1-sol-healthcare", 2.0, 10.0, 0.10, None, None, 4.0, 15.0),
    ],
)
def test_healthcare_standard_short_and_long_rates(
    model: str,
    input_rate: float,
    output_rate: float,
    cached: float,
    write_30m: float | None,
    write_12h: float | None,
    above_in: float,
    above_out: float,
):
    settings = Settings()
    price = resolve_price(model, settings.pricing, fallback_per_1k=0.002)
    assert price.is_fallback is False
    assert price.input_per_1m == pytest.approx(input_rate)
    assert price.output_per_1m == pytest.approx(output_rate)
    assert price.cached_input_per_1m == pytest.approx(cached)
    assert price.cache_write_30m_per_1m == (
        None if write_30m is None else pytest.approx(write_30m)
    )
    assert price.cache_write_12h_per_1m == (
        None if write_12h is None else pytest.approx(write_12h)
    )

    catalog = settings.pricing.models[model]
    assert catalog.input_threshold_tokens == 272_000
    assert catalog.above_input_per_1m == pytest.approx(above_in)
    assert catalog.above_output_per_1m == pytest.approx(above_out)
    assert catalog.supports_flex is False

    above = resolve_price(
        model,
        settings.pricing,
        fallback_per_1k=0.002,
        input_tokens=272_000,
    )
    assert above.input_per_1m == pytest.approx(above_in)
    assert above.output_per_1m == pytest.approx(above_out)


@pytest.mark.parametrize("model", _NO_CACHE_WRITE_IDS)
def test_older_healthcare_ids_do_not_invent_cache_write_fields(model: str):
    raw = _DEFAULT_MODEL_PRICES[model]
    for field in (
        "cache_write_30m_per_1m",
        "cache_write_12h_per_1m",
        "cache_write_1h_per_1m",
        "cache_write_per_1m",
    ):
        assert field not in raw, f"{model} must not invent {field}"

    settings = Settings()
    catalog = settings.pricing.models[model]
    assert catalog.cache_write_30m_per_1m is None
    assert catalog.cache_write_12h_per_1m is None
    assert catalog.cache_write_1h_per_1m is None
    assert catalog.cache_write_per_1m is None

    price = resolve_price(model, settings.pricing, fallback_per_1k=0.002)
    assert price.cache_write_30m_per_1m is None
    assert price.cache_write_12h_per_1m is None
    # Must not resolve to the parent's published write columns via prefix.
    parent = model.removesuffix("-healthcare")
    parent_price = resolve_price(parent, settings.pricing, fallback_per_1k=0.002)
    assert parent_price.cache_write_30m_per_1m is not None
    assert price.cache_write_30m_per_1m != parent_price.cache_write_30m_per_1m


def test_healthcare_longer_key_wins_over_parent_prefix():
    settings = Settings()
    table = settings.pricing.models
    assert matching_model_key("gpt-6.2-astra-healthcare", table) == "gpt-6.2-astra-healthcare"
    assert matching_model_key("gpt-6.2-sol-healthcare", table) == "gpt-6.2-sol-healthcare"
    assert matching_model_key("gpt-6-astra-healthcare", table) == "gpt-6-astra-healthcare"
    assert matching_model_key("gpt-6.1-sol-healthcare", table) == "gpt-6.1-sol-healthcare"
    assert matching_model_key("openai.gpt-6.2-astra-healthcare", table) == (
        "gpt-6.2-astra-healthcare"
    )
    # Parents remain distinct.
    assert matching_model_key("gpt-6.2-astra", table) == "gpt-6.2-astra"
    assert matching_model_key("gpt-6-astra", table) == "gpt-6-astra"


@pytest.mark.parametrize("model", HEALTHCARE_IDS)
def test_healthcare_fast_multiplier_is_2x(model: str):
    settings = Settings()
    standard = cost_usd(
        model,
        1_000_000,
        1_000_000,
        settings.pricing,
        fallback_per_1k=0.002,
    )
    fast = cost_usd(
        model,
        1_000_000,
        1_000_000,
        settings.pricing,
        fallback_per_1k=0.002,
        service_tier="fast",
    )
    assert fast == pytest.approx(standard * 2.0)
    assert model_supports_flex(model, pricing=settings.pricing) is False


@pytest.mark.parametrize("model", HEALTHCARE_IDS)
def test_healthcare_capabilities_and_param_compat_match_parent(model: str):
    caps = known_model_capabilities(model)
    assert {"tools", "json", "vision", "audio", "long_context"} <= set(caps)

    entry = lookup_frontier_param_compat(model)
    assert entry is not None
    assert {"temperature", "top_p", "logprobs"} <= set(entry.unsupported_params)
    assert entry.tools_transport == "responses"

    parent = model.removesuffix("-healthcare")
    parent_entry = lookup_frontier_param_compat(parent)
    assert parent_entry is not None
    assert entry.unsupported_params == parent_entry.unsupported_params
    assert entry.tools_transport == parent_entry.tools_transport
    assert entry.reasoning_effort_floor == parent_entry.reasoning_effort_floor
    assert entry.system_as_developer == parent_entry.system_as_developer


def test_healthcare_models_cards_mark_flex_unsupported():
    settings = Settings()
    cards = {c["id"]: c for c in openai_model_cards(settings)}
    for model in HEALTHCARE_IDS:
        card = cards[model]
        assert {"tools", "json", "vision", "audio", "long_context"} <= set(
            card["capabilities"]
        )
        assert card["service_tier"]["flex"]["supported"] is False


def test_healthcare_promo_window_documented():
    """Promo at least through 2026-12-31; no invented post-promo baseline."""
    for model in HEALTHCARE_IDS:
        raw = _DEFAULT_MODEL_PRICES[model]
        # Without published post-promo list rates, do not invent baseline.
        assert "baseline" not in raw
        # Window marker when present must not end before 2026-12-31.
        if "effective_to" in raw:
            assert raw["effective_to"] >= "2026-12-31"

    budgets = BUDGETS.read_text(encoding="utf-8")
    for model in HEALTHCARE_IDS:
        assert model in budgets
    assert "2026-12-31" in budgets
    assert "healthcare" in budgets.lower()
