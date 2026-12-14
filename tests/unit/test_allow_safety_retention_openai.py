"""OpenAI Safety Retention dial under ZDR (`allow_safety_retention_openai`, #2540)."""

from __future__ import annotations

import json

import httpx
import pytest

from daari.auth.virtual_keys import Team, VirtualKey, allow_safety_retention_openai_for
from daari.config.settings import FrontierProviderConfig, ProviderFloorConfig, Settings
from daari.gateway.guardrails import engine_from_block, profile_engines_from_settings
from daari.gateway.internal import InternalRequest, Message, RequestMeta
from daari.gateway.provider_prefs import (
    ProviderPreferences,
    ZdrSafetyRetentionUnavailable,
    as_openrouter_payload,
    is_openai_target,
    merge_provider_floor,
    parse_provider,
)
from daari.router.frontier import FrontierExecutor
from daari.router.frontier_pool import FrontierPool, ProviderSlot, build_frontier_pool
from daari.router.openrouter import openrouter_slot
from daari.router.profile import PromptProfile
from daari.router.router import Router
from daari.server.auth import AuthClaims, apply_auth_claims_to_meta
from daari.setup.doctor import (
    _check_zdr_safety_retention_dials,
    _check_zdr_safety_retention_openai,
)


def test_provider_preferences_allow_safety_retention_default_omitted():
    prefs = ProviderPreferences(zdr=True)
    assert prefs.allow_safety_retention_openai is None
    assert as_openrouter_payload(prefs) == {"zdr": True}


def test_provider_preferences_allow_safety_retention_false_serialized():
    prefs = parse_provider({"zdr": True, "allow_safety_retention_openai": False})
    assert prefs is not None
    assert prefs.allow_safety_retention_openai is False
    assert as_openrouter_payload(prefs) == {
        "zdr": True,
        "allow_safety_retention_openai": False,
    }


def test_merge_floor_tightens_and_never_weakens_client_preference():
    floor_deny = ProviderFloorConfig(zdr=True, allow_safety_retention_openai=False)
    assert floor_deny.is_set() is True

    # Client omits -> floor enforces False
    merged_none = merge_provider_floor(None, floor_deny)
    assert merged_none is not None
    assert merged_none.zdr is True
    assert merged_none.allow_safety_retention_openai is False

    # Client sends True -> floor tightens to False
    merged_true = merge_provider_floor(
        ProviderPreferences(zdr=True, allow_safety_retention_openai=True),
        floor_deny,
    )
    assert merged_true is not None
    assert merged_true.allow_safety_retention_openai is False

    # Floor allows (True) or unset (None), client sends False -> client False preserved
    floor_allow = ProviderFloorConfig(zdr=True, allow_safety_retention_openai=True)
    merged_client_strict = merge_provider_floor(
        ProviderPreferences(zdr=True, allow_safety_retention_openai=False),
        floor_allow,
    )
    assert merged_client_strict is not None
    assert merged_client_strict.allow_safety_retention_openai is False

    # Floor with only allow_safety_retention_openai=True is passthrough (is_set False)
    assert ProviderFloorConfig(allow_safety_retention_openai=True).is_set() is False
    assert ProviderFloorConfig(allow_safety_retention_openai=False).is_set() is True


def test_is_openai_target_detection():
    assert is_openai_target("openai/gpt-4o") is True
    assert is_openai_target("openai.gpt-5") is True
    assert is_openai_target("anthropic/claude-opus-4") is False
    assert is_openai_target("llama3.2:3b") is False

    openai_direct = FrontierProviderConfig(
        id="openai",
        base_url="https://api.openai.com/v1",
        model="gpt-4o",
        zdr=True,
    )
    assert is_openai_target("daari", openai_direct) is True

    anthropic_direct = FrontierProviderConfig(
        id="anthropic",
        base_url="https://api.anthropic.com",
        model="claude-sonnet-4",
        zdr=True,
    )
    assert is_openai_target("daari", anthropic_direct) is False

    or_openai = openrouter_slot(model="openai/gpt-4o", zdr=True, safety_retention=True)
    assert or_openai.safety_retention is True
    assert is_openai_target("daari", or_openai) is True


def _mock_openrouter_executor(captured: dict, *, model: str = "openai/gpt-4o") -> FrontierExecutor:
    def handler(request: httpx.Request) -> httpx.Response:
        captured["body"] = json.loads(request.content)
        captured["url"] = str(request.url)
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": "ok-or"}}],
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


