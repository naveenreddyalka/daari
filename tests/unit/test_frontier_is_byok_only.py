"""BYOK frontier_is_byok_only — block shared capacity for the whole frontier provider (#2541)."""

from __future__ import annotations

import httpx
import pytest
from httpx import ASGITransport, AsyncClient

from daari.auth.frontier_binding import (
    FrontierBindingError,
    binding_from_meta,
    byok_only_from_meta,
    effective_byok_only,
    write_binding_to_meta,
)
from daari.auth.virtual_keys import VirtualKeyStore
from daari.gateway.admin_read import redact_key, redact_team
from daari.gateway.internal import DaariMeta, InternalRequest, InternalResponse, Message, RequestMeta
from daari.observability.metrics import Metrics
from daari.observability.spend import SpendContext, bind_spend_context, current_spend_context
from daari.router.circuit_breaker import CircuitBreaker
from daari.router.frontier import FrontierExecutor
from daari.router.frontier_pool import FrontierPool, ProviderSlot
from daari.router.router import AppContext
from daari.server.app import create_app
from daari.server.auth import AuthClaims, apply_auth_claims_to_meta


def _request(**meta_kwargs) -> InternalRequest:
    return InternalRequest(
        messages=[Message(role="user", content="escalate me")],
        model="daari",
        meta=RequestMeta(**meta_kwargs),
    )


def _ok(provider: str = "primary") -> InternalResponse:
    return InternalResponse(
        content=f"answer from {provider}",
        model="gpt-4o-mini",
        daari_meta=DaariMeta(
            tier="L6",
            executor="frontier",
            provider_id=provider,
            latency_ms=10,
            model="gpt-4o-mini",
        ),
    )


def _status_error(status: int) -> httpx.HTTPStatusError:
    upstream = httpx.Request("POST", "http://frontier.test/v1/chat/completions")
    return httpx.HTTPStatusError(
        f"http {status}",
        request=upstream,
        response=httpx.Response(status, request=upstream),
    )


def test_binding_meta_roundtrip_and_validation():
    meta = write_binding_to_meta(
        {},
        frontier_api_key="sk-team",
        frontier_is_exclusive=False,
        frontier_is_byok_only=True,
    )
    assert binding_from_meta(meta) == ("sk-team", None)
    assert byok_only_from_meta(meta) is True

    # Clearing flag works
    cleared = write_binding_to_meta(meta, frontier_is_byok_only=False)
    assert byok_only_from_meta(cleared) is False
    assert byok_only_from_meta({}) is False

    # Cannot enable without a bound credential or pool
    with pytest.raises(ValueError, match="frontier_is_byok_only"):
        write_binding_to_meta({}, frontier_is_byok_only=True)

    # Cannot combine with fallback-only credentials
    with pytest.raises(ValueError, match="fallback"):
        write_binding_to_meta(
            {"frontier_fallback_only": True},
            frontier_api_key="sk-team",
            frontier_is_byok_only=True,
        )

    # Clearing both credential and pool drops orphaned byok_only
    emptied = write_binding_to_meta(meta, frontier_api_key=None, frontier_pool=None)
    assert byok_only_from_meta(emptied) is False


def test_effective_byok_only_precedence():
    assert (
        effective_byok_only(
            key_api_key="sk-k",
            key_byok_only=True,
            team_api_key="sk-t",
            team_byok_only=False,
        )
        is True
    )
    assert (
        effective_byok_only(
            key_api_key=None,
            key_pool=None,
            key_byok_only=True,
            team_api_key="sk-t",
            team_byok_only=False,
        )
        is False
    )
    assert (
        effective_byok_only(
            team_api_key="sk-t",
            team_byok_only=True,
        )
        is True
    )


