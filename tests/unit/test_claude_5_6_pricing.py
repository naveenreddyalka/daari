"""Claude Opus/Sonnet 5.6 catalog rates, matching, thinking, and ZDR (#2739)."""

from __future__ import annotations

from pathlib import Path

import pytest

from daari.config.settings import Settings
from daari.gateway.internal import InternalRequest, Message, SamplingParams
from daari.pricing import cost_usd, matching_model_key, resolve_price
from daari.router.capabilities import (
    anthropic_capabilities,
    anthropic_model_line,
    anthropic_thinking_disabled_supported,
    is_retention_required_model,
    known_model_capabilities,
)
from daari.router.frontier import FrontierExecutor
from daari.router.param_compat import (
    apply_frontier_param_compat,
    lookup_frontier_param_compat,
)

BUDGETS = Path("docs/developer/guides/configuration/budgets-frontier.md")


def test_claude_opus_5_6_pricing_rates():
    settings = Settings()
    price = resolve_price("claude-opus-5-6", settings.pricing, fallback_per_1k=0.002)
    assert price.is_fallback is False
    assert price.input_per_1m == pytest.approx(4.0)
    assert price.output_per_1m == pytest.approx(20.0)
    assert price.cached_input_per_1m == pytest.approx(0.20)
    assert price.cache_write_1h_per_1m == pytest.approx(8.00)


def test_claude_sonnet_5_6_pricing_rates():
    settings = Settings()
    price = resolve_price("claude-sonnet-5-6", settings.pricing, fallback_per_1k=0.002)
    assert price.is_fallback is False
    assert price.input_per_1m == pytest.approx(2.0)
    assert price.output_per_1m == pytest.approx(10.0)
    assert price.cached_input_per_1m == pytest.approx(0.10)
    assert price.cache_write_1h_per_1m == pytest.approx(4.00)


@pytest.mark.parametrize(
    "model",
    (
        "claude-opus-5-6-20261221",
        "anthropic.claude-opus-5-6",
        "anthropic.claude-opus-5-6-20261221",
    ),
)
def test_claude_opus_5_6_dated_and_vendor_ids_are_not_fallback(model):
    settings = Settings()
    price = resolve_price(model, settings.pricing, fallback_per_1k=0.002)
    assert price.is_fallback is False
    assert price.input_per_1m == pytest.approx(4.0)
    assert price.cached_input_per_1m == pytest.approx(0.20)


@pytest.mark.parametrize(
    "model",
    (
        "claude-sonnet-5-6-20261221",
        "anthropic.claude-sonnet-5-6",
        "anthropic.claude-sonnet-5-6-20261221",
    ),
)
def test_claude_sonnet_5_6_dated_and_vendor_ids_are_not_fallback(model):
    settings = Settings()
    price = resolve_price(model, settings.pricing, fallback_per_1k=0.002)
    assert price.is_fallback is False
    assert price.input_per_1m == pytest.approx(2.0)
    assert price.cached_input_per_1m == pytest.approx(0.10)


def test_claude_5_6_keys_do_not_collide_with_5_or_5_5():
    settings = Settings()
    table = settings.pricing.models
    assert matching_model_key("claude-opus-5-6", table) == "claude-opus-5-6"
    assert matching_model_key("claude-opus-5-6-20261221", table) == "claude-opus-5-6"
    assert matching_model_key("anthropic.claude-opus-5-6", table) == "claude-opus-5-6"
    assert matching_model_key("claude-sonnet-5-6", table) == "claude-sonnet-5-6"
    assert matching_model_key("claude-sonnet-5-6-20261221", table) == "claude-sonnet-5-6"
    assert matching_model_key("anthropic.claude-sonnet-5-6", table) == "claude-sonnet-5-6"
    assert matching_model_key("claude-opus-5", table) == "claude-opus-5"
    assert matching_model_key("claude-opus-5-5", table) == "claude-opus-5-5"
    assert matching_model_key("claude-sonnet-5", table) == "claude-sonnet-5"
    assert matching_model_key("claude-sonnet-5-5", table) == "claude-sonnet-5-5"
    # Collision today: 5.6 currently bills as the 5.0 family.
    opus5 = resolve_price("claude-opus-5", settings.pricing, fallback_per_1k=0.002)
    opus56 = resolve_price("claude-opus-5-6", settings.pricing, fallback_per_1k=0.002)
    assert opus56.input_per_1m != opus5.input_per_1m
    sonnet5 = resolve_price("claude-sonnet-5", settings.pricing, fallback_per_1k=0.002)
    sonnet56 = resolve_price("claude-sonnet-5-6", settings.pricing, fallback_per_1k=0.002)
    assert sonnet56.cached_input_per_1m != sonnet5.cached_input_per_1m


