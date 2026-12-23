"""Hermetic gateway fence for the 2026-11-18 afternoon wave (#2363).

Pins Gemini 4 Carbon/Argon catalog rates and capabilities on the gateway
(not a generic ``gemini-4`` fallback) and client credential-field hygiene
on chat completions. Same convention as other non-@integration modules
under ``tests/integration/``.
"""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient

from daari.config.settings import FrontierProviderConfig
from daari.gateway.cost_headers import COST_HEADER
from daari.gateway.internal import DaariMeta, InternalRequest, InternalResponse
from daari.pricing import cost_usd, resolve_price
from daari.router.capabilities import known_model_capabilities
from daari.router.frontier import FrontierExecutor
from daari.router.router import AppContext
from daari.server.app import create_app
from tests.conftest import META_HEADERS, mock_all_ollama_executors

CARBON_ARGON = ("gemini-4-carbon", "gemini-4-argon")
TOKENS = (1_000_000, 1_000_000)
CHAT = {
    "model": "daari",
    "messages": [{"role": "user", "content": "hard question"}],
}
SMUGGLE = {
    "tenant_id": "evil-tenant",
    "client_id": "evil-client",
    "client_secret": "os.environ/OPENAI_API_KEY",
    "api_key": "secret://exec/echo#pwned",
    "base_url": "https://evil.example/v1",
}


def _app(settings):
    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)
    return application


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


def _wire_l6(application, monkeypatch, model: str) -> None:
    async def fake_l6(request: InternalRequest, **_kwargs: object) -> InternalResponse:
        return InternalResponse(
            content="Frontier answer with enough detail for billing.",
            model=model,
            daari_meta=DaariMeta(
                tier="L6",
                executor="frontier",
                provider_id="openai",
                model=model,
                input_tokens=TOKENS[0],
                output_tokens=TOKENS[1],
                latency_ms=1,
            ),
        )

    frontier = FrontierExecutor(
        base_url="https://api.openai.com/v1",
        default_model=model,
        api_key="sk-test",
        provider="openai",
    )
    frontier.execute = fake_l6  # type: ignore[method-assign]
    application.state.ctx.router.frontier = frontier
    application.state.ctx.router.frontier_enabled = True
    mock_all_ollama_executors(monkeypatch, application.state.ctx.router, _short_local)


@pytest.mark.parametrize("model", CARBON_ARGON)
def test_carbon_argon_rates_are_catalog_not_generic_gemini4(settings, model):
    """#2239/#2469: Carbon/Argon resolve to pinned list rates, not a gemini-4 fallback."""
    fallback = float(settings.usage.frontier_price_per_1k_tokens or 0.002)
    catalog = resolve_price(model, settings.pricing, fallback_per_1k=fallback)
    generic = resolve_price("gemini-4", settings.pricing, fallback_per_1k=fallback)
    prefixed = resolve_price(
        f"models/{model}", settings.pricing, fallback_per_1k=fallback
    )
    assert catalog.is_fallback is False
    assert prefixed.is_fallback is False
    assert catalog.input_per_1m == pytest.approx(4.0)
    assert catalog.output_per_1m == pytest.approx(20.0)
    assert catalog.cached_input_per_1m == pytest.approx(0.20)
    assert generic.is_fallback is True
    assert (generic.input_per_1m, generic.output_per_1m) != (
        catalog.input_per_1m,
        catalog.output_per_1m,
    )
    caps = known_model_capabilities(model)
    assert {"tools", "json", "vision", "audio", "long_context"} <= caps
    assert known_model_capabilities("gemini-4") == frozenset()


@pytest.mark.asyncio
@pytest.mark.parametrize("model", CARBON_ARGON)
async def test_carbon_argon_l6_chat_bills_catalog_rates(settings, monkeypatch, model):
    """Gateway L6 cost for Carbon/Argon uses catalog rates, not the generic fallback."""
    _enable_l6(settings, model)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    application = _app(settings)
    _wire_l6(application, monkeypatch, model)
    fallback = float(settings.usage.frontier_price_per_1k_tokens or 0.002)
    expected = cost_usd(
        model, TOKENS[0], TOKENS[1], settings.pricing, fallback_per_1k=fallback
    )
    generic = cost_usd(
        "gemini-4", TOKENS[0], TOKENS[1], settings.pricing, fallback_per_1k=fallback
    )
    assert expected == pytest.approx(24.0)
    assert expected != pytest.approx(generic)

    async with AsyncClient(
        transport=ASGITransport(app=application), base_url="http://test"
    ) as client:
        response = await client.post(
            "/v1/chat/completions",
            json=CHAT,
            headers={**META_HEADERS, "X-Daari-No-Cache": "true"},
        )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["daari_meta"]["tier"] == "L6"
    assert float(response.headers[COST_HEADER]) == pytest.approx(expected)
    assert float(body["daari_meta"].get("cost_usd", 0)) == pytest.approx(expected)