def test_store_team_and_key_frontier_is_byok_only(tmp_path):
    store = VirtualKeyStore(str(tmp_path / "vk.sqlite3"))
    team = store.create_team(
        "eng",
        frontier_api_key="sk-team",
        frontier_is_byok_only=True,
    )
    assert team.frontier_is_byok_only is True
    loaded = store.get_team(team.team_id)
    assert loaded is not None
    assert loaded.frontier_is_byok_only is True

    created = store.create(
        "alice",
        team="eng",
        frontier_api_key="sk-key",
        frontier_is_byok_only=True,
    )
    found = store.resolve(created.plaintext)
    assert found is not None
    assert found.frontier_is_byok_only is True

    assert store.update_team_frontier_binding(team.team_id, frontier_is_byok_only=False)
    assert store.get_team(team.team_id).frontier_is_byok_only is False

    assert store.update_frontier_binding(created.key.key_id, frontier_is_byok_only=False)
    assert store.resolve(created.plaintext).frontier_is_byok_only is False

    assert redact_team(store.get_team(team.team_id))["frontier_is_byok_only"] is False
    assert redact_key(store.resolve(created.plaintext))["frontier_is_byok_only"] is False


@pytest.mark.asyncio
async def test_byok_only_skips_same_provider_shared_slot_and_fails_closed():
    """After bound Anthropic key 401s, shared Anthropic slot is skipped and pool fails closed."""
    metrics = Metrics()
    anth_byok = FrontierExecutor(
        base_url="https://api.anthropic.com",
        default_model="claude-sonnet-4",
        api_key="sk-org-anth",
        provider="anthropic-byok",
    )
    anth_shared = FrontierExecutor(
        base_url="https://api.anthropic.com",
        default_model="claude-opus-4",
        api_key="sk-org-anth-shared",
        provider="anthropic-shared",
    )
    seen: list[str] = []

    async def fail_401(request, *, escalated_from, local_confidence):
        seen.append("anthropic-byok")
        raise _status_error(401)

    async def should_not_run(request, *, escalated_from, local_confidence):
        seen.append("anthropic-shared")
        return _ok("anthropic-shared")

    anth_byok.execute = fail_401  # type: ignore[method-assign]
    anth_shared.execute = should_not_run  # type: ignore[method-assign]
    anth_byok.metrics = metrics
    anth_shared.metrics = metrics

    pool = FrontierPool(
        slots=[
            ProviderSlot(id="anthropic-byok", executor=anth_byok, keys=["sk-org-anth"]),
            ProviderSlot(id="anthropic-shared", executor=anth_shared, keys=["sk-org-anth-shared"]),
        ]
    )
    ctx = SpendContext(request_id="byok-only-miss")
    token = bind_spend_context(ctx)
    try:
        with pytest.raises(FrontierBindingError, match="byok_only") as excinfo:
            await pool.execute(
                _request(
                    frontier_api_key="sk-tenant-bad",
                    frontier_api_key_source="team",
                    frontier_credential_source="team",
                    frontier_is_byok_only=True,
                ),
                escalated_from="L3",
                local_confidence=0.2,
            )
        assert excinfo.value.status_code == 404
        assert current_spend_context() is not None
        assert current_spend_context().credential_source == "team"
    finally:
        from daari.observability.spend import _spend_ctx

        _spend_ctx.reset(token)

    assert seen == ["anthropic-byok"]
    snap = metrics.snapshot(include_histograms=True)["frontier_binding"]
    assert snap.get("team:byok_only_skip") == 1
    assert snap.get("team:byok_only_miss") == 1


