"""Per-key / per-team required_headers overlay (#2511)."""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient

from daari.auth.virtual_keys import VirtualKeyStore
from daari.config.settings import HeaderPolicySettings, Settings
from daari.gateway.internal import DaariMeta, InternalRequest, InternalResponse
from daari.router.router import AppContext
from daari.server.app import create_app
from daari.server.header_policy import (
    effective_required_headers,
    evaluate_required_header_names,
    required_headers_from_meta,
    write_required_headers_to_meta,
)


def test_coerce_and_meta_round_trip() -> None:
    assert required_headers_from_meta(None) == ()
    assert required_headers_from_meta({}) == ()
    assert required_headers_from_meta({"required_headers": []}) == ()
    assert required_headers_from_meta({"required_headers": ["X-Customer-Id", "x-app"]}) == (
        "X-Customer-Id",
        "x-app",
    )
    meta = write_required_headers_to_meta({}, required_headers=["X-Customer-Id"])
    assert meta["required_headers"] == ["X-Customer-Id"]
    cleared = write_required_headers_to_meta(meta, required_headers=None)
    assert "required_headers" not in cleared


def test_effective_union_global_team_key() -> None:
    assert effective_required_headers() == ()
    assert effective_required_headers(key_required=["X-A"]) == ("X-A",)
    assert effective_required_headers(
        global_required=["X-Global"],
        team_required=["X-Team"],
        key_required=["X-Key", "x-global"],  # case-insensitive dedupe
    ) == ("X-Global", "X-Team", "X-Key")
    # Key/team cannot drop a global require — union only grows.
    assert "X-Global" in effective_required_headers(
        global_required=["X-Global"],
        key_required=[],
    )


def test_evaluate_required_header_names() -> None:
    decision = evaluate_required_header_names(["X-Customer-Id"], {})
    assert decision is not None
    assert decision.code == "header_required"
    assert decision.status_code == 400
    assert evaluate_required_header_names(
        ["X-Customer-Id"],
        {"x-customer-id": "acme"},
    ) is None
    assert (
        evaluate_required_header_names(["X-Customer-Id"], {"x-customer-id": "  "})
        is not None
    )


def test_store_accepts_required_headers_on_key_and_team(tmp_path) -> None:
    store = VirtualKeyStore(tmp_path / "vk.sqlite3")
    team = store.create_team("eng", required_headers=["X-Team-Id"])
    assert team.required_headers == ("X-Team-Id",)
    created = store.create(
        "ci",
        team="eng",
        required_headers=["X-Customer-Id"],
    )
    found = store.resolve(created.plaintext)
    assert found is not None
    assert found.required_headers == ("X-Customer-Id",)
    loaded = store.get_team(team.team_id)
    assert loaded is not None
    assert loaded.required_headers == ("X-Team-Id",)
    # metadata.required_headers also works
    via_meta = store.create(
        "meta",
        metadata={"required_headers": ["X-From-Meta"]},
    )
    assert store.resolve(via_meta.plaintext).required_headers == ("X-From-Meta",)
    open_key = store.create("open")
    assert store.resolve(open_key.plaintext).required_headers == ()


def _mock_execute(app) -> None:
    async def fake(request: InternalRequest) -> InternalResponse:
        return InternalResponse(
            content="ok",
            model=request.model or "llama3.2:3b",
            daari_meta=DaariMeta(tier="L3", executor="ollama", latency_ms=1),
        )

    app.state.ctx.router.route = fake
    app.state.ctx.router.ollama.execute = fake


def _app(settings: Settings, store: VirtualKeyStore):
    app = create_app(settings)
    app.state.ctx = AppContext.from_settings(settings)
    app.state.virtual_key_store = store
    app.state.ctx.virtual_key_store = store
    _mock_execute(app)
    return app


