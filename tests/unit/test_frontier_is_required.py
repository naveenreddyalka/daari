"""BYOK frontier_is_required — block shared capacity only for covered models (#2552).

Precedence when several dials are set: ``frontier_is_exclusive`` fails closed
before provider fallthrough; ``frontier_is_byok_only`` wins over
``frontier_is_required`` and blocks the whole provider family; ``is_required``
alone skips shared slots only for models the credential covers.
"""

from __future__ import annotations

import httpx
import pytest
from httpx import ASGITransport, AsyncClient

from daari.auth.frontier_binding import (
    FrontierBindingError,
    allowed_models_from_meta,
    binding_from_meta,
    credential_covers_model,
    effective_required,
    required_from_meta,
    write_binding_to_meta,
)
from daari.auth.virtual_keys import VirtualKeyStore
from daari.gateway.admin_read import redact_key, redact_team
from daari.gateway.internal import DaariMeta, InternalRequest, InternalResponse, Message, RequestMeta
from daari.observability.metrics import Metrics
from daari.observability.spend import SpendContext, bind_spend_context, current_spend_context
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


def _ok(provider: str = "primary", model: str = "gpt-4o-mini") -> InternalResponse:
    return InternalResponse(
        content=f"answer from {provider}",
        model=model,
        daari_meta=DaariMeta(
            tier="L6",
            executor="frontier",
            provider_id=provider,
            latency_ms=10,
            model=model,
        ),
    )


def _status_error(status: int) -> httpx.HTTPStatusError:
    upstream = httpx.Request("POST", "http://frontier.test/v1/chat/completions")
    return httpx.HTTPStatusError(
        f"http {status}",
        request=upstream,
        response=httpx.Response(status, request=upstream),
    )


def _executor(base: str, model: str, provider: str, key: str) -> FrontierExecutor:
    return FrontierExecutor(
        base_url=base,
        default_model=model,
        api_key=key,
        provider=provider,
    )


def test_binding_meta_roundtrip_and_validation():
    meta = write_binding_to_meta(
        {},
        frontier_api_key="sk-team",
        frontier_is_required=True,
        frontier_allowed_models=["claude-sonnet-*", "claude-opus-4"],
    )
    assert binding_from_meta(meta) == ("sk-team", None)
    assert required_from_meta(meta) is True
    assert allowed_models_from_meta(meta) == ("claude-sonnet-*", "claude-opus-4")
    assert credential_covers_model(allowed_models_from_meta(meta), "claude-sonnet-4") is True
    assert credential_covers_model(allowed_models_from_meta(meta), "gpt-4o") is False
    assert credential_covers_model(None, "gpt-4o") is True

    cleared = write_binding_to_meta(meta, frontier_is_required=False)
    assert required_from_meta(cleared) is False

    with pytest.raises(ValueError, match="frontier_is_required"):
        write_binding_to_meta({}, frontier_is_required=True)

    with pytest.raises(ValueError, match="fallback"):
        write_binding_to_meta(
            {"frontier_fallback_only": True},
            frontier_api_key="sk-team",
            frontier_is_required=True,
        )

    emptied = write_binding_to_meta(meta, frontier_api_key=None, frontier_pool=None)
    assert required_from_meta(emptied) is False
    assert allowed_models_from_meta(emptied) is None


def test_effective_required_follows_binding_layer():
    assert (
        effective_required(
            key_api_key="sk-k",
            key_required=True,
            team_api_key="sk-t",
            team_required=False,
        )
        is True
    )
    assert (
        effective_required(
            key_api_key=None,
            key_pool=None,
            key_required=True,
            team_api_key="sk-t",
            team_required=False,
        )
        is False
    )
    assert effective_required(team_api_key="sk-t", team_required=True) is True


def test_store_team_and_key_frontier_is_required(tmp_path):
    store = VirtualKeyStore(str(tmp_path / "vk.sqlite3"))
    team = store.create_team(
        "eng",
        frontier_api_key="sk-team",
        frontier_is_required=True,
        frontier_allowed_models=["claude-*"],
    )
    assert team.frontier_is_required is True
    assert team.frontier_allowed_models == ("claude-*",)
    loaded = store.get_team(team.team_id)
    assert loaded is not None
    assert loaded.frontier_is_required is True
    assert loaded.frontier_allowed_models == ("claude-*",)

    created = store.create(
        "alice",
        team="eng",
        frontier_api_key="sk-key",
        frontier_is_required=True,
        frontier_allowed_models=["claude-sonnet-4"],
    )
    found = store.resolve(created.plaintext)
    assert found is not None
    assert found.frontier_is_required is True
    assert found.frontier_allowed_models == ("claude-sonnet-4",)

    assert store.update_team_frontier_binding(team.team_id, frontier_is_required=False)
    assert store.get_team(team.team_id).frontier_is_required is False

    assert store.update_frontier_binding(created.key.key_id, frontier_is_required=False)
    assert store.resolve(created.plaintext).frontier_is_required is False

    assert redact_team(store.get_team(team.team_id))["frontier_is_required"] is False
    assert redact_key(store.resolve(created.plaintext))["frontier_is_required"] is False
    assert redact_key(store.resolve(created.plaintext))["frontier_allowed_models"] == [
        "claude-sonnet-4"
    ]


