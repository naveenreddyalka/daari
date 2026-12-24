"""Hermetic gateway fence for the 2026-11-19 afternoon wave (#2378).

Pins GPT-6.2 tools_transport / sampler strip, Ultrafast allow/deny for 6.2
pins, Responses ``store:false`` leading-developer placement, background
``completion_window`` discounts on a billed spend row, and frontier image
generation usage landing in spend/stats. Same convention as other
non-@integration modules under ``tests/integration/``.
"""

from __future__ import annotations

import json

import httpx
import pytest
from httpx import ASGITransport, AsyncClient

from daari.auth.virtual_keys import VirtualKeyStore
from daari.config.settings import FrontierProviderConfig
from daari.gateway.cost_headers import COST_HEADER
from daari.gateway.internal import DaariMeta, InternalRequest, InternalResponse
from daari.pricing import cost_usd
from daari.router.frontier import FrontierExecutor
from daari.router.retry import RetryPolicy
from daari.router.router import AppContext
from daari.server.app import create_app
from tests.conftest import META_HEADERS, mock_all_ollama_executors

GPT62 = "gpt-6.2-sol"
GPT62_ASTRA = "gpt-6.2-astra"
# Stay under the GPT-6.2 272K long-context cliff so catalog base rates apply.
TOKENS = (100_000, 10_000)
TOOLS = [{"type": "function", "function": {"name": "lookup", "parameters": {}}}]
SYSTEM = "You are a long reusable system prompt."


def _app(settings):
    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)
    return application


def _zero_retry() -> RetryPolicy:
    return RetryPolicy(attempts=1, base_delay=0.0, max_delay=0.0, jitter=0.0)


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


def _enable_l6(settings, model: str) -> None:
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    settings.frontier.enabled = True
    settings.frontier.confidence_threshold = 0.99
    settings.frontier.model = model
    settings.models.speed_lifecycle_as_of = "2026-12-24"


def _enable_spend(settings, tmp_path) -> None:
    settings.usage.spend.enabled = True
    settings.usage.spend.path = str(tmp_path / "spend.sqlite3")


def _spend_rows(app):
    ledger = app.state.ctx.router.spend_ledger
    return list(ledger.iter_rows(since="2000-01-01T00:00:00+00:00"))


def _openai_ok(captured: dict, *, model: str, tokens: tuple[int, int] = (8, 6)):
    def handler(request: httpx.Request) -> httpx.Response:
        captured["path"] = request.url.path
        captured["payload"] = json.loads(request.content)
        if request.url.path.endswith("/responses"):
            return httpx.Response(
                200,
                json={
                    "id": "resp_62",
                    "object": "response",
                    "status": "completed",
                    "model": model,
                    "output": [
                        {
                            "type": "message",
                            "id": "msg_62",
                            "status": "completed",
                            "role": "assistant",
                            "content": [
                                {
                                    "type": "output_text",
                                    "text": "Frontier answer with enough detail.",
                                    "annotations": [],
                                }
                            ],
                        }
                    ],
                    "usage": {
                        "input_tokens": tokens[0],
                        "output_tokens": tokens[1],
                    },
                },
            )
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": "Frontier answer with enough detail."
                        }
                    }
                ],
                "usage": {
                    "prompt_tokens": tokens[0],
                    "completion_tokens": tokens[1],
                },
            },
        )

    return handler


def _wire_openai(
    application,
    monkeypatch,
    captured: dict,
    *,
    model: str,
    tokens: tuple[int, int] = (8, 6),
) -> None:
    executor = FrontierExecutor(
        base_url="https://api.openai.com/v1",
        default_model=model,
        api_key="sk-test",
        provider="openai",
        transport=httpx.MockTransport(_openai_ok(captured, model=model, tokens=tokens)),
        retry=_zero_retry(),
    )
    # Bare executor (not a region-unlabeled pool slot) so EU key pins still reach L6.
    application.state.ctx.router.frontier = executor
    application.state.ctx.router.frontier_enabled = True
    mock_all_ollama_executors(monkeypatch, application.state.ctx.router, _short_local)


