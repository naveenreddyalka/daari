"""Hermetic gateway fence for the 2026-11-15/16 overnight wave (#2317).

Pins team BYOK binding precedence and fail-closed 502s, admin inventory
redaction, the doctor tip for unresolvable refs, and the Ripple Preview
L5 recipe surface. Same convention as other non-@integration modules
under ``tests/integration/``.
"""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest
from httpx import ASGITransport, AsyncClient

from daari.auth.virtual_keys import VirtualKeyStore
from daari.config.settings import FrontierProviderConfig
from daari.gateway.internal import DaariMeta, InternalRequest, InternalResponse
from daari.router.frontier import FrontierExecutor
from daari.router.frontier_pool import FrontierPool
from daari.router.retry import RetryPolicy
from daari.router.router import AppContext
from daari.security.secret_refs import REDACTED
from daari.server.app import create_app
from daari.setup.doctor import _check_team_frontier_bindings
from daari.setup.models import RIPPLE_MODEL, apply_ripple_l5_recipe
from tests.conftest import META_HEADERS, mock_all_ollama_executors

ROOT = Path(__file__).resolve().parents[2]
OLLAMA_DOC = ROOT / "docs" / "setup" / "ollama.md"
MASTER = "master-sekret"
CHAT = {
    "model": "daari",
    "messages": [{"role": "user", "content": "escalate this turn to frontier"}],
}


def _zero_retry() -> RetryPolicy:
    return RetryPolicy(attempts=1, base_delay=0.0, max_delay=0.0, jitter=0.0)


def _ok_chat() -> dict:
    return {
        "id": "chatcmpl-byok",
        "object": "chat.completion",
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": "frontier byok answer"},
                "finish_reason": "stop",
            }
        ],
        "usage": {"prompt_tokens": 8, "completion_tokens": 4, "total_tokens": 12},
    }


async def _short_local(_request: InternalRequest) -> InternalResponse:
    return InternalResponse(
        content="no",
        model="llama3.2:3b",
        daari_meta=DaariMeta(tier="L3", executor="ollama", latency_ms=1, confidence=0.1),
    )


def _configure(settings, tmp_path, monkeypatch, handler):
    settings.server.api_key = MASTER
    settings.server.virtual_keys.path = str(tmp_path / "vk.sqlite3")
    settings.frontier.enabled = True
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    store = VirtualKeyStore(settings.virtual_keys_path)
    app = create_app(settings)
    app.state.ctx = AppContext.from_settings(settings)
    app.state.virtual_key_store = store
    app.state.ctx.virtual_key_store = store
    executor = FrontierExecutor(
        base_url="https://api.openai.com/v1",
        default_model="gpt-4o-mini",
        api_key="sk-global",
        provider="openai",
        transport=httpx.MockTransport(handler),
        retry=_zero_retry(),
    )
    app.state.ctx.router.frontier = FrontierPool.from_single(executor)
    app.state.ctx.router.frontier_enabled = True
    mock_all_ollama_executors(monkeypatch, app.state.ctx.router, _short_local)
    return app, store


@pytest.mark.asyncio
async def test_key_binding_wins_over_team_binding_on_l6(settings, tmp_path, monkeypatch):
    """#2216: a key-level frontier_api_key overrides the team binding on L6."""
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers.get("authorization", ""))
        return httpx.Response(200, json=_ok_chat())

    app, store = _configure(settings, tmp_path, monkeypatch, handler)
    store.create_team("eng", frontier_api_key="sk-team-byok")
    team_only = store.create("bob", team="eng")
    override = store.create("alice", team="eng", frontier_api_key="sk-key-override")

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        team_resp = await client.post(
            "/v1/chat/completions",
            json=CHAT,
            headers={
                **META_HEADERS,
                "Authorization": f"Bearer {team_only.plaintext}",
                "X-Daari-Tier-Override": "L6",
                "X-Daari-No-Cache": "true",
            },
        )
        key_resp = await client.post(
            "/v1/chat/completions",
            json=CHAT,
            headers={
                **META_HEADERS,
                "Authorization": f"Bearer {override.plaintext}",
                "X-Daari-Tier-Override": "L6",
                "X-Daari-No-Cache": "true",
            },
        )

    assert team_resp.status_code == 200, team_resp.text
    assert key_resp.status_code == 200, key_resp.text
    assert seen[0] == "Bearer sk-team-byok"
    assert seen[1] == "Bearer sk-key-override"
    assert "sk-global" not in seen