@pytest.mark.asyncio
async def test_required_skips_covered_shared_slot_and_fails_closed():
    """Unrestricted coverage: after the bound key 401s, same-provider shared is skipped."""
    metrics = Metrics()
    anth_byok = _executor("https://api.anthropic.com", "claude-sonnet-4", "anthropic-byok", "sk-org")
    anth_shared = _executor(
        "https://api.anthropic.com", "claude-opus-4", "anthropic-shared", "sk-shared"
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
            ProviderSlot(id="anthropic-byok", executor=anth_byok, keys=["sk-org"]),
            ProviderSlot(id="anthropic-shared", executor=anth_shared, keys=["sk-shared"]),
        ]
    )
    ctx = SpendContext(request_id="required-miss")
    token = bind_spend_context(ctx)
    try:
        with pytest.raises(FrontierBindingError, match="is_required") as excinfo:
            await pool.execute(
                _request(
                    frontier_api_key="sk-tenant-bad",
                    frontier_api_key_source="team",
                    frontier_credential_source="team",
                    frontier_is_required=True,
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
    assert snap.get("team:is_required_skip") == 1
    assert snap.get("team:is_required_miss") == 1


@pytest.mark.asyncio
async def test_required_uncovered_model_falls_through_to_shared_slot():
    """Models outside frontier_allowed_models still use the same-provider shared slot."""
    anth_byok = _executor("https://api.anthropic.com", "claude-sonnet-4", "anthropic-byok", "sk-org")
    anth_shared = _executor(
        "https://api.anthropic.com", "claude-opus-4", "anthropic-shared", "sk-shared"
    )
    seen: list[str] = []

    async def fail_401(request, *, escalated_from, local_confidence):
        seen.append("anthropic-byok")
        raise _status_error(401)

    async def ok_shared(request, *, escalated_from, local_confidence):
        seen.append("anthropic-shared")
        return _ok("anthropic-shared", model="claude-opus-4")

    anth_byok.execute = fail_401  # type: ignore[method-assign]
    anth_shared.execute = ok_shared  # type: ignore[method-assign]
    pool = FrontierPool(
        slots=[
            ProviderSlot(id="anthropic-byok", executor=anth_byok, keys=["sk-org"]),
            ProviderSlot(id="anthropic-shared", executor=anth_shared, keys=["sk-shared"]),
        ]
    )
    result = await pool.execute(
        _request(
            frontier_api_key="sk-tenant",
            frontier_api_key_source="key",
            frontier_credential_source="key",
            frontier_is_required=True,
            frontier_allowed_models=["claude-sonnet-4"],
        ),
        escalated_from="L3",
        local_confidence=0.2,
    )
    assert result.daari_meta.provider_id == "anthropic-shared"
    assert seen == ["anthropic-byok", "anthropic-shared"]


@pytest.mark.asyncio
async def test_required_skips_covered_and_continues_to_unrelated_provider():
    metrics = Metrics()
    anth_byok = _executor("https://api.anthropic.com", "claude-sonnet-4", "anthropic-byok", "sk-org")
    anth_shared = _executor(
        "https://api.anthropic.com", "claude-opus-4", "anthropic-shared", "sk-shared"
    )
    openai_other = _executor("https://api.openai.com/v1", "gpt-4o", "openai", "sk-oai")
    seen: list[str] = []

    async def fail_401(request, *, escalated_from, local_confidence):
        seen.append("anthropic-byok")
        raise _status_error(401)

    async def should_not_run(request, *, escalated_from, local_confidence):
        seen.append("anthropic-shared")
        return _ok("anthropic-shared")

    async def ok_openai(request, *, escalated_from, local_confidence):
        seen.append("openai")
        return _ok("openai", model="gpt-4o")

    anth_byok.execute = fail_401  # type: ignore[method-assign]
    anth_shared.execute = should_not_run  # type: ignore[method-assign]
    openai_other.execute = ok_openai  # type: ignore[method-assign]
    for executor in (anth_byok, anth_shared, openai_other):
        executor.metrics = metrics
    pool = FrontierPool(
        slots=[
            ProviderSlot(id="anthropic-byok", executor=anth_byok, keys=["sk-org"]),
            ProviderSlot(id="anthropic-shared", executor=anth_shared, keys=["sk-shared"]),
            ProviderSlot(id="openai", executor=openai_other, keys=["sk-oai"]),
        ]
    )
    result = await pool.execute(
        _request(
            frontier_api_key="sk-tenant-key",
            frontier_api_key_source="key",
            frontier_credential_source="key",
            frontier_is_required=True,
            frontier_is_exclusive=False,
            frontier_allowed_models=["claude-*"],
        ),
        escalated_from="L3",
        local_confidence=0.2,
    )
    assert result.daari_meta.provider_id == "openai"
    assert result.daari_meta.credential_source == "key"
    assert seen == ["anthropic-byok", "openai"]
    snap = metrics.snapshot(include_histograms=True)["frontier_binding"]
    assert snap.get("key:is_required_skip") == 1
    assert snap.get("key:is_required_miss", 0) == 0


@pytest.mark.asyncio
async def test_byok_only_wins_over_is_required_for_uncovered_models():
    """When both dials are true, byok-only blocks the provider even for uncovered models."""
    metrics = Metrics()
    anth_byok = _executor("https://api.anthropic.com", "claude-sonnet-4", "anthropic-byok", "sk-org")
    anth_shared = _executor(
        "https://api.anthropic.com", "claude-opus-4", "anthropic-shared", "sk-shared"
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
            ProviderSlot(id="anthropic-byok", executor=anth_byok, keys=["sk-org"]),
            ProviderSlot(id="anthropic-shared", executor=anth_shared, keys=["sk-shared"]),
        ]
    )
    with pytest.raises(FrontierBindingError, match="byok_only"):
        await pool.execute(
            _request(
                frontier_api_key="sk-tenant",
                frontier_api_key_source="key",
                frontier_credential_source="key",
                frontier_is_required=True,
                frontier_is_byok_only=True,
                frontier_allowed_models=["claude-sonnet-4"],
            ),
            escalated_from="L3",
            local_confidence=0.2,
        )
    assert seen == ["anthropic-byok"]
    snap = metrics.snapshot(include_histograms=True)["frontier_binding"]
    assert snap.get("key:byok_only_skip") == 1
    assert snap.get("key:is_required_skip", 0) == 0


@pytest.mark.asyncio
async def test_required_default_false_falls_through():
    anth_1 = _executor("https://api.anthropic.com", "claude-sonnet-4", "anthropic-1", "sk-1")
    anth_2 = _executor("https://api.anthropic.com", "claude-opus-4", "anthropic-2", "sk-2")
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
            ProviderSlot(id="anthropic-1", executor=anth_1, keys=["sk-1"]),
            ProviderSlot(id="anthropic-2", executor=anth_2, keys=["sk-2"]),
        ]
    )
    result = await pool.execute(
        _request(frontier_api_key="sk-tenant", frontier_is_required=False),
        escalated_from="L3",
        local_confidence=0.2,
    )
    assert result.daari_meta.provider_id == "anthropic-2"
    assert seen == ["anthropic-1", "anthropic-2"]


