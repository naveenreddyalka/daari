"""Real token counts and per-model pricing (#156, #157).

Every token count used to be `len(chars) // 4` and every cost used one flat
rate, so the savings report, budgets, and spend gauges were all estimates of an
estimate. Providers report usage; read it.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import date

import httpx
import pytest

from daari.config.settings import PricingSettings, Settings
from daari.gateway.internal import DaariMeta, InternalRequest, InternalResponse, Message
from daari.observability.usage import UsageLedger
from daari.pricing import cost_usd, resolve_price
from daari.router.frontier import FrontierExecutor
from daari.router.router import OllamaExecutor


def _request(text: str = "hello") -> InternalRequest:
    return InternalRequest(messages=[Message(role="user", content=text)], model="daari")


# --- provider-reported usage ------------------------------------------------


@pytest.mark.asyncio
async def test_ollama_execute_captures_reported_token_counts(monkeypatch):
    """Ollama returns prompt_eval_count/eval_count; they must not be discarded."""
    captured = {
        "message": {"content": "hi there"},
        "prompt_eval_count": 41,
        "eval_count": 7,
    }

    class _Response:
        status_code = 200

        def json(self):
            return captured

    class _Client:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def post(self, *args, **kwargs):
            return _Response()

    monkeypatch.setattr("daari.router.router.httpx.AsyncClient", lambda **kw: _Client())
    executor = OllamaExecutor(base_url="http://test", default_model="llama3.2:3b")
    response = await executor.execute(_request())
    assert response.daari_meta.input_tokens == 41
    assert response.daari_meta.output_tokens == 7
    assert response.daari_meta.usage_estimated is False


@pytest.mark.asyncio
async def test_frontier_execute_captures_usage():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": "frontier answer"}}],
                "usage": {"prompt_tokens": 120, "completion_tokens": 34},
            },
        )

    executor = FrontierExecutor(
        base_url="http://frontier.test",
        default_model="gpt-4o",
        api_key="sk-test",
        transport=httpx.MockTransport(handler),
    )
    response = await executor.execute(_request(), escalated_from="L3", local_confidence=0.2)
    assert response.daari_meta.input_tokens == 120
    assert response.daari_meta.output_tokens == 34
    assert response.daari_meta.usage_estimated is False


@pytest.mark.asyncio
async def test_missing_usage_falls_back_to_estimate_and_is_flagged():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"choices": [{"message": {"content": "no usage here"}}]})

    executor = FrontierExecutor(
        base_url="http://frontier.test",
        default_model="gpt-4o",
        api_key="sk-test",
        transport=httpx.MockTransport(handler),
    )
    response = await executor.execute(_request(), escalated_from="L3", local_confidence=0.2)
    assert response.daari_meta.usage_estimated is True
    assert response.daari_meta.output_tokens is not None, "an estimate is still recorded"


# --- ledger schema and migration -------------------------------------------


def test_ledger_records_tokens_model_and_provider(tmp_path):
    ledger = UsageLedger(tmp_path / "ledger.sqlite3")
    ledger.record(
        tier="L6",
        prompt_chars=400,
        completion_chars=80,
        input_tokens=100,
        output_tokens=20,
        model="gpt-4o",
        provider="openai",
    )
    ledger.flush()
    with sqlite3.connect(ledger.path) as conn:
        row = conn.execute(
            "SELECT model, provider, input_tokens, output_tokens FROM usage WHERE tier = 'L6'"
        ).fetchone()
    assert row == ("gpt-4o", "openai", 100, 20)


def test_ledger_migrates_a_pre_token_database(tmp_path):
    """An existing ledger from before this change must keep working."""
    path = tmp_path / "old.sqlite3"
    with sqlite3.connect(path) as conn:
        conn.executescript(
            """
            CREATE TABLE usage (
                day TEXT NOT NULL, tier TEXT NOT NULL,
                requests INTEGER NOT NULL DEFAULT 0,
                cache_hits INTEGER NOT NULL DEFAULT 0,
                prompt_chars INTEGER NOT NULL DEFAULT 0,
                completion_chars INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (day, tier)
            );
            CREATE TABLE client_usage (
                day TEXT NOT NULL, client_id TEXT NOT NULL, tier TEXT NOT NULL,
                requests INTEGER NOT NULL DEFAULT 0,
                cache_hits INTEGER NOT NULL DEFAULT 0,
                prompt_chars INTEGER NOT NULL DEFAULT 0,
                completion_chars INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (day, client_id, tier)
            );
            INSERT INTO usage (day, tier, requests, prompt_chars, completion_chars)
            VALUES ('2026-01-01', 'L3', 5, 1000, 500);
            """
        )
    ledger = UsageLedger(path)
    assert ledger.enabled, "migration must not disable the ledger"
    ledger.record(tier="L3", input_tokens=10, output_tokens=5, model="llama3.2:3b")
    report = ledger.report(days=100000)
    assert report["enabled"] is True
    assert report["totals"]["requests"] >= 6, "pre-existing rows must survive"


# --- per-model pricing ------------------------------------------------------


def test_resolve_price_prefers_exact_model_entry():
    pricing = PricingSettings(
        models={"gpt-4o": {"input_per_1m": 2.5, "output_per_1m": 10.0}}
    )
    price = resolve_price("gpt-4o", pricing, fallback_per_1k=0.002)
    assert price.input_per_1m == 2.5
    assert price.output_per_1m == 10.0


def test_resolve_price_falls_back_for_unknown_model():
    pricing = PricingSettings(models={})
    price = resolve_price("some-new-model", pricing, fallback_per_1k=0.002)
    # 0.002 per 1k tokens == 2.00 per 1M, applied to both directions.
    assert price.input_per_1m == pytest.approx(2.0)
    assert price.output_per_1m == pytest.approx(2.0)
    assert price.is_fallback is True


def test_cost_uses_direction_specific_rates():
    pricing = PricingSettings(
        models={"gpt-4o": {"input_per_1m": 2.5, "output_per_1m": 10.0}}
    )
    # 1M input + 1M output should not be priced at a single blended rate.
    usd = cost_usd("gpt-4o", 1_000_000, 1_000_000, pricing, fallback_per_1k=0.002)
    assert usd == pytest.approx(12.5)


def test_flat_rate_is_still_honoured_when_no_table_configured():
    pricing = PricingSettings(models={})
    usd = cost_usd("anything", 500_000, 500_000, pricing, fallback_per_1k=0.002)
    assert usd == pytest.approx(2.0)


def test_ledger_spend_uses_per_model_pricing(tmp_path):
    ledger = UsageLedger(tmp_path / "ledger.sqlite3")
    pricing = PricingSettings(
        models={
            "cheap-model": {"input_per_1m": 1.0, "output_per_1m": 1.0},
            "pricey-model": {"input_per_1m": 100.0, "output_per_1m": 100.0},
        }
    )
    ledger.record(tier="L6", input_tokens=1_000_000, output_tokens=0, model="cheap-model")
    ledger.record(tier="L6", input_tokens=1_000_000, output_tokens=0, model="pricey-model")
    spend = ledger.frontier_spend_usd(pricing=pricing, fallback_per_1k=0.002)
    assert spend == pytest.approx(101.0), "each model must be priced at its own rate"


def test_doctor_warns_about_unpriced_frontier_model():
    from daari.pricing import pricing_warnings

    settings = Settings()
    settings.frontier.enabled = True
    settings.frontier.model = "brand-new-model"
    settings.pricing.models = {}
    warnings = pricing_warnings(settings)
    assert any("brand-new-model" in warning for warning in warnings)


def test_default_pricing_table_covers_the_default_frontier_model():
    settings = Settings()
    price = resolve_price(
        settings.frontier.model, settings.pricing, fallback_per_1k=0.002
    )
    assert price.is_fallback is False, "the shipped default model should be priced"


def test_shipped_legacy_prices_are_unchanged():
    settings = Settings()
    expected = {
        "gpt-4o": (2.50, 10.00, 1.25),
        "gpt-4o-mini": (0.15, 0.60, 0.075),
        "claude-3-5-sonnet": (3.00, 15.00, None),
        "claude-3-5-haiku": (0.80, 4.00, None),
        "claude-3-opus": (15.00, 75.00, None),
    }
    for model, (inp, out, cached) in expected.items():
        price = resolve_price(model, settings.pricing, fallback_per_1k=0.002)
        assert price.is_fallback is False
        assert price.input_per_1m == pytest.approx(inp)
        assert price.output_per_1m == pytest.approx(out)
        assert price.cached_input_per_1m == (
            pytest.approx(cached) if cached is not None else None
        )


def test_resolve_price_covers_september_2026_frontier_lineup():
    """List prices as published on 2026-09-07 (see budgets-frontier.md)."""
    settings = Settings()
    expected = {
        # https://platform.claude.com/docs/en/models/fable-5-1/overview
        "claude-fable-5-1": (10.0, 50.0, 0.25),
        # https://platform.claude.com/docs/en/release-notes/overview (#2204)
        "claude-fable-5-2": (8.0, 40.0, 0.20),
        "claude-mythos-5-2": (8.0, 40.0, 0.20),
        # https://platform.claude.com/docs/en/about-claude/pricing
        "claude-opus-5": (5.0, 25.0, 0.50),
        "claude-sonnet-5": (2.0, 10.0, 0.20),
        "claude-haiku-4-5": (1.0, 5.0, 0.10),
        # OpenAI API price table, standard short-context tier
        "gpt-6-astra": (10.0, 50.0, 1.00),
        "gpt-6.1-sol": (2.0, 10.0, 0.10),
        "gpt-6.1-terra": (1.0, 5.0, 0.05),
        # Baseline $5/$30 once the promo ends 2026-11-30 (#2297 / #2468).
        "gpt-5.6": (5.0, 30.0, 0.50),
        "gpt-5.6-sol": (5.0, 30.0, 0.50),
        "gpt-5.6-terra": (2.0, 12.0, 0.20),
        "gpt-5.6-luna": (0.20, 1.20, 0.02),
        # https://ai.google.dev/gemini-api/docs/pricing — intro rate through 2026-12-31
        "gemini-3.8-flash": (0.75, 3.75, 0.075),
        # https://aistudio.google.com/docs/pricing — list from 2026-12-01; intro
        # $2/$10/$0.10 cache through 2026-11-30 via effective_to (#2469)
        "gemini-4-carbon": (4.0, 20.0, 0.20),
        "gemini-4-argon": (4.0, 20.0, 0.20),
        "gemini-4-hydrogen": (1.50, 7.50, 0.075),
        "gemini-4-neon": (3.00, 15.00, 0.15),
    }
    for model, (inp, out, cached) in expected.items():
        price = resolve_price(
            model, settings.pricing, fallback_per_1k=0.002, now=date(2026, 12, 1)
        )
        assert price.is_fallback is False, model
        assert price.input_per_1m == pytest.approx(inp), model
        assert price.output_per_1m == pytest.approx(out), model
        assert price.cached_input_per_1m == pytest.approx(cached), model


def test_resolve_price_matches_dated_and_provider_prefixed_aliases():
    settings = Settings()
    dated = resolve_price(
        "claude-fable-5-1-20260901", settings.pricing, fallback_per_1k=0.002
    )
    bedrock = resolve_price(
        "anthropic.claude-fable-5-1", settings.pricing, fallback_per_1k=0.002
    )
    regional = resolve_price(
        "us.anthropic.claude-fable-5-1", settings.pricing, fallback_per_1k=0.002
    )
    gemini = resolve_price(
        "models/gemini-3.8-flash", settings.pricing, fallback_per_1k=0.002
    )
    carbon = resolve_price(
        "models/gemini-4-carbon",
        settings.pricing,
        fallback_per_1k=0.002,
        now=date(2026, 12, 1),
    )
    argon = resolve_price(
        "models/gemini-4-argon",
        settings.pricing,
        fallback_per_1k=0.002,
        now=date(2026, 12, 1),
    )
    for price in (dated, bedrock, regional, gemini, carbon, argon):
        assert price.is_fallback is False
    assert dated.cached_input_per_1m == pytest.approx(0.25)
    assert bedrock.input_per_1m == pytest.approx(10.0)
    assert regional.output_per_1m == pytest.approx(50.0)
    assert gemini.input_per_1m == pytest.approx(0.75)
    assert carbon.input_per_1m == pytest.approx(4.0)
    assert carbon.output_per_1m == pytest.approx(20.0)
    assert carbon.cached_input_per_1m == pytest.approx(0.20)
    assert argon.input_per_1m == pytest.approx(4.0)
    assert argon.output_per_1m == pytest.approx(20.0)
    assert argon.cached_input_per_1m == pytest.approx(0.20)
    # Longer specific keys still win over a family prefix.
    luna = resolve_price("gpt-5.6-luna", settings.pricing, fallback_per_1k=0.002)
    assert luna.input_per_1m == pytest.approx(0.20)
    # Fable/Mythos 5.2 must win over 5.1 for dated/vendor aliases (#2204).
    fable52 = resolve_price(
        "claude-fable-5-2-20261109", settings.pricing, fallback_per_1k=0.002
    )
    mythos52 = resolve_price(
        "anthropic.claude-mythos-5-2", settings.pricing, fallback_per_1k=0.002
    )
    assert fable52.input_per_1m == pytest.approx(8.0)
    assert fable52.output_per_1m == pytest.approx(40.0)
    assert fable52.cached_input_per_1m == pytest.approx(0.20)
    assert fable52.cache_write_1h_per_1m == pytest.approx(16.0)
    assert mythos52.input_per_1m == pytest.approx(8.0)
    assert mythos52.output_per_1m == pytest.approx(40.0)


def test_doctor_does_not_warn_for_priced_september_2026_models():
    from daari.pricing import pricing_warnings

    settings = Settings()
    settings.frontier.enabled = True
    for model in (
        "claude-fable-5-1",
        "claude-fable-5-2",
        "claude-mythos-5-2",
        "gpt-6-astra",
        "gpt-6.1-sol",
        "gpt-6.1-terra",
        "gemini-3.8-flash",
        "gemini-4-carbon",
        "gemini-4-argon",
        "gemini-4-hydrogen",
        "gemini-4-neon",
        "models/gemini-4-carbon",
        "models/gemini-4-argon",
        "models/gemini-4-hydrogen",
        "models/gemini-4-neon",
        "claude-fable-5-1-20260901",
        "anthropic.claude-fable-5-1",
        "anthropic.claude-fable-5-2",
        "claude-mythos-5-2-20261109",
    ):
        settings.frontier.model = model
        assert pricing_warnings(settings) == [], model


# --- API surface ------------------------------------------------------------


def test_openai_usage_reports_measured_tokens():
    from daari.gateway.openai import build_chat_completion_payload

    response = InternalResponse(
        content="an answer",
        model="gpt-4o",
        daari_meta=DaariMeta(
            tier="L6",
            executor="frontier",
            input_tokens=120,
            output_tokens=34,
            usage_estimated=False,
        ),
    )
    payload = build_chat_completion_payload(response, prompt_chars=4000, include_daari_meta=True)
    assert payload["usage"]["prompt_tokens"] == 120
    assert payload["usage"]["completion_tokens"] == 34
    assert payload["usage"]["total_tokens"] == 154
    assert payload["daari_meta"]["usage_estimated"] is False


def test_openai_usage_flags_estimates():
    from daari.gateway.openai import build_chat_completion_payload

    response = InternalResponse(
        content="x" * 40,
        model="llama3.2:3b",
        daari_meta=DaariMeta(tier="L3", executor="ollama"),
    )
    payload = build_chat_completion_payload(response, prompt_chars=400, include_daari_meta=True)
    assert payload["usage"]["prompt_tokens"] == 100
    assert payload["daari_meta"]["usage_estimated"] is True


def test_json_shape_unchanged_for_clients():
    """usage keeps the OpenAI token keys plus cached_tokens (#2839)."""
    from daari.gateway.openai import build_chat_completion_payload

    response = InternalResponse(
        content="hi", model="m", daari_meta=DaariMeta(tier="L3", executor="ollama")
    )
    payload = build_chat_completion_payload(response, prompt_chars=8, include_daari_meta=False)
    assert set(payload["usage"]) == {
        "prompt_tokens",
        "completion_tokens",
        "total_tokens",
        "prompt_tokens_details",
    }
    assert payload["usage"]["prompt_tokens_details"] == {"cached_tokens": 0}
    json.dumps(payload)


# --- multi_agent nested rows priced per declared model (#1553) --------------


def _multi_agent_pricing() -> PricingSettings:
    return PricingSettings(
        models={
            "parent-model": {"input_per_1m": 10.0, "output_per_1m": 30.0},
            "cheap-sub": {"input_per_1m": 1.0, "output_per_1m": 2.0},
            "pricey-sub": {"input_per_1m": 100.0, "output_per_1m": 200.0},
        }
    )


def test_multi_agent_cost_breakdown_prices_each_declared_model():
    from daari.pricing import cost_breakdown, multi_agent_cost_breakdown

    pricing = _multi_agent_pricing()
    rows = [
        {"agent_id": "a", "model": "cheap-sub", "input_tokens": 400_000, "output_tokens": 80_000},
        {"agent_id": "b", "model": "pricey-sub", "input_tokens": 300_000, "output_tokens": 60_000},
    ]
    parts = multi_agent_cost_breakdown(
        "parent-model",
        800_000,
        160_000,
        rows,
        pricing,
        fallback_per_1k=0.002,
    )
    kw = dict(pricing=pricing, fallback_per_1k=0.002)
    # Remainder (800k-700k, 160k-140k) is the parent's own turn at the parent rate.
    expected = (
        cost_breakdown("parent-model", 100_000, 20_000, **kw).total
        + cost_breakdown("cheap-sub", 400_000, 80_000, **kw).total
        + cost_breakdown("pricey-sub", 300_000, 60_000, **kw).total
    )
    assert parts.total == pytest.approx(expected)
    assert parts.total != pytest.approx(cost_breakdown("parent-model", 800_000, 160_000, **kw).total)
    assert rows[0]["cost_usd"] == pytest.approx(cost_breakdown("cheap-sub", 400_000, 80_000, **kw).total)
    assert rows[1]["cost_usd"] == pytest.approx(
        cost_breakdown("pricey-sub", 300_000, 60_000, **kw).total
    )


def test_multi_agent_cost_breakdown_falls_back_to_parent_model_when_undeclared():
    from daari.pricing import cost_breakdown, multi_agent_cost_breakdown

    pricing = _multi_agent_pricing()
    rows = [
        {"agent_id": "a", "input_tokens": 400_000, "output_tokens": 80_000},
        {"agent_id": "b", "input_tokens": 300_000, "output_tokens": 60_000},
    ]
    parts = multi_agent_cost_breakdown(
        "parent-model", 800_000, 160_000, rows, pricing, fallback_per_1k=0.002
    )
    parent_only = cost_breakdown(
        "parent-model", 800_000, 160_000, pricing, fallback_per_1k=0.002
    )
    assert parts.total == pytest.approx(parent_only.total)
    assert parts.input_usd == pytest.approx(parent_only.input_usd)
    assert parts.output_usd == pytest.approx(parent_only.output_usd)
    assert rows[0]["cost_usd"] == pytest.approx(
        cost_breakdown("parent-model", 400_000, 80_000, pricing, fallback_per_1k=0.002).total
    )


def test_multi_agent_cost_breakdown_keeps_cache_dims_and_multipliers_on_parent():
    """Cache reads/writes and tier/speed multipliers still apply (parent remainder)."""
    from daari.pricing import cost_breakdown, multi_agent_cost_breakdown

    pricing = PricingSettings(
        models={
            "parent-model": {
                "input_per_1m": 10.0,
                "output_per_1m": 30.0,
                "cached_input_per_1m": 1.0,
            },
            "cheap-sub": {"input_per_1m": 1.0, "output_per_1m": 2.0},
        }
    )
    rows = [{"agent_id": "a", "model": "cheap-sub", "input_tokens": 100_000, "output_tokens": 10_000}]
    parts = multi_agent_cost_breakdown(
        "parent-model",
        300_000,
        40_000,
        rows,
        pricing,
        fallback_per_1k=0.002,
        cached_input_tokens=50_000,
        service_tier="priority",
    )
    expected = (
        cost_breakdown(
            "parent-model",
            200_000,
            30_000,
            pricing,
            fallback_per_1k=0.002,
            cached_input_tokens=50_000,
            service_tier="priority",
        ).total
        + cost_breakdown(
            "cheap-sub", 100_000, 10_000, pricing, fallback_per_1k=0.002, service_tier="priority"
        ).total
    )
    assert parts.total == pytest.approx(expected)


def test_multi_agent_cost_breakdown_without_nested_tokens_matches_cost_breakdown():
    from daari.pricing import cost_breakdown, multi_agent_cost_breakdown

    pricing = _multi_agent_pricing()
    rows = [{"agent_id": "a", "model": "cheap-sub", "cost": 0.01}]
    parts = multi_agent_cost_breakdown(
        "parent-model", 1_000, 100, rows, pricing, fallback_per_1k=0.002
    )
    assert parts.total == pytest.approx(
        cost_breakdown("parent-model", 1_000, 100, pricing, fallback_per_1k=0.002).total
    )
    assert "cost_usd" not in rows[0]


def test_openai_token_usage_undercount_sum_preserved_with_models():
    """Model on nested rows must not change #1500 undercount summation."""
    from daari.observability.tokens import openai_token_usage

    payload = {
        "usage": {"input_tokens": 100, "output_tokens": 20},
        "agent_usages": [
            {"agent_id": "a", "model": "gpt-6-luna", "input_tokens": 400, "output_tokens": 80},
            {"agent_id": "b", "model": "gpt-6.1-sol", "input_tokens": 300, "output_tokens": 60},
        ],
    }
    assert openai_token_usage(payload, prompt_chars=10, content="x") == (800, 160, False)
