"""Hermetic gateway fence for the 2026-11-10 evening wave (#2224).

Pins SG/CA residency 1.10× cost, Anthropic ``frontier.auto_caching``
top-level ``cache_control``, opt-in ``failover_on_http_5xx`` retry of a
mocked 501, and Fable/Mythos 5.2 advisor fail-fast. Same convention as
other non-@integration modules under ``tests/integration/``.
"""

from __future__ import annotations

import json

import httpx
import pytest
from httpx import ASGITransport, AsyncClient

from daari.auth.virtual_keys import VirtualKeyStore
from daari.gateway.cost_headers import COST_HEADER
from daari.gateway.internal import DaariMeta, InternalRequest, InternalResponse
from daari.pricing import cost_usd, regional_processing_factor
from daari.router.anthropic_messages import ADVISOR_TOOL_TYPE
from daari.router.frontier import FrontierExecutor
from daari.router.frontier_pool import FrontierPool, ProviderSlot
from daari.router.retry import RetryPolicy
from daari.router.router import AppContext
from daari.server.app import create_app
from tests.conftest import META_HEADERS, mock_all_ollama_executors

RESIDENCY_MODEL = "gpt-6-luna"
RESIDENCY_TOKENS = (1_000_000, 1_000_000)
CHAT = {
    "model": "daari",
    "messages": [{"role": "user", "content": "hard question"}],
}


def _app(settings):
    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)
    return application


def _bind_store(application, store):
    application.state.virtual_key_store = store
    application.state.ctx.virtual_key_store = store


async def _short_local(_request: InternalRequest) -> InternalResponse:
    return InternalResponse(
        content="no",
        model="llama3.2:3b",
        daari_meta=DaariMeta(
            tier="L3",
            executor="ollama",
            latency_ms=1,
            confidence=0.1,
        ),
    )


def _enable_spend(settings, tmp_path):
    settings.usage.spend.enabled = True
    settings.usage.spend.path = str(tmp_path / "spend.sqlite3")


def _spend_rows(app):
    ledger = app.state.ctx.router.spend_ledger
    return list(ledger.iter_rows(since="2000-01-01T00:00:00+00:00"))


def _zero_retry(*, failover_on_http_5xx: bool = False) -> RetryPolicy:
    return RetryPolicy(
        attempts=2,
        base_delay=0.0,
        max_delay=0.0,
        jitter=0.0,
        failover_on_http_5xx=failover_on_http_5xx,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("pin", ["sg", "ca"])
async def test_sg_ca_residency_pin_records_1_10x_cost(
    settings, tmp_path, monkeypatch, pin
):
    """#2220: SG/CA-pinned L6 cost includes the 1.10× residency multiplier."""
    settings.server.api_key = "master"
    settings.server.virtual_keys.path = str(tmp_path / f"vk-residency-{pin}.sqlite3")
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    settings.frontier.enabled = True
    settings.frontier.confidence_threshold = 0.99
    _enable_spend(settings, tmp_path)
    store = VirtualKeyStore(settings.virtual_keys_path)
    pinned = store.create(f"{pin}-bot", region_pin=pin)
    application = _app(settings)
    _bind_store(application, store)

    async def fake_l6(
        request: InternalRequest, **_kwargs: object
    ) -> InternalResponse:
        return InternalResponse(
            content="Frontier answer with enough detail for billing.",
            model=RESIDENCY_MODEL,
            daari_meta=DaariMeta(
                tier="L6",
                executor="frontier",
                provider_id="openai",
                model=RESIDENCY_MODEL,
                input_tokens=RESIDENCY_TOKENS[0],
                output_tokens=RESIDENCY_TOKENS[1],
                latency_ms=1,
            ),
        )

    frontier = FrontierExecutor(
        base_url="https://api.openai.com/v1",
        default_model=RESIDENCY_MODEL,
        api_key="sk-test",
        provider="openai",
    )
    frontier.execute = fake_l6  # type: ignore[method-assign]
    application.state.ctx.router.frontier = frontier
    application.state.ctx.router.frontier_enabled = True
    mock_all_ollama_executors(monkeypatch, application.state.ctx.router, _short_local)

    fallback = float(settings.usage.frontier_price_per_1k_tokens or 0.002)
    assert regional_processing_factor(pin, RESIDENCY_MODEL) == pytest.approx(1.10)
    expected = cost_usd(
        RESIDENCY_MODEL,
        RESIDENCY_TOKENS[0],
        RESIDENCY_TOKENS[1],
        settings.pricing,
        fallback_per_1k=fallback,
        region_pin=pin,
    )

    async with AsyncClient(
        transport=ASGITransport(app=application), base_url="http://test"
    ) as client:
        response = await client.post(
            "/v1/chat/completions",
            json=CHAT,
            headers={
                "Authorization": f"Bearer {pinned.plaintext}",
                "X-Daari-No-Cache": "true",
                "X-Daari-Meta": "true",
            },
        )
    assert response.status_code == 200, response.text
    assert response.json()["daari_meta"]["tier"] == "L6"
    assert float(response.headers[COST_HEADER]) == pytest.approx(expected)
    assert float(response.json()["daari_meta"].get("cost_usd", 0)) == pytest.approx(
        expected
    )
    rows = _spend_rows(application)
    assert rows
    assert float(rows[-1]["cost_usd"]) == pytest.approx(expected)


@pytest.mark.asyncio
async def test_auto_caching_injects_anthropic_top_level_cache_control(
    settings, monkeypatch
):
    """#2221: frontier.auto_caching puts top-level cache_control on Anthropic L6."""
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    settings.frontier.enabled = True
    settings.frontier.confidence_threshold = 0.99
    settings.frontier.auto_caching = True
    application = _app(settings)
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured.update(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "content": [
                    {
                        "type": "text",
                        "text": "Anthropic frontier answer with enough detail.",
                    }
                ],
                "stop_reason": "end_turn",
                "usage": {"input_tokens": 8, "output_tokens": 6},
            },
        )

    executor = FrontierExecutor(
        base_url="https://api.anthropic.com/v1",
        default_model="claude-sonnet-5-5",
        api_key="sk-ant-test",
        provider="anthropic",
        prompt_cache=False,
        auto_caching=True,
        transport=httpx.MockTransport(handler),
        retry=_zero_retry(),
    )
    application.state.ctx.router.frontier = FrontierPool.from_single(executor)
    application.state.ctx.router.frontier_enabled = True
    mock_all_ollama_executors(monkeypatch, application.state.ctx.router, _short_local)

    async with AsyncClient(
        transport=ASGITransport(app=application), base_url="http://test"
    ) as client:
        response = await client.post(
            "/v1/chat/completions",
            json=CHAT,
            headers={**META_HEADERS, "X-Daari-No-Cache": "true"},
        )
    assert response.status_code == 200, response.text
    assert response.json()["daari_meta"]["tier"] == "L6"
    assert captured.get("cache_control") == {"type": "ephemeral"}


