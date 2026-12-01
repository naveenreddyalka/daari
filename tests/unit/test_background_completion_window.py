"""Background Responses completion_window discounts (#2377)."""

from __future__ import annotations

from pathlib import Path

import pytest

from daari.config.settings import Settings
from daari.gateway.responses import ResponsesRequest
from daari.observability.spend import (
    EXPORT_FIELDS,
    GROUP_BY_DIMS,
    SpendContext,
    SpendLedger,
    export_dict,
)
from daari.pricing import (
    background_completion_window_factor,
    cost_usd,
    resolve_service_tier_for_request,
)

BUDGETS = Path("docs/developer/guides/configuration/budgets-frontier.md")


def test_completion_window_factors():
    assert background_completion_window_factor("2h") == pytest.approx(0.70)
    assert background_completion_window_factor("8h") == pytest.approx(0.60)
    assert background_completion_window_factor(None) == 1.0
    assert background_completion_window_factor("24h") == 1.0
    assert background_completion_window_factor("bogus") == 1.0


def test_background_window_discounts_standard_cost():
    settings = Settings()
    model = "gpt-6.2-sol"
    standard = cost_usd(model, 1_000_000, 0, settings.pricing, fallback_per_1k=0.002)
    two_h = cost_usd(
        model,
        1_000_000,
        0,
        settings.pricing,
        fallback_per_1k=0.002,
        completion_window="2h",
    )
    eight_h = cost_usd(
        model,
        1_000_000,
        0,
        settings.pricing,
        fallback_per_1k=0.002,
        completion_window="8h",
    )
    assert two_h == pytest.approx(standard * 0.70)
    assert eight_h == pytest.approx(standard * 0.60)


def test_gpt_6_2_flex_cleared_with_background_warning():
    for model in ("gpt-6.2-astra", "gpt-6.2-sol"):
        decision = resolve_service_tier_for_request(
            model=model, service_tier="flex", region_pin=None
        )
        assert decision.service_tier == "standard"
        assert decision.warning == "flex_unsupported_use_background"
        assert "service_tier" in decision.dropped_params


def test_flex_still_halves_non_gpt_6_2():
    decision = resolve_service_tier_for_request(
        model="gpt-4o-mini", service_tier="flex", region_pin=None
    )
    assert decision.service_tier == "flex"
    assert decision.warning is None
    settings = Settings()
    standard = cost_usd(
        "gpt-4o-mini", 1_000_000, 0, settings.pricing, fallback_per_1k=0.002
    )
    flex = cost_usd(
        "gpt-4o-mini",
        1_000_000,
        0,
        settings.pricing,
        fallback_per_1k=0.002,
        service_tier="flex",
    )
    assert flex == pytest.approx(standard * 0.5)


def test_responses_request_accepts_completion_window():
    body = ResponsesRequest.model_validate(
        {"model": "gpt-6.2-sol", "input": "hi", "background": True, "completion_window": "2h"}
    )
    assert body.background is True
    assert body.completion_window == "2h"


def test_spend_row_surfaces_completion_window(tmp_path):
    path = tmp_path / "spend.db"
    ledger = SpendLedger(path, enabled=True)
    assert "completion_window" in EXPORT_FIELDS
    assert "completion_window" in GROUP_BY_DIMS
    ledger.record(
        request_id="r1",
        model="gpt-6.2-sol",
        tier="L6",
        input_tokens=1000,
        output_tokens=0,
        cost_usd=0.0014,
        completion_window="2h",
    )
    rows = list(ledger.iter_rows(since="1970-01-01T00:00:00+00:00"))
    assert len(rows) == 1
    exported = export_dict(rows[0])
    assert exported["completion_window"] == "2h"
    ctx = SpendContext(completion_window="8h")
    assert ctx.completion_window == "8h"


def test_budgets_doc_mentions_background_window_discounts():
    text = BUDGETS.read_text(encoding="utf-8")
    assert "completion_window" in text
    assert "0.70" in text or "70%" in text or "−30%" in text or "-30%" in text
    assert "0.60" in text or "60%" in text or "−40%" in text or "-40%" in text
    assert "flex_unsupported_use_background" in text