def _patch_images_upstream(monkeypatch, handler) -> None:
    from daari.gateway import images

    images._http = None
    real = httpx.AsyncClient

    class Patched(real):
        def __init__(self, *args, **kwargs):
            if kwargs.get("transport") is None:
                kwargs["transport"] = httpx.MockTransport(handler)
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", Patched)
    monkeypatch.setattr("daari.gateway.images.httpx.AsyncClient", Patched)


@pytest.mark.asyncio
async def test_gpt_6_2_strips_samplers_and_warns_tools_transport(settings, monkeypatch):
    """#2374: GPT-6.2 L6 chat drops sampler knobs and warns tools→Responses."""
    events: list[tuple[str, dict]] = []

    def capture(event: str, payload: dict | None = None, **kwargs):
        events.append((event, dict(payload or {}) | dict(kwargs)))

    monkeypatch.setattr("daari.gateway.request_log.log_gateway_event", capture)
    _enable_l6(settings, GPT62)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    application = _app(settings)
    captured: dict = {}
    _wire_openai(application, monkeypatch, captured, model=GPT62)

    async with AsyncClient(
        transport=ASGITransport(app=application), base_url="http://test"
    ) as client:
        response = await client.post(
            "/v1/chat/completions",
            json={
                "model": GPT62,
                "messages": [{"role": "user", "content": "escalate with tools"}],
                "temperature": 0.9,
                "top_p": 0.8,
                "logprobs": True,
                "tools": TOOLS,
            },
            headers={
                **META_HEADERS,
                "X-Daari-No-Cache": "true",
                "X-Daari-Tier-Override": "L6",
                "X-Daari-Tools": "passthrough",
            },
        )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["daari_meta"]["tier"] == "L6"
    payload = captured["payload"]
    assert "temperature" not in payload
    assert "top_p" not in payload
    assert "logprobs" not in payload
    assert payload["tools"] == TOOLS
    dropped = body["daari_meta"].get("dropped_params") or []
    for name in ("temperature", "top_p", "logprobs"):
        assert name in dropped
    warning = body["daari_meta"].get("warning") or ""
    assert "responses" in warning.lower()
    assert any(name == "frontier.tools_transport" for name, _ in events)


@pytest.mark.asyncio
async def test_ultrafast_allows_gpt_6_2_sol_and_bills_promo(settings, tmp_path, monkeypatch):
    """#2375: GPT-6.2 Sol keeps Ultrafast and bills the 3× promo factor."""
    _enable_l6(settings, GPT62)
    _enable_spend(settings, tmp_path)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    application = _app(settings)
    captured: dict = {}
    _wire_openai(application, monkeypatch, captured, model=GPT62, tokens=TOKENS)
    fallback = float(settings.usage.frontier_price_per_1k_tokens or 0.002)
    standard = cost_usd(
        GPT62, TOKENS[0], TOKENS[1], settings.pricing, fallback_per_1k=fallback
    )
    expected = cost_usd(
        GPT62,
        TOKENS[0],
        TOKENS[1],
        settings.pricing,
        fallback_per_1k=fallback,
        service_tier="ultrafast",
    )
    assert expected == pytest.approx(standard * 3.0)

    async with AsyncClient(
        transport=ASGITransport(app=application), base_url="http://test"
    ) as client:
        card = await client.get(f"/v1/models/{GPT62}", headers=META_HEADERS)
        denied_card = await client.get("/v1/models/gpt-4o-mini", headers=META_HEADERS)
        allowed = await client.post(
            "/v1/chat/completions",
            json={
                "model": GPT62,
                "messages": [{"role": "user", "content": "go ultrafast"}],
                "service_tier": "ultrafast",
            },
            headers={**META_HEADERS, "X-Daari-No-Cache": "true", "X-Daari-Tier-Override": "L6"},
        )
        denied = await client.post(
            "/v1/chat/completions",
            json={
                "model": "gpt-4o-mini",
                "messages": [{"role": "user", "content": "not ultrafast"}],
                "service_tier": "ultrafast",
            },
            headers={**META_HEADERS, "X-Daari-No-Cache": "true", "X-Daari-Tier-Override": "L6"},
        )

    assert card.status_code == 200, card.text
    assert card.json()["service_tier"]["ultrafast"]["supported"] is True
    assert denied_card.status_code == 200, denied_card.text
    assert "service_tier" not in denied_card.json()
    assert allowed.status_code == 200, allowed.text
    assert allowed.json()["daari_meta"]["tier"] == "L6"
    assert allowed.json()["daari_meta"].get("service_tier") == "ultrafast"
    assert "ultrafast_unsupported" not in (allowed.json()["daari_meta"].get("warning") or "")
    billed_in = int(allowed.json()["daari_meta"].get("input_tokens") or TOKENS[0])
    billed_out = int(allowed.json()["daari_meta"].get("output_tokens") or TOKENS[1])
    billed_expected = cost_usd(
        GPT62,
        billed_in,
        billed_out,
        settings.pricing,
        fallback_per_1k=fallback,
        service_tier="ultrafast",
    )
    assert billed_expected == pytest.approx(
        cost_usd(
            GPT62,
            billed_in,
            billed_out,
            settings.pricing,
            fallback_per_1k=fallback,
        )
        * 3.0
    )
    assert float(allowed.headers[COST_HEADER]) == pytest.approx(billed_expected)
    assert denied.status_code == 200, denied.text
    assert "ultrafast_unsupported_model" in (denied.json()["daari_meta"].get("warning") or "")


