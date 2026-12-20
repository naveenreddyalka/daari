"""Hermetic gateway fence for the 2026-11-04 overnight / 11-05 morning wave (#2137).

Pins Anthropic message-threads create/continue on ``/v1/messages``, TPD /
user_tpd fields on ``GET /v1/daari/keys``, and the virtual-model selection
``mode`` label on ``/metrics``. Same convention as other non-@integration
modules under ``tests/integration/``.
"""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient

from daari.auth.virtual_keys import VirtualKeyStore
from daari.gateway.internal import DaariMeta, InternalRequest, InternalResponse
from daari.router.anthropic_messages import THREAD_BETA, clear_anthropic_thread_creates
from daari.router.router import AppContext
from daari.server.app import create_app
from tests.conftest import META_HEADERS, MOCK_MODEL_CONTENT, mock_all_ollama_executors


@pytest.fixture(autouse=True)
def _reset_thread_registry() -> None:
    clear_anthropic_thread_creates()
    yield
    clear_anthropic_thread_creates()


def _app(settings):
    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)
    return application


def _fake_local(content: str = MOCK_MODEL_CONTENT):
    async def fake(request: InternalRequest) -> InternalResponse:
        return InternalResponse(
            content=content,
            model="llama3.2:3b",
            daari_meta=DaariMeta(tier="L3", executor="ollama", latency_ms=1),
        )

    return fake


def _patch_local_executors(application, fake_local) -> None:
    for tier in ("ollama_l3", "ollama_l4", "ollama_l5", "ollama"):
        executor = getattr(application.state.ctx.router, tier, None)
        if executor is not None:
            executor.execute = fake_local  # type: ignore[method-assign]


def _bind_keys(settings, tmp_path, app) -> VirtualKeyStore:
    settings.server.api_key = "master"
    settings.server.virtual_keys.path = str(tmp_path / "vk.sqlite3")
    settings.server.virtual_keys.enabled = True
    store = VirtualKeyStore(settings.virtual_keys_path)
    app.state.virtual_key_store = store
    app.state.ctx.virtual_key_store = store
    return store


@pytest.mark.asyncio
async def test_message_threads_create_and_continue_on_local(settings):
    """#2093: local create is soft-ignored; continue without create fails closed."""
    settings.frontier.enabled = False
    app = _app(settings)
    _patch_local_executors(app, _fake_local("local-ok-enough-length"))

    headers = {
        **META_HEADERS,
        "anthropic-version": "2023-06-01",
        "anthropic-beta": THREAD_BETA,
        "x-api-key": "test",
        "X-Daari-No-Frontier": "true",
    }
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        created = await client.post(
            "/v1/messages",
            headers=headers,
            json={
                "model": "daari",
                "max_tokens": 16,
                "messages": [{"role": "user", "content": "hi"}],
                "thread": {"type": "create"},
            },
        )
        continued = await client.post(
            "/v1/messages",
            headers=headers,
            json={
                "model": "daari",
                "max_tokens": 16,
                "messages": [{"role": "user", "content": "again"}],
                "thread": {
                    "type": "continue",
                    "previous_message_id": "msg_orphan",
                },
            },
        )

    assert created.status_code == 200, created.text
    warning = (created.json().get("daari_meta") or {}).get("warning") or ""
    assert "thread" in warning.lower() or "message_thread" in warning.lower()
    assert continued.status_code == 400
    detail = continued.json().get("detail") or continued.json()
    assert "thread" in str(detail).lower()
    assert app.state.ctx.metrics.anthropic_message_thread.get("continue_rejected", 0) == 1


@pytest.mark.asyncio
async def test_admin_keys_inventory_includes_tpd_fields(settings, tmp_path):
    """#2056: GET /v1/daari/keys exposes tpd and user_tpd on inventory rows."""
    settings.server.api_key = "master"
    settings.server.virtual_keys.path = str(tmp_path / "vk.sqlite3")
    settings.server.virtual_keys.enabled = True
    app = _app(settings)
    store = _bind_keys(settings, tmp_path, app)
    created = store.create("agent", client_id="key-a", tpd=500, user_tpd=100)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        listing = await client.get(
            "/v1/daari/keys",
            headers={"Authorization": "Bearer master"},
        )

    assert listing.status_code == 200, listing.text
    body = listing.json()
    rows = body.get("keys") or body.get("items") or []
    match = next((row for row in rows if row.get("key_id") == created.key.key_id), None)
    assert match is not None, body
    assert match["tpd"] == 500
    assert match["user_tpd"] == 100


@pytest.mark.asyncio
async def test_metrics_exposes_virtual_model_selection_mode_label(settings, monkeypatch):
    """#2084: /metrics HELP and mode= label for virtual-model selection."""
    settings.server.api_key = "master"
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    settings.routing.virtual_models = {"chat-default": ["L3"]}
    settings.routing.virtual_model_selection = "performance"
    app = _app(settings)
    mock_all_ollama_executors(monkeypatch, app.state.ctx.router, _fake_local())

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        chat = await client.post(
            "/v1/chat/completions",
            json={
                "model": "chat-default",
                "messages": [{"role": "user", "content": "mode label"}],
            },
            headers={"Authorization": "Bearer master", "X-Daari-No-Cache": "true"},
        )
        metrics = await client.get("/metrics", headers={"Authorization": "Bearer master"})

    assert chat.status_code == 200, chat.text
    assert metrics.status_code == 200, metrics.text
    text = metrics.text
    assert "daari_virtual_model_selection_total" in text
    assert 'daari_virtual_model_selection_total{mode="performance"}' in text