@pytest.mark.asyncio
async def test_failover_on_http_5xx_retries_mocked_501(settings, monkeypatch):
    """#2222: dial on retries a mocked 501 and serves the later success."""
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    settings.frontier.enabled = True
    settings.frontier.confidence_threshold = 0.99
    settings.upstream.retry.failover_on_http_5xx = True
    application = _app(settings)
    hits = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        hits["n"] += 1
        if hits["n"] == 1:
            return httpx.Response(501, json={"error": {"message": "not implemented"}})
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": "Recovered frontier answer with enough detail."
                        }
                    }
                ],
                "usage": {"prompt_tokens": 4, "completion_tokens": 6},
            },
        )

    executor = FrontierExecutor(
        base_url="https://api.openai.com/v1",
        default_model="gpt-4o-mini",
        api_key="sk-test",
        provider="openai",
        transport=httpx.MockTransport(handler),
        retry=_zero_retry(failover_on_http_5xx=True),
    )
    application.state.ctx.router.frontier = FrontierPool.from_single(executor)
    application.state.ctx.router.frontier_enabled = True
    mock_all_ollama_executors(monkeypatch, application.state.ctx.router, _short_local)

    async with AsyncClient(
        transport=ASGITransport(app=application), base_url="http://test"
    ) as client:
        response = await client.post(
            "/v1/chat/completions",
            json=CHAT,
            headers={**META_HEADERS, "X-Daari-No-Cache": "true"},
        )
    assert response.status_code == 200, response.text
    assert response.json()["daari_meta"]["tier"] == "L6"
    assert hits["n"] == 2


@pytest.mark.asyncio
async def test_fable_52_weaker_advisor_400s_without_l6_http(settings, monkeypatch):
    """#2223: Fable 5.2 + weaker advisor is HTTP 400 with zero L6 egress."""
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    settings.frontier.enabled = True
    settings.frontier.confidence_threshold = 0.99
    application = _app(settings)
    hits = {"n": 0}

    def handler(_request: httpx.Request) -> httpx.Response:
        hits["n"] += 1
        return httpx.Response(
            200,
            json={
                "content": [{"type": "text", "text": "should not be reached"}],
                "stop_reason": "end_turn",
            },
        )

    executor = FrontierExecutor(
        base_url="https://api.anthropic.com/v1",
        default_model="claude-fable-5-2",
        api_key="sk-ant-test",
        provider="anthropic",
        transport=httpx.MockTransport(handler),
        retry=_zero_retry(),
    )
    slot = ProviderSlot(id="anthropic", executor=executor, keys=["sk-ant-test"])
    application.state.ctx.router.frontier = FrontierPool(
        slots=[slot],
        base_url=executor.base_url,
        default_model=executor.default_model,
        api_key=executor.api_key,
        provider="anthropic",
    )
    application.state.ctx.router.frontier_enabled = True
    mock_all_ollama_executors(monkeypatch, application.state.ctx.router, _short_local)

    async with AsyncClient(
        transport=ASGITransport(app=application), base_url="http://test"
    ) as client:
        response = await client.post(
            "/v1/messages",
            json={
                "model": "daari",
                "max_tokens": 32,
                "messages": [{"role": "user", "content": "plan"}],
                "tools": [
                    {
                        "type": ADVISOR_TOOL_TYPE,
                        "name": "advisor",
                        "model": "claude-opus-5-5",
                    }
                ],
            },
            headers={**META_HEADERS, "X-Daari-No-Cache": "true"},
        )
    assert response.status_code == 400, response.text
    assert hits["n"] == 0
    detail = str(response.json().get("detail") or response.text)
    assert "claude-fable-5-2" in detail or "advisor" in detail.lower()
