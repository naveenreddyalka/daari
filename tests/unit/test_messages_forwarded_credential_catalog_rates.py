"""Messages + forwarded Anthropic credentials still bill on-box catalog (#2396).

LiteLLM #52313: forwarded Anthropic credentials on /v1/messages ignored
deployment custom prices → spend 0, budgets never advanced. daari meters from
the Pure-Python catalog regardless of which Anthropic credential signs L6.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient

from daari.auth.virtual_keys import VirtualKeyStore
from daari.gateway.cost_headers import COST_HEADER
from daari.gateway.internal import DaariMeta, InternalRequest, InternalResponse
from daari.observability.spend import SpendLedger, install_spend_hook
from daari.observability.usage import UsageLedger
from daari.pricing import cost_usd, resolve_price
from daari.router.router import AppContext
from daari.server.app import create_app
from tests.conftest import META_HEADERS, mock_all_ollama_executors

COMPARE = "docs/developer/resources/compare-litellm.md"
MODEL = "claude-sonnet-5"
INPUT_TOKENS = 1_000_000
OUTPUT_TOKENS = 500_000


async def _low_confidence(_request: InternalRequest) -> InternalResponse:
    return InternalResponse(
        content="no",
        model="llama3.2:3b",
        daari_meta=DaariMeta(tier="L3", executor="ollama", provider_id="ollama", latency_ms=1),
    )


def _app(settings, tmp_path: Path, monkeypatch):
    settings.server.api_key = "master"
    settings.server.virtual_keys.path = str(tmp_path / "vk.sqlite3")
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    settings.frontier.enabled = True
    settings.frontier.confidence_threshold = 0.99
    settings.frontier.base_url = "https://api.anthropic.com"
    settings.frontier.model = MODEL
    settings.usage.path = str(tmp_path / "usage.sqlite3")
    settings.usage.spend.enabled = True
    settings.usage.spend.path = str(tmp_path / "spend.sqlite3")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-global")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")

    store = VirtualKeyStore(settings.virtual_keys_path)
    app = create_app(settings)
    app.state.ctx = AppContext.from_settings(settings)
    app.state.virtual_key_store = store
    app.state.ctx.virtual_key_store = store

    usage = UsageLedger(tmp_path / "usage.sqlite3")
    spend = SpendLedger(tmp_path / "spend.sqlite3", enabled=True)
    install_spend_hook(usage, spend)
    app.state.ctx.router.usage_ledger = usage
    app.state.ctx.router.spend_ledger = spend
    return app, store, usage, spend


@pytest.mark.asyncio
async def test_messages_forwarded_anthropic_credential_bills_catalog_and_budget(
    settings, tmp_path, monkeypatch
):
    """BYOK Anthropic credential toward L6 still meters catalog rates (#2396)."""
    app, store, usage, spend = _app(settings, tmp_path, monkeypatch)
    key = store.create(
        "byok",
        client_id="key-byok",
        daily_budget_usd=100.0,
        frontier_api_key="sk-ant-forwarded-client",
    )
    seen_meta: list = []

    async def fake_l6(request: InternalRequest, *, escalated_from: str, local_confidence: float):
        seen_meta.append(request.meta)
        return InternalResponse(
            content="catalog-priced answer",
            model=MODEL,
            daari_meta=DaariMeta(
                tier="L6",
                executor="frontier",
                provider_id="anthropic",
                model=MODEL,
                escalated_from=escalated_from,
                input_tokens=INPUT_TOKENS,
                output_tokens=OUTPUT_TOKENS,
                # Provider omitted usage.cost — LiteLLM #52313 class would bill 0.
                cost_usd=None,
            ),
        )

    mock_all_ollama_executors(monkeypatch, app.state.ctx.router, _low_confidence)
    monkeypatch.setattr(app.state.ctx.router.frontier, "execute", fake_l6)

    expected = cost_usd(
        MODEL,
        INPUT_TOKENS,
        OUTPUT_TOKENS,
        settings.pricing,
        fallback_per_1k=settings.usage.frontier_price_per_1k_tokens,
    )
    assert expected > 0
    assert resolve_price(
        MODEL, settings.pricing, fallback_per_1k=settings.usage.frontier_price_per_1k_tokens
    ).is_fallback is False

    price_kwargs = dict(
        pricing=settings.pricing,
        fallback_per_1k=float(settings.usage.frontier_price_per_1k_tokens or 0.002),
    )
    before = usage.frontier_spend_usd_for_client("key-byok", **price_kwargs)
    headers = {
        **META_HEADERS,
        "x-api-key": key.plaintext,
        "anthropic-version": "2023-06-01",
    }
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/v1/messages",
            json={
                "model": MODEL,
                "max_tokens": 64,
                "messages": [{"role": "user", "content": "bill me"}],
            },
            headers=headers,
        )
    assert response.status_code == 200, response.text
    assert seen_meta, "L6 must have been reached"
    assert seen_meta[0].frontier_api_key == "sk-ant-forwarded-client"
    assert float(response.headers[COST_HEADER]) == pytest.approx(expected)

    rows = list(spend.iter_rows(since="1970-01-01T00:00:00+00:00"))
    assert rows, "spend ledger must record the Messages call"
    row = rows[-1]
    assert float(row["cost_usd"]) == pytest.approx(expected)
    assert float(row["cost_usd"]) > 0
    assert row["model"] == MODEL
    assert row["credential_source"] == "key"
    assert row["tier"] == "L6"

    after = usage.frontier_spend_usd_for_client("key-byok", **price_kwargs)
    assert after == pytest.approx(before + expected)
    assert after > before