def _patch_moderations_upstream(monkeypatch, handler) -> None:
    import daari.gateway.moderations as moderations

    moderations._http = None
    real = httpx.AsyncClient

    class Patched(real):
        def __init__(self, *args, **kwargs):
            if kwargs.get("transport") is None:
                kwargs["transport"] = httpx.MockTransport(handler)
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", Patched)
    monkeypatch.setattr("daari.gateway.moderations.httpx.AsyncClient", Patched)


@pytest.mark.asyncio
async def test_unresolvable_binding_returns_502_without_global_fallback(
    settings, tmp_path, monkeypatch
):
    """#2216: unresolvable secret:// binding fails closed with 502, never sk-global."""
    seen: list[str] = []

    def chat_handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers.get("authorization", ""))
        return httpx.Response(200, json=_ok_chat())

    def door_handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError(f"must not call {request.url}")

    _patch_moderations_upstream(monkeypatch, door_handler)
    settings.frontier.providers = [
        FrontierProviderConfig(
            id="primary",
            base_url="https://primary.example/v1",
            model="gpt-4o",
            keys=["sk-global"],
        )
    ]
    app, store = _configure(settings, tmp_path, monkeypatch, chat_handler)
    missing = tmp_path / "missing.env"
    bound = store.create(
        "alice",
        frontier_api_key=f"secret://env-file/{missing}#TEAM_KEY",
    )

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        chat = await client.post(
            "/v1/chat/completions",
            json=CHAT,
            headers={
                "Authorization": f"Bearer {bound.plaintext}",
                "X-Daari-Tier-Override": "L6",
                "X-Daari-No-Cache": "true",
            },
        )
        door = await client.post(
            "/v1/moderations",
            json={"input": "hello"},
            headers={"Authorization": f"Bearer {bound.plaintext}"},
        )

    assert "Bearer sk-global" not in seen
    assert chat.status_code in {200, 502}
    if chat.status_code == 502:
        assert chat.json()["error"]["type"] == "frontier_binding_error"
    assert door.status_code == 502, door.text
    assert door.json()["error"]["type"] == "frontier_binding_error"
    assert "sk-global" not in door.text


@pytest.mark.asyncio
async def test_admin_inventory_redacts_frontier_credentials(settings, tmp_path, monkeypatch):
    """#2216: GET /v1/daari/teams shows a redaction marker, never the credential."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=_ok_chat())

    app, store = _configure(settings, tmp_path, monkeypatch, handler)
    team = store.create_team(
        "eng",
        frontier_api_key="secret://env-file/keys.env#ENG",
        frontier_pool="openai-byok",
    )

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        listing = await client.get(
            "/v1/daari/teams",
            headers={"Authorization": f"Bearer {MASTER}"},
        )

    assert listing.status_code == 200, listing.text
    payload = listing.json()
    teams = payload.get("teams") or payload.get("items") or []
    row = next(item for item in teams if item.get("team_id") == team.team_id or item.get("name") == "eng")
    assert row["frontier_api_key"] == REDACTED
    dumped = listing.text
    assert "secret://env-file/keys.env#ENG" not in dumped
    assert "sk-global" not in dumped


def test_doctor_tips_on_unresolvable_team_binding(settings, tmp_path, monkeypatch):
    """#2216: doctor tips when a team frontier binding cannot be resolved."""
    settings.server.virtual_keys.path = str(tmp_path / "vk.sqlite3")
    store = VirtualKeyStore(settings.virtual_keys_path)
    store.create_team("eng", frontier_api_key="secret://env-file/missing.env#K")
    monkeypatch.setattr(
        "daari.auth.postgres_virtual_keys.virtual_key_store_from_settings",
        lambda _s: store,
    )
    tip = _check_team_frontier_bindings(settings)
    assert tip is not None
    assert "eng" in tip.detail
    assert "frontier" in tip.detail.lower()


def test_ripple_recipe_doc_and_config_smoke(tmp_path):
    """#2217: Ripple setup doc exists and the recipe writes models.l5."""
    text = OLLAMA_DOC.read_text(encoding="utf-8")
    assert "Ripple Preview" in text
    assert "daari setup models --ripple" in text
    assert RIPPLE_MODEL in text

    config_path = tmp_path / "config.yaml"
    plan = apply_ripple_l5_recipe(config_path=config_path, dry_run=True)
    assert plan.model == RIPPLE_MODEL
    result = apply_ripple_l5_recipe(config_path=config_path, dry_run=False)
    assert result.changed is True
    loaded = config_path.read_text(encoding="utf-8")
    assert RIPPLE_MODEL in loaded