def test_claude_opus_5_6_cache_write_cost():
    settings = Settings()
    usd = cost_usd(
        "claude-opus-5-6",
        input_tokens=0,
        output_tokens=0,
        pricing=settings.pricing,
        fallback_per_1k=0.002,
        cache_write_tokens=1_000_000,
        cache_ttl="1h",
    )
    assert usd == pytest.approx(8.00)


def test_claude_sonnet_5_6_cache_write_cost():
    settings = Settings()
    usd = cost_usd(
        "claude-sonnet-5-6",
        input_tokens=0,
        output_tokens=0,
        pricing=settings.pricing,
        fallback_per_1k=0.002,
        cache_write_tokens=1_000_000,
        cache_ttl="1h",
    )
    assert usd == pytest.approx(4.00)


def test_claude_5_6_capabilities_and_line():
    opus = known_model_capabilities("claude-opus-5-6")
    sonnet = known_model_capabilities("claude-sonnet-5-6")
    assert {"tools", "json", "vision", "long_context"} <= set(opus)
    assert {"tools", "json", "vision", "long_context"} <= set(sonnet)
    assert known_model_capabilities("anthropic.claude-opus-5-6") == opus
    assert known_model_capabilities("anthropic.claude-sonnet-5-6") == sonnet
    assert anthropic_model_line("claude-opus-5-6") == "opus"
    assert anthropic_model_line("anthropic.claude-opus-5-6-20261221") == "opus"
    assert anthropic_model_line("claude-sonnet-5-6") == "sonnet"
    assert anthropic_model_line("anthropic.claude-sonnet-5-6-20261221") == "sonnet"


@pytest.mark.parametrize("model", ("claude-opus-5-6", "claude-sonnet-5-6"))
def test_claude_5_6_param_compat_strips_samplers(model):
    entry = lookup_frontier_param_compat(model)
    assert entry is not None
    assert entry.unsupported_params >= frozenset({"temperature", "top_p", "top_k"})
    assert lookup_frontier_param_compat(f"anthropic.{model}") is entry

    payload = {
        "model": model,
        "temperature": 0.9,
        "top_p": 0.8,
        "top_k": 40,
        "max_tokens": 1024,
    }
    result = apply_frontier_param_compat(payload, model)
    assert "temperature" not in payload
    assert "top_p" not in payload
    assert "top_k" not in payload
    assert payload["max_tokens"] == 1024
    for name in ("temperature", "top_p", "top_k"):
        assert name in result.dropped_params


def test_claude_5_and_5_5_pricing_and_compat_stay_distinct():
    settings = Settings()
    opus5 = resolve_price("claude-opus-5", settings.pricing, fallback_per_1k=0.002)
    assert opus5.is_fallback is False
    assert opus5.input_per_1m == pytest.approx(5.0)
    opus55 = resolve_price("claude-opus-5-5", settings.pricing, fallback_per_1k=0.002)
    assert opus55.is_fallback is False
    assert opus55.input_per_1m == pytest.approx(4.0)
    assert lookup_frontier_param_compat("claude-opus-5") is None
    assert lookup_frontier_param_compat("claude-sonnet-5") is None
    assert lookup_frontier_param_compat("claude-opus-5-5") is not None
    assert lookup_frontier_param_compat("claude-sonnet-5-5") is not None