@pytest.mark.asyncio
async def test_key_only_require(settings, tmp_path):
    settings.server.api_key = "master"
    settings.server.virtual_keys.path = str(tmp_path / "vk.sqlite3")
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    settings.server.header_policy = HeaderPolicySettings(enabled=False)
    store = VirtualKeyStore(settings.virtual_keys_path)
    locked = store.create(
        "locked",
        client_id="locked",
        required_headers=["X-Customer-Id"],
    )
    open_key = store.create("open", client_id="open")
    app = _app(settings, store)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        denied = await client.post(
            "/v1/chat/completions",
            json={
                "model": "llama3.2:3b",
                "messages": [{"role": "user", "content": "hi"}],
            },
            headers={
                "Authorization": f"Bearer {locked.plaintext}",
                "X-Daari-No-Cache": "true",
            },
        )
        assert denied.status_code == 400, denied.text
        body = denied.json()["error"]
        assert body["code"] == "header_required"
        assert body["type"] == "header_policy_error"

        ok = await client.post(
            "/v1/chat/completions",
            json={
                "model": "llama3.2:3b",
                "messages": [{"role": "user", "content": "hi"}],
            },
            headers={
                "Authorization": f"Bearer {locked.plaintext}",
                "X-Daari-No-Cache": "true",
                "X-Customer-Id": "acme",
            },
        )
        assert ok.status_code == 200, ok.text

        passthrough = await client.post(
            "/v1/chat/completions",
            json={
                "model": "llama3.2:3b",
                "messages": [{"role": "user", "content": "hi"}],
            },
            headers={
                "Authorization": f"Bearer {open_key.plaintext}",
                "X-Daari-No-Cache": "true",
            },
        )
        assert passthrough.status_code == 200, passthrough.text

        health = await client.get("/health")
        assert health.status_code == 200


@pytest.mark.asyncio
async def test_team_inherit_require(settings, tmp_path):
    settings.server.api_key = "master"
    settings.server.virtual_keys.path = str(tmp_path / "vk.sqlite3")
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    settings.server.header_policy = HeaderPolicySettings(enabled=False)
    store = VirtualKeyStore(settings.virtual_keys_path)
    store.create_team("eng", required_headers=["X-Team-Tenant"])
    member = store.create("member", client_id="member", team="eng")
    app = _app(settings, store)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        denied = await client.post(
            "/v1/chat/completions",
            json={
                "model": "llama3.2:3b",
                "messages": [{"role": "user", "content": "hi"}],
            },
            headers={
                "Authorization": f"Bearer {member.plaintext}",
                "X-Daari-No-Cache": "true",
            },
        )
        assert denied.status_code == 400, denied.text
        assert denied.json()["error"]["code"] == "header_required"

        ok = await client.post(
            "/v1/chat/completions",
            json={
                "model": "llama3.2:3b",
                "messages": [{"role": "user", "content": "hi"}],
            },
            headers={
                "Authorization": f"Bearer {member.plaintext}",
                "X-Daari-No-Cache": "true",
                "X-Team-Tenant": "eng",
            },
        )
        assert ok.status_code == 200, ok.text


@pytest.mark.asyncio
async def test_global_plus_key_union(settings, tmp_path):
    settings.server.api_key = "master"
    settings.server.virtual_keys.path = str(tmp_path / "vk.sqlite3")
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    settings.server.header_policy = HeaderPolicySettings(
        enabled=True,
        required=["X-Global-Env"],
    )
    store = VirtualKeyStore(settings.virtual_keys_path)
    key = store.create(
        "both",
        client_id="both",
        required_headers=["X-Customer-Id"],
    )
    app = _app(settings, store)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        # Missing global → denied by global policy (even before key overlay).
        missing_global = await client.post(
            "/v1/chat/completions",
            json={
                "model": "llama3.2:3b",
                "messages": [{"role": "user", "content": "hi"}],
            },
            headers={
                "Authorization": f"Bearer {key.plaintext}",
                "X-Daari-No-Cache": "true",
                "X-Customer-Id": "acme",
            },
        )
        assert missing_global.status_code == 400, missing_global.text
        assert missing_global.json()["error"]["code"] == "header_required"

        # Global present, key header missing → post-auth overlay.
        missing_key = await client.post(
            "/v1/chat/completions",
            json={
                "model": "llama3.2:3b",
                "messages": [{"role": "user", "content": "hi"}],
            },
            headers={
                "Authorization": f"Bearer {key.plaintext}",
                "X-Daari-No-Cache": "true",
                "X-Global-Env": "prod",
            },
        )
        assert missing_key.status_code == 400, missing_key.text
        assert missing_key.json()["error"]["code"] == "header_required"

        both = await client.post(
            "/v1/chat/completions",
            json={
                "model": "llama3.2:3b",
                "messages": [{"role": "user", "content": "hi"}],
            },
            headers={
                "Authorization": f"Bearer {key.plaintext}",
                "X-Daari-No-Cache": "true",
                "X-Global-Env": "prod",
                "X-Customer-Id": "acme",
            },
        )
        assert both.status_code == 200, both.text

        # Open probes stay exempt even with global policy on
        # (ready may be 503 without Ollama — just not header_policy_error).
        health = await client.get("/health")
        assert health.status_code == 200
        ready = await client.get("/ready")
        ready_err = ready.json().get("error") if ready.headers.get(
            "content-type", ""
        ).startswith("application/json") else None
        if isinstance(ready_err, dict):
            assert ready_err.get("type") != "header_policy_error"
        else:
            assert ready.status_code != 400
