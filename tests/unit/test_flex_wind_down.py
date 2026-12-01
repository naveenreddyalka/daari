"""Flex wind-down: catalog capability, degrade, pricing fence, doctor tip."""

from __future__ import annotations

import json
from types import SimpleNamespace

import httpx
import pytest

from daari.config.settings import ModelPrice, Settings
from daari.gateway.internal import DaariMeta, InternalRequest, InternalResponse, Message
from daari.gateway.sampling import SamplingParams
from daari.pricing import cost_usd, model_supports_flex, resolve_service_tier_for_request
from daari.router.capabilities import openai_flex_capability
from daari.router.param_compat import apply_frontier_param_compat
from daari.setup.doctor import _check_flex_service_tier, run_doctor


def test_catalog_flex_capability_defaults():
    assert model_supports_flex("gpt-4o-mini") is True
    assert model_supports_flex("gemini-4-hydrogen") is True
    assert model_supports_flex("gpt-6.1-sol") is True
    for model in (
        "gpt-6.2-astra",
        "gpt-6.2-sol",
        "gpt-6.2-nova",
        "openai/gpt-6.2-sol",
        "gpt-live-1.1",
        "gpt-live-1",
        "gpt-image-2.6-flare",
        "gpt-image-2.6-sunburst",
    ):
        assert model_supports_flex(model) is False, model

    on_cutoff = SimpleNamespace(
        models={
            "custom-on-cutoff": SimpleNamespace(supports_flex=None, launched="2026-11-17"),
        }
    )
    after = SimpleNamespace(
        models={
            "custom-after": SimpleNamespace(supports_flex=None, launched="2026-11-18"),
        }
    )
    assert model_supports_flex("custom-on-cutoff", pricing=on_cutoff) is True
    assert model_supports_flex("custom-after", pricing=after) is False

    override = SimpleNamespace(
        models={
            "gpt-6.2-sol": SimpleNamespace(supports_flex=True, launched="2026-11-17"),
        }
    )
    assert model_supports_flex("gpt-6.2-sol", pricing=override) is True
    assert openai_flex_capability("gpt-4o-mini") is None
    assert openai_flex_capability("gpt-6.2-sol") == {"flex": {"supported": False}}
    assert openai_flex_capability("gpt-live-1.1") == {"flex": {"supported": False}}


def test_settings_catalog_marks_shipped_non_flex_models():
    settings = Settings()
    for model in (
        "gpt-6.2-astra",
        "gpt-6.2-sol",
        "gpt-live-1",
        "gpt-live-1.1",
        "gpt-image-2.6-flare",
        "gpt-image-2.6-sunburst",
    ):
        entry = settings.pricing.models[model]
        assert entry.supports_flex is False
    assert settings.pricing.models["gpt-6.2-sol"].launched == "2026-11-17"
    late = ModelPrice(input_per_1m=1.0, output_per_1m=2.0, launched="2026-12-01")
    settings.pricing.models["gpt-future"] = late
    assert model_supports_flex("gpt-future", pricing=settings.pricing) is False


def test_flex_on_non_capable_model_degrades_to_standard_with_honesty():
    for model in ("gpt-6.2-sol", "gpt-6.2-astra", "gpt-live-1.1", "gpt-image-2.6-flare", "gpt-9"):
        pricing = None
        if model == "gpt-9":
            pricing = SimpleNamespace(
                models={"gpt-9": SimpleNamespace(supports_flex=None, launched="2026-12-02")}
            )
        decision = resolve_service_tier_for_request(
            model=model, service_tier="flex", region_pin=None, pricing=pricing
        )
        assert decision.service_tier == "standard", model
        assert decision.warning == "flex_unsupported_use_background"
        assert "service_tier" in decision.dropped_params
        params = SamplingParams(service_tier=decision.service_tier)
        assert params.openai_payload()["service_tier"] == "standard"
        assert "flex" not in params.openai_payload().values()


def test_flex_on_capable_model_is_unchanged():
    decision = resolve_service_tier_for_request(
        model="gpt-4o-mini", service_tier="flex", region_pin=None
    )
    assert decision.service_tier == "flex"
    assert decision.warning is None
    assert decision.dropped_params == ()
    payload = {"service_tier": "flex", "temperature": 0.2}
    result = apply_frontier_param_compat(payload, "gpt-4o-mini")
    assert payload["service_tier"] == "flex"
    assert "service_tier" not in result.dropped_params


