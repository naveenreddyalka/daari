"""Operator allow_provisional_providers dial on marketplace / OpenRouter legs (#2513)."""

from __future__ import annotations

import json

import httpx
import pytest

from daari.config.settings import FrontierProviderConfig, ProviderFloorConfig, Settings
from daari.gateway.guardrails import engine_from_block, profile_engines_from_settings
from daari.gateway.internal import InternalRequest, Message, RequestMeta
from daari.gateway.provider_prefs import (
    ProviderPreferences,
    ProvisionalProvidersUnavailable,
    as_openrouter_payload,
    merge_provider_floor,
    parse_provider,
)
from daari.router.frontier import FrontierExecutor
from daari.router.frontier_pool import FrontierPool, ProviderSlot, build_frontier_pool
from daari.router.router import Router


def test_provider_preferences_allow_provisional_default_omitted():
    prefs = ProviderPreferences(sort="price")
    assert prefs.allow_provisional_providers is None
    assert as_openrouter_payload(prefs) == {"sort": "price"}


def test_provider_preferences_allow_provisional_false_serialized():
    prefs = parse_provider({"allow_provisional_providers": False, "only": ["anthropic"]})
    assert prefs is not None
    assert prefs.allow_provisional_providers is False
    assert as_openrouter_payload(prefs) == {
        "allow_provisional_providers": False,
        "only": ["anthropic"],
    }


def test_merge_floor_allow_provisional_false_when_client_omits():
    floor = ProviderFloorConfig(allow_provisional_providers=False)
    assert floor.is_set() is True
    merged = merge_provider_floor(None, floor, provisional_providers=["prov-a", "prov-b"])
    assert merged is not None
    assert merged.allow_provisional_providers is False
    assert merged.ignore == ["prov-a", "prov-b"]
    assert as_openrouter_payload(merged) == {
        "allow_provisional_providers": False,
        "ignore": ["prov-a", "prov-b"],
    }


def test_merge_floor_client_cannot_override_false_to_true():
    floor = ProviderFloorConfig(
        allow_provisional_providers=False,
        only=["anthropic", "openai"],
        ignore=["together"],
    )
    client = ProviderPreferences(
        allow_provisional_providers=True,
        only=["anthropic"],
        ignore=["novita"],
    )
    merged = merge_provider_floor(client, floor, provisional_providers=["prov-x"])
    assert merged is not None
    assert merged.allow_provisional_providers is False
    assert merged.only == ["anthropic"]
    assert merged.ignore == ["together", "prov-x", "novita"]


def test_merge_floor_allow_provisional_true_is_passthrough():
    floor = ProviderFloorConfig(allow_provisional_providers=True)
    assert floor.is_set() is False
    client = ProviderPreferences(only=["anthropic"])
    assert merge_provider_floor(client, floor) is client
    assert merge_provider_floor(None, floor) is None


def _mock_openrouter_executor(captured: dict, *, model: str = "openrouter/auto") -> FrontierExecutor:
    def handler(request: httpx.Request) -> httpx.Response:
        captured["body"] = json.loads(request.content)
        captured["url"] = str(request.url)
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": "ok"}}],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1, "cost": 0.01},
            },
        )

    return FrontierExecutor(
        base_url="https://openrouter.ai/api/v1",
        default_model=model,
        api_key="sk-or-test",
        provider="openrouter",
        transport=httpx.MockTransport(handler),
    )


def _mock_openai_executor(captured: dict, *, model: str = "gpt-4o-mini") -> FrontierExecutor:
    def handler(request: httpx.Request) -> httpx.Response:
        captured["body"] = json.loads(request.content)
        captured["url"] = str(request.url)
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": "ok-direct"}}],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1},
            },
        )

    return FrontierExecutor(
        base_url="https://api.openai.com/v1",
        default_model=model,
        api_key="sk-openai-test",
        provider="openai",
        transport=httpx.MockTransport(handler),
    )


@pytest.mark.asyncio
async def test_pool_dial_on_passthrough_uses_provisional_slot():
    captured: dict = {}
    pool = FrontierPool(
        slots=[
            ProviderSlot(
                id="openrouter-prov",
                executor=_mock_openrouter_executor(captured),
                keys=["sk-or-test"],
                provisional=True,
            )
        ],
        allow_provisional_providers=True,
    )
    request = InternalRequest(
        messages=[Message(role="user", content="hello")],
        model="daari",
    )
    response = await pool.execute(request, escalated_from="L3", local_confidence=0.2)
    assert response.content == "ok"
    assert "provider" not in captured["body"]


@pytest.mark.asyncio
async def test_pool_dial_off_provisional_only_fails_closed():
    captured: dict = {}
    pool = FrontierPool(
        slots=[
            ProviderSlot(
                id="openrouter-prov",
                executor=_mock_openrouter_executor(captured),
                keys=["sk-or-test"],
                provisional=True,
            )
        ],
        allow_provisional_providers=False,
    )
    request = InternalRequest(
        messages=[Message(role="user", content="secret")],
        model="daari",
        provider=ProviderPreferences(allow_provisional_providers=True),
    )
    with pytest.raises(ProvisionalProvidersUnavailable):
        await pool.execute(request, escalated_from="L3", local_confidence=0.2)
    assert captured == {}


