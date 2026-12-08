"""BYOK frontier_is_exclusive — fail closed, no shared-pool fallthrough (#2510)."""

from __future__ import annotations

import httpx
import pytest
from httpx import ASGITransport, AsyncClient

from daari.auth.frontier_binding import (
    FrontierBindingError,
    binding_from_meta,
    exclusive_from_meta,
    write_binding_to_meta,
)
from daari.auth.virtual_keys import VirtualKeyStore
from daari.gateway.admin_read import redact_key, redact_team
from daari.gateway.internal import DaariMeta, InternalRequest, InternalResponse, Message
from daari.observability.metrics import Metrics
from daari.observability.spend import SpendContext, bind_spend_context, current_spend_context
from daari.router.circuit_breaker import CircuitBreaker
from daari.router.frontier import FrontierExecutor
from daari.router.frontier_pool import FrontierPool, ProviderSlot
from daari.router.router import AppContext
from daari.server.app import create_app
from daari.server.auth import AuthClaims, apply_auth_claims_to_meta


def _request(**meta_kwargs) -> InternalRequest:
    from daari.gateway.internal import RequestMeta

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


def test_binding_meta_roundtrip_exclusive_default_false():
    meta = write_binding_to_meta({}, frontier_api_key="sk-team", frontier_is_exclusive=True)
    assert binding_from_meta(meta) == ("sk-team", None)
    assert exclusive_from_meta(meta) is True
    cleared = write_binding_to_meta(meta, frontier_is_exclusive=False)
    assert exclusive_from_meta(cleared) is False
    assert exclusive_from_meta({}) is False


def test_store_team_and_key_frontier_is_exclusive(tmp_path):
    store = VirtualKeyStore(str(tmp_path / "vk.sqlite3"))
    team = store.create_team(
        "eng",
        frontier_api_key="sk-team",
        frontier_is_exclusive=True,
    )
    assert team.frontier_is_exclusive is True
    loaded = store.get_team(team.team_id)
    assert loaded is not None
    assert loaded.frontier_is_exclusive is True

    created = store.create(
        "alice",
        team="eng",
        frontier_api_key="sk-key",
        frontier_is_exclusive=True,
    )
    found = store.resolve(created.plaintext)
    assert found is not None
    assert found.frontier_is_exclusive is True

    assert store.update_team_frontier_binding(
        team.team_id, frontier_api_key="sk-team-2", frontier_is_exclusive=False
    )
    assert store.get_team(team.team_id).frontier_is_exclusive is False

    assert store.update_frontier_binding(
        created.key.key_id, frontier_is_exclusive=False
    )
    assert store.resolve(created.plaintext).frontier_is_exclusive is False

    redacted = redact_team(store.get_team(team.team_id))
    assert redacted["frontier_is_exclusive"] is False
    key_row = redact_key(store.resolve(created.plaintext))
    assert key_row["frontier_is_exclusive"] is False


@pytest.mark.asyncio
async def test_exclusive_hit_attributes_credential_source():
    metrics = Metrics()
    executor = FrontierExecutor(
        base_url="http://primary", default_model="a", api_key="sk-global", provider="primary"
    )
    captured: list[str | None] = []

    async def ok(request, *, escalated_from, local_confidence):
        captured.append(executor.api_key)
        return _ok()

    executor.execute = ok  # type: ignore[method-assign]
    executor.metrics = metrics
    pool = FrontierPool(
        slots=[ProviderSlot(id="primary", executor=executor, keys=["sk-global"])]
    )
    ctx = SpendContext(request_id="ex-hit")
    token = bind_spend_context(ctx)
    try:
        result = await pool.execute(
            _request(
                frontier_api_key="sk-exclusive",
                frontier_api_key_source="key",
                frontier_credential_source="key",
                frontier_is_exclusive=True,
            ),
            escalated_from="L3",
            local_confidence=0.2,
        )
    finally:
        from daari.observability.spend import _spend_ctx

        _spend_ctx.reset(token)

    assert result.content.startswith("answer")
    assert captured[-1] == "sk-exclusive"
    assert result.daari_meta.credential_source == "key"
    assert metrics.snapshot(include_histograms=True)["frontier_binding"]["key:signed"] == 1