@pytest.mark.asyncio
async def test_messages_missing_catalog_model_uses_fallback_not_silent_zero(
    settings, tmp_path, monkeypatch
):
    """Unknown model id falls back to flat rate — never silent $0 (#2396)."""
    app, store, usage, spend = _app(settings, tmp_path, monkeypatch)
    key = store.create(
        "byok-miss",
        client_id="key-miss",
        daily_budget_usd=100.0,
        frontier_api_key="sk-ant-forwarded",
    )
    unknown = "anthropic-custom-unpriced-xyz"

    async def fake_l6(request: InternalRequest, *, escalated_from: str, local_confidence: float):
        return InternalResponse(
            content="fallback-priced",
            model=unknown,
            daari_meta=DaariMeta(
                tier="L6",
                executor="frontier",
                provider_id="anthropic",
                model=unknown,
                escalated_from=escalated_from,
                input_tokens=INPUT_TOKENS,
                output_tokens=0,
                cost_usd=None,
            ),
        )

    mock_all_ollama_executors(monkeypatch, app.state.ctx.router, _low_confidence)
    monkeypatch.setattr(app.state.ctx.router.frontier, "execute", fake_l6)

    fallback = float(settings.usage.frontier_price_per_1k_tokens or 0.002)
    price = resolve_price(unknown, settings.pricing, fallback_per_1k=fallback)
    assert price.is_fallback is True
    expected = cost_usd(
        unknown, INPUT_TOKENS, 0, settings.pricing, fallback_per_1k=fallback
    )
    assert expected > 0

    headers = {
        **META_HEADERS,
        "x-api-key": key.plaintext,
        "anthropic-version": "2023-06-01",
    }
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/v1/messages",
            json={
                "model": unknown,
                "max_tokens": 16,
                "messages": [{"role": "user", "content": "hi"}],
            },
            headers=headers,
        )
    assert response.status_code == 200, response.text
    assert float(response.headers[COST_HEADER]) == pytest.approx(expected)
    rows = list(spend.iter_rows(since="1970-01-01T00:00:00+00:00"))
    assert rows and float(rows[-1]["cost_usd"]) == pytest.approx(expected)
    assert float(rows[-1]["cost_usd"]) > 0
    assert usage.frontier_spend_usd_for_client(
        "key-miss",
        pricing=settings.pricing,
        fallback_per_1k=fallback,
    ) == pytest.approx(expected)


def test_compare_litellm_notes_52313_catalog_price_immunity():
    text = Path(COMPARE).read_text(encoding="utf-8").lower()
    assert "52313" in text
    assert "custom" in text and "price" in text
    assert "catalog" in text or "on-box" in text
    assert "messages" in text or "/v1/messages" in text
