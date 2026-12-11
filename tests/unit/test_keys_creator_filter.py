"""Creator attribution and GET /v1/daari/keys?creator_user_id= filter (#2531)."""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient

from daari.auth.virtual_keys import VirtualKeyStore, filter_virtual_keys
from daari.enterprise.audit import AuditLog
from daari.enterprise.config import SsoKeyPolicy, SsoSettings
from daari.enterprise.sso import mint_dev_token
from daari.enterprise.sso_keys import sync_sso_virtual_key
from daari.gateway.admin_read import keys_inventory, redact_key
from daari.router.router import AppContext
from daari.server.app import create_app


def _make_app(settings, tmp_path, *, sso_enabled: bool = True, admin_min_role: str = "admin"):
    settings.server.api_key = "master-sekret"
    settings.server.virtual_keys.path = str(tmp_path / "vk.sqlite3")
    settings.enterprise.audit_path = str(tmp_path / "audit.sqlite3")
    settings.enterprise.sso.enabled = sso_enabled
    settings.enterprise.sso.admin_min_role = admin_min_role
    if sso_enabled:
        settings.enterprise.sso.secret = "sso-hs-secret"
        settings.enterprise.sso.issuer = "daari-dev"
    store = VirtualKeyStore(settings.virtual_keys_path)
    team_a = store.create_team("alpha")
    team_b = store.create_team("beta")
    k_alice = store.create(
        "alice-key",
        team=team_a.name,
        client_id="alice",
        creator_user_id="usr_alice",
    )
    k_bob = store.create(
        "bob-key",
        team=team_b.name,
        client_id="bob",
        creator_user_id="usr_bob",
    )
    k_legacy = store.create("legacy-key", team=team_a.name, client_id="legacy")
    app = create_app(settings)
    app.state.ctx = AppContext.from_settings(settings)
    app.state.virtual_key_store = store
    app.state.ctx.virtual_key_store = store
    return app, store, team_a, team_b, k_alice, k_bob, k_legacy


def test_store_persists_creator_user_id_and_filters(tmp_path):
    store = VirtualKeyStore(tmp_path / "vk.sqlite3")
    k1 = store.create("k1", creator_user_id="  usr_alice  ")
    k2 = store.create("k2", creator_user_id="usr_bob")
    k3 = store.create("k3")

    assert k1.key.creator_user_id == "usr_alice"
    assert k2.key.creator_user_id == "usr_bob"
    assert k3.key.creator_user_id is None

    listed = {k.key_id: k for k in store.list()}
    assert listed[k1.key.key_id].creator_user_id == "usr_alice"
    assert listed[k2.key.key_id].creator_user_id == "usr_bob"
    assert listed[k3.key.key_id].creator_user_id is None

    resolved = store.resolve(k1.plaintext)
    assert resolved is not None
    assert resolved.creator_user_id == "usr_alice"

    rotated = store.rotate(k1.key.key_id)
    assert rotated is not None
    assert rotated.key.creator_user_id == "usr_alice"

    hits = filter_virtual_keys(store.list(), creator_user_id="usr_alice")
    assert [k.key_id for k in hits] == [k1.key.key_id]
    assert filter_virtual_keys(store.list(), creator_user_id="usr_nobody") == []


def test_sso_mint_and_refresh_preserve_creator_user_id(tmp_path):
    store = VirtualKeyStore(tmp_path / "vk.sqlite3")
    audit = AuditLog(tmp_path / "audit.sqlite3")
    sso = SsoSettings(
        enabled=True,
        mapping_claim="groups",
        key_mappings={"eng": SsoKeyPolicy(daily_budget_usd=5.0)},
    )

    first = sync_sso_virtual_key(
        store,
        subject="idp-sub-42",
        claims={"sub": "idp-sub-42", "groups": ["eng"]},
        sso=sso,
        audit=audit,
        role="user",
    )
    assert first["virtual_key_minted"] is True
    key_after_mint = next(k for k in store.list() if k.key_id == first["virtual_key_id"])
    assert key_after_mint.creator_user_id == "idp-sub-42"

    # Refreshing policy limits must not drop creator_user_id.
    sso.key_mappings["eng"] = SsoKeyPolicy(daily_budget_usd=10.0)
    second = sync_sso_virtual_key(
        store,
        subject="idp-sub-42",
        claims={"sub": "idp-sub-42", "groups": ["eng"]},
        sso=sso,
        audit=audit,
        role="user",
    )
    assert second["virtual_key_minted"] is False
    key_after_refresh = next(k for k in store.list() if k.key_id == first["virtual_key_id"])
    assert key_after_refresh.creator_user_id == "idp-sub-42"


