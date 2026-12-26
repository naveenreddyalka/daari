"""Hermetic gateway fence for the 2026-11-24 night wave (#2457).

Pins in-flight budget-reservation admission denial (402, counters, no
upstream), the Grafana reservation-denied panel, the doctor tip when the
flag is on without USD windows, healthcare catalog cards on ``/v1/models``,
and GPT-6.2 ``configuration_update`` Responses forwarding. Same convention
as other non-@integration modules under ``tests/integration/``.
"""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient

from daari.auth.virtual_keys import VirtualKeyStore
from daari.config.settings import Settings
from daari.gateway.internal import DaariMeta, InternalRequest, InternalResponse
from daari.observability.usage import UsageLedger
from daari.router.frontier import FrontierExecutor
from daari.router.router import AppContext
from daari.server.app import create_app
from daari.setup.doctor import _check_budget_reserve_in_flight
from tests.conftest import META_HEADERS
from tests.unit.test_grafana_dashboard import (
    test_grafana_dashboard_includes_budget_reservation_denied_panel as _grafana_reservation_panel_pin,
)

CHAT = {
    "model": "gpt-4o",
    "messages": [{"role": "user", "content": "hi"}],
    "max_tokens": 2000,
}
HEALTHCARE_IDS = (
    "gpt-6.2-astra-healthcare",
    "gpt-6.2-sol-healthcare",
    "gpt-6-astra-healthcare",
    "gpt-6.1-sol-healthcare",
)


def _app(settings: Settings):
    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)
    return application


def _reservation_app(settings, tmp_path, *, reserve: bool = True):
    settings = Settings.model_validate(
        {
            **settings.model_dump(),
            "budgets": {
                "reserve_in_flight": reserve,
                "default_output_tokens": 4096,
            },
            "frontier": {"enabled": True, "model": "gpt-4o"},
            "usage": {
                **settings.usage.model_dump(),
                "frontier_price_per_1k_tokens": 0.002,
                "path": str(tmp_path / "usage.sqlite3"),
            },
            "server": {
                **settings.server.model_dump(),
                "api_key": "master",
                "virtual_keys": {"path": str(tmp_path / "vk.sqlite3")},
            },
        }
    )
    store = VirtualKeyStore(settings.virtual_keys_path)
    app = _app(settings)
    app.state.virtual_key_store = store
    app.state.ctx.virtual_key_store = store
    ledger = UsageLedger(tmp_path / "usage.sqlite3")
    app.state.ctx.router.usage_ledger = ledger
    # Tiny window: gpt-4o max_tokens=2000 estimate is ~$0.02, so a $0.01 cap
    # denies a single oversized admit while settled spend is still $0.
    key = store.create("a", client_id="key-a", daily_budget_usd=0.01)
    return app, key


@pytest.mark.asyncio
async def test_oversized_admission_denies_without_upstream(settings, tmp_path):
    """#2451/#2452: oversized reserve_in_flight admit is 402 with no hop."""
    app, key = _reservation_app(settings, tmp_path, reserve=True)
    hops: list[str] = []

    async def fake(request: InternalRequest) -> InternalResponse:
        hops.append(request.model or "")
        return InternalResponse(
            content="should not run",
            model=request.model or "gpt-4o",
            daari_meta=DaariMeta(
                tier="L6", executor="openai", provider_id="openai", latency_ms=1
            ),
        )

    app.state.ctx.router.ollama.execute = fake
    frontier = getattr(app.state.ctx.router, "frontier", None)
    if frontier is not None and hasattr(frontier, "execute"):
        frontier.execute = fake

    headers = {
        "Authorization": f"Bearer {key.plaintext}",
        "X-Daari-No-Cache": "true",
        "X-Daari-Tier": "L6",
    }
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.post(
            "/v1/chat/completions", json=CHAT, headers=headers
        )
        metrics = await client.get(
            "/metrics", headers={"Authorization": "Bearer master"}
        )

    assert response.status_code == 402, response.text
    error = response.json()["error"]
    assert error["type"] == "budget_exceeded"
    assert error["client_id"] == "key-a"
    assert hops == [], f"upstream called on reservation deny: {hops}"
    snap = app.state.ctx.metrics
    assert int(snap.budget_reservation_denied) >= 1
    assert int(snap.rejects.get("budget_reservation", 0)) >= 1
    assert metrics.status_code == 200, metrics.text
    assert "daari_budget_reservation_denied_total" in metrics.text
    assert 'daari_rejects_total{kind="budget_reservation"}' in metrics.text


def test_grafana_dashboard_includes_budget_reservation_denied_panel():
    """Reuse the unit pin (#2289) rather than a second brittle JSON parse."""
    _grafana_reservation_panel_pin()


def test_doctor_tips_when_reserve_in_flight_without_usd_windows(settings, tmp_path):
    """#2290: doctor tips when reserve_in_flight is on without USD windows."""
    settings.budgets.reserve_in_flight = True
    settings.server.virtual_keys.path = str(tmp_path / "vk.sqlite3")
    settings.server.virtual_keys.enabled = True
    VirtualKeyStore(settings.virtual_keys_path).create("bot", client_id="bot")
    result = _check_budget_reserve_in_flight(settings)
    assert result.ok is False
    assert result.optional is True
    assert "reserve_in_flight" in result.detail
    assert "USD" in result.detail or "budget" in result.detail.lower()


@pytest.mark.asyncio
async def test_healthcare_models_list_on_v1_models(settings):
    """#2453: OpenAI healthcare catalog ids appear on GET /v1/models."""
    settings.frontier.enabled = True
    application = _app(settings)
    async with AsyncClient(
        transport=ASGITransport(app=application), base_url="http://test"
    ) as client:
        response = await client.get("/v1/models", headers=META_HEADERS)
    assert response.status_code == 200, response.text
    cards = {item["id"]: item for item in response.json()["data"]}
    missing = [model for model in HEALTHCARE_IDS if model not in cards]
    assert not missing, f"healthcare ids missing from /v1/models: {missing}"
    for model in HEALTHCARE_IDS:
        caps = set(cards[model].get("capabilities") or [])
        assert {"tools", "json", "vision"} <= caps


@pytest.mark.asyncio
async def test_gateway_forwards_configuration_update_on_l6_payload(settings):
    """#2455: trailing configuration_update stays on the L6 Responses payload."""
    app = _app(settings)
    captured: dict = {}
    config = {"type": "configuration_update", "reasoning": {"effort": "high"}}

    async def fake_route(request: InternalRequest) -> InternalResponse:
        captured["request"] = request
        executor = FrontierExecutor(
            api_key="sk-test",
            base_url="https://api.openai.com/v1",
            default_model="gpt-6.2-sol",
            provider="openai",
        )
        captured["payload"] = executor._openai_responses_payload(request, stream=False)
        return InternalResponse(
            content="ok",
            model="gpt-6.2-sol",
            daari_meta=DaariMeta(tier="L6", executor="openai", latency_ms=1),
        )

    app.state.ctx.router.route = fake_route
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.post(
            "/v1/responses",
            json={
                "model": "gpt-6.2-sol",
                "input": [
                    {"type": "message", "role": "user", "content": "hello"},
                    config,
                ],
                "reasoning": {"effort": "low"},
            },
            headers={"X-Daari-Meta": "true"},
        )
    assert response.status_code == 200, response.text
    req = captured["request"]
    assert any(m.responses_passthrough_item == config for m in req.messages)
    assert captured["payload"]["input"][-1] == config
    warning = (response.json().get("daari_meta") or {}).get("warning")
    assert warning is None or "responses_prefix_items_ignored" not in warning
