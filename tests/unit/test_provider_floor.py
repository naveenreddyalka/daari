"""Operator data-policy floor for marketplace legs (#2418)."""

from __future__ import annotations

import json

import httpx
import pytest

from daari.config.settings import FrontierProviderConfig, ProviderFloorConfig, Settings
from daari.gateway.internal import InternalRequest, Message
from daari.gateway.provider_prefs import (
    ProviderPreferences,
    ZdrUnavailable,
    as_openrouter_payload,
    merge_provider_floor,
    parse_provider,
    require_zdr_slot,
)
from daari.router.frontier import FrontierExecutor
from daari.router.frontier_pool import FrontierPool, ProviderSlot, build_frontier_pool
from daari.setup.doctor import _check_provider_floor


def test_merge_floor_when_client_omits_provider():
    floor = ProviderFloorConfig(zdr=True, data_collection="deny", only=["anthropic"])
    merged = merge_provider_floor(None, floor)
    assert merged is not None
    assert merged.zdr is True
    assert merged.data_collection == "deny"
    assert merged.only == ["anthropic"]
    assert as_openrouter_payload(merged) == {
        "zdr": True,
        "data_collection": "deny",
        "only": ["anthropic"],
    }


def test_client_cannot_weaken_zdr_or_data_collection():
    floor = ProviderFloorConfig(zdr=True, data_collection="deny")
    client = ProviderPreferences(zdr=False, data_collection="allow", sort="price")
    merged = merge_provider_floor(client, floor)
    assert merged is not None
    assert merged.zdr is True
    assert merged.data_collection == "deny"
    assert merged.sort == "price"


def test_only_intersects_floor_and_client():
    floor = ProviderFloorConfig(only=["anthropic", "openai", "google"])
    client = ProviderPreferences(only=["openai", "mistral"])
    merged = merge_provider_floor(client, floor)
    assert merged is not None
    assert merged.only == ["openai"]


def test_client_may_tighten_only_and_add_ignore():
    floor = ProviderFloorConfig(only=["anthropic", "openai"], ignore=["together"])
    client = ProviderPreferences(only=["anthropic"], ignore=["novita"])
    merged = merge_provider_floor(client, floor)
    assert merged is not None
    assert merged.only == ["anthropic"]
    assert merged.ignore == ["together", "novita"]


def test_empty_floor_leaves_client_unchanged():
    client = ProviderPreferences(sort="latency")
    assert merge_provider_floor(client, None) is client
    assert merge_provider_floor(client, ProviderFloorConfig()) is client
    assert merge_provider_floor(None, None) is None
    assert merge_provider_floor(None, ProviderFloorConfig()) is None


def test_floor_zdr_fails_closed_without_slot_zdr():
    prefs = merge_provider_floor(None, ProviderFloorConfig(zdr=True))
    with pytest.raises(ZdrUnavailable, match="zdr"):
        require_zdr_slot(prefs, [FrontierProviderConfig(id="openrouter", zdr=False)])


@pytest.mark.asyncio
async def test_pool_applies_floor_when_client_sends_no_provider():
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["body"] = json.loads(request.content)
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": "ok"}}],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1, "cost": 0.01},
            },
        )

    executor = FrontierExecutor(
        base_url="https://openrouter.ai/api/v1",
        default_model="openrouter/auto",
        api_key="sk-or-test",
        provider="openrouter",
        transport=httpx.MockTransport(handler),
    )
    floor = ProviderFloorConfig(zdr=True, data_collection="deny")
    pool = FrontierPool(
        slots=[
            ProviderSlot(
                id="openrouter",
                executor=executor,
                keys=["sk-or-test"],
                zdr=True,
                provider_floor=floor,
            )
        ]
    )
    request = InternalRequest(
        messages=[Message(role="user", content="hello")],
        model="daari",
        provider=None,
    )
    response = await pool.execute(request, escalated_from="L3", local_confidence=0.2)
    assert captured["body"]["provider"] == {"zdr": True, "data_collection": "deny"}
    assert response.daari_meta.provider_prefs == {"zdr": True, "data_collection": "deny"}


@pytest.mark.asyncio
async def test_pool_floor_zdr_fails_closed_without_slot_flag():
    executor = FrontierExecutor(
        base_url="https://openrouter.ai/api/v1",
        default_model="openrouter/auto",
        api_key="sk-or-test",
        provider="openrouter",
    )
    pool = FrontierPool(
        slots=[
            ProviderSlot(
                id="openrouter",
                executor=executor,
                keys=["sk-or-test"],
                zdr=False,
                provider_floor=ProviderFloorConfig(zdr=True),
            )
        ]
    )
    request = InternalRequest(
        messages=[Message(role="user", content="secret")],
        model="daari",
        provider=None,
    )
    with pytest.raises(ZdrUnavailable):
        await pool.execute(request, escalated_from="L3", local_confidence=0.1)


def test_build_pool_carries_provider_floor(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-test")
    settings = Settings.model_validate(
        {
            "frontier": {
                "enabled": True,
                "providers": [
                    {
                        "id": "openrouter",
                        "base_url": "https://openrouter.ai/api/v1",
                        "model": "openrouter/auto",
                        "api_key_env": "OPENROUTER_API_KEY",
                        "provider_floor": {
                            "zdr": True,
                            "data_collection": "deny",
                            "only": ["anthropic"],
                            "ignore": ["together"],
                        },
                    }
                ],
            }
        }
    )
    pool = build_frontier_pool(settings)
    assert len(pool.slots) == 1
    floor = pool.slots[0].provider_floor
    assert floor is not None
    assert floor.zdr is True
    assert floor.data_collection == "deny"
    assert floor.only == ["anthropic"]
    assert floor.ignore == ["together"]


def test_doctor_tips_when_openrouter_slot_lacks_floor():
    settings = Settings.model_validate(
        {
            "frontier": {
                "enabled": True,
                "providers": [
                    {
                        "id": "openrouter",
                        "base_url": "https://openrouter.ai/api/v1",
                        "model": "openrouter/auto",
                    }
                ],
            }
        }
    )
    tip = _check_provider_floor(settings)
    assert tip is not None
    assert tip.ok is False
    assert tip.optional is True
    assert "provider_floor" in tip.detail
    assert "openrouter" in tip.detail.lower()


def test_doctor_quiet_when_floor_set_or_non_openrouter():
    settings = Settings.model_validate(
        {
            "frontier": {
                "enabled": True,
                "providers": [
                    {
                        "id": "openrouter",
                        "base_url": "https://openrouter.ai/api/v1",
                        "model": "openrouter/auto",
                        "provider_floor": {"data_collection": "deny"},
                    },
                    {
                        "id": "openai",
                        "base_url": "https://api.openai.com/v1",
                        "model": "gpt-4o-mini",
                    },
                ],
            }
        }
    )
    assert _check_provider_floor(settings) is None


def test_parse_provider_still_works_alongside_floor():
    prefs = parse_provider({"data_collection": "allow", "zdr": False, "sort": "price"})
    floor = ProviderFloorConfig(zdr=True, data_collection="deny")
    merged = merge_provider_floor(prefs, floor)
    assert merged is not None
    assert merged.zdr is True
    assert merged.data_collection == "deny"
    assert merged.sort == "price"
