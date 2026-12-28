"""Provider batch discount for batches-facade items (#2771)."""

from __future__ import annotations

import sqlite3

import pytest

from daari.auth.budgets import budget_status
from daari.auth.virtual_keys import VirtualKey
from daari.config.settings import Settings
from daari.gateway.batches import BatchGovernance
from daari.gateway.budget_headers import BUDGET_REMAINING_HEADER, budget_headers
from daari.gateway.internal import DaariMeta, InternalRequest, InternalResponse, Message
from daari.gateway.openai import _execute_batch_chat_body
from daari.observability.budget_alerts import BudgetAlerter, crossings
from daari.observability.metrics import Metrics
from daari.observability.prometheus import render_prometheus
from daari.observability.spend import (
    EXPORT_FIELDS,
    GROUP_BY_DIMS,
    SpendContext,
    SpendLedger,
    compute_request_usd,
    export_dict,
)
from daari.observability.usage import UsageLedger
from daari.pricing import (
    _BATCH_FACTORS,
    batch_factor,
    batch_pricing_provider,
    cost_breakdown,
    cost_usd,
    multi_agent_cost_breakdown,
)
from daari.router.router import AppContext
from tests.conftest import mock_all_ollama_executors

MODEL = "gpt-4o-mini"
TOKENS = (100_000, 10_000)


def _price(**kwargs) -> float:
    return cost_usd(MODEL, *TOKENS, Settings().pricing, fallback_per_1k=0.002, **kwargs)


def _ctx(tmp_path, settings) -> AppContext:
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    settings.usage.path = str(tmp_path / "usage.db")
    settings.usage.spend.enabled = True
    settings.usage.spend.path = str(tmp_path / "spend.db")
    return AppContext.from_settings(settings)


def _frontier(provider: str = "openai", **meta) -> InternalResponse:
    return InternalResponse(
        content="Frontier answer with enough detail for the user.",
        model=MODEL,
        daari_meta=DaariMeta(
            tier="L6",
            executor="frontier",
            provider_id=provider,
            model=MODEL,
            input_tokens=TOKENS[0],
            output_tokens=TOKENS[1],
            **meta,
        ),
    )


def _ctx_price(ctx: AppContext) -> float:
    return cost_usd(
        MODEL,
        *TOKENS,
        ctx.router.pricing,
        fallback_per_1k=float(ctx.settings.usage.frontier_price_per_1k_tokens or 0.002),
    )


def _rows(ctx: AppContext) -> list[dict]:
    return list(ctx.router.spend_ledger.iter_rows(since="2000-01-01T00:00:00+00:00"))


def _wire_frontier(ctx: AppContext, settings_provider: str, monkeypatch, **meta) -> None:
    async def short_local(_request: InternalRequest) -> InternalResponse:
        return InternalResponse(
            content="no",
            model="llama3.2:3b",
            daari_meta=DaariMeta(tier="L3", executor="ollama", latency_ms=1, confidence=0.1),
        )

    async def fake_l6(request, *, escalated_from: str, local_confidence: float):
        return _frontier(
            settings_provider, escalated_from=escalated_from, confidence=local_confidence, **meta
        )

    mock_all_ollama_executors(monkeypatch, ctx.router, short_local)
    monkeypatch.setattr(ctx.router.frontier, "execute", fake_l6)


def _enable_frontier(settings, monkeypatch) -> None:
    settings.frontier.enabled = True
    settings.frontier.confidence_threshold = 0.99
    settings.frontier.model = MODEL
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")


@pytest.mark.parametrize("provider", ["openai", "anthropic", "openrouter", " OpenAI "])
def test_batch_factor_for_published_providers(provider):
    assert batch_factor(provider) == pytest.approx(0.5)
    assert set(_BATCH_FACTORS) == {"openai", "anthropic", "openrouter"}


@pytest.mark.parametrize("provider", [None, "", "ollama", "gemini", "xai"])
def test_batch_factor_is_identity_without_published_discount(provider):
    assert batch_factor(provider) == 1.0
    assert _price(batch_provider=provider) == pytest.approx(_price())


def test_batch_pricing_provider_falls_back_to_known_hosts():
    assert batch_pricing_provider("claude") == "anthropic"
    assert batch_pricing_provider("slot-a", "https://openrouter.ai/api/v1") == "openrouter"
    assert batch_pricing_provider("slot-b", "https://api.openai.com/v1") == "openai"
    assert batch_pricing_provider("slot-c", "https://api.anthropic.com") == "anthropic"
    assert batch_pricing_provider("slot-d", "https://example.com/openrouter.ai") is None
    assert batch_pricing_provider("openai-compat", "https://llm.internal/v1") is None


