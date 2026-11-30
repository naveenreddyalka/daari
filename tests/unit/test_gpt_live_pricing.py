"""GPT-Live-1.1 / GPT-Live-1 catalog duration rates (#2394)."""

from __future__ import annotations

from pathlib import Path

import pytest

from daari.config.settings import Settings, _DEFAULT_MODEL_PRICES
from daari.pricing import matching_model_key
from daari.router.capabilities import known_model_capabilities, openai_model_cards

BUDGETS = Path("docs/developer/guides/configuration/budgets-frontier.md")
COMPARE = Path("docs/developer/resources/compare-litellm.md")
ENTERPRISE = Path("docs/prd/ENTERPRISE.md")


@pytest.mark.parametrize("model", ("gpt-live-1.1", "gpt-live-1"))
def test_gpt_live_active_and_standby_per_minute_rates(model: str):
    settings = Settings()
    catalog = settings.pricing.models[model]
    assert catalog.usd_per_minute == pytest.approx(0.05)
    assert catalog.usd_per_minute_standby == pytest.approx(0.02)
    assert catalog.billing_unit == "per_minute"
    raw = _DEFAULT_MODEL_PRICES[model]
    assert raw["usd_per_minute"] == pytest.approx(0.05)
    assert raw["usd_per_minute_standby"] == pytest.approx(0.02)
    assert raw["billing_unit"] == "per_minute"


def test_gpt_live_longer_key_wins():
    settings = Settings()
    table = settings.pricing.models
    assert matching_model_key("gpt-live-1.1", table) == "gpt-live-1.1"
    assert matching_model_key("openai.gpt-live-1.1", table) == "gpt-live-1.1"
    assert matching_model_key("gpt-live-1", table) == "gpt-live-1"
    assert matching_model_key("openai.gpt-live-1-20261119", table) == "gpt-live-1"


@pytest.mark.parametrize("model", ("gpt-live-1.1", "gpt-live-1"))
def test_gpt_live_capabilities_mark_audio_live_modality(model: str):
    caps = known_model_capabilities(model)
    assert "audio" in caps
    assert "live" in caps


def test_gpt_live_models_cards_advertise_modalities_not_live_route():
    settings = Settings()
    cards = {c["id"]: c for c in openai_model_cards(settings)}
    for model in ("gpt-live-1.1", "gpt-live-1"):
        card = cards[model]
        assert "audio" in card["capabilities"]
        assert "live" in card["capabilities"]
        assert card["modalities"]["input"] == ["audio"]
        assert card["modalities"]["output"] == ["audio"]
        assert card.get("live_route") is not True
        assert "/v1/live" not in str(card)


def test_budgets_and_docs_note_live_watch_and_separate_tokens():
    budgets = BUDGETS.read_text(encoding="utf-8")
    assert "gpt-live-1.1" in budgets
    assert "0.05" in budgets and "0.02" in budgets
    assert "standby" in budgets.lower()
    assert "per-minute" in budgets.lower() or "per minute" in budgets.lower()
    lower = budgets.lower()
    assert "watch" in lower or "/v1/live" in budgets
    assert "token" in lower

    compare = COMPARE.read_text(encoding="utf-8")
    assert "gpt-live" in compare.lower() or "GPT-Live" in compare
    enterprise = ENTERPRISE.read_text(encoding="utf-8")
    assert "gpt-live" in enterprise.lower() or "Live" in enterprise