@pytest.mark.asyncio
async def test_byok_only_skips_same_provider_and_continues_to_unrelated_provider():
    """Blocked Anthropic skips shared Anthropic slot but continues to unrelated OpenAI slot."""
    metrics = Metrics()
    anth_byok = FrontierExecutor(
        base_url="https://api.anthropic.com",
        default_model="claude-sonnet-4",
        api_key="sk-org-anth",
        provider="anthropic-byok",
    )
    anth_shared = FrontierExecutor(
        base_url="https://api.anthropic.com",
        default_model="claude-opus-4",
        api_key="sk-org-anth-shared",
        provider="anthropic-shared",
    )
    openai_other = FrontierExecutor(
        base_url="https://api.openai.com/v1",
        default_model="gpt-4o",
        api_key="sk-org-openai",
        provider="openai",
    )
    seen: list[str] = []

    async def fail_401(request, *, escalated_from, local_confidence):
        seen.append("anthropic-byok")
        raise _status_error(401)

    async def should_not_run(request, *, escalated_from, local_confidence):
        seen.append("anthropic-shared")
        return _ok("anthropic-shared")

    async def ok_openai(request, *, escalated_from, local_confidence):
        seen.append("openai")
        return _ok("openai")

    anth_byok.execute = fail_401  # type: ignore[method-assign]
    anth_shared.execute = should_not_run  # type: ignore[method-assign]
    openai_other.execute = ok_openai  # type: ignore[method-assign]
    anth_byok.metrics = metrics
    anth_shared.metrics = metrics
    openai_other.metrics = metrics

    pool = FrontierPool(
        slots=[
            ProviderSlot(id="anthropic-byok", executor=anth_byok, keys=["sk-org-anth"]),
            ProviderSlot(id="anthropic-shared", executor=anth_shared, keys=["sk-org-anth-shared"]),
            ProviderSlot(id="openai", executor=openai_other, keys=["sk-org-openai"]),
        ]
    )
    result = await pool.execute(
        _request(
            frontier_api_key="sk-tenant-key",
            frontier_api_key_source="key",
            frontier_credential_source="key",
            frontier_is_byok_only=True,
            frontier_is_exclusive=False,
        ),
        escalated_from="L3",
        local_confidence=0.2,
    )
    assert result.daari_meta.provider_id == "openai"
    assert seen == ["anthropic-byok", "openai"]
    snap = metrics.snapshot(include_histograms=True)["frontier_binding"]
    assert snap.get("key:byok_only_skip") == 1
    assert snap.get("key:byok_only_miss", 0) == 0


@pytest.mark.asyncio
async def test_non_byok_only_default_falls_through_to_same_provider_slot():
    """Default (frontier_is_byok_only=False) keeps today's fallthrough to the next slot."""
    anth_1 = FrontierExecutor(
        base_url="https://api.anthropic.com",
        default_model="claude-sonnet-4",
        api_key="sk-org-1",
        provider="anthropic-1",
    )
    anth_2 = FrontierExecutor(
        base_url="https://api.anthropic.com",
        default_model="claude-opus-4",
        api_key="sk-org-2",
        provider="anthropic-2",
    )
    seen: list[str] = []

    async def fail_401(request, *, escalated_from, local_confidence):
        seen.append("anthropic-1")
        raise _status_error(401)

    async def ok_2(request, *, escalated_from, local_confidence):
        seen.append("anthropic-2")
        return _ok("anthropic-2")

    anth_1.execute = fail_401  # type: ignore[method-assign]
    anth_2.execute = ok_2  # type: ignore[method-assign]
    pool = FrontierPool(
        slots=[
            ProviderSlot(
                id="anthropic-1",
                executor=anth_1,
                keys=["sk-org-1"],
                breaker=CircuitBreaker(failure_threshold=5, cooldown_seconds=60),
            ),
            ProviderSlot(id="anthropic-2", executor=anth_2, keys=["sk-org-2"]),
        ]
    )
    result = await pool.execute(
        _request(frontier_api_key="sk-tenant", frontier_is_byok_only=False),
        escalated_from="L3",
        local_confidence=0.2,
    )
    assert result.daari_meta.provider_id == "anthropic-2"
    assert seen == ["anthropic-1", "anthropic-2"]