@pytest.mark.parametrize("provider", ["openai", "anthropic", "openrouter"])
def test_batch_factor_halves_catalog_cost(provider):
    assert _price(batch_provider=provider) == pytest.approx(_price() * 0.5)


def test_batch_factor_composes_with_custom_catalog_and_cache_rates():
    settings = Settings()
    settings.pricing.models[MODEL] = settings.pricing.models[MODEL].model_copy(
        update={"input_per_1m": 2.0, "output_per_1m": 8.0, "cached_input_per_1m": 1.0}
    )
    kwargs = dict(fallback_per_1k=0.002, cached_input_tokens=100_000)
    base = cost_breakdown(MODEL, 1_000_000, 500_000, settings.pricing, **kwargs)
    batch = cost_breakdown(
        MODEL, 1_000_000, 500_000, settings.pricing, batch_provider="openai", **kwargs
    )
    assert batch.input_usd == pytest.approx(base.input_usd * 0.5)
    assert batch.output_usd == pytest.approx(base.output_usd * 0.5)

    rows = [{"model": MODEL, "input_tokens": 1000, "output_tokens": 100}]
    multi = multi_agent_cost_breakdown(
        MODEL,
        *TOKENS,
        rows,
        settings.pricing,
        fallback_per_1k=0.002,
        batch_provider="openai",
    )
    plain = cost_usd(MODEL, *TOKENS, settings.pricing, fallback_per_1k=0.002)
    assert multi.total == pytest.approx(plain * 0.5)


@pytest.mark.parametrize(
    "other",
    [
        {"service_tier": "flex"},
        {"service_tier": "priority"},
        {"confirmed_service_tier": "flex"},
        {"completion_window": "2h"},
        {"completion_window": "8h", "service_tier": "flex"},
        {"usage_speed": "fast"},
    ],
)
def test_batch_factor_never_stacks_with_other_pricing_modes(other):
    assert _price(batch_provider="openai", **other) == pytest.approx(_price() * 0.5)


def test_batch_factor_keeps_regional_surcharge():
    settings = Settings()
    base = cost_usd("gpt-6-luna", *TOKENS, settings.pricing, fallback_per_1k=0.002)
    both = cost_usd(
        "gpt-6-luna",
        *TOKENS,
        settings.pricing,
        fallback_per_1k=0.002,
        batch_provider="openai",
        region_pin="eu",
    )
    assert both == pytest.approx(base * 0.5 * 1.10)


@pytest.mark.parametrize("tier", ["L0", "L1", "L2", "L3", "L4", "L5"])
def test_local_tiers_stay_free(tier):
    kwargs = dict(
        tier=tier,
        model="llama3.2:3b",
        input_tokens=1000,
        output_tokens=100,
        cached_tokens=0,
        pricing=Settings().pricing,
        fallback_per_1k=0.002,
    )
    assert compute_request_usd(**kwargs, batch_provider="openai") == compute_request_usd(
        **kwargs
    )
    assert compute_request_usd(**kwargs, batch_provider="openai")[0] == 0.0


def test_ollama_cloud_on_local_tier_is_not_discounted():
    kwargs = dict(
        tier="L3",
        model="gpt-oss:cloud",
        input_tokens=1000,
        output_tokens=100,
        cached_tokens=0,
        pricing=Settings().pricing,
        fallback_per_1k=0.002,
    )
    assert compute_request_usd(**kwargs, batch_provider="openai") == compute_request_usd(
        **kwargs
    )


def test_spend_row_records_batch_factor(tmp_path):
    assert "batch_factor" in EXPORT_FIELDS
    assert "batch_factor" in GROUP_BY_DIMS
    ledger = SpendLedger(tmp_path / "spend.db", enabled=True)
    pricing = Settings().pricing
    for batch_provider in ("anthropic", None):
        ledger.record_from_usage(
            SpendContext(pricing=pricing, batch_provider=batch_provider),
            tier="L6",
            model=MODEL,
            provider="anthropic",
            input_tokens=TOKENS[0],
            output_tokens=TOKENS[1],
        )
    ledger.record_from_usage(
        SpendContext(pricing=pricing, batch_provider="anthropic"),
        tier="L3",
        model="llama3.2:3b",
        input_tokens=10,
        output_tokens=10,
    )
    discounted, plain, local = [
        export_dict(row) for row in ledger.iter_rows(since="2000-01-01T00:00:00+00:00")
    ]
    assert discounted["batch_factor"] == pytest.approx(0.5)
    assert discounted["cost_usd"] == pytest.approx(_price() * 0.5, abs=1e-7)
    assert plain["batch_factor"] == 0.0
    assert plain["cost_usd"] == pytest.approx(_price(), abs=1e-7)
    assert local["batch_factor"] == 0.0
    assert local["cost_usd"] == 0.0


