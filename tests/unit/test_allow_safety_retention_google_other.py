"""Google / other Safety Retention dials under ZDR (#2553)."""

from __future__ import annotations

import json

import httpx
import pytest

from daari.auth.virtual_keys import (
    Team,
    VirtualKey,
    allow_safety_retention_google_for,
    allow_safety_retention_other_for,
)
from daari.config.settings import FrontierProviderConfig, ProviderFloorConfig, Settings
from daari.gateway.internal import InternalRequest, Message, RequestMeta
from daari.gateway.provider_prefs import (
    ProviderPreferences,
    ZdrSafetyRetentionUnavailable,
    as_openrouter_payload,
    is_google_target,
    is_other_target,
    merge_provider_floor,
    parse_provider,
)
from daari.router.frontier import FrontierExecutor
from daari.router.frontier_pool import FrontierPool, ProviderSlot, build_frontier_pool
from daari.router.openrouter import openrouter_slot
from daari.server.auth import AuthClaims, apply_auth_claims_to_meta
from daari.setup.doctor import _check_zdr_safety_retention_dials


def test_provider_preferences_google_other_default_omitted():
    prefs = ProviderPreferences(zdr=True)
    assert prefs.allow_safety_retention_google is None
    assert prefs.allow_safety_retention_other is None
    assert as_openrouter_payload(prefs) == {"zdr": True}


def test_provider_preferences_google_other_false_serialized():
    prefs = parse_provider(
        {
            "zdr": True,
            "allow_safety_retention_google": False,
            "allow_safety_retention_other": False,
        }
    )
    assert prefs is not None
    assert prefs.allow_safety_retention_google is False
    assert prefs.allow_safety_retention_other is False
    assert as_openrouter_payload(prefs) == {
        "zdr": True,
        "allow_safety_retention_google": False,
        "allow_safety_retention_other": False,
    }


def test_merge_floor_tightens_google_and_other_never_weakens():
    floor_deny = ProviderFloorConfig(
        zdr=True,
        allow_safety_retention_google=False,
        allow_safety_retention_other=False,
    )
    assert floor_deny.is_set() is True

    merged_none = merge_provider_floor(None, floor_deny)
    assert merged_none is not None
    assert merged_none.allow_safety_retention_google is False
    assert merged_none.allow_safety_retention_other is False

    merged_true = merge_provider_floor(
        ProviderPreferences(
            zdr=True,
            allow_safety_retention_google=True,
            allow_safety_retention_other=True,
        ),
        floor_deny,
    )
    assert merged_true is not None
    assert merged_true.allow_safety_retention_google is False
    assert merged_true.allow_safety_retention_other is False

    floor_allow = ProviderFloorConfig(
        zdr=True,
        allow_safety_retention_google=True,
        allow_safety_retention_other=True,
    )
    merged_client = merge_provider_floor(
        ProviderPreferences(
            zdr=True,
            allow_safety_retention_google=False,
            allow_safety_retention_other=False,
        ),
        floor_allow,
    )
    assert merged_client is not None
    assert merged_client.allow_safety_retention_google is False
    assert merged_client.allow_safety_retention_other is False

    assert ProviderFloorConfig(allow_safety_retention_google=True).is_set() is False
    assert ProviderFloorConfig(allow_safety_retention_google=False).is_set() is True
    assert ProviderFloorConfig(allow_safety_retention_other=False).is_set() is True


def test_is_google_and_other_target_detection():
    assert is_google_target("google/gemini-2.5-pro") is True
    assert is_google_target("google.gemini-pro") is True
    assert is_google_target("openai/gpt-4o") is False
    assert is_google_target("anthropic/claude-opus-4") is False

    google_direct = FrontierProviderConfig(
        id="google",
        base_url="https://generativelanguage.googleapis.com/v1beta",
        model="gemini-2.5-pro",
        zdr=True,
    )
    assert is_google_target("daari", google_direct) is True
    assert is_other_target("daari", google_direct) is False

    anthropic = FrontierProviderConfig(
        id="anthropic",
        base_url="https://api.anthropic.com",
        model="claude-sonnet-4",
        zdr=True,
    )
    assert is_google_target("daari", anthropic) is False
    assert is_other_target("daari", anthropic) is True
    assert is_other_target("anthropic/claude-opus-4") is True
    assert is_other_target("openai/gpt-4o") is False
    assert is_other_target("google/gemini-2.5-pro") is False

    or_google = openrouter_slot(
        model="google/gemini-2.5-pro", zdr=True, safety_retention=True
    )
    assert or_google.safety_retention is True
    assert is_google_target("daari", or_google) is True