def test_param_compat_does_not_forward_flex_for_non_capable_models():
    payload = {"service_tier": "Flex", "max_tokens": 16}
    result = apply_frontier_param_compat(payload, "gpt-6.2-sol")
    assert payload["service_tier"] == "standard"
    assert "service_tier" in result.dropped_params
    assert any("flex_unsupported_use_background" in note for note in result.warnings)
    priority = {"service_tier": "priority"}
    kept = apply_frontier_param_compat(priority, "gpt-image-2.6-flare")
    assert priority["service_tier"] == "priority"
    assert kept.dropped_params == []


@pytest.mark.asyncio
async def test_frontier_forward_degrades_flex_before_upstream():
    from daari.router.frontier import FrontierExecutor
    from daari.router.retry import RetryPolicy

    bodies: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "id": "chatcmpl-test",
                "service_tier": "standard",
                "choices": [
                    {
                        "message": {"role": "assistant", "content": "ok"},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5},
            },
        )

    executor = FrontierExecutor(
        base_url="https://api.openai.com/v1",
        default_model="gpt-6.2-sol",
        api_key="sk-test",
        provider="openai",
        retry=RetryPolicy(attempts=1, base_delay=0.0, max_delay=0.0, jitter=0.0),
        transport=httpx.MockTransport(handler),
    )
    response = await executor.execute(
        InternalRequest(
            messages=[Message(role="user", content="hi")],
            model="gpt-6.2-sol",
            sampling=SamplingParams(max_tokens=16, service_tier="flex"),
        ),
        escalated_from="L3",
        local_confidence=0.2,
    )
    assert bodies and bodies[0].get("service_tier") == "standard"
    assert "flex" not in json.dumps(bodies[0])
    assert "service_tier" in (response.daari_meta.dropped_params or [])
    assert "flex_unsupported_use_background" in (response.daari_meta.warning or "")
    assert response.daari_meta.service_tier_from_upstream is True
    assert response.daari_meta.service_tier == "standard"


def test_flex_factor_requires_capability_and_confirmation():
    settings = Settings()
    pricing = settings.pricing
    standard = cost_usd("gpt-4o-mini", 1_000_000, 0, pricing, fallback_per_1k=0.002)
    flex = cost_usd(
        "gpt-4o-mini",
        1_000_000,
        0,
        pricing,
        fallback_per_1k=0.002,
        service_tier="flex",
    )
    confirmed_flex = cost_usd(
        "gpt-4o-mini",
        1_000_000,
        0,
        pricing,
        fallback_per_1k=0.002,
        service_tier="flex",
        confirmed_service_tier="flex",
    )
    confirmed_default = cost_usd(
        "gpt-4o-mini",
        1_000_000,
        0,
        pricing,
        fallback_per_1k=0.002,
        service_tier="flex",
        confirmed_service_tier="default",
    )
    gated = cost_usd(
        "gpt-6.2-sol",
        1_000_000,
        0,
        pricing,
        fallback_per_1k=0.002,
        service_tier="flex",
    )
    gated_even_if_confirmed = cost_usd(
        "gpt-6.2-sol",
        1_000_000,
        0,
        pricing,
        fallback_per_1k=0.002,
        service_tier="flex",
        confirmed_service_tier="flex",
    )
    settings.pricing.models["gpt-future"] = ModelPrice(
        input_per_1m=3.0, output_per_1m=9.0, launched="2026-12-01"
    )
    future_standard = cost_usd("gpt-future", 1_000_000, 0, pricing, fallback_per_1k=0.002)
    future_flex = cost_usd(
        "gpt-future",
        1_000_000,
        0,
        pricing,
        fallback_per_1k=0.002,
        service_tier="flex",
    )
    assert flex == pytest.approx(standard * 0.5)
    assert confirmed_flex == pytest.approx(standard * 0.5)
    assert confirmed_default == pytest.approx(standard)
    assert gated == pytest.approx(
        cost_usd("gpt-6.2-sol", 1_000_000, 0, pricing, fallback_per_1k=0.002)
    )
    assert gated_even_if_confirmed == gated
    assert future_flex == pytest.approx(future_standard)