@pytest.mark.asyncio
async def test_pool_dial_off_skips_provisional_and_composes_prefs():
    captured_prov: dict = {}
    captured_ok: dict = {}
    pool = FrontierPool(
        slots=[
            ProviderSlot(
                id="openrouter-prov",
                executor=_mock_openrouter_executor(captured_prov),
                keys=["sk-or-test"],
                provisional=True,
            ),
            ProviderSlot(
                id="openrouter-vetted",
                executor=_mock_openrouter_executor(captured_ok),
                keys=["sk-or-test"],
                provisional=False,
            ),
        ],
        allow_provisional_providers=False,
        provisional_providers=("prov-a",),
    )
    request = InternalRequest(
        messages=[Message(role="user", content="hello")],
        model="daari",
        provider=ProviderPreferences(
            allow_provisional_providers=True,
            only=["anthropic", "openai"],
            ignore=["together"],
        ),
    )
    response = await pool.execute(request, escalated_from="L3", local_confidence=0.2)
    assert response.content == "ok"
    assert captured_prov == {}
    assert captured_ok["body"]["provider"] == {
        "allow_provisional_providers": False,
        "only": ["anthropic", "openai"],
        "ignore": ["prov-a", "together"],
    }


@pytest.mark.asyncio
async def test_pool_dial_off_non_openrouter_slot_unaffected():
    captured: dict = {}
    pool = FrontierPool(
        slots=[
            ProviderSlot(
                id="openai",
                executor=_mock_openai_executor(captured),
                keys=["sk-openai-test"],
                provisional=True,
            )
        ],
        allow_provisional_providers=False,
        provisional_providers=("prov-a",),
    )
    request = InternalRequest(
        messages=[Message(role="user", content="hello")],
        model="daari",
    )
    response = await pool.execute(request, escalated_from="L3", local_confidence=0.2)
    assert response.content == "ok-direct"
    assert "provider" not in captured["body"]


@pytest.mark.asyncio
async def test_pool_stream_dial_off_provisional_only_fails_closed():
    captured: dict = {}
    pool = FrontierPool(
        slots=[
            ProviderSlot(
                id="openrouter-prov",
                executor=_mock_openrouter_executor(captured),
                keys=["sk-or-test"],
                provisional=True,
            )
        ],
        allow_provisional_providers=False,
    )
    request = InternalRequest(
        messages=[Message(role="user", content="secret")],
        model="daari",
    )
    with pytest.raises(ProvisionalProvidersUnavailable):
        async for _ in pool.stream(request, escalated_from="L3", local_confidence=0.2):
            pass


def test_build_pool_carries_provisional_settings(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-test")
    settings = Settings.model_validate(
        {
            "frontier": {
                "enabled": True,
                "allow_provisional_providers": False,
                "provisional_providers": ["prov-a", "prov-b"],
                "providers": [
                    {
                        "id": "openrouter-prov",
                        "base_url": "https://openrouter.ai/api/v1",
                        "model": "openrouter/auto",
                        "api_key_env": "OPENROUTER_API_KEY",
                        "provisional": True,
                    },
                    {
                        "id": "openrouter-main",
                        "base_url": "https://openrouter.ai/api/v1",
                        "model": "openrouter/auto",
                        "api_key_env": "OPENROUTER_API_KEY",
                        "provider_floor": {
                            "allow_provisional_providers": False,
                        },
                    },
                ],
            }
        }
    )
    pool = build_frontier_pool(settings)
    assert pool.allow_provisional_providers is False
    assert pool.provisional_providers == ("prov-a", "prov-b")
    assert pool.slots[0].provisional is True
    assert pool.slots[1].provisional is False
    assert pool.slots[1].provider_floor is not None
    assert pool.slots[1].provider_floor.allow_provisional_providers is False


@pytest.mark.asyncio
async def test_guardrail_profile_enforces_allow_provisional_providers_false():
    settings = Settings.model_validate(
        {
            "guardrails": {
                "enabled": False,
                "profiles": {
                    "enterprise": {
                        "enabled": True,
                        "allow_provisional_providers": False,
                    },
                    "relaxed": {
                        "enabled": True,
                        "allow_provisional_providers": True,
                    },
                },
            }
        }
    )
    engines = profile_engines_from_settings(settings)
    assert engines["enterprise"] is not None
    assert engines["enterprise"].allow_provisional_providers is False
    assert engines["relaxed"] is not None
    assert engines["relaxed"].allow_provisional_providers is True

    captured: dict = {}
    pool = FrontierPool(
        slots=[
            ProviderSlot(
                id="openrouter",
                executor=_mock_openrouter_executor(captured),
                keys=["sk-or-test"],
                provisional=False,
            )
        ],
        allow_provisional_providers=True,
    )
    router = Router(
        cache=None,
        semantic_cache=None,
        metrics=None,
        frontier=pool,
        guardrails=engine_from_block(settings.guardrails, settings=settings),
        guardrail_profiles=engines,
    )

    from daari.router.profile import PromptProfile

    req_enterprise = InternalRequest(
        messages=[Message(role="user", content="hello")],
        model="daari",
        provider=ProviderPreferences(allow_provisional_providers=True, only=["anthropic"]),
        meta=RequestMeta(guardrail_profile="enterprise"),
    )
    profile = PromptProfile(category="chat", complexity="trivial", prompt_tokens_est=10)
    await router._apply_input_policy(req_enterprise, profile)
    assert req_enterprise.meta.allow_provisional_providers is False

    resp = await pool.execute(req_enterprise, escalated_from="L3", local_confidence=0.2)
    assert resp.content == "ok"
    assert captured["body"]["provider"] == {
        "allow_provisional_providers": False,
        "only": ["anthropic"],
    }

    captured.clear()
    req_relaxed = InternalRequest(
        messages=[Message(role="user", content="hello")],
        model="daari",
        meta=RequestMeta(guardrail_profile="relaxed"),
    )
    await router._apply_input_policy(req_relaxed, profile)
    assert req_relaxed.meta.allow_provisional_providers is None
    await pool.execute(req_relaxed, escalated_from="L3", local_confidence=0.2)
    assert "provider" not in captured["body"]
