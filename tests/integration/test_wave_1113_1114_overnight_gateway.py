"""Hermetic gateway fence for the 2026-11-13/14 overnight wave (#2285).

Pins server-side web_search tool billing into ``tool_usage`` and total
cost, opt-in in-flight budget reservation deny/release, per-key Prometheus
labels with overflow, and Claude Fable 5.2 catalog rates including fast
mode. Same convention as other non-@integration modules under
``tests/integration/``.
"""

from __future__ import annotations

import asyncio

import httpx
import pytest
from httpx import ASGITransport, AsyncClient

from daari.auth.virtual_keys import VirtualKeyStore
from daari.config.settings import Settings
from daari.gateway.internal import DaariMeta, InternalRequest, InternalResponse
from daari.observability.usage import UsageLedger
from daari.pricing import resolve_price
from daari.router.capabilities import anthropic_capabilities
from daari.router.frontier import FrontierExecutor
from daari.router.frontier_pool import FrontierPool
from daari.router.retry import RetryPolicy
from daari.router.router import AppContext
from daari.server.app import create_app
from tests.conftest import META_HEADERS, mock_all_ollama_executors

CHAT = {
    "model": "gpt-4o",
    "messages": [{"role": "user", "content": "hi"}],
    "max_tokens": 2000,
}


def _zero_retry() -> RetryPolicy:
    return RetryPolicy(attempts=1, base_delay=0.0, max_delay=0.0, jitter=0.0)


def _app(settings):
    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)
    return application


def _spend(ledger: UsageLedger, client_id: str, usd: float) -> None:
    ledger.record(
        tier="L6",
        client_id=client_id,
        model="",
        input_tokens=int(usd / 0.002 * 1000),
        output_tokens=0,
    )


@pytest.mark.asyncio
async def test_web_search_response_bills_tool_usage_and_total_cost(settings, monkeypatch):
    """#2277: a Responses hop with web_search_call records tool_usage and fee."""
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    settings.frontier.enabled = True
    settings.frontier.provider = "openai"
    settings.frontier.model = "gpt-4o-mini"
    settings.frontier.base_url = "https://api.openai.com/v1"
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    app = _app(settings)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "id": "resp_ws",
                "object": "response",
                "status": "completed",
                "model": "gpt-4o-mini",
                "output": [
                    {
                        "type": "web_search_call",
                        "id": "ws_1",
                        "status": "completed",
                        "action": {"type": "search", "query": "headlines"},
                    },
                    {
                        "type": "message",
                        "id": "msg_1",
                        "status": "completed",
                        "role": "assistant",
                        "content": [
                            {
                                "type": "output_text",
                                "text": "Headlines from the web search hop.",
                                "annotations": [],
                            }
                        ],
                    },
                ],
                "usage": {"input_tokens": 1000, "output_tokens": 100},
            },
        )

    executor = FrontierExecutor(
        base_url="https://api.openai.com/v1",
        default_model="gpt-4o-mini",
        api_key="sk-test",
        provider="openai",
        transport=httpx.MockTransport(handler),
        retry=_zero_retry(),
    )
    app.state.ctx.router.frontier = FrontierPool.from_single(executor)
    app.state.ctx.router.frontier_enabled = True

    async def short_local(_request: InternalRequest) -> InternalResponse:
        return InternalResponse(
            content="no",
            model="llama3.2:3b",
            daari_meta=DaariMeta(
                tier="L3", executor="ollama", latency_ms=1, confidence=0.1
            ),
        )

    mock_all_ollama_executors(monkeypatch, app.state.ctx.router, short_local)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/v1/responses",
            json={
                "model": "gpt-4o-mini",
                "input": "latest headlines?",
                "web_search_options": {"search_context_size": "low"},
            },
            headers={
                **META_HEADERS,
                "X-Daari-No-Cache": "true",
                "X-Daari-Tier-Override": "L6",
            },
        )

    assert response.status_code == 200, response.text
    meta = response.json()["daari_meta"]
    assert meta.get("tool_usage", {}).get("web_search") == 1, (
        f"tool_usage: expected web_search=1, got {meta.get('tool_usage')}"
    )
    assert meta.get("tool_cost_usd") == pytest.approx(0.01), (
        f"tool fee: expected 0.01, got {meta.get('tool_cost_usd')}"
    )
    token_cost = float(meta.get("cost_usd") or 0)
    assert token_cost + float(meta.get("tool_cost_usd") or 0) > token_cost, (
        "total cost: web_search fee must add to billed spend"
    )