@pytest.mark.asyncio
async def test_ultrafast_denies_gpt_6_2_astra_on_eu_pin(settings, tmp_path, monkeypatch):
    """#2375: Astra-class EU pins clear Ultrafast with ultrafast_eu_unsupported."""
    _enable_l6(settings, GPT62_ASTRA)
    settings.server.api_key = "master"
    settings.server.virtual_keys.path = str(tmp_path / "vk-astra-eu.sqlite3")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    store = VirtualKeyStore(settings.virtual_keys_path)
    pinned = store.create("eu-bot", region_pin="eu")
    application = _app(settings)
    application.state.virtual_key_store = store
    application.state.ctx.virtual_key_store = store
    captured: dict = {}
    _wire_openai(application, monkeypatch, captured, model=GPT62_ASTRA)

    async with AsyncClient(
        transport=ASGITransport(app=application), base_url="http://test"
    ) as client:
        response = await client.post(
            "/v1/chat/completions",
            json={
                "model": GPT62_ASTRA,
                "messages": [{"role": "user", "content": "eu ultrafast"}],
                "service_tier": "ultrafast",
            },
            headers={
                **META_HEADERS,
                "Authorization": f"Bearer {pinned.plaintext}",
                "X-Daari-No-Cache": "true",
                "X-Daari-Tier-Override": "L6",
            },
        )

    assert response.status_code == 200, response.text
    meta = response.json()["daari_meta"]
    assert meta["tier"] == "L6"
    assert meta.get("service_tier") in (None, "", "standard")
    assert "ultrafast_eu_unsupported" in (meta.get("warning") or "")


@pytest.mark.asyncio
async def test_gpt_6_2_responses_payload_uses_leading_developer(settings, monkeypatch):
    """#2376: store:false GPT-6.2 L6 Responses input starts with developer."""
    _enable_l6(settings, GPT62)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    application = _app(settings)
    captured: dict = {}
    _wire_openai(application, monkeypatch, captured, model=GPT62)

    async with AsyncClient(
        transport=ASGITransport(app=application), base_url="http://test"
    ) as client:
        response = await client.post(
            "/v1/messages",
            json={
                "model": GPT62,
                "max_tokens": 64,
                "system": SYSTEM,
                "messages": [{"role": "user", "content": "hi"}],
            },
            headers={
                "anthropic-version": "2023-06-01",
                "x-api-key": "test-key",
                **META_HEADERS,
                "X-Daari-No-Cache": "true",
                "X-Daari-Tier-Override": "L6",
            },
        )

    assert response.status_code == 200, response.text
    assert captured.get("path", "").endswith("/responses")
    payload = captured["payload"]
    assert payload["store"] is False
    assert payload["input"][0] == {"role": "developer", "content": SYSTEM}
    assert payload["input"][1]["role"] == "user"
    assert "instructions" not in payload or payload.get("instructions") != SYSTEM


