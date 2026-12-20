"""Hermetic gateway fence for the 2026-11-09 afternoon wave (#2208).

Pins opt-in W3C baggage→request tags, scrapable ``service_tier_not_allowed``
deny/degrade counters plus Grafana panel exprs, and Fable/Mythos 5.2 catalog
presence on ``/v1/models``. Same convention as other non-@integration
modules under ``tests/integration/``.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient

from daari.auth.virtual_keys import VirtualKeyStore
from daari.config.settings import FrontierProviderConfig
from daari.gateway.internal import DaariMeta, InternalRequest, InternalResponse
from daari.router.router import AppContext
from daari.server.app import create_app
from tests.conftest import META_HEADERS, MOCK_MODEL_CONTENT, mock_all_ollama_executors

ROOT = Path(__file__).resolve().parents[2]
DASHBOARD = ROOT / "deploy" / "grafana" / "daari-dashboard.json"
HELM_DASHBOARD = ROOT / "deploy" / "helm" / "daari" / "files" / "grafana" / "daari-dashboard.json"
CHAT_PRIORITY = {
    "model": "llama3.2:3b",
    "messages": [{"role": "user", "content": "hi"}],
    "service_tier": "priority",
}


def _app(settings):
    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)
    return application


def _fake_ok_capture(seen: list[InternalRequest]):
    async def fake(request: InternalRequest) -> InternalResponse:
        seen.append(request)
        warning = getattr(request.sampling, "gate_warning", None)
        return InternalResponse(
            content=MOCK_MODEL_CONTENT,
            model=request.model or "llama3.2:3b",
            daari_meta=DaariMeta(
                tier="L3",
                executor="ollama",
                provider_id="ollama:l3",
                latency_ms=1,
                warning=warning,
            ),
        )

    return fake


@pytest.mark.asyncio
async def test_baggage_to_tags_on_and_off(settings, monkeypatch):
    """#2153: baggage keys become tags only when routing.baggage_to_tags is on."""
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False

    async def _chat(*, enabled: bool) -> list[str]:
        settings.routing.baggage_to_tags = enabled
        application = _app(settings)
        seen: list[InternalRequest] = []
        mock_all_ollama_executors(
            monkeypatch, application.state.ctx.router, _fake_ok_capture(seen)
        )
        async with AsyncClient(
            transport=ASGITransport(app=application), base_url="http://test"
        ) as client:
            response = await client.post(
                "/v1/chat/completions",
                json={
                    "model": "daari",
                    "messages": [{"role": "user", "content": "hello"}],
                    "metadata": {"tags": ["eval"]},
                },
                headers={"X-Daari-Tags": "canary", "baggage": "team=eng,env=prod"},
            )
        assert response.status_code == 200, response.text
        assert seen
        return list(seen[0].meta.tags or [])

    on_tags = await _chat(enabled=True)
    assert on_tags == ["baggage:env", "baggage:team", "canary", "eval"]
    off_tags = await _chat(enabled=False)
    assert off_tags == ["canary", "eval"]
    assert all(not tag.startswith("baggage:") for tag in off_tags)


@pytest.mark.asyncio
async def test_service_tier_deny_degrade_counters_and_grafana_panels(
    settings, tmp_path
):
    """#2152: deny/degrade counters stay scrapable and Grafana panels still chart them."""
    settings.server.api_key = "master"
    settings.server.virtual_keys.path = str(tmp_path / "vk-tier-wave.sqlite3")
    settings.server.virtual_keys.enabled = True
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    settings.observability.prometheus = True
    application = _app(settings)
    store = VirtualKeyStore(settings.virtual_keys_path)
    application.state.virtual_key_store = store
    application.state.ctx.virtual_key_store = store
    captured: list[InternalRequest] = []
    fake = _fake_ok_capture(captured)
    for tier in ("ollama_l3", "ollama_l4", "ollama_l5", "ollama"):
        executor = getattr(application.state.ctx.router, tier, None)
        if executor is not None:
            executor.execute = fake  # type: ignore[method-assign]

    locked = store.create("locked", allowed_service_tiers=["default"])
    degrade = store.create(
        "degrade",
        allowed_service_tiers=["default"],
        degrade_disallowed_service_tier=True,
    )
    master = {"Authorization": "Bearer master"}

    async with AsyncClient(
        transport=ASGITransport(app=application), base_url="http://test"
    ) as client:
        denied = await client.post(
            "/v1/chat/completions",
            json=CHAT_PRIORITY,
            headers={
                "Authorization": f"Bearer {locked.plaintext}",
                "X-Daari-No-Cache": "true",
            },
        )
        after_deny = await client.get("/metrics", headers=master)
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

    assert denied.status_code == 403, denied.text
    assert 'daari_rejects_total{kind="service_tier_not_allowed"} 1' in after_deny.text
    assert degraded.status_code == 200, degraded.text
    warning = (degraded.json().get("daari_meta") or {}).get("warning") or ""
    assert "service_tier_not_allowed_degraded" in warning
    assert (
        'daari_soft_warnings_total{kind="service_tier_not_allowed_degraded"} 1'
        in after_degrade.text
    )

    payload = json.loads(DASHBOARD.read_text(encoding="utf-8"))
    reject_exprs = [
        t.get("expr", "")
        for panel in payload["panels"]
        for t in panel.get("targets", [])
    ]
    assert any(
        'daari_rejects_total' in expr and 'kind="service_tier_not_allowed"' in expr
        for expr in reject_exprs
    )
    assert any(
        "daari_soft_warnings_total" in expr
        and 'kind="service_tier_not_allowed_degraded"' in expr
        for expr in reject_exprs
    )
    assert DASHBOARD.read_bytes() == HELM_DASHBOARD.read_bytes()


@pytest.mark.asyncio
async def test_fable_mythos_52_present_on_models_catalog(settings):
    """#2201-era catalog: claude-fable-5-2 and claude-mythos-5-2 list on /v1/models."""
    settings.frontier.enabled = True
    settings.frontier.providers = [
        FrontierProviderConfig(id="anthropic", model="claude-fable-5-2"),
        FrontierProviderConfig(id="anthropic", model="claude-mythos-5-2"),
    ]
    application = _app(settings)
    async with AsyncClient(
        transport=ASGITransport(app=application), base_url="http://test"
    ) as client:
        response = await client.get("/v1/models", headers=META_HEADERS)
    assert response.status_code == 200, response.text
    ids = {item["id"] for item in response.json()["data"]}
    assert "claude-fable-5-2" in ids
    assert "claude-mythos-5-2" in ids