def _mock_openrouter_executor(captured: dict, *, model: str) -> FrontierExecutor:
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


@pytest.mark.asyncio
async def test_pool_zdr_deny_google_safety_retention_only_fails_closed():
    captured: dict = {}
    pool = FrontierPool(
        slots=[
            ProviderSlot(
                id="openrouter-sr",
                executor=_mock_openrouter_executor(
                    captured, model="google/gemini-2.5-pro"
                ),
                keys=["sk-or-test"],
                zdr=True,
                safety_retention=True,
            )
        ],
        allow_safety_retention_google=False,
    )
    request = InternalRequest(
        messages=[Message(role="user", content="secret")],
        model="google/gemini-2.5-pro",
        provider=ProviderPreferences(zdr=True, allow_safety_retention_google=True),
    )
    with pytest.raises(ZdrSafetyRetentionUnavailable) as exc:
        await pool.execute(request, escalated_from="L3", local_confidence=0.2)
    assert "safety retention" in str(exc.value).lower()
    assert "google" in str(exc.value).lower()
    assert captured == {}


@pytest.mark.asyncio
async def test_pool_zdr_deny_google_excludes_sr_and_uses_full_zdr():
    captured_sr: dict = {}
    captured_zdr: dict = {}
    pool = FrontierPool(
        slots=[
            ProviderSlot(
                id="openrouter-sr",
                executor=_mock_openrouter_executor(
                    captured_sr, model="google/gemini-2.5-pro"
                ),
                keys=["sk-or-test"],
                zdr=True,
                safety_retention=True,
            ),
            ProviderSlot(
                id="openrouter-full-zdr",
                executor=_mock_openrouter_executor(
                    captured_zdr, model="google/gemini-2.5-pro"
                ),
                keys=["sk-or-test"],
                zdr=True,
                safety_retention=False,
            ),
        ],
        allow_safety_retention_google=False,
    )
    request = InternalRequest(
        messages=[Message(role="user", content="hello")],
        model="google/gemini-2.5-pro",
        provider=ProviderPreferences(zdr=True),
    )
    resp = await pool.execute(request, escalated_from="L3", local_confidence=0.2)
    assert resp.content == "ok-or"
    assert captured_sr == {}
    assert captured_zdr["body"]["provider"] == {
        "zdr": True,
        "allow_safety_retention_google": False,
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("dial", (True, None))
async def test_pool_zdr_google_allow_or_unset_keeps_todays_selection(dial):
    captured: dict = {}
    pool = FrontierPool(
        slots=[
            ProviderSlot(
                id="openrouter-sr",
                executor=_mock_openrouter_executor(
                    captured, model="google/gemini-2.5-pro"
                ),
                keys=["sk-or-test"],
                zdr=True,
                safety_retention=True,
            )
        ],
        allow_safety_retention_google=dial,
    )
    request = InternalRequest(
        messages=[Message(role="user", content="hello")],
        model="google/gemini-2.5-pro",
        provider=ProviderPreferences(zdr=True),
    )
    resp = await pool.execute(request, escalated_from="L3", local_confidence=0.2)
    assert resp.content == "ok-or"
    assert captured["body"]["provider"] == {"zdr": True}


@pytest.mark.asyncio
async def test_pool_zdr_deny_other_safety_retention_only_fails_closed():
    captured: dict = {}
    pool = FrontierPool(
        slots=[
            ProviderSlot(
                id="openrouter-sr",
                executor=_mock_openrouter_executor(
                    captured, model="anthropic/claude-opus-4"
                ),
                keys=["sk-or-test"],
                zdr=True,
                safety_retention=True,
            )
        ],
        allow_safety_retention_other=False,
    )
    request = InternalRequest(
        messages=[Message(role="user", content="secret")],
        model="anthropic/claude-opus-4",
        provider=ProviderPreferences(zdr=True),
    )
    with pytest.raises(ZdrSafetyRetentionUnavailable) as exc:
        await pool.execute(request, escalated_from="L3", local_confidence=0.2)
    assert "safety retention" in str(exc.value).lower()
    assert captured == {}


@pytest.mark.asyncio
async def test_pool_zdr_deny_other_excludes_sr_and_uses_full_zdr():
    captured_sr: dict = {}
    captured_zdr: dict = {}
    pool = FrontierPool(
        slots=[
            ProviderSlot(
                id="openrouter-sr",
                executor=_mock_openrouter_executor(
                    captured_sr, model="meta-llama/llama-3.1-70b"
                ),
                keys=["sk-or-test"],
                zdr=True,
                safety_retention=True,
            ),
            ProviderSlot(
                id="openrouter-full-zdr",
                executor=_mock_openrouter_executor(
                    captured_zdr, model="meta-llama/llama-3.1-70b"
                ),
                keys=["sk-or-test"],
                zdr=True,
                safety_retention=False,
            ),
        ],
        allow_safety_retention_other=False,
    )
    request = InternalRequest(
        messages=[Message(role="user", content="hello")],
        model="meta-llama/llama-3.1-70b",
        provider=ProviderPreferences(zdr=True),
    )
    resp = await pool.execute(request, escalated_from="L3", local_confidence=0.2)
    assert resp.content == "ok-or"
    assert captured_sr == {}
    assert captured_zdr["body"]["provider"] == {
        "zdr": True,
        "allow_safety_retention_other": False,
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("dial", (True, None))
async def test_pool_zdr_other_allow_or_unset_keeps_todays_selection(dial):
    captured: dict = {}
    pool = FrontierPool(
        slots=[
            ProviderSlot(
                id="openrouter-sr",
                executor=_mock_openrouter_executor(
                    captured, model="anthropic/claude-opus-4"
                ),
                keys=["sk-or-test"],
                zdr=True,
                safety_retention=True,
            )
        ],
        allow_safety_retention_other=dial,
    )
    request = InternalRequest(
        messages=[Message(role="user", content="hello")],
        model="anthropic/claude-opus-4",
        provider=ProviderPreferences(zdr=True),
    )
    resp = await pool.execute(request, escalated_from="L3", local_confidence=0.2)
    assert resp.content == "ok-or"
    assert captured["body"]["provider"] == {"zdr": True}


@pytest.mark.asyncio
async def test_pool_google_deny_does_not_exclude_openai_or_other():
    captured: dict = {}
    pool = FrontierPool(
        slots=[
            ProviderSlot(
                id="openrouter-openai-sr",
                executor=_mock_openrouter_executor(captured, model="openai/gpt-4o"),
                keys=["sk-or-test"],
                zdr=True,
                safety_retention=True,
            )
        ],
        allow_safety_retention_google=False,
        allow_safety_retention_other=False,
    )
    request = InternalRequest(
        messages=[Message(role="user", content="hello")],
        model="openai/gpt-4o",
        provider=ProviderPreferences(zdr=True),
    )
    resp = await pool.execute(request, escalated_from="L3", local_confidence=0.2)
    assert resp.content == "ok-or"


@pytest.mark.asyncio
async def test_pool_operator_allow_never_weakens_stricter_google_client_or_key():
    captured: dict = {}
    pool = FrontierPool(
        slots=[
            ProviderSlot(
                id="openrouter-sr",
                executor=_mock_openrouter_executor(
                    captured, model="google/gemini-2.5-pro"
                ),
                keys=["sk-or-test"],
                zdr=True,
                safety_retention=True,
                provider_floor=ProviderFloorConfig(
                    zdr=True,
                    allow_safety_retention_google=True,
                ),
            )
        ],
        allow_safety_retention_google=True,
    )
    req_client = InternalRequest(
        messages=[Message(role="user", content="secret")],
        model="google/gemini-2.5-pro",
        provider=ProviderPreferences(zdr=True, allow_safety_retention_google=False),
    )
    with pytest.raises(ZdrSafetyRetentionUnavailable):
        await pool.execute(req_client, escalated_from="L3", local_confidence=0.2)

    req_key = InternalRequest(
        messages=[Message(role="user", content="secret")],
        model="google/gemini-2.5-pro",
        provider=ProviderPreferences(zdr=True),
        meta=RequestMeta(allow_safety_retention_google=False),
    )
    with pytest.raises(ZdrSafetyRetentionUnavailable):
        await pool.execute(req_key, escalated_from="L3", local_confidence=0.2)
    assert captured == {}


def test_build_pool_carries_google_other_settings(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-test")
    settings = Settings.model_validate(
        {
            "frontier": {
                "enabled": True,
                "allow_safety_retention_google": False,
                "allow_safety_retention_other": False,
                "providers": [
                    {
                        "id": "openrouter-google-sr",
                        "base_url": "https://openrouter.ai/api/v1",
                        "model": "google/gemini-2.5-pro",
                        "api_key_env": "OPENROUTER_API_KEY",
                        "zdr": True,
                        "safety_retention": True,
                        "provider_floor": {
                            "zdr": True,
                            "allow_safety_retention_google": False,
                            "allow_safety_retention_other": False,
                        },
                    },
                ],
            }
        }
    )
    pool = build_frontier_pool(settings)
    assert pool.allow_safety_retention_google is False
    assert pool.allow_safety_retention_other is False
    assert pool.slots[0].provider_floor is not None
    assert pool.slots[0].provider_floor.allow_safety_retention_google is False
    assert pool.slots[0].provider_floor.allow_safety_retention_other is False


def test_virtual_key_and_team_google_other_tighten():
    key_strict = VirtualKey(
        key_id="k1",
        name="strict",
        prefix="dk_1",
        metadata={
            "allow_safety_retention_google": False,
            "allow_safety_retention_other": False,
        },
    )
    team_relaxed = Team(
        team_id="t1",
        name="relaxed",
        metadata={
            "allow_safety_retention_google": True,
            "allow_safety_retention_other": True,
        },
    )
    assert allow_safety_retention_google_for(key_strict, team_relaxed) is False
    assert allow_safety_retention_other_for(key_strict, team_relaxed) is False
    assert allow_safety_retention_google_for(None, team_relaxed) is True

    claims = AuthClaims(
        kind="virtual",
        allow_safety_retention_google=False,
        allow_safety_retention_other=False,
    )
    meta = RequestMeta()
    apply_auth_claims_to_meta(meta, claims)
    assert meta.allow_safety_retention_google is False
    assert meta.allow_safety_retention_other is False


def test_doctor_tips_when_zdr_floor_on_and_google_or_other_unset():
    settings = Settings()
    settings.frontier.enabled = True
    settings.frontier.providers = [
        FrontierProviderConfig(
            id="openrouter-zdr",
            base_url="https://openrouter.ai/api/v1",
            model="google/gemini-2.5-pro",
            zdr=True,
            provider_floor=ProviderFloorConfig(zdr=True),
        )
    ]
    tip = _check_zdr_safety_retention_dials(settings)
    assert tip is not None
    assert tip.ok is False
    assert tip.optional is True
    assert "openrouter-zdr" in tip.detail
    assert "allow_safety_retention_google" in tip.detail
    assert "allow_safety_retention_other" in tip.detail

    settings.frontier.providers[0].provider_floor.allow_safety_retention_google = False
    settings.frontier.providers[0].provider_floor.allow_safety_retention_other = False
    settings.frontier.providers[0].provider_floor.allow_safety_retention_openai = False
    assert _check_zdr_safety_retention_dials(settings) is None

    settings.frontier.providers[0].provider_floor.allow_safety_retention_google = None
    settings.frontier.providers[0].provider_floor.allow_safety_retention_other = None
    settings.frontier.providers[0].provider_floor.allow_safety_retention_openai = None
    settings.frontier.allow_safety_retention_google = False
    settings.frontier.allow_safety_retention_other = False
    settings.frontier.allow_safety_retention_openai = False
    assert _check_zdr_safety_retention_dials(settings) is None
