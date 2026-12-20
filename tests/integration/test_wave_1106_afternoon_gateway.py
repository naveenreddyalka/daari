"""Hermetic gateway fence for the 2026-11-06 afternoon wave (#2156).

Pins Responses input rebuild keeping prior assistant refusal parts across a
mocked local hop, and ``allowed_service_tiers`` deny/degrade incrementing
``service_tier_not_allowed`` / ``service_tier_not_allowed_degraded`` on
metrics and stats. Same convention as other non-@integration modules under
``tests/integration/``.
"""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient

from daari.auth.virtual_keys import VirtualKeyStore
from daari.gateway.internal import DaariMeta, InternalRequest, InternalResponse
from daari.router.router import AppContext
from daari.server.app import create_app
from tests.conftest import META_HEADERS, MOCK_MODEL_CONTENT

CHAT_PRIORITY = {
    "model": "llama3.2:3b",
    "messages": [{"role": "user", "content": "hi"}],
    "service_tier": "priority",
}


def _app(settings):
    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)
    return application


def _bind_keys(settings, tmp_path, app) -> VirtualKeyStore:
    settings.server.api_key = "master"
    settings.server.virtual_keys.path = str(tmp_path / "vk.sqlite3")
    settings.server.virtual_keys.enabled = True
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    settings.observability.prometheus = True
    store = VirtualKeyStore(settings.virtual_keys_path)
    app.state.virtual_key_store = store
    app.state.ctx.virtual_key_store = store
    return store


def _patch_capture(app, captured: list[InternalRequest]) -> None:
    async def fake(request: InternalRequest) -> InternalResponse:
        captured.append(request)
        warning = getattr(request.sampling, "gate_warning", None)
        return InternalResponse(
            content=MOCK_MODEL_CONTENT,
            model=request.model or "llama3.2:3b",
            daari_meta=DaariMeta(
                tier="L3",
                executor="ollama",
                latency_ms=1,
                warning=warning,
            ),
        )

    for tier in ("ollama_l3", "ollama_l4", "ollama_l5", "ollama"):
        executor = getattr(app.state.ctx.router, tier, None)
        if executor is not None:
            executor.execute = fake  # type: ignore[method-assign]


@pytest.mark.asyncio
async def test_responses_keeps_prior_assistant_refusal_across_hop(settings):
    """#2105: refusal parts survive Responses input rebuild onto the local hop."""
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    settings.routing.max_tier_for_chat = "L3"
    app = _app(settings)
    captured: list[InternalRequest] = []
    _patch_capture(app, captured)

    payload = {
        "model": "daari",
        "input": [
            {
                "type": "message",
                "role": "assistant",
                "content": [{"type": "refusal", "refusal": "I must refuse."}],
            },
            {"type": "message", "role": "user", "content": "try again"},
        ],
    }
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post("/v1/responses", json=payload, headers=META_HEADERS)

    assert response.status_code == 200, response.text
    assert captured, "expected the mocked local hop to receive the rebuilt input"
    assistant = next((m for m in captured[0].messages if m.role == "assistant"), None)
    assert assistant is not None
    assert "I must refuse." in (assistant.content or "")


@pytest.mark.asyncio
async def test_service_tier_deny_and_degrade_increment_metrics(settings, tmp_path):
    """#2110: deny/degrade cliffs show up as reject vs soft-warning kinds."""
    settings.server.api_key = "master"
    settings.server.virtual_keys.path = str(tmp_path / "vk.sqlite3")
    settings.server.virtual_keys.enabled = True
    settings.observability.prometheus = True
    app = _app(settings)
    store = _bind_keys(settings, tmp_path, app)
    captured: list[InternalRequest] = []
    _patch_capture(app, captured)
    locked = store.create("locked", allowed_service_tiers=["default"])
    degrade = store.create(
        "degrade",
        allowed_service_tiers=["default"],
        degrade_disallowed_service_tier=True,
    )
    master = {"Authorization": "Bearer master"}

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        denied = await client.post(
            "/v1/chat/completions",
            json=CHAT_PRIORITY,
            headers={
                "Authorization": f"Bearer {locked.plaintext}",
                "X-Daari-No-Cache": "true",
            },
        )
        after_deny = await client.get("/metrics", headers=master)
        stats_deny = await client.get("/v1/daari/stats", headers=master)
        degraded = await client.post(
            "/v1/chat/completions",
            json=CHAT_PRIORITY,
            headers={
                "Authorization": f"Bearer {degrade.plaintext}",
                "X-Daari-No-Cache": "true",
                "X-Daari-Meta": "true",
            },
        )
        after_degrade = await client.get("/metrics", headers=master)
        stats_degrade = await client.get("/v1/daari/stats", headers=master)

    assert denied.status_code == 403, denied.text
    assert 'daari_rejects_total{kind="service_tier_not_allowed"} 1' in after_deny.text
    assert (stats_deny.json().get("rejects") or {}).get("service_tier_not_allowed") == 1

    assert degraded.status_code == 200, degraded.text
    warning = (degraded.json().get("daari_meta") or {}).get("warning") or ""
    assert "service_tier_not_allowed_degraded" in warning
    assert (
        'daari_soft_warnings_total{kind="service_tier_not_allowed_degraded"} 1'
        in after_degrade.text
    )
    assert (stats_degrade.json().get("soft_warnings") or {}).get(
        "service_tier_not_allowed_degraded"
    ) == 1
