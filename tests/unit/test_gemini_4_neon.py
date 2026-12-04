"""Gemini 4 Neon catalog rates, capabilities, and xhigh (#2426)."""

from __future__ import annotations

from pathlib import Path

import pytest

from daari.config.settings import Settings
from daari.gateway.internal import InternalRequest, Message
from daari.gateway.sampling import ACCEPTED_REASONING_EFFORTS, SamplingParams
from daari.pricing import cost_usd, matching_model_key, resolve_price, service_tier_factor
from daari.router.capabilities import known_model_capabilities
from daari.router.frontier import FrontierExecutor

BUDGETS = Path("docs/developer/guides/configuration/budgets-frontier.md")
COMPARE = Path("docs/developer/resources/compare-litellm.md")


def test_neon_list_price_and_vendor_alias():
    settings = Settings()
    price = resolve_price(
        "models/gemini-4-neon", settings.pricing, fallback_per_1k=0.002
    )
    assert price.is_fallback is False
    assert price.input_per_1m == pytest.approx(3.00)
    assert price.output_per_1m == pytest.approx(15.00)
    assert price.cached_input_per_1m == pytest.approx(0.15)
    assert matching_model_key("models/gemini-4-neon", settings.pricing.models) == (
        "gemini-4-neon"
    )


def test_neon_key_beats_a_gemini_4_prefix():
    table = {
        "gemini-4": {"input_per_1m": 9.0, "output_per_1m": 9.0},
        "gemini-4-carbon": {"input_per_1m": 4.0, "output_per_1m": 20.0},
        "gemini-4-neon": {"input_per_1m": 3.0, "output_per_1m": 15.0},
    }
    assert matching_model_key("gemini-4-neon", table) == "gemini-4-neon"
    assert matching_model_key("models/gemini-4-neon", table) == "gemini-4-neon"
    assert matching_model_key("gemini-4-carbon", table) == "gemini-4-carbon"


def test_neon_uses_shared_service_tier_multipliers():
    settings = Settings()
    base = cost_usd(
        "gemini-4-neon",
        1_000_000,
        0,
        settings.pricing,
        fallback_per_1k=0.002,
    )
    priority = cost_usd(
        "models/gemini-4-neon",
        1_000_000,
        0,
        settings.pricing,
        fallback_per_1k=0.002,
        service_tier="priority",
    )
    flex = cost_usd(
        "gemini-4-neon",
        1_000_000,
        0,
        settings.pricing,
        fallback_per_1k=0.002,
        service_tier="flex",
    )
    assert base == pytest.approx(3.00)
    assert priority == pytest.approx(6.00)  # shared 2×, not Hydrogen 1.8×
    assert flex == pytest.approx(1.50)
    assert service_tier_factor("priority", "gemini-4-neon") == 2.0
    assert service_tier_factor("priority", "gemini-4-hydrogen") == 1.8


def test_neon_capabilities_match_carbon_and_hydrogen():
    neon = known_model_capabilities("gemini-4-neon")
    carbon = known_model_capabilities("gemini-4-carbon")
    hydrogen = known_model_capabilities("gemini-4-hydrogen")
    assert neon == carbon == hydrogen
    assert {"tools", "json", "vision", "audio", "long_context"} <= set(neon)
    assert known_model_capabilities("models/gemini-4-neon") == neon


def test_xhigh_is_accepted_and_forwarded_on_neon():
    assert "xhigh" in ACCEPTED_REASONING_EFFORTS
    params = SamplingParams.from_openai_body({"reasoning_effort": "xhigh"})
    assert params.reasoning_effort == "xhigh"
    assert params.openai_payload()["reasoning_effort"] == "xhigh"

    executor = FrontierExecutor(
        base_url="https://generativelanguage.googleapis.com/v1beta/openai",
        default_model="gemini-4-neon",
        api_key="test",
        provider="openai",
    )
    request = InternalRequest(
        messages=[Message(role="user", content="hi")],
        model="daari",
        sampling=SamplingParams(reasoning_effort="xhigh"),
    )
    payload = executor._openai_payload(request, stream=False)
    assert payload["model"] == "gemini-4-neon"
    assert payload["reasoning_effort"] == "xhigh"


def test_docs_mention_neon_next_to_carbon_argon_hydrogen():
    budgets = BUDGETS.read_text(encoding="utf-8")
    compare = COMPARE.read_text(encoding="utf-8")
    for model in (
        "gemini-4-carbon",
        "gemini-4-argon",
        "gemini-4-hydrogen",
        "gemini-4-neon",
    ):
        assert model in budgets
    assert "Neon" in compare
    assert "xhigh" in budgets
    assert "xhigh" in compare