def test_spend_ledger_migrates_batch_factor_column(tmp_path):
    path = tmp_path / "old.db"
    SpendLedger(path, enabled=True)
    conn = sqlite3.connect(path)
    conn.execute("ALTER TABLE spend_requests DROP COLUMN batch_factor")
    conn.commit()
    conn.close()
    ledger = SpendLedger(path, enabled=True)
    ledger.record(tier="L6", batch_factor=0.5)
    (row,) = ledger.iter_rows(since="2000-01-01T00:00:00+00:00")
    assert row["batch_factor"] == pytest.approx(0.5)


def test_usage_ledger_counts_batch_discount(tmp_path):
    path = tmp_path / "u.db"
    UsageLedger(path)
    conn = sqlite3.connect(path)
    for table in ("usage", "client_usage", "user_usage"):
        conn.execute(f"ALTER TABLE {table} DROP COLUMN batch_discount_input_tokens")
        conn.execute(f"ALTER TABLE {table} DROP COLUMN batch_discount_output_tokens")
    conn.commit()
    conn.close()

    ledger = UsageLedger(path)
    pricing = Settings().pricing
    common = dict(tier="L6", model=MODEL, input_tokens=TOKENS[0], output_tokens=TOKENS[1])
    ledger.record(client_id="k", user_id="u", batch_factor=0.5, **common)
    ledger.record(client_id="k", user_id="u", **common)
    expected = _price() * 1.5
    kw = dict(pricing=pricing)
    assert ledger.frontier_spend_usd(**kw) == pytest.approx(expected)
    assert ledger.frontier_spend_usd_for_client("k", **kw) == pytest.approx(expected)
    assert ledger.frontier_spend_usd_for_user("k", "u", **kw) == pytest.approx(expected)
    assert ledger.frontier_spend_usd_for_end_user("u", **kw) == pytest.approx(expected)
    assert ledger.frontier_spend_usd_for_model_patterns(["gpt-*"], **kw) == pytest.approx(
        expected
    )
    (user,) = ledger.end_users(**kw)
    assert user["spend"]["today_usd"] == pytest.approx(expected, abs=1e-5)


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["openai", "anthropic", "openrouter"])
async def test_batch_item_bills_at_batch_rate(tmp_path, settings, monkeypatch, provider):
    _enable_frontier(settings, monkeypatch)
    ctx = _ctx(tmp_path, settings)
    _wire_frontier(ctx, provider, monkeypatch, service_tier="flex")
    await _execute_batch_chat_body(
        ctx,
        {
            "model": "daari",
            "messages": [{"role": "user", "content": "escalate please"}],
            "service_tier": "flex",
        },
        governance=BatchGovernance(client_id="key-a"),
    )
    expected = _ctx_price(ctx) * 0.5
    (row,) = _rows(ctx)
    assert row["tier"] == "L6"
    assert row["cost_usd"] == pytest.approx(expected, abs=1e-7)
    assert row["batch_factor"] == pytest.approx(0.5)

    snap = ctx.metrics.snapshot(include_histograms=True)
    assert snap["cost_input_usd"] + snap["cost_output_usd"] == pytest.approx(expected)
    assert snap["batch_discount_applied"] == {provider: 1}
    assert snap["batch_discount_usd"][provider] == pytest.approx(expected)
    text = render_prometheus(ctx.metrics)
    assert f"daari_cost_input_usd_total {float(snap['cost_input_usd'])}" in text
    assert f'daari_batch_discount_applied_total{{provider="{provider}"}} 1' in text