@pytest.mark.asyncio
async def test_router_degrades_flex_with_dropped_params(tmp_path):
    from daari.cache.exact import ExactCache
    from daari.cache.semantic import SemanticCache
    from daari.observability.metrics import Metrics
    from daari.router.router import OllamaExecutor, Router
    from tests.conftest import NoopEmbedder

    seen: dict[str, str | None] = {}

    executor = OllamaExecutor(base_url="http://test", default_model="llama3.2:3b", tier="L3")

    async def fake_execute(request: InternalRequest) -> InternalResponse:
        seen["tier"] = request.sampling.service_tier
        payload = request.sampling.openai_payload()
        seen["forwarded"] = payload.get("service_tier")
        return InternalResponse(
            content="A confident answer with plenty of length to avoid escalation.",
            model="llama3.2:3b",
            daari_meta=DaariMeta(
                tier="L3", executor="ollama", provider_id="ollama", latency_ms=1
            ),
        )

    executor.execute = fake_execute  # type: ignore[method-assign]
    router = Router(
        cache=ExactCache(str(tmp_path / "l0"), enabled=False),
        semantic_cache=SemanticCache(
            path=str(tmp_path / "l1"), embedder=NoopEmbedder(), enabled=False
        ),
        ollama_l3=executor,
        metrics=Metrics(),
        max_tier_for_chat="L3",
    )
    request = InternalRequest(
        messages=[Message(role="user", content="hello there")],
        model="gpt-live-1.1",
        sampling=SamplingParams(service_tier="flex"),
    )
    response = await router.route(request)
    assert seen["tier"] == "standard"
    assert seen["forwarded"] == "standard"
    assert "service_tier" in (response.daari_meta.dropped_params or [])
    assert "flex_unsupported_use_background" in (response.daari_meta.warning or "")


def test_doctor_tip_for_flex_pins_on_non_capable_models(settings, tmp_path):
    from daari.auth.virtual_keys import VirtualKeyStore
    from daari.config.settings import FrontierProviderConfig

    assert _check_flex_service_tier(settings) is None

    settings.frontier.service_tier = "flex"
    settings.frontier.model = "gpt-4o-mini"
    assert _check_flex_service_tier(settings) is None

    settings.frontier.model = "gpt-6.2-sol"
    default_tip = _check_flex_service_tier(settings)
    assert default_tip is not None
    assert default_tip.name == "flex_service_tier"
    assert default_tip.optional is True
    assert default_tip.ok is False
    assert "frontier.model=gpt-6.2-sol" in default_tip.detail
    settings.frontier.service_tier = None
    settings.frontier.model = "gpt-6-luna"

    settings.frontier.providers = [
        FrontierProviderConfig(
            id="openai", model="gpt-image-2.6-flare", service_tier="flex"
        )
    ]
    provider_tip = _check_flex_service_tier(settings)
    assert provider_tip is not None
    assert "gpt-image-2.6-flare" in provider_tip.detail
    settings.frontier.providers = []

    settings.routing.virtual_models = {"chat": ["gpt-6.2-astra", "gpt-4o-mini"]}
    settings.routing.virtual_model_service_tier = {"chat": "flex"}
    virtual_tip = _check_flex_service_tier(settings)
    assert virtual_tip is not None
    assert "gpt-6.2-astra" in virtual_tip.detail
    assert "gpt-4o-mini" not in virtual_tip.detail
    settings.routing.virtual_model_service_tier = {}
    settings.routing.virtual_models = {}

    settings.server.virtual_keys.path = str(tmp_path / "vk.sqlite3")
    settings.server.virtual_keys.enabled = True
    store = VirtualKeyStore(settings.virtual_keys_path)
    store.create(
        "live-key",
        metadata={"service_tier": "flex"},
        allowed_models=["gpt-live-1.1"],
    )
    store.create(
        "ok-key",
        metadata={"service_tier": "flex"},
        allowed_models=["gpt-4o-mini"],
    )
    key_tip = _check_flex_service_tier(settings)
    assert key_tip is not None
    assert "live-key" in key_tip.detail
    assert "gpt-live-1.1" in key_tip.detail
    assert "ok-key" not in key_tip.detail

    def _down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down", request=request)

    rows = run_doctor(settings, httpx_client=httpx.Client(transport=httpx.MockTransport(_down)))
    assert any(row.name == "flex_service_tier" and "gpt-live-1.1" in row.detail for row in rows)