def test_sonnet_5_6_thinking_always_on():
    assert anthropic_thinking_disabled_supported("claude-sonnet-5-6") is False
    assert anthropic_thinking_disabled_supported("anthropic.claude-sonnet-5-6") is False
    caps = anthropic_capabilities("claude-sonnet-5-6")
    assert caps["thinking"]["types"]["disabled"]["supported"] is False
    assert caps["thinking"]["default_effort"] == "medium"
    # 5.5 still accepts disabled.
    assert anthropic_thinking_disabled_supported("claude-sonnet-5-5") is True


def test_sonnet_5_6_disabled_thinking_is_remapped_not_emitted():
    payload = {
        "model": "claude-sonnet-5-6",
        "messages": [{"role": "user", "content": "hi"}],
        "max_tokens": 64,
        "thinking": {"type": "disabled"},
    }
    apply_frontier_param_compat(payload, "claude-sonnet-5-6")
    assert payload["thinking"]["type"] != "disabled"
    assert payload.get("output_config", {}).get("effort") == "medium"


def test_sonnet_5_6_effort_none_does_not_disable_thinking():
    executor = FrontierExecutor(
        base_url="https://api.anthropic.com",
        default_model="claude-sonnet-5-6",
        api_key="sk-ant-test",
        provider="anthropic",
    )
    request = InternalRequest(
        messages=[Message(role="user", content="hi")],
        model="claude-sonnet-5-6",
        sampling=SamplingParams(max_tokens=64, reasoning_effort="none"),
    )
    payload = executor._anthropic_payload(request, stream=False)
    thinking = payload.get("thinking") or {}
    assert thinking.get("type") != "disabled"
    effort = (payload.get("output_config") or {}).get("effort")
    assert effort != "none"
    assert effort == "medium"

    raw = {
        "model": "claude-sonnet-5-6",
        "messages": [{"role": "user", "content": "hi"}],
        "max_tokens": 64,
        "thinking": {"type": "adaptive"},
        "output_config": {"effort": "none"},
    }
    apply_frontier_param_compat(raw, "claude-sonnet-5-6")
    assert raw["thinking"]["type"] != "disabled"
    assert raw["output_config"]["effort"] == "medium"


def test_sonnet_5_6_omitted_effort_defaults_to_medium():
    payload = {
        "model": "claude-sonnet-5-6",
        "messages": [{"role": "user", "content": "hi"}],
        "max_tokens": 64,
    }
    apply_frontier_param_compat(payload, "claude-sonnet-5-6")
    assert payload.get("output_config", {}).get("effort") == "medium"
    thinking = payload.get("thinking") or {}
    assert thinking.get("type") != "disabled"


def test_opus_5_6_zdr_not_required_but_default_retention_visible():
    assert is_retention_required_model("claude-opus-5-6") is False
    assert is_retention_required_model("anthropic.claude-opus-5-6") is False
    caps = anthropic_capabilities("claude-opus-5-6")
    retention = caps.get("retention") or {}
    assert retention.get("required") is not True
    assert retention.get("default_days") == 30 or retention.get("min_days") == 30
    assert retention.get("zero_data_retention") is True
    from daari.gateway.provider_prefs import ProviderPreferences, require_zdr_retention_ok

    require_zdr_retention_ok(
        ProviderPreferences(zdr=True),
        "claude-opus-5-6",
        authorized=(),
    )


def test_opus_5_6_does_not_inherit_opus_5_fast_preview():
    caps = anthropic_capabilities("claude-opus-5-6")
    speed = caps.get("speed")
    assert speed is None or speed.get("fast", {}).get("supported") is not True


def test_budgets_frontier_docs_pin_claude_5_6():
    text = BUDGETS.read_text(encoding="utf-8")
    assert "claude-opus-5-6" in text
    assert "claude-sonnet-5-6" in text
    assert "4.00" in text or "$4" in text
    assert "2.00" in text or "$2" in text