@pytest.mark.asyncio
async def test_background_completion_window_discount_on_billed_row(
    settings, tmp_path, monkeypatch
):
    """#2377: background Responses 2h window bills 0.70× Standard on the ledger."""
    _enable_l6(settings, GPT62)
    _enable_spend(settings, tmp_path)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    application = _app(settings)
    captured: dict = {}
    _wire_openai(application, monkeypatch, captured, model=GPT62, tokens=TOKENS)
    fallback = float(settings.usage.frontier_price_per_1k_tokens or 0.002)
    standard = cost_usd(
        GPT62, TOKENS[0], TOKENS[1], settings.pricing, fallback_per_1k=fallback
    )
    expected = cost_usd(
        GPT62,
        TOKENS[0],
        TOKENS[1],
        settings.pricing,
        fallback_per_1k=fallback,
        completion_window="2h",
    )
    assert expected == pytest.approx(standard * 0.70)

    async with AsyncClient(
        transport=ASGITransport(app=application), base_url="http://test"
    ) as client:
        created = await client.post(
            "/v1/responses",
            json={
                "model": GPT62,
                "input": "later with a window",
                "background": True,
                "completion_window": "2h",
            },
            headers={
                **META_HEADERS,
                "X-Daari-No-Cache": "true",
                "X-Daari-Tier-Override": "L6",
            },
        )
        assert created.status_code == 200, created.text
        response_id = created.json()["id"]
        body = None
        for _ in range(40):
            fetched = await client.get(
                f"/v1/responses/{response_id}", headers=META_HEADERS
            )
            body = fetched.json()
            if body.get("status") == "completed":
                break
        assert body is not None
        assert body["status"] == "completed", body

    rows = _spend_rows(application)
    assert rows, "expected a billed spend row after background completion"
    billed = rows[-1]
    assert billed.get("completion_window") == "2h"
    billed_expected = cost_usd(
        GPT62,
        int(billed["input_tokens"]),
        int(billed["output_tokens"]),
        settings.pricing,
        fallback_per_1k=fallback,
        completion_window="2h",
    )
    standard_billed = cost_usd(
        GPT62,
        int(billed["input_tokens"]),
        int(billed["output_tokens"]),
        settings.pricing,
        fallback_per_1k=fallback,
    )
    assert billed_expected == pytest.approx(standard_billed * 0.70)
    assert float(billed["cost_usd"]) == pytest.approx(billed_expected)


@pytest.mark.asyncio
async def test_image_generation_usage_lands_in_spend_and_stats(
    settings, tmp_path, monkeypatch
):
    """#2249: frontier image usage bills catalog rates into spend and stats."""
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    settings.frontier.enabled = True
    settings.frontier.providers = [
        FrontierProviderConfig(
            id="openai",
            base_url="https://api.openai.com/v1",
            model="dall-e-3",
            keys=["sk-test"],
        )
    ]
    _enable_spend(settings, tmp_path)
    settings.usage.enabled = True
    model = "gpt-image-2.6-flare"
    upstream = {
        "created": 1,
        "data": [{"url": "https://cdn.example/generated.png"}],
        "usage": {
            "input_tokens": 1_000,
            "output_tokens": 2_000,
            "total_tokens": 3_000,
            "input_tokens_details": {"text_tokens": 400, "image_tokens": 600},
        },
    }

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=upstream)

    _patch_images_upstream(monkeypatch, handler)
    application = _app(settings)
    expected = (
        (400 / 1_000_000) * 5.0 + (600 / 1_000_000) * 8.0 + (2_000 / 1_000_000) * 30.0
    )

    async with AsyncClient(
        transport=ASGITransport(app=application), base_url="http://test"
    ) as client:
        response = await client.post(
            "/v1/images/generations",
            json={"prompt": "a cube", "model": model, "n": 1},
        )
        stats = await client.get("/v1/daari/stats")

    assert response.status_code == 200, response.text
    assert float(response.headers[COST_HEADER]) == pytest.approx(expected)
    rows = _spend_rows(application)
    assert len(rows) == 1
    assert rows[0]["model"] == model
    assert float(rows[0]["cost_usd"]) == pytest.approx(expected)
    assert stats.status_code == 200, stats.text
    images_tier = (stats.json().get("tiers") or {}).get("images") or {}
    assert int(images_tier.get("count") or 0) >= 1
    usage_spend = application.state.ctx.router.usage_ledger.frontier_spend_usd(
        pricing=settings.pricing,
        fallback_per_1k=float(settings.usage.frontier_price_per_1k_tokens or 0.002),
    )
    assert usage_spend > 0.0
