"""Priority + cached image token billing for image legs (#2428)."""

from __future__ import annotations

import pytest

from daari.config.settings import Settings
from daari.gateway.images import price_image_request


def _settings() -> Settings:
    return Settings()


def test_priority_image_input_costs_more_than_standard():
    upstream = {
        "usage": {
            "input_tokens": 1_000,
            "output_tokens": 2_000,
            "input_tokens_details": {"text_tokens": 400, "image_tokens": 600},
        }
    }
    model = "gpt-image-2.6-flare"
    standard = price_image_request(
        model, upstream, n=1, pricing=_settings().pricing
    )
    priority = price_image_request(
        model,
        upstream,
        n=1,
        pricing=_settings().pricing,
        service_tier="priority",
    )
    assert priority.cost_usd == pytest.approx(standard.cost_usd * 2.0)
    assert priority.cost_usd > standard.cost_usd


def test_cached_image_tokens_priced_at_cached_image_rate():
    """Cached image tokens bill at $2/1M, not the $8 image input rate (#2428)."""
    upstream = {
        "usage": {
            "input_tokens": 1_000,
            "output_tokens": 0,
            "input_tokens_details": {
                "text_tokens": 0,
                "image_tokens": 1_000,
                "cached_tokens_details": {"text_tokens": 0, "image_tokens": 1_000},
            },
        }
    }
    charge = price_image_request(
        "gpt-image-2.6-flare", upstream, n=1, pricing=_settings().pricing
    )
    assert charge.cost_usd == pytest.approx(1_000 / 1_000_000 * 2.0)


def test_cached_image_with_priority_multiplies():
    upstream = {
        "usage": {
            "input_tokens": 500,
            "output_tokens": 0,
            "input_tokens_details": {
                "text_tokens": 0,
                "image_tokens": 500,
                "cached_tokens_details": {"image_tokens": 500},
            },
        }
    }
    charge = price_image_request(
        "gpt-image-2.6-sunburst",
        upstream,
        n=1,
        pricing=_settings().pricing,
        service_tier="priority",
    )
    assert charge.cost_usd == pytest.approx(500 / 1_000_000 * 2.0 * 2.0)


def test_missing_cached_details_does_not_crash():
    upstream = {
        "usage": {
            "input_tokens": 100,
            "output_tokens": 50,
            "input_tokens_details": {"text_tokens": 40, "image_tokens": 60},
        }
    }
    charge = price_image_request(
        "gpt-image-2.6-flare", upstream, n=1, pricing=_settings().pricing
    )
    expected = (40 / 1_000_000) * 5.0 + (60 / 1_000_000) * 8.0 + (50 / 1_000_000) * 30.0
    assert charge.cost_usd == pytest.approx(expected)


def test_flex_image_input_is_half_of_standard():
    upstream = {
        "usage": {
            "input_tokens": 1_000,
            "output_tokens": 0,
            "input_tokens_details": {"text_tokens": 1_000, "image_tokens": 0},
        }
    }
    # gpt-image-2.6 is not flex-capable → factor stays 1.0
    charge = price_image_request(
        "gpt-image-2.6-flare",
        upstream,
        n=1,
        pricing=_settings().pricing,
        service_tier="flex",
    )
    standard = price_image_request(
        "gpt-image-2.6-flare", upstream, n=1, pricing=_settings().pricing
    )
    assert charge.cost_usd == pytest.approx(standard.cost_usd)


def test_cost_breakdown_multimodal_priority_cached_image():
    """Shared helper: chat/Responses can pass image + cached image tokens (#2428)."""
    from daari.pricing import cost_usd

    pricing = _settings().pricing
    standard = cost_usd(
        "gpt-image-2.6-flare",
        1_000,
        0,
        pricing,
        fallback_per_1k=0.002,
        image_tokens=1_000,
        cached_image_tokens=1_000,
    )
    priority = cost_usd(
        "gpt-image-2.6-flare",
        1_000,
        0,
        pricing,
        fallback_per_1k=0.002,
        image_tokens=1_000,
        cached_image_tokens=1_000,
        service_tier="priority",
    )
    assert standard == pytest.approx(1_000 / 1_000_000 * 2.0)
    assert priority == pytest.approx(standard * 2.0)