@pytest.mark.asyncio
async def test_byok_only_stream_skips_same_provider_and_fails_closed():
    metrics = Metrics()
    anth_byok = FrontierExecutor(
        base_url="https://api.anthropic.com",
        default_model="claude-sonnet-4",
        api_key="sk-org-anth",
        provider="anthropic-byok",
    )
    anth_shared = FrontierExecutor(
        base_url="https://api.anthropic.com",
        default_model="claude-opus-4",
        api_key="sk-org-anth-shared",
        provider="anthropic-shared",
    )
    seen: list[str] = []

    async def fail_stream(request, *, escalated_from=None, local_confidence=None):
        seen.append("anthropic-byok")
        raise _status_error(401)
        yield  # pragma: no cover

    async def should_not_stream(request, *, escalated_from=None, local_confidence=None):
        seen.append("anthropic-shared")
        yield {"choices": [{"delta": {"content": "bad"}}]}

    anth_byok.stream = fail_stream  # type: ignore[method-assign]
    anth_shared.stream = should_not_stream  # type: ignore[method-assign]
    anth_byok.metrics = metrics
    anth_shared.metrics = metrics

    pool = FrontierPool(
        slots=[
            ProviderSlot(id="anthropic-byok", executor=anth_byok, keys=["sk-org-anth"]),
            ProviderSlot(id="anthropic-shared", executor=anth_shared, keys=["sk-org-anth-shared"]),
        ]
    )
    with pytest.raises(FrontierBindingError, match="byok_only") as excinfo:
        async for _ in pool.stream(
            _request(
                frontier_api_key="sk-tenant-bad",
                frontier_api_key_source="key",
                frontier_credential_source="key",
                frontier_is_byok_only=True,
            ),
            escalated_from="L3",
            local_confidence=0.2,
        ):
            pass
    assert excinfo.value.status_code == 404
    assert seen == ["anthropic-byok"]
    snap = metrics.snapshot(include_histograms=True)["frontier_binding"]
    assert snap.get("key:byok_only_skip") == 1
    assert snap.get("key:byok_only_miss") == 1


def test_apply_auth_claims_stamps_byok_only():
    vk = type(
        "VK",
        (),
        {
            "frontier_api_key": "sk-key",
            "frontier_pool": None,
            "frontier_is_exclusive": False,
            "frontier_is_byok_only": True,
            "key_id": "k1",
            "signal_overrides": (),
            "metadata": {},
        },
    )()
    claims = AuthClaims(
        kind="virtual",
        key_id="k1",
        client_id="c1",
        virtual_key=vk,
        team_frontier_api_key="sk-team",
        team_frontier_pool=None,
        team_frontier_is_exclusive=False,
        team_frontier_is_byok_only=False,
    )
    meta = RequestMeta()
    apply_auth_claims_to_meta(meta, claims)
    assert meta.frontier_api_key == "sk-key"
    assert meta.frontier_is_byok_only is True


@pytest.mark.asyncio
async def test_admin_patch_frontier_is_byok_only_and_validation(settings, tmp_path):
    settings.server.api_key = "master-sekret"
    settings.server.virtual_keys.path = str(tmp_path / "vk.sqlite3")
    settings.enterprise.sso.enabled = False
    settings.enterprise.audit_path = str(tmp_path / "audit.sqlite3")
    store = VirtualKeyStore(settings.virtual_keys_path)
    team = store.create_team("eng")
    created = store.create("alice", team="eng")
    app = create_app(settings)
    app.state.ctx = AppContext.from_settings(settings)
    app.state.virtual_key_store = store
    app.state.ctx.virtual_key_store = store

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        # Rejects byok_only without bound credential/pool (400)
        bad = await client.patch(
            f"/v1/daari/teams/{team.team_id}",
            headers={"Authorization": "Bearer master-sekret"},
            json={"frontier_is_byok_only": True},
        )
        assert bad.status_code == 400

        # Succeeds with bound credential
        ok = await client.patch(
            f"/v1/daari/teams/{team.team_id}",
            headers={"Authorization": "Bearer master-sekret"},
            json={"frontier_api_key": "sk-team", "frontier_is_byok_only": True},
        )
        assert ok.status_code == 200
        assert ok.json()["frontier_is_byok_only"] is True
        assert store.get_team(team.team_id).frontier_is_byok_only is True

        key_ok = await client.patch(
            f"/v1/daari/keys/{created.key.key_id}",
            headers={"Authorization": "Bearer master-sekret"},
            json={"frontier_api_key": "sk-key", "frontier_is_byok_only": True},
        )
        assert key_ok.status_code == 200
        assert key_ok.json()["frontier_is_byok_only"] is True
        assert store.resolve(created.plaintext).frontier_is_byok_only is True