_CLAUDE_56_IDS = tuple(
    variant
    for base in ("claude-opus-5-6", "claude-sonnet-5-6")
    for variant in (base, f"{base}-20261221", f"anthropic.{base}")
)


def _claude_executor(model: str) -> FrontierExecutor:
    return FrontierExecutor(
        base_url="https://api.anthropic.com",
        default_model=model,
        api_key="sk-ant-test",
        provider="anthropic",
    )


@pytest.mark.parametrize("model", _CLAUDE_56_IDS)
@pytest.mark.parametrize("kind", ("disabled", "between_tools"))
def test_claude_5_6_unsupported_thinking_types_become_adaptive(model, kind):
    payload = {"model": model, "thinking": {"type": kind}}
    result = apply_frontier_param_compat(payload, model)
    assert payload["thinking"] == {"type": "adaptive"}
    assert f"thinking.{kind}" in result.dropped_params
    assert any(kind in warning for warning in result.warnings)


@pytest.mark.parametrize("model", _CLAUDE_56_IDS)
def test_claude_5_6_budget_thinking_becomes_adaptive_effort(model):
    payload = {"model": model, "thinking": {"type": "enabled", "budget_tokens": 16000}}
    result = apply_frontier_param_compat(payload, model)
    assert payload["thinking"] == {"type": "adaptive"}
    assert payload["output_config"]["effort"] == "high"
    assert "budget_tokens" in result.dropped_params
    assert any("budget_tokens" in warning for warning in result.warnings)


@pytest.mark.parametrize("model", ("claude-opus-5-6", "claude-sonnet-5-6"))
@pytest.mark.parametrize(
    "choice",
    (
        {"type": "any"},
        {"type": "tool", "name": "lookup"},
        "required",
        {"type": "function", "function": {"name": "lookup"}},
    ),
)
def test_claude_5_6_forced_tool_choice_becomes_auto(model, choice):
    executor = _claude_executor(model)
    request = InternalRequest(
        messages=[Message(role="user", content="hi")],
        model=model,
        tools=[{"type": "function", "function": {"name": "lookup", "parameters": {}}}],
        sampling=SamplingParams(max_tokens=64, tool_choice=choice),
    )
    payload = executor._anthropic_payload(request, stream=False)
    assert payload["tool_choice"] == {"type": "auto"}
    assert "tool_choice" in executor.last_param_compat.dropped_params


def test_opus_5_6_effort_none_does_not_disable_thinking():
    executor = _claude_executor("claude-opus-5-6")
    request = InternalRequest(
        messages=[Message(role="user", content="hi")],
        model="claude-opus-5-6",
        sampling=SamplingParams(max_tokens=64, reasoning_effort="none"),
    )
    payload = executor._anthropic_payload(request, stream=False)
    assert (payload.get("thinking") or {}).get("type") != "disabled"

    raw = {"model": "claude-opus-5-6", "output_config": {"effort": "none"}}
    apply_frontier_param_compat(raw, "claude-opus-5-6")
    assert (raw.get("thinking") or {}).get("type") != "disabled"
    assert raw["output_config"]["effort"] != "none"


def test_opus_5_6_thinking_disabled_unsupported():
    assert anthropic_thinking_disabled_supported("claude-opus-5-6") is False
    assert anthropic_thinking_disabled_supported("anthropic.claude-opus-5-6") is False
    caps = anthropic_capabilities("claude-opus-5-6")
    assert caps["thinking"]["types"]["disabled"]["supported"] is False
    assert anthropic_thinking_disabled_supported("claude-opus-5-5") is True


def test_titles_display_beta_is_not_added_without_client_header():
    from daari.router.anthropic_messages import anthropic_headers_for_request

    request = InternalRequest(
        messages=[Message(role="user", content="hi")],
        model="claude-opus-5-6",
        sampling=SamplingParams(max_tokens=64, thinking={"type": "adaptive", "display": "titles"}),
    )
    headers = anthropic_headers_for_request("sk-ant-test", request)
    assert "thinking-display-titles-2026-12-01" not in headers.get("anthropic-beta", "")
