"""Hermetic gateway fence for the 2026-11-10/11 overnight wave (#2236).

Pins cost-aware virtual-model selection (`routing.virtual_model_selection:
cost`) preferring a $0 local candidate over a priced frontier entry, SLO
demotion of that local candidate onto the next hop, and the Grafana
SLO-demotion panel. Same convention as other non-@integration modules
under ``tests/integration/``.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient

from daari.gateway.internal import DaariMeta, InternalRequest, InternalResponse
from daari.router.router import AppContext
from daari.server.app import create_app
from tests.conftest import META_HEADERS, MOCK_MODEL_CONTENT, mock_all_ollama_executors

ROOT = Path(__file__).resolve().parents[2]
DASHBOARD = ROOT / "deploy" / "grafana" / "daari-dashboard.json"
HELM_DASHBOARD = ROOT / "deploy" / "helm" / "daari" / "files" / "grafana" / "daari-dashboard.json"
FRONTIER_MODEL = "gpt-4o"
VIRTUAL_MODEL = "chat-cost"


def _app(settings):
    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)
    return application


async def _fake_local(_request: InternalRequest) -> InternalResponse:
    return InternalResponse(
        content=MOCK_MODEL_CONTENT,
        model="llama3.2:3b",
        daari_meta=DaariMeta(
            tier="L3",
            executor="ollama",
            provider_id="ollama:l3",
            latency_ms=1,
        ),
    )


def _slo_panel(payload: dict) -> dict | None:
    return next(
        (
            panel
            for panel in payload["panels"]
            if "slo demotion" in panel.get("title", "").lower()
            or "virtual-model slo" in panel.get("title", "").lower()
        ),
        None,
    )


@pytest.mark.asyncio
async def test_cost_mode_prefers_local_then_slo_demotes_to_frontier(settings, monkeypatch):
    """#2164/#2169: cost mode serves $0 local first; over-SLO local yields the next hop."""
    settings.server.api_key = "master"
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    settings.observability.prometheus = True
    settings.frontier.enabled = True
    settings.routing.virtual_models = {VIRTUAL_MODEL: [FRONTIER_MODEL, "L3"]}
    settings.routing.virtual_model_selection = "cost"
    settings.routing.virtual_model_latency_slo_ms = {VIRTUAL_MODEL: 1000.0}
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    app = _app(settings)

    frontier_calls: list[str] = []

    async def fake_l6(request, *, escalated_from: str, local_confidence: float):
        frontier_calls.append(request.model)
        return InternalResponse(
            content=MOCK_MODEL_CONTENT,
            model=request.model,
            daari_meta=DaariMeta(
                tier="L6",
                executor="frontier",
                provider_id="openai",
                escalated_from=escalated_from,
                latency_ms=1,
            ),
        )

    monkeypatch.setattr(app.state.ctx.router.frontier, "execute", fake_l6)
    mock_all_ollama_executors(monkeypatch, app.state.ctx.router, _fake_local)

    master = {"Authorization": "Bearer master"}
    headers = {**META_HEADERS, **master, "X-Daari-No-Cache": "true"}
    chat = {
        "model": VIRTUAL_MODEL,
        "messages": [{"role": "user", "content": "cost then slo"}],
        "stream": False,
    }

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        first = await client.post("/v1/chat/completions", json=chat, headers=headers)
        assert first.status_code == 200, first.text
        first_meta = first.json()["daari_meta"]
        assert first_meta["virtual_model"] == VIRTUAL_MODEL
        assert first_meta["virtual_candidate"] == "L3"
        assert first_meta["tier"] == "L3"
        assert frontier_calls == []

        tracker = app.state.ctx.router.virtual_model_perf
        for _ in range(8):
            tracker.observe_success(VIRTUAL_MODEL, "L3", latency_ms=9000.0)
            tracker.observe_success(VIRTUAL_MODEL, FRONTIER_MODEL, latency_ms=400.0)
        second = await client.post("/v1/chat/completions", json=chat, headers=headers)
        metrics = await client.get("/metrics", headers=master)

    assert second.status_code == 200, second.text
    second_meta = second.json()["daari_meta"]
    assert second_meta["virtual_model"] == VIRTUAL_MODEL
    assert second_meta["virtual_candidate"] == FRONTIER_MODEL
    assert second_meta["tier"] == "L6"
    assert frontier_calls == [FRONTIER_MODEL]
    assert 'daari_virtual_model_slo_demotion_total{outcome="demoted"}' in metrics.text
    demoted_line = next(
        line
        for line in metrics.text.splitlines()
        if line.startswith('daari_virtual_model_slo_demotion_total{outcome="demoted"}')
    )
    assert int(demoted_line.rsplit(" ", 1)[-1]) >= 1


def test_grafana_dashboard_pins_virtual_model_slo_demotion_panel():
    """#2227: overview and Helm Grafana JSON chart SLO demotion by outcome."""
    for path in (DASHBOARD, HELM_DASHBOARD):
        payload = json.loads(path.read_text(encoding="utf-8"))
        panel = _slo_panel(payload)
        assert panel is not None, f"expected a virtual-model SLO demotion panel in {path}"
        exprs = [target.get("expr", "") for target in panel.get("targets", [])]
        legends = [target.get("legendFormat", "") for target in panel.get("targets", [])]
        assert any("daari_virtual_model_slo_demotion_total" in expr for expr in exprs)
        assert any("outcome" in expr for expr in exprs)
        assert any("rate(" in expr for expr in exprs)
        assert any("{{outcome}}" in legend for legend in legends)
        assert not any(
            "by (virtual_model)" in expr
            or "by(virtual_model)" in expr
            or 'virtual_model="' in expr
            for expr in exprs
        )
