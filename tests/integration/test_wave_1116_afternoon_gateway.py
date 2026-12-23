"""Hermetic gateway fence for the 2026-11-16 afternoon wave (#2325).

Pins Anthropic ``frontier.auto_caching`` inject / client-wins / non-Anthropic
omit, CA/SG/KR/GB/AE residency 1.10× on a premium OpenAI model, unpinned 1.0,
and the compare-litellm 1.108.10 LTS floor. Same convention as other
non-@integration modules under ``tests/integration/``.
"""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
from httpx import ASGITransport, AsyncClient

from daari.auth.virtual_keys import VirtualKeyStore
from daari.gateway.cost_headers import COST_HEADER
from daari.gateway.internal import DaariMeta, InternalRequest, InternalResponse
from daari.pricing import cost_usd, regional_processing_factor
from daari.router.frontier import FrontierExecutor
from daari.router.frontier_pool import FrontierPool
from daari.router.retry import RetryPolicy
from daari.router.router import AppContext
from daari.server.app import create_app
from tests.conftest import META_HEADERS, mock_all_ollama_executors

ROOT = Path(__file__).resolve().parents[2]
COMPARE_DOC = ROOT / "docs" / "developer" / "resources" / "compare-litellm.md"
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


def _zero_retry() -> RetryPolicy:
    return RetryPolicy(attempts=1, base_delay=0.0, max_delay=0.0, jitter=0.0)


def _anthropic_ok(captured: dict):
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

    return handler


def _openai_ok(captured: dict):
    def handler(request: httpx.Request) -> httpx.Response:
        captured.update(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": "OpenAI frontier answer with enough detail."
                        }
                    }
                ],
                "usage": {"prompt_tokens": 8, "completion_tokens": 6},
            },
        )

    return handler


def _wire_anthropic(application, monkeypatch, captured: dict, *, auto_caching: bool):
    executor = FrontierExecutor(
        base_url="https://api.anthropic.com/v1",
        default_model="claude-sonnet-5-5",
        api_key="sk-ant-test",
        provider="anthropic",
        prompt_cache=False,
        auto_caching=auto_caching,
        transport=httpx.MockTransport(_anthropic_ok(captured)),
        retry=_zero_retry(),
    )
    application.state.ctx.router.frontier = FrontierPool.from_single(executor)
    application.state.ctx.router.frontier_enabled = True
    mock_all_ollama_executors(monkeypatch, application.state.ctx.router, _short_local)


def _wire_openai(application, monkeypatch, captured: dict, *, auto_caching: bool):
    executor = FrontierExecutor(
        base_url="https://api.openai.com/v1",
        default_model="gpt-4o-mini",
        api_key="sk-test",
        provider="openai",
        auto_caching=auto_caching,
        transport=httpx.MockTransport(_openai_ok(captured)),
        retry=_zero_retry(),
    )
    application.state.ctx.router.frontier = FrontierPool.from_single(executor)
    application.state.ctx.router.frontier_enabled = True
    mock_all_ollama_executors(monkeypatch, application.state.ctx.router, _short_local)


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
    _wire_anthropic(application, monkeypatch, captured, auto_caching=True)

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
async def test_client_cache_control_wins_on_anthropic_l6(settings, monkeypatch):
    """#2221: client-supplied top-level cache_control is preserved over the dial."""
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    settings.frontier.enabled = True
    settings.frontier.confidence_threshold = 0.99
    settings.frontier.auto_caching = True
    application = _app(settings)
    captured: dict = {}
    _wire_anthropic(application, monkeypatch, captured, auto_caching=True)
    client_cc = {"type": "ephemeral", "ttl": "1h"}

    async with AsyncClient(
        transport=ASGITransport(app=application), base_url="http://test"
    ) as client:
        response = await client.post(
            "/v1/chat/completions",
            json={**CHAT, "cache_control": client_cc},
            headers={**META_HEADERS, "X-Daari-No-Cache": "true"},
        )
    assert response.status_code == 200, response.text
    assert response.json()["daari_meta"]["tier"] == "L6"
    assert captured.get("cache_control") == client_cc


@pytest.mark.asyncio
async def test_auto_caching_does_not_leak_to_openai_l6(settings, monkeypatch):
    """#2221: non-Anthropic L6 bodies omit top-level cache_control."""
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    settings.frontier.enabled = True
    settings.frontier.confidence_threshold = 0.99
    settings.frontier.auto_caching = True
    application = _app(settings)
    captured: dict = {}
    _wire_openai(application, monkeypatch, captured, auto_caching=True)

    async with AsyncClient(
        transport=ASGITransport(app=application), base_url="http://test"
    ) as client:
        response = await client.post(
            "/v1/chat/completions",
            json={**CHAT, "cache_control": {"type": "ephemeral"}},
            headers={**META_HEADERS, "X-Daari-No-Cache": "true"},
        )
    assert response.status_code == 200, response.text
    assert response.json()["daari_meta"]["tier"] == "L6"
    assert "cache_control" not in captured


@pytest.mark.parametrize("pin", ["ca", "sg", "kr", "gb", "ae"])
def test_expanded_residency_pins_are_1_10_on_premium_openai(pin):
    """#2220: expanded pin set returns 1.10 on a post-cutoff premium model."""
    assert regional_processing_factor(pin, RESIDENCY_MODEL) == pytest.approx(1.10)


def test_unpinned_premium_model_has_no_residency_uplift():
    assert regional_processing_factor(None, RESIDENCY_MODEL) == 1.0
    assert regional_processing_factor("", RESIDENCY_MODEL) == 1.0


@pytest.mark.asyncio
@pytest.mark.parametrize("pin", ["kr", "gb", "ae"])
async def test_kr_gb_ae_residency_pin_records_1_10x_cost(
    settings, tmp_path, monkeypatch, pin
):
    """#2220: KR/GB/AE-pinned L6 cost includes the 1.10× residency multiplier."""
    settings.server.api_key = "master"
    settings.server.virtual_keys.path = str(tmp_path / f"vk-residency-{pin}.sqlite3")
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    settings.frontier.enabled = True
    settings.frontier.confidence_threshold = 0.99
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


def test_compare_litellm_names_lts_floor_1_108_10():
    """#2324/#2325: compare doc names the 1.108.10 LTS floor once that docs PR landed."""
    text = COMPARE_DOC.read_text(encoding="utf-8")
    assert "1.108.10" in text
    assert "releases/tag/v1.108.10" in text