@pytest.mark.asyncio
async def test_reserve_in_flight_denies_and_releases_on_error(settings, tmp_path):
    """#2278: reservation denies over remainder and releases after abort/error."""
    settings = Settings.model_validate(
        {
            **settings.model_dump(),
            "budgets": {"reserve_in_flight": True, "default_output_tokens": 4096},
            "frontier": {"enabled": True, "model": "gpt-4o"},
            "usage": {
                **settings.usage.model_dump(),
                "frontier_price_per_1k_tokens": 0.002,
                "path": str(tmp_path / "usage.sqlite3"),
            },
            "server": {
                **settings.server.model_dump(),
                "api_key": "master",
                "virtual_keys": {"path": str(tmp_path / "vk.sqlite3")},
            },
        }
    )
    store = VirtualKeyStore(settings.virtual_keys_path)
    app = create_app(settings)
    app.state.ctx = AppContext.from_settings(settings)
    app.state.virtual_key_store = store
    app.state.ctx.virtual_key_store = store
    ledger = UsageLedger(tmp_path / "usage.sqlite3")
    app.state.ctx.router.usage_ledger = ledger
    key = store.create("a", client_id="key-a", daily_budget_usd=1.0)
    _spend(ledger, "key-a", 0.95)

    async def delayed(request: InternalRequest) -> InternalResponse:
        await asyncio.sleep(0.08)
        return InternalResponse(
            content="ok",
            model=request.model or "gpt-4o",
            daari_meta=DaariMeta(
                tier="L6", executor="openai", provider_id="openai", latency_ms=1
            ),
        )

    app.state.ctx.router.ollama.execute = delayed
    frontier = getattr(app.state.ctx.router, "frontier", None)
    if frontier is not None and hasattr(frontier, "execute"):
        frontier.execute = delayed

    headers = {
        "Authorization": f"Bearer {key.plaintext}",
        "X-Daari-No-Cache": "true",
        "X-Daari-Tier": "L6",
    }
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        results = await asyncio.gather(
            *[
                client.post("/v1/chat/completions", json=CHAT, headers=headers)
                for _ in range(6)
            ]
        )
        codes = sorted(r.status_code for r in results)
        assert 402 in codes, f"reservation deny: expected 402 in {codes}"
        assert 200 in codes, f"reservation deny: expected a 200 in {codes}"

        async def boom(request: InternalRequest) -> InternalResponse:
            raise RuntimeError("upstream abort")

        app.state.ctx.router.ollama.execute = boom
        if frontier is not None and hasattr(frontier, "execute"):
            frontier.execute = boom
        aborted = await client.post("/v1/chat/completions", json=CHAT, headers=headers)

    assert aborted.status_code >= 400
    reserve = getattr(app.state, "budget_reservations", None)
    assert reserve is not None, "reservation ledger missing after abort"
    assert reserve.reserved("key", "key-a", "day") == pytest.approx(0.0), (
        "reservation release: in-flight hold leaked after abort"
    )


@pytest.mark.asyncio
async def test_key_metrics_exposes_bounded_key_label_and_overflow(
    settings, tmp_path, monkeypatch
):
    """#2279: key_metrics on labels daari_requests_total and overflows past the cap."""
    settings.observability.key_metrics = True
    settings.observability.key_metrics_max_keys = 1
    settings.observability.prometheus = True
    settings.server.api_key = "master"
    settings.server.virtual_keys.path = str(tmp_path / "vk.sqlite3")
    settings.usage.spend.enabled = True
    settings.usage.spend.path = str(tmp_path / "spend.sqlite3")
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    store = VirtualKeyStore(settings.virtual_keys_path)
    app = _app(settings)
    app.state.virtual_key_store = store
    app.state.ctx.virtual_key_store = store
    app.state.ctx.metrics.configure_key_metrics(enabled=True, max_keys=1)

    async def local_ok(_request: InternalRequest) -> InternalResponse:
        return InternalResponse(
            content="local answer with enough detail here",
            model="llama3.2:3b",
            daari_meta=DaariMeta(tier="L3", executor="ollama", latency_ms=1),
        )

    mock_all_ollama_executors(monkeypatch, app.state.ctx.router, local_ok)
    key_a = store.create("a", client_id="key-a")
    key_b = store.create("b", client_id="key-b")

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        for plaintext in (key_a.plaintext, key_b.plaintext):
            posted = await client.post(
                "/v1/chat/completions",
                json={
                    "model": "llama3.2:3b",
                    "messages": [{"role": "user", "content": "hello local"}],
                },
                headers={
                    "Authorization": f"Bearer {plaintext}",
                    "X-Daari-No-Cache": "true",
                },
            )
            assert posted.status_code == 200, posted.text
        prom = await client.get("/metrics", headers={"Authorization": "Bearer master"})

    assert prom.status_code == 200, prom.text
    text = prom.text
    assert 'daari_requests_total{' in text and 'key="' in text, (
        f"key_metrics: expected key label on daari_requests_total, got:\n{text[:800]}"
    )
    assert 'key="-overflow"' in text, (
        f"key_metrics: expected overflow bucket after max_keys=1, got:\n{text[:800]}"
    )


def test_fable_52_catalog_and_fast_mode_rates():
    """#2280: claude-fable-5-2 and a dated alias price at $8/$40; fast mode $16/$80."""
    settings = Settings()
    for model in ("claude-fable-5-2", "claude-fable-5-2-20261109"):
        price = resolve_price(model, settings.pricing, fallback_per_1k=0.002)
        assert price.is_fallback is False, f"{model} fell back to flat rate"
        assert price.input_per_1m == pytest.approx(8.0), model
        assert price.output_per_1m == pytest.approx(40.0), model
        assert price.cached_input_per_1m == pytest.approx(0.20), model
        fast = anthropic_capabilities(model)["speed"]["fast"]
        assert fast["supported"] is True, model
        assert fast["beta_header"] is False, model
        assert fast["input_per_1m"] == pytest.approx(16.0), model
        assert fast["output_per_1m"] == pytest.approx(80.0), model
