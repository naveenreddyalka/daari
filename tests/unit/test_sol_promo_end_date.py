"""Pin Sol promo end-date honesty — official end is 2026-11-30 (#2393)."""

from __future__ import annotations

from pathlib import Path

import pytest

from daari.config.settings import Settings, _DEFAULT_MODEL_PRICES

ROOT = Path(__file__).resolve().parents[2]
SETTINGS = ROOT / "daari/config/settings.py"
BUDGETS = ROOT / "docs/developer/guides/configuration/budgets-frontier.md"
ENTERPRISE = ROOT / "docs/prd/ENTERPRISE.md"
COMPARE = ROOT / "docs/developer/resources/compare-litellm.md"

# Ops/source files that must not reintroduce the stale community date.
_PINNED_SOURCES = (SETTINGS, BUDGETS, ENTERPRISE, COMPARE)


def test_default_catalog_keeps_promo_rates_with_nov30_window():
    for key in ("gpt-5.6", "gpt-5.6-sol"):
        entry = _DEFAULT_MODEL_PRICES[key]
        assert entry["input_per_1m"] == pytest.approx(4.0)
        assert entry["output_per_1m"] == pytest.approx(20.0)
        assert entry["cached_input_per_1m"] == pytest.approx(0.40)
        assert entry["effective_to"] == "2026-11-30"
        baseline = entry["baseline"]
        assert baseline["input_per_1m"] == pytest.approx(5.0)
        assert baseline["output_per_1m"] == pytest.approx(30.0)
        assert baseline["cached_input_per_1m"] == pytest.approx(0.50)


def test_settings_resolve_matches_catalog_window():
    settings = Settings()
    for key in ("gpt-5.6", "gpt-5.6-sol"):
        assert settings.pricing.models[key].effective_to == "2026-11-30"


def test_stale_2026_11_21_sol_expiry_absent_from_ops_sources():
    """Fail if the pre-card community date reappears next to Sol pricing copy."""
    for path in _PINNED_SOURCES:
        text = path.read_text(encoding="utf-8")
        # Narrow: only flag when 11-21 appears near Sol / gpt-5.6 pricing context.
        lower = text.lower()
        if "2026-11-21" not in text:
            continue
        for idx in [i for i in range(len(text)) if text.startswith("2026-11-21", i)]:
            window = lower[max(0, idx - 120) : idx + 140]
            sol_context = any(
                token in window
                for token in ("sol", "gpt-5.6", "promo", "effective_to", "baseline")
            )
            assert not sol_context, (
                f"{path.relative_to(ROOT)} still cites 2026-11-21 near Sol/promo copy"
            )


def test_docs_name_corrected_nov30_window():
    budgets = BUDGETS.read_text(encoding="utf-8")
    assert "2026-11-30" in budgets
    assert "gpt-5.6" in budgets
    enterprise = ENTERPRISE.read_text(encoding="utf-8")
    assert "2026-11-30" in enterprise
    settings_src = SETTINGS.read_text(encoding="utf-8")
    assert "2026-11-30" in settings_src
    assert "2026-11-21" not in settings_src