def _mock_openai_executor(captured: dict, *, model: str = "gpt-4o") -> FrontierExecutor:
    def handler(request: httpx.Request) -> httpx.Response:
        captured["body"] = json.loads(request.content)
        captured["url"] = str(request.url)
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": "ok-openai"}}],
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
async def test_pool_zdr_deny_safety_retention_only_fails_closed():
    captured: dict = {}
    pool = FrontierPool(
        slots=[
            ProviderSlot(
                id="openrouter-sr",
                executor=_mock_openrouter_executor(captured, model="openai/gpt-4o"),
                keys=["sk-or-test"],
                zdr=True,
                safety_retention=True,
            )
        ],
        allow_safety_retention_openai=False,
    )
    request = InternalRequest(
        messages=[Message(role="user", content="secret")],
        model="openai/gpt-4o",
        provider=ProviderPreferences(zdr=True, allow_safety_retention_openai=True),
    )
    with pytest.raises(ZdrSafetyRetentionUnavailable) as exc:
        await pool.execute(request, escalated_from="L3", local_confidence=0.2)
    assert "safety retention" in str(exc.value).lower()
    assert captured == {}


@pytest.mark.asyncio
async def test_pool_zdr_deny_excludes_safety_retention_and_uses_full_zdr():
    captured_sr: dict = {}
    captured_zdr: dict = {}
    pool = FrontierPool(
        slots=[
            ProviderSlot(
                id="openrouter-sr",
                executor=_mock_openrouter_executor(captured_sr, model="openai/gpt-4o"),
                keys=["sk-or-test"],
                zdr=True,
                safety_retention=True,
            ),
            ProviderSlot(
                id="openrouter-full-zdr",
                executor=_mock_openrouter_executor(captured_zdr, model="openai/gpt-4o"),
                keys=["sk-or-test"],
                zdr=True,
                safety_retention=False,
            ),
        ],
        allow_safety_retention_openai=False,
    )
    request = InternalRequest(
        messages=[Message(role="user", content="hello")],
        model="openai/gpt-4o",
        provider=ProviderPreferences(zdr=True),
    )
    resp = await pool.execute(request, escalated_from="L3", local_confidence=0.2)
    assert resp.content == "ok-or"
    assert captured_sr == {}
    assert captured_zdr["body"]["provider"] == {
        "zdr": True,
        "allow_safety_retention_openai": False,
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("dial", (True, None))
async def test_pool_zdr_allow_or_unset_keeps_todays_selection(dial):
    captured: dict = {}
    pool = FrontierPool(
        slots=[
            ProviderSlot(
                id="openrouter-sr",
                executor=_mock_openrouter_executor(captured, model="openai/gpt-4o"),
                keys=["sk-or-test"],
                zdr=True,
                safety_retention=True,
            )
        ],
        allow_safety_retention_openai=dial,
    )
    request = InternalRequest(
        messages=[Message(role="user", content="hello")],
        model="openai/gpt-4o",
        provider=ProviderPreferences(zdr=True),
    )
    resp = await pool.execute(request, escalated_from="L3", local_confidence=0.2)
    assert resp.content == "ok-or"
    assert captured["body"]["provider"] == {"zdr": True}


@pytest.mark.asyncio
async def test_pool_zdr_deny_applies_to_direct_openai_hosted_slot():
    captured: dict = {}
    pool = FrontierPool(
        slots=[
            ProviderSlot(
                id="openai-sr",
                executor=_mock_openai_executor(captured, model="gpt-4o"),
                keys=["sk-openai-test"],
                zdr=True,
                safety_retention=True,
            )
        ],
        allow_safety_retention_openai=False,
    )
    request = InternalRequest(
        messages=[Message(role="user", content="secret")],
        model="daari",
        provider=ProviderPreferences(zdr=True),
    )
    with pytest.raises(ZdrSafetyRetentionUnavailable):
        await pool.execute(request, escalated_from="L3", local_confidence=0.2)
    assert captured == {}


@pytest.mark.asyncio
async def test_pool_zdr_deny_does_not_exclude_non_openai_model():
    captured: dict = {}
    pool = FrontierPool(
        slots=[
            ProviderSlot(
                id="openrouter-anthropic",
                executor=_mock_openrouter_executor(captured, model="anthropic/claude-opus-4"),
                keys=["sk-or-test"],
                zdr=True,
                safety_retention=True,
            )
        ],
        allow_safety_retention_openai=False,
    )
    request = InternalRequest(
        messages=[Message(role="user", content="hello")],
        model="anthropic/claude-opus-4",
        provider=ProviderPreferences(zdr=True),
    )
    resp = await pool.execute(request, escalated_from="L3", local_confidence=0.2)
    assert resp.content == "ok-or"


@pytest.mark.asyncio
async def test_pool_operator_allow_never_weakens_stricter_client_or_key_pref():
    captured: dict = {}
    pool = FrontierPool(
        slots=[
            ProviderSlot(
                id="openrouter-sr",
                executor=_mock_openrouter_executor(captured, model="openai/gpt-4o"),
                keys=["sk-or-test"],
                zdr=True,
                safety_retention=True,
                provider_floor=ProviderFloorConfig(
                    zdr=True,
                    allow_safety_retention_openai=True,
                ),
            )
        ],
        allow_safety_retention_openai=True,
    )
    # Stricter client preference
    req_client = InternalRequest(
        messages=[Message(role="user", content="secret")],
        model="openai/gpt-4o",
        provider=ProviderPreferences(zdr=True, allow_safety_retention_openai=False),
    )
    with pytest.raises(ZdrSafetyRetentionUnavailable):
        await pool.execute(req_client, escalated_from="L3", local_confidence=0.2)

    # Stricter key preference via RequestMeta
    req_key = InternalRequest(
        messages=[Message(role="user", content="secret")],
        model="openai/gpt-4o",
        provider=ProviderPreferences(zdr=True),
        meta=RequestMeta(allow_safety_retention_openai=False),
    )
    with pytest.raises(ZdrSafetyRetentionUnavailable):
        await pool.execute(req_key, escalated_from="L3", local_confidence=0.2)
    assert captured == {}


@pytest.mark.asyncio
async def test_pool_stream_zdr_deny_safety_retention_only_fails_closed():
    captured: dict = {}
    pool = FrontierPool(
        slots=[
            ProviderSlot(
                id="openrouter-sr",
                executor=_mock_openrouter_executor(captured, model="openai/gpt-4o"),
                keys=["sk-or-test"],
                zdr=True,
                safety_retention=True,
            )
        ],
        allow_safety_retention_openai=False,
    )
    request = InternalRequest(
        messages=[Message(role="user", content="secret")],
        model="openai/gpt-4o",
        provider=ProviderPreferences(zdr=True),
    )
    with pytest.raises(ZdrSafetyRetentionUnavailable):
        async for _ in pool.stream(request, escalated_from="L3", local_confidence=0.2):
            pass


def test_build_pool_carries_safety_retention_settings(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-test")
    settings = Settings.model_validate(
        {
            "frontier": {
                "enabled": True,
                "allow_safety_retention_openai": False,
                "providers": [
                    {
                        "id": "openrouter-sr",
                        "base_url": "https://openrouter.ai/api/v1",
                        "model": "openai/gpt-4o",
                        "api_key_env": "OPENROUTER_API_KEY",
                        "zdr": True,
                        "safety_retention": True,
                    },
                    {
                        "id": "openrouter-zdr",
                        "base_url": "https://openrouter.ai/api/v1",
                        "model": "openai/gpt-4o",
                        "api_key_env": "OPENROUTER_API_KEY",
                        "zdr": True,
                        "provider_floor": {
                            "zdr": True,
                            "allow_safety_retention_openai": False,
                        },
                    },
                ],
            }
        }
    )
    pool = build_frontier_pool(settings)
    assert pool.allow_safety_retention_openai is False
    assert pool.slots[0].safety_retention is True
    assert pool.slots[1].safety_retention is False
    assert pool.slots[1].provider_floor is not None
    assert pool.slots[1].provider_floor.allow_safety_retention_openai is False


@pytest.mark.asyncio
async def test_guardrail_profile_tightens_allow_safety_retention_openai():
    settings = Settings.model_validate(
        {
            "guardrails": {
                "enabled": False,
                "profiles": {
                    "strict-zdr": {
                        "enabled": True,
                        "allow_safety_retention_openai": False,
                    },
                    "relaxed": {
                        "enabled": True,
                        "allow_safety_retention_openai": True,
                    },
                },
            }
        }
    )
    engines = profile_engines_from_settings(settings)
    assert engines["strict-zdr"].allow_safety_retention_openai is False
    assert engines["relaxed"].allow_safety_retention_openai is True

    captured: dict = {}
    pool = FrontierPool(
        slots=[
            ProviderSlot(
                id="openrouter-zdr",
                executor=_mock_openrouter_executor(captured, model="openai/gpt-4o"),
                keys=["sk-or-test"],
                zdr=True,
                safety_retention=False,
            )
        ],
    )
    router = Router(
        cache=None,
        semantic_cache=None,
        metrics=None,
        frontier=pool,
        guardrails=engine_from_block(settings.guardrails, settings=settings),
        guardrail_profiles=engines,
    )
    profile = PromptProfile(category="chat", complexity="trivial", prompt_tokens_est=10)

    req_strict = InternalRequest(
        messages=[Message(role="user", content="hello")],
        model="openai/gpt-4o",
        provider=ProviderPreferences(zdr=True, allow_safety_retention_openai=True),
        meta=RequestMeta(guardrail_profile="strict-zdr"),
    )
    await router._apply_input_policy(req_strict, profile)
    assert req_strict.meta.allow_safety_retention_openai is False

    resp = await pool.execute(req_strict, escalated_from="L3", local_confidence=0.2)
    assert resp.content == "ok-or"
    assert captured["body"]["provider"] == {
        "zdr": True,
        "allow_safety_retention_openai": False,
    }


def test_virtual_key_and_team_allow_safety_retention_openai_tighten():
    key_strict = VirtualKey(
        key_id="k1",
        name="strict",
        prefix="dk_1",
        metadata={"allow_safety_retention_openai": False},
    )
    team_relaxed = Team(
        team_id="t1",
        name="relaxed",
        metadata={"allow_safety_retention_openai": True},
    )
    assert allow_safety_retention_openai_for(key_strict, team_relaxed) is False
    assert allow_safety_retention_openai_for(None, team_relaxed) is True

    claims = AuthClaims(kind="virtual", allow_safety_retention_openai=False)
    meta = RequestMeta()
    apply_auth_claims_to_meta(meta, claims)
    assert meta.allow_safety_retention_openai is False


def test_doctor_tips_when_zdr_floor_on_and_dial_unset():
    settings = Settings()
    settings.frontier.enabled = True
    settings.frontier.providers = [
        FrontierProviderConfig(
            id="openrouter-zdr",
            base_url="https://openrouter.ai/api/v1",
            model="openai/gpt-4o",
            zdr=True,
            provider_floor=ProviderFloorConfig(zdr=True),
        )
    ]
    tip = _check_zdr_safety_retention_openai(settings)
    assert tip is not None
    assert tip.ok is False
    assert tip.optional is True
    assert "openrouter-zdr" in tip.detail
    assert "allow_safety_retention_openai" in tip.detail
    assert _check_zdr_safety_retention_dials(settings) is not None

    # Setting all dials on provider_floor silences the tip
    floor = settings.frontier.providers[0].provider_floor
    floor.allow_safety_retention_openai = False
    floor.allow_safety_retention_google = False
    floor.allow_safety_retention_other = False
    assert _check_zdr_safety_retention_openai(settings) is None
    floor.allow_safety_retention_openai = True
    floor.allow_safety_retention_google = True
    floor.allow_safety_retention_other = True
    assert _check_zdr_safety_retention_openai(settings) is None

    # Setting on global frontier silences the tip
    floor.allow_safety_retention_openai = None
    floor.allow_safety_retention_google = None
    floor.allow_safety_retention_other = None
    settings.frontier.allow_safety_retention_openai = False
    settings.frontier.allow_safety_retention_google = False
    settings.frontier.allow_safety_retention_other = False
    assert _check_zdr_safety_retention_openai(settings) is None

    # No ZDR floor -> quiet
    settings.frontier.allow_safety_retention_openai = None
    settings.frontier.allow_safety_retention_google = None
    settings.frontier.allow_safety_retention_other = None
    settings.frontier.providers[0].provider_floor = ProviderFloorConfig(data_collection="deny")
    assert _check_zdr_safety_retention_openai(settings) is None
