"""Verified ZDR sieve: verified_zdr dial, key data_policy, zdr_enforced traces (#2769)."""

from __future__ import annotations

import pytest

from daari.config.settings import FrontierProviderConfig, ProviderFloorConfig, Settings
from daari.gateway.provider_prefs import (
    ProviderPreferences,
    VerifiedZdrConflict,
    ZdrUnavailable,
    as_openrouter_payload,
    effective_data_policy,
    merge_provider_floor,
    parse_provider,
    require_zdr_slot,
)
from daari.observability.trace import RequestTrace, TraceStore


def _slot(slot_id: str, *, zdr: bool = False, verified_zdr: bool = False, floor=None):
    return FrontierProviderConfig(
        id=slot_id,
        base_url="https://openrouter.ai/api/v1",
        model="openai/gpt-4o",
        zdr=zdr,
        verified_zdr=verified_zdr,
        provider_floor=floor,
    )


def test_verified_zdr_implies_zdr():
    prefs = parse_provider({"verified_zdr": True})
    assert prefs is not None
    assert prefs.verified_zdr is True
    assert prefs.zdr is True


def test_verified_zdr_with_zdr_false_is_conflict():
    with pytest.raises(VerifiedZdrConflict):
        parse_provider({"verified_zdr": True, "zdr": False})


def test_openrouter_payload_keeps_zdr_and_omits_verified_flag():
    payload = as_openrouter_payload(ProviderPreferences(verified_zdr=True, zdr=True))
    assert payload["zdr"] is True
    assert "verified_zdr" not in payload


def test_require_zdr_slot_refuses_without_verified_slot():
    prefs = ProviderPreferences(verified_zdr=True, zdr=True)
    with pytest.raises(ZdrUnavailable, match="verified"):
        require_zdr_slot(prefs, [_slot("or", zdr=True)])


def test_require_zdr_slot_accepts_verified_slot():
    prefs = ProviderPreferences(verified_zdr=True, zdr=True)
    require_zdr_slot(prefs, [_slot("plain", zdr=True), _slot("ver", zdr=True, verified_zdr=True)])


def test_floor_verified_zdr_tightens_client():
    floor = ProviderFloorConfig(verified_zdr=True)
    assert floor.is_set()
    merged = merge_provider_floor(ProviderPreferences(), floor)
    assert merged is not None
    assert merged.verified_zdr is True
    assert merged.zdr is True
    merged_none = merge_provider_floor(None, floor)
    assert merged_none is not None and merged_none.verified_zdr and merged_none.zdr


@pytest.mark.asyncio
async def test_frontier_pool_sieves_to_verified_slots(monkeypatch):
    from daari.gateway.internal import InternalRequest, Message
    from daari.router.frontier_pool import FrontierPool, ProviderSlot

    class _Exec:
        provider = "openrouter"
        base_url = "https://openrouter.ai/api/v1"
        default_model = "openai/gpt-4o"
        api_key = "k"
        prompt_cache = False

    plain = ProviderSlot(id="plain", executor=_Exec(), keys=["k"], zdr=True)
    pool = FrontierPool(
        slots=[plain],
        base_url=_Exec.base_url,
        default_model=_Exec.default_model,
        api_key="k",
        provider="openrouter",
    )
    request = InternalRequest(
        messages=[Message(role="user", content="hi")],
        model="openai/gpt-4o",
        provider=ProviderPreferences(verified_zdr=True, zdr=True),
    )
    with pytest.raises(ZdrUnavailable):
        await pool.execute(request, escalated_from="L3", local_confidence=0.1)


def test_effective_data_policy_from_floors():
    settings = Settings()
    settings.frontier.enabled = True
    settings.frontier.providers = [
        _slot(
            "a",
            zdr=True,
            verified_zdr=True,
            floor=ProviderFloorConfig(verified_zdr=True, allow_safety_retention_openai=False),
        ),
        _slot(
            "b",
            zdr=True,
            verified_zdr=True,
            floor=ProviderFloorConfig(verified_zdr=True, allow_safety_retention_openai=False),
        ),
    ]
    policy = effective_data_policy(settings)
    assert policy["zdr"] is True
    assert policy["verified_zdr"] is True
    assert policy["allow_safety_retention_openai"] is False


def test_effective_data_policy_requires_every_slot():
    settings = Settings()
    settings.frontier.enabled = True
    settings.frontier.providers = [
        _slot("a", zdr=True, floor=ProviderFloorConfig(zdr=True)),
        _slot("b"),
    ]
    policy = effective_data_policy(settings)
    assert policy["zdr"] is False
    assert policy["verified_zdr"] is False


def test_effective_data_policy_local_only_is_zdr():
    settings = Settings()
    settings.frontier.enabled = False
    policy = effective_data_policy(settings)
    assert policy["zdr"] is True
    assert policy["verified_zdr"] is True


def test_trace_store_records_and_filters_zdr_enforced(tmp_path):
    store = TraceStore(tmp_path / "traces.sqlite3")
    enforced = RequestTrace("t-zdr")
    plain = RequestTrace("t-plain")
    store.save(enforced, tier="L6", zdr_enforced=True)
    store.save(plain, tier="L3")
    assert store.get("t-zdr")["zdr_enforced"] is True
    assert store.get("t-plain")["zdr_enforced"] is False
    only = store.list(zdr_enforced=True)
    assert [row["trace_id"] for row in only] == ["t-zdr"]
    assert only[0]["zdr_enforced"] is True
    off = store.list(zdr_enforced=False)
    assert [row["trace_id"] for row in off] == ["t-plain"]
    assert len(store.list()) == 2


def test_trace_store_zdr_enforced_from_step(tmp_path):
    store = TraceStore(tmp_path / "traces.sqlite3")
    trace = RequestTrace("t-step")
    trace.add("zdr_enforced", verified=True)
    store.save(trace, tier="L6")
    assert store.get("t-step")["zdr_enforced"] is True
