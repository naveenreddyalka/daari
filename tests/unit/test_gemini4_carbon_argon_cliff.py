"""Hermetic pin: Gemini 4 Carbon/Argon list rates on/after 2026-12-01 (#2566)."""

from __future__ import annotations

from datetime import date, datetime, timezone
from pathlib import Path

import pytest

from daari.config.settings import Settings
from daari.pricing import resolve_price

ROOT = Path(__file__).resolve().parents[2]
BUDGETS = ROOT / "docs/developer/guides/configuration/budgets-frontier.md"

MODELS = (
    "gemini-4-carbon",
    "gemini-4-argon",
    "models/gemini-4-carbon",
    "models/gemini-4-argon",
)


def _frozen_price(model: str, now: date | datetime):
    settings = Settings()
    return resolve_price(
        model, settings.pricing, fallback_per_1k=0.002, now=now
    )


@pytest.mark.parametrize("model", MODELS)
def test_carbon_argon_intro_on_last_instant_before_cliff(model: str) -> None:
    intro = _frozen_price(model, date(2026, 11, 30))
    last_instant = _frozen_price(
        model, datetime(2026, 11, 30, 23, 59, 59, tzinfo=timezone.utc)
    )
    for price in (intro, last_instant):
        assert price.is_fallback is False
        assert price.input_per_1m == pytest.approx(2.0)
        assert price.output_per_1m == pytest.approx(10.0)
        assert price.cached_input_per_1m == pytest.approx(0.10)


@pytest.mark.parametrize("model", MODELS)
def test_carbon_argon_list_rates_on_and_after_cliff(model: str) -> None:
    for when in (
        date(2026, 12, 1),
        datetime(2026, 12, 1, tzinfo=timezone.utc),
        date(2026, 12, 16),
    ):
        listed = _frozen_price(model, when)
        assert listed.is_fallback is False
        assert listed.input_per_1m == pytest.approx(4.0)
        assert listed.output_per_1m == pytest.approx(20.0)
        assert listed.cached_input_per_1m == pytest.approx(0.20)


def test_budgets_table_lists_post_cliff_carbon_argon_rates() -> None:
    text = BUDGETS.read_text(encoding="utf-8")
    carbon = next(
        line for line in text.splitlines() if line.startswith("| `gemini-4-carbon`")
    )
    argon = next(
        line for line in text.splitlines() if line.startswith("| `gemini-4-argon`")
    )
    assert "| 4.00 |" in carbon
    assert "| 0.20 |" in carbon
    assert "| 20.00 |" in carbon
    assert "| 2.00 |" not in carbon
    assert "| 4.00 |" in argon
    assert "| 0.20 |" in argon
    assert "| 20.00 |" in argon
    assert "| 2.00 |" not in argon
    assert "2026-12-01" in carbon or "2026-12-01" in argon