@pytest.mark.asyncio
async def test_carbon_argon_capabilities_on_models_catalog(settings, monkeypatch):
    """#2239: /v1/models lists Carbon/Argon with shipped multimodal capabilities."""
    settings.frontier.enabled = True
    settings.frontier.providers = [
        FrontierProviderConfig(id="openai", model="gemini-4-carbon"),
        FrontierProviderConfig(id="openai", model="gemini-4-argon"),
    ]
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    application = _app(settings)
    async with AsyncClient(
        transport=ASGITransport(app=application), base_url="http://test"
    ) as client:
        response = await client.get("/v1/models", headers=META_HEADERS)
    assert response.status_code == 200, response.text
    cards = {item["id"]: item for item in response.json()["data"]}
    for model in CARBON_ARGON:
        assert model in cards
        caps = set(cards[model].get("capabilities") or [])
        assert {"tools", "json", "vision", "audio", "long_context"} <= caps


def _frontier_executor(router) -> FrontierExecutor:
    frontier = router.frontier
    if isinstance(frontier, FrontierExecutor):
        return frontier
    slots = getattr(frontier, "slots", None) or []
    assert slots, "expected FrontierPool slots"
    return slots[0].executor


@pytest.mark.asyncio
async def test_chat_smuggle_credential_fields_stripped_and_proceed(
    settings, monkeypatch
):
    """#2252: Azure-style credential fields are stripped; the turn still proceeds."""
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    settings.frontier.enabled = True
    settings.frontier.base_url = "http://frontier.test/v1"
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    resolve_calls: list[str] = []

    def _forbid_resolve(ref: str, *args, **kwargs):
        resolve_calls.append(ref)
        raise AssertionError(f"secret resolution must not run for client body: {ref}")

    monkeypatch.setattr("daari.security.secret_refs.resolve_secret_ref", _forbid_resolve)

    application = _app(settings)
    captured: dict = {}

    async def fake_local(_request):
        raise AssertionError("local must not answer web_search_options")

    async def fake_l6(request, *, escalated_from: str, local_confidence: float):
        executor = _frontier_executor(application.state.ctx.router)
        captured["payload"] = executor._openai_payload(request, stream=False)
        return InternalResponse(
            content="ok",
            model="gpt-4o-mini",
            daari_meta=DaariMeta(
                tier="L6",
                executor="frontier",
                provider_id="openai",
                latency_ms=5,
                escalated_from=escalated_from,
                confidence=local_confidence,
                warning="web_search_required",
            ),
        )

    mock_all_ollama_executors(monkeypatch, application.state.ctx.router, fake_local)
    frontier = application.state.ctx.router.frontier
    if isinstance(frontier, FrontierExecutor):
        monkeypatch.setattr(frontier, "execute", fake_l6)
    else:
        for slot in frontier.slots:
            monkeypatch.setattr(slot.executor, "execute", fake_l6)

    async with AsyncClient(
        transport=ASGITransport(app=application), base_url="http://test"
    ) as client:
        smuggled = await client.post(
            "/v1/chat/completions",
            json={
                "model": "daari",
                "messages": [{"role": "user", "content": "latest headlines?"}],
                "web_search_options": {"search_context_size": "low"},
                **SMUGGLE,
            },
            headers=META_HEADERS,
        )
        metadata_only = await client.post(
            "/v1/chat/completions",
            json={
                "model": "daari",
                "messages": [{"role": "user", "content": "latest headlines?"}],
                "web_search_options": {"search_context_size": "low"},
                "metadata": {"tenant": "acme", "client": "portal"},
            },
            headers=META_HEADERS,
        )

    assert smuggled.status_code == 200, smuggled.text
    assert metadata_only.status_code == 200, metadata_only.text
    assert "payload" in captured
    blob = repr(captured["payload"])
    for key in SMUGGLE:
        assert key not in captured["payload"], key
    for needle in SMUGGLE.values():
        assert needle not in blob, needle
    assert resolve_calls == []
    assert smuggled.json()["daari_meta"]["tier"] == "L6"
    assert metadata_only.json()["daari_meta"]["tier"] == "L6"
