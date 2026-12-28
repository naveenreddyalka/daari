"""provider.tee and :tee slugs are honored or refused (#2773)."""

from __future__ import annotations

import json

import httpx
import pytest

from daari.config.settings import FrontierProviderConfig, ProviderFloorConfig, Settings
from daari.gateway.internal import InternalRequest, Message
from daari.gateway.provider_prefs import (
    ProviderPreferences,
    TeeUnavailable,
    apply_modality_provider,
    as_openrouter_payload,
    merge_provider_floor,
    parse_provider,
    require_tee_slot,
)
from daari.pricing import resolve_price
from daari.router.aliases import local_model_alias
from daari.router.frontier import FrontierExecutor
from daari.router.frontier_pool import FrontierPool, ProviderSlot, build_frontier_pool
from daari.router.retry import RetryPolicy


def _executor(slot_id: str, base_url: str, seen: list, *, status: int = 200) -> FrontierExecutor:
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        if status != 200:
            return httpx.Response(status, json={"error": {"message": "down"}})
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": "Frontier answer with enough detail."}}],
                "usage": {"prompt_tokens": 8, "completion_tokens": 6},
            },
        )

    return FrontierExecutor(
        base_url=base_url,
        default_model="openai/gpt-4o",
        api_key="sk-test",
        provider=slot_id,
        transport=httpx.MockTransport(handler),
        retry=RetryPolicy(attempts=1, base_delay=0.0, max_delay=0.0, jitter=0.0),
    )


def _slot(slot_id: str, base_url: str, seen: list, *, status: int = 200, **kwargs) -> ProviderSlot:
    return ProviderSlot(
        id=slot_id,
        executor=_executor(slot_id, base_url, seen, status=status),
        keys=["sk-test"],
        **kwargs,
    )


def _pool(*slots: ProviderSlot) -> FrontierPool:
    first = slots[0].executor
    return FrontierPool(
        slots=list(slots), base_url=first.base_url, default_model=first.default_model,
        api_key="sk-test",
    )


def _request(model: str = "openai/gpt-4o", provider: ProviderPreferences | None = None):
    return InternalRequest(
        messages=[Message(role="user", content="hi")], model=model, provider=provider
    )


OPENROUTER = "https://openrouter.ai/api/v1"
DIRECT = "https://api.openai.com/v1"


def test_parse_provider_keeps_tee():
    assert ProviderPreferences().tee is False
    prefs = parse_provider({"tee": True})
    assert prefs is not None
    assert prefs.tee is True
    assert parse_provider({"tee": False}) is None


def test_openrouter_payloads_forward_tee():
    prefs = parse_provider({"tee": True, "zdr": True})
    assert as_openrouter_payload(prefs) == {"zdr": True, "tee": True}
    fragment, dropped = apply_modality_provider(
        ProviderPreferences(tee=True), base_url=OPENROUTER
    )
    assert fragment == {"tee": True}
    assert dropped == []


def test_tee_slug_sets_provider_tee():
    request = _request("anthropic/claude-opus-5-6:tee")
    assert request.provider is not None and request.provider.tee is True
    merged = _request("openai/gpt-4o:tee", ProviderPreferences(zdr=True))
    assert merged.provider.tee and merged.provider.zdr
    assert _request("openai/gpt-4o:floor").provider is None
    assert local_model_alias("openai/gpt-4o:tee") is None
    assert local_model_alias("openai/gpt-4o:floor") == "floor"
    assert local_model_alias("openai/gpt-4o:nitro") == "nitro"


def test_tee_slug_prices_as_base_model():
    pricing = Settings().pricing
    base = resolve_price("openai/gpt-4o", pricing, fallback_per_1k=0.002)
    tee = resolve_price("openai/gpt-4o:tee", pricing, fallback_per_1k=0.002)
    assert not base.is_fallback
    assert tee == base


def test_floor_tee_is_tighten_only():
    floor = ProviderFloorConfig(tee=True)
    assert floor.is_set()
    assert merge_provider_floor(None, floor).tee is True
    assert merge_provider_floor(ProviderPreferences(tee=False, zdr=True), floor).tee is True
    client = ProviderPreferences(tee=True)
    assert merge_provider_floor(client, ProviderFloorConfig(zdr=True)).tee is True


def test_require_tee_slot():
    prefs = ProviderPreferences(tee=True)
    direct = FrontierProviderConfig(id="openai", base_url=DIRECT)
    assert direct.tee is False
    with pytest.raises(TeeUnavailable, match="refusing to drop the constraint"):
        require_tee_slot(prefs, [direct])
    require_tee_slot(prefs, [direct, FrontierProviderConfig(id="x", base_url=OPENROUTER)])
    require_tee_slot(prefs, [FrontierProviderConfig(id="enclave", base_url=DIRECT, tee=True)])
    require_tee_slot(None, [direct])


def test_build_frontier_pool_carries_slot_tee(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    settings = Settings()
    settings.frontier.enabled = True
    settings.frontier.providers = [FrontierProviderConfig(id="enclave", tee=True)]
    assert build_frontier_pool(settings).slots[0].tee is True


@pytest.mark.asyncio
async def test_pool_forwards_tee_slug_to_openrouter():
    direct_seen: list = []
    seen: list = []
    pool = _pool(_slot("direct", DIRECT, direct_seen), _slot("openrouter", OPENROUTER, seen))
    request = _request("openai/gpt-4o:tee")
    request.model = "llama3.2:3b"
    await pool.execute(request, escalated_from="L3", local_confidence=0.1)
    assert direct_seen == []
    assert seen[0]["model"] == "openai/gpt-4o:tee"
    assert seen[0]["provider"] == {"tee": True}


@pytest.mark.asyncio
async def test_pool_never_falls_back_to_non_tee_slot():
    direct_seen: list = []
    seen: list = []
    pool = _pool(
        _slot("openrouter", OPENROUTER, seen, status=503),
        _slot("direct", DIRECT, direct_seen),
    )
    with pytest.raises(RuntimeError):
        await pool.execute(
            _request(provider=ProviderPreferences(tee=True)),
            escalated_from="L3",
            local_confidence=0.1,
        )
    assert seen and direct_seen == []


@pytest.mark.asyncio
async def test_pool_accepts_declared_tee_slot():
    seen: list = []
    pool = _pool(_slot("enclave", DIRECT, seen, tee=True))
    await pool.execute(_request("gpt-4o:tee"), escalated_from="L3", local_confidence=0.1)
    assert seen[0]["model"] == "openai/gpt-4o"
    assert "provider" not in seen[0]


@pytest.mark.asyncio
async def test_pool_applies_tee_floor_across_slots():
    seen: list = []
    pool = _pool(
        _slot("openrouter", OPENROUTER, seen),
        _slot("other", OPENROUTER, [], provider_floor=ProviderFloorConfig(tee=True)),
    )
    await pool.execute(_request(), escalated_from="L3", local_confidence=0.1)
    assert seen[0]["provider"] == {"tee": True}


@pytest.mark.asyncio
async def test_pool_execute_and_stream_refuse_without_tee_slot():
    pool = _pool(_slot("direct", DIRECT, []))
    request = _request(provider=ProviderPreferences(tee=True))
    with pytest.raises(TeeUnavailable):
        await pool.execute(request, escalated_from="L3", local_confidence=0.1)
    with pytest.raises(TeeUnavailable):
        async for _ in pool.stream(request):
            pass