@pytest.mark.asyncio
async def test_exclusive_miss_no_shared_fallthrough():
    """Exclusive BYOK 401 must not succeed via another slot's shared key."""
    metrics = Metrics()
    primary = FrontierExecutor(
        base_url="http://p", default_model="a", api_key="sk-house", provider="primary"
    )
    secondary = FrontierExecutor(
        base_url="http://s", default_model="b", api_key="sk-house-2", provider="secondary"
    )
    seen: list[str | None] = []

    async def fail_auth(request, *, escalated_from, local_confidence):
        seen.append(primary.api_key)
        raise _status_error(401)

    async def should_not_run(request, *, escalated_from, local_confidence):
        seen.append(secondary.api_key)
        return _ok("secondary")

    primary.execute = fail_auth  # type: ignore[method-assign]
    secondary.execute = should_not_run  # type: ignore[method-assign]
    primary.metrics = metrics
    pool = FrontierPool(
        slots=[
            ProviderSlot(id="primary", executor=primary, keys=["sk-house"]),
            ProviderSlot(id="secondary", executor=secondary, keys=["sk-house-2"]),
        ]
    )
    ctx = SpendContext(request_id="ex-miss")
    token = bind_spend_context(ctx)
    try:
        with pytest.raises(FrontierBindingError, match="exclusive") as excinfo:
            await pool.execute(
                _request(
                    frontier_api_key="sk-revoked",
                    frontier_api_key_source="team",
                    frontier_credential_source="team",
                    frontier_is_exclusive=True,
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

    assert seen == ["sk-revoked"]
    snap = metrics.snapshot(include_histograms=True)["frontier_binding"]
    assert snap.get("team:exclusive_miss") == 1


@pytest.mark.asyncio
async def test_non_exclusive_fallthrough_to_next_slot():
    """Default (non-exclusive) BYOK still tries the next provider with the bound key."""
    primary = FrontierExecutor(
        base_url="http://p", default_model="a", api_key="sk-house", provider="primary"
    )
    secondary = FrontierExecutor(
        base_url="http://s", default_model="b", api_key="sk-house-2", provider="secondary"
    )
    seen: list[str | None] = []

    async def fail_auth(request, *, escalated_from, local_confidence):
        seen.append(primary.api_key)
        raise _status_error(401)

    async def ok(request, *, escalated_from, local_confidence):
        seen.append(secondary.api_key)
        return _ok("secondary")

    primary.execute = fail_auth  # type: ignore[method-assign]
    secondary.execute = ok  # type: ignore[method-assign]
    pool = FrontierPool(
        slots=[
            ProviderSlot(
                id="primary",
                executor=primary,
                keys=["sk-house"],
                breaker=CircuitBreaker(failure_threshold=5, cooldown_seconds=60),
            ),
            ProviderSlot(id="secondary", executor=secondary, keys=["sk-house-2"]),
        ]
    )
    result = await pool.execute(
        _request(frontier_api_key="sk-team-byok", frontier_is_exclusive=False),
        escalated_from="L3",
        local_confidence=0.2,
    )
    assert result.daari_meta.provider_id == "secondary"
    assert seen == ["sk-team-byok", "sk-team-byok"]


@pytest.mark.asyncio
async def test_exclusive_pin_unmatched_is_exclusivity_miss():
    metrics = Metrics()
    executor = FrontierExecutor(
        base_url="http://p", default_model="a", api_key="sk-g", provider="primary"
    )
    executor.metrics = metrics
    pool = FrontierPool(
        slots=[ProviderSlot(id="primary", executor=executor, keys=["sk-g"])]
    )
    with pytest.raises(FrontierBindingError, match="exclusive") as excinfo:
        await pool.execute(
            _request(
                frontier_pool="missing-slot",
                frontier_pool_source="key",
                frontier_is_exclusive=True,
            ),
            escalated_from="L3",
            local_confidence=0.2,
        )
    assert excinfo.value.status_code == 404
    snap = metrics.snapshot(include_histograms=True)["frontier_binding"]
    assert snap.get("key:exclusive_miss") == 1


def test_apply_auth_claims_stamps_exclusive():
    from daari.gateway.internal import RequestMeta

    vk = type(
        "VK",
        (),
        {
            "frontier_api_key": "sk-key",
            "frontier_pool": None,
            "frontier_is_exclusive": True,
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
    )
    meta = RequestMeta()
    apply_auth_claims_to_meta(meta, claims)
    assert meta.frontier_api_key == "sk-key"
    assert meta.frontier_is_exclusive is True


def _app_with_store(settings, tmp_path, *, master: str = "master-sekret"):
    settings.server.api_key = master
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
    return app, store, created, team


@pytest.mark.asyncio
async def test_admin_patch_frontier_is_exclusive(settings, tmp_path):
    app, store, created, team = _app_with_store(settings, tmp_path)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        ok = await client.patch(
            f"/v1/daari/teams/{team.team_id}",
            headers={"Authorization": "Bearer master-sekret"},
            json={
                "frontier_api_key": "sk-team",
                "frontier_is_exclusive": True,
            },
        )
        assert ok.status_code == 200
        assert ok.json()["frontier_is_exclusive"] is True
        assert store.get_team(team.team_id).frontier_is_exclusive is True

        key_ok = await client.patch(
            f"/v1/daari/keys/{created.key.key_id}",
            headers={"Authorization": "Bearer master-sekret"},
            json={"frontier_is_exclusive": True, "frontier_api_key": "sk-key"},
        )
        assert key_ok.status_code == 200
        assert key_ok.json()["frontier_is_exclusive"] is True
        assert store.resolve(created.plaintext).frontier_is_exclusive is True