def test_apply_auth_claims_stamps_required_coverage_from_allowlist():
    vk = type(
        "VK",
        (),
        {
            "frontier_api_key": "sk-key",
            "frontier_pool": None,
            "frontier_is_exclusive": False,
            "frontier_is_byok_only": False,
            "frontier_is_required": True,
            "frontier_allowed_models": None,
            "allowed_models": ("claude-*",),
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
        allowed_models=("claude-*",),
        team_frontier_api_key="sk-team",
        team_frontier_pool=None,
        team_frontier_is_exclusive=False,
        team_frontier_is_byok_only=False,
        team_frontier_is_required=False,
        team_allowed_models=("gpt-*",),
    )
    meta = RequestMeta()
    apply_auth_claims_to_meta(meta, claims)
    assert meta.frontier_api_key == "sk-key"
    assert meta.frontier_is_required is True
    assert meta.frontier_allowed_models == ["claude-*"]


@pytest.mark.asyncio
async def test_admin_patch_frontier_is_required_and_validation(settings, tmp_path):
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
        bad = await client.patch(
            f"/v1/daari/teams/{team.team_id}",
            headers={"Authorization": "Bearer master-sekret"},
            json={"frontier_is_required": True},
        )
        assert bad.status_code == 400

        ok = await client.patch(
            f"/v1/daari/teams/{team.team_id}",
            headers={"Authorization": "Bearer master-sekret"},
            json={
                "frontier_api_key": "sk-team",
                "frontier_is_required": True,
                "frontier_allowed_models": ["claude-*"],
            },
        )
        assert ok.status_code == 200
        assert ok.json()["frontier_is_required"] is True
        assert ok.json()["frontier_allowed_models"] == ["claude-*"]
        assert store.get_team(team.team_id).frontier_is_required is True

        key_ok = await client.patch(
            f"/v1/daari/keys/{created.key.key_id}",
            headers={"Authorization": "Bearer master-sekret"},
            json={"frontier_api_key": "sk-key", "frontier_is_required": True},
        )
        assert key_ok.status_code == 200
        assert key_ok.json()["frontier_is_required"] is True
        assert store.resolve(created.plaintext).frontier_is_required is True