@pytest.mark.asyncio
async def test_batch_item_discounts_provider_reported_cost(tmp_path, settings, monkeypatch):
    _enable_frontier(settings, monkeypatch)
    ctx = _ctx(tmp_path, settings)
    _wire_frontier(ctx, "openrouter", monkeypatch, cost_usd=0.4)
    await _execute_batch_chat_body(
        ctx, {"model": "daari", "messages": [{"role": "user", "content": "escalate please"}]}
    )
    (row,) = _rows(ctx)
    assert row["cost_usd"] == pytest.approx(0.2)
    assert row["batch_factor"] == pytest.approx(0.5)
    snap = ctx.metrics.snapshot(include_histograms=True)
    assert snap["cost_input_usd"] + snap["cost_output_usd"] == pytest.approx(0.2)


@pytest.mark.asyncio
async def test_local_batch_item_records_no_discount(tmp_path, settings, monkeypatch):
    ctx = _ctx(tmp_path, settings)

    async def local(request: InternalRequest) -> InternalResponse:
        return InternalResponse(
            content="ok",
            model=request.model or "llama3.2:3b",
            daari_meta=DaariMeta(tier="L3", executor="ollama", provider_id="ollama"),
        )

    mock_all_ollama_executors(monkeypatch, ctx.router, local)
    await _execute_batch_chat_body(
        ctx, {"model": "llama3.2:3b", "messages": [{"role": "user", "content": "hi"}]}
    )
    (row,) = _rows(ctx)
    assert row["cost_usd"] == 0.0
    assert row["batch_factor"] == 0.0
    assert ctx.metrics.snapshot(include_histograms=True)["batch_discount_applied"] == {}


def test_interactive_and_undiscounted_providers_keep_list_rate(tmp_path, settings):
    ctx = _ctx(tmp_path, settings)
    interactive = InternalRequest(messages=[Message(role="user", content="hi")], model=MODEL)
    assert interactive.meta.batch_pricing is False
    response = _frontier()
    ctx.router._ledger_record(interactive, response)
    assert response.daari_meta.cost_usd == pytest.approx(_ctx_price(ctx))

    batched = InternalRequest(messages=[Message(role="user", content="hi")], model=MODEL)
    batched.meta.batch_pricing = True
    other = _frontier("xai")
    ctx.router._ledger_record(batched, other)
    assert other.daari_meta.cost_usd == pytest.approx(_ctx_price(ctx))
    assert all(row["batch_factor"] == 0.0 for row in _rows(ctx))


def test_budget_headers_and_webhooks_use_discounted_spend(tmp_path, settings):
    ctx = _ctx(tmp_path, settings)
    full = _ctx_price(ctx)
    cap = full * 1.2
    key = VirtualKey(  # type: ignore[call-arg]
        key_id="k1", name="k", prefix="dk", client_id="key-a", daily_budget_usd=cap
    )
    kw = dict(
        client_id="key-a",
        team_client_ids=[],
        pricing=ctx.router.pricing,
        fallback_per_1k=float(ctx.settings.usage.frontier_price_per_1k_tokens or 0.002),
    )
    before = budget_status(key, None, ctx.router.usage_ledger, **kw)
    request = InternalRequest(messages=[Message(role="user", content="hi")], model=MODEL)
    request.meta.client_id = "key-a"
    request.meta.batch_pricing = True
    ctx.router._ledger_record(request, _frontier())
    after = budget_status(key, None, ctx.router.usage_ledger, **kw)
    (status,) = after
    discounted = full * 0.5
    assert status.spend == pytest.approx(discounted)
    headers = budget_headers(status)
    assert float(headers[BUDGET_REMAINING_HEADER]) == pytest.approx(cap - discounted, abs=1e-5)
    # At list price this request would have crossed the 80% threshold.
    assert full / cap > 0.8
    assert crossings(before, after, (0.8,)) == []
    ((hit, mark),) = crossings(before, after, (0.4,))
    body = BudgetAlerter(webhook_url="https://example.com/hook").payload(
        hit, mark, key=key, team=None
    )
    assert body["spent_usd"] == pytest.approx(discounted, abs=1e-5)


def test_prometheus_batch_discount_series_only_when_recorded():
    metrics = Metrics()
    assert "# TYPE daari_batch_discount_usd_total counter" in render_prometheus(metrics)
    assert "daari_batch_discount_applied_total{" not in render_prometheus(metrics)
    metrics.record_batch_discount(provider="openai", discount_usd=0.03)
    metrics.record_batch_discount(provider="", discount_usd=1.0)
    text = render_prometheus(metrics)
    assert 'daari_batch_discount_applied_total{provider="openai"} 1' in text
    assert 'daari_batch_discount_usd_total{provider="openai"} 0.03' in text