def test_admin_read_redact_and_inventory_creator_controls(tmp_path):
    store = VirtualKeyStore(tmp_path / "vk.sqlite3")
    k1 = store.create("k1", creator_user_id="usr_alice")
    store.create("k2", creator_user_id="usr_bob")

    assert redact_key(k1.key, include_creator=True)["creator_user_id"] == "usr_alice"
    assert "creator_user_id" not in redact_key(k1.key, include_creator=False)

    hit = keys_inventory(store, creator_user_id="usr_alice", include_creator=True)
    assert hit["total"] == 1
    assert hit["keys"][0]["key_id"] == k1.key.key_id
    assert hit["keys"][0]["creator_user_id"] == "usr_alice"

    miss = keys_inventory(store, creator_user_id="usr_nobody", include_creator=True)
    assert miss["total"] == 0
    assert miss["keys"] == []

    hidden = keys_inventory(store, include_creator=False)
    assert hidden["total"] == 2
    assert all("creator_user_id" not in row for row in hidden["keys"])


@pytest.mark.asyncio
async def test_get_keys_creator_filter_master_and_unscoped_admin(settings, tmp_path):
    app, _store, _team_a, _team_b, k_alice, _k_bob, _k_legacy = _make_app(settings, tmp_path)
    master = {"Authorization": "Bearer master-sekret"}
    org_admin = {
        "Authorization": "Bearer "
        + mint_dev_token(subject="org-admin", role="admin", secret="sso-hs-secret", issuer="daari-dev")
    }
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        # Absent param keeps full listing and exposes creator_user_id for permitted callers.
        full = await client.get("/v1/daari/keys", headers=master)
        assert full.status_code == 200
        body = full.json()
        assert body["total"] == 3
        by_id = {row["key_id"]: row for row in body["keys"]}
        assert by_id[k_alice.key.key_id]["creator_user_id"] == "usr_alice"

        # Filter hit.
        hit = await client.get(
            "/v1/daari/keys",
            params={"creator_user_id": "usr_alice"},
            headers=org_admin,
        )
        assert hit.status_code == 200
        assert hit.json()["total"] == 1
        assert hit.json()["keys"][0]["key_id"] == k_alice.key.key_id
        assert hit.json()["keys"][0]["creator_user_id"] == "usr_alice"

        # Filter miss.
        miss = await client.get(
            "/v1/daari/keys",
            params={"creator_user_id": "usr_unknown"},
            headers=master,
        )
        assert miss.status_code == 200
        assert miss.json()["total"] == 0
        assert miss.json()["keys"] == []


@pytest.mark.asyncio
async def test_get_keys_creator_filter_permission_denied(settings, tmp_path):
    app, _store, team_a, _team_b, k_alice, _k_bob, _k_legacy = _make_app(
        settings, tmp_path, admin_min_role="analyst"
    )
    # 1) Unscoped admin explicitly lacking can_view_creators.
    no_creator_admin = {
        "Authorization": "Bearer "
        + mint_dev_token(
            subject="limited-admin",
            role="admin",
            secret="sso-hs-secret",
            issuer="daari-dev",
            extra={"can_view_creators": False},
        )
    }
    # 2) Team-scoped workspace operator (no explicit can_view_creators grant).
    workspace_op = {
        "Authorization": "Bearer "
        + mint_dev_token(
            subject="ws-op",
            role="admin",
            secret="sso-hs-secret",
            issuer="daari-dev",
            extra={"team_id": team_a.team_id},
        )
    }
    # 3) Team-scoped operator WITH explicit can_view_creators=True.
    workspace_op_allowed = {
        "Authorization": "Bearer "
        + mint_dev_token(
            subject="ws-op-audit",
            role="admin",
            secret="sso-hs-secret",
            issuer="daari-dev",
            extra={"team_id": team_a.team_id, "can_view_creators": True},
        )
    }
    # 4) Analyst role (below admin, no can_view_creators grant).
    analyst = {
        "Authorization": "Bearer "
        + mint_dev_token(
            subject="analyst-1",
            role="analyst",
            secret="sso-hs-secret",
            issuer="daari-dev",
        )
    }

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        for headers in (no_creator_admin, workspace_op, analyst):
            denied = await client.get(
                "/v1/daari/keys",
                params={"creator_user_id": "usr_alice"},
                headers=headers,
            )
            assert denied.status_code == 403

            listing = await client.get("/v1/daari/keys", headers=headers)
            assert listing.status_code == 200
            for row in listing.json()["keys"]:
                assert "creator_user_id" not in row

        allowed = await client.get(
            "/v1/daari/keys",
            params={"creator_user_id": "usr_alice", "team_id": team_a.team_id},
            headers=workspace_op_allowed,
        )
        assert allowed.status_code == 200
        assert allowed.json()["total"] == 1
        assert allowed.json()["keys"][0]["key_id"] == k_alice.key.key_id
        assert allowed.json()["keys"][0]["creator_user_id"] == "usr_alice"
