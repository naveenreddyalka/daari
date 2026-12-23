"""Hermetic gateway fence for the 2026-11-14 afternoon wave (#2291).

Pins OCR/image request deadlines, server-side tool-fee Prometheus counters
on billed settle vs flat $0 local paths, the Grafana budget-reservation
denial panel, and the doctor tip when ``budgets.reserve_in_flight`` is on
without USD windows. Same convention as other non-@integration modules
under ``tests/integration/``.
"""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
from httpx import ASGITransport, AsyncClient

from daari.auth.virtual_keys import VirtualKeyStore
from daari.config.settings import FrontierProviderConfig, Settings
from daari.gateway.internal import DaariMeta, InternalRequest, InternalResponse
from daari.router.frontier import FrontierExecutor
from daari.router.frontier_pool import FrontierPool
from daari.router.retry import RetryPolicy
from daari.router.router import AppContext
from daari.server.app import create_app
from daari.setup.doctor import _check_budget_reserve_in_flight
from tests.conftest import META_HEADERS, mock_all_ollama_executors

ROOT = Path(__file__).resolve().parents[2]
DASHBOARD = ROOT / "deploy" / "grafana" / "daari-dashboard.json"


def _app(settings):
    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)
    return application


def _zero_retry() -> RetryPolicy:
    return RetryPolicy(attempts=1, base_delay=0.0, max_delay=0.0, jitter=0.0)


def _frontier_images_settings(tmp_path) -> Settings:
    settings = Settings.model_validate(
        {
            "models": {"l3": "llama3.2:3b"},
            "cache": {"l0": {"enabled": False, "path": str(tmp_path / "l0")}},
            "upstream": {"request_deadline_seconds": 30},
            "frontier": {
                "enabled": True,
                "providers": [
                    {
                        "id": "openai",
                        "base_url": "https://api.openai.com/v1",
                        "model": "dall-e-3",
                        "keys": ["sk-test"],
                    }
                ],
            },
        }
    )
    if settings.frontier.providers and not isinstance(
        settings.frontier.providers[0], FrontierProviderConfig
    ):
        settings.frontier.providers = [
            FrontierProviderConfig.model_validate(p) if isinstance(p, dict) else p
            for p in settings.frontier.providers
        ]
    return settings


def _patch_httpx_seen(monkeypatch) -> list:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"ok": True})

    real = httpx.AsyncClient

    class Patched(real):
        def __init__(self, *args, **kwargs):
            if kwargs.get("transport") is None:
                kwargs["transport"] = httpx.MockTransport(handler)
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", Patched)
    for mod in ("daari.gateway.ocr", "daari.gateway.images"):
        monkeypatch.setattr(f"{mod}.httpx.AsyncClient", Patched)
        import importlib

        module = importlib.import_module(mod)
        if hasattr(module, "_http"):
            module._http = None
    return seen


@pytest.mark.asyncio
async def test_ocr_deadline_header_is_504_without_upstream(tmp_path, monkeypatch):
    """#2287: X-Daari-Deadline-Ms: 0 on OCR returns 504 and skips upstream."""
    seen = _patch_httpx_seen(monkeypatch)
    settings = _frontier_images_settings(tmp_path)
    settings.ocr.base_url = ""
    settings.ocr.vision_model = ""
    app = _app(settings)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/v1/ocr",
            json={
                "model": "mistral-ocr-latest",
                "document": {
                    "type": "image_url",
                    "image_url": "data:image/png;base64,aaaa",
                },
            },
            headers={"X-Daari-Deadline-Ms": "0"},
        )

    assert response.status_code == 504
    body = response.json()["error"]
    assert body["type"] == "request_deadline_exceeded"
    assert body["deadline_seconds"] == 0
    assert seen == []
    assert app.state.ctx.metrics.deadline_exhausted == 1


@pytest.mark.asyncio
async def test_images_generations_deadline_header_is_504_without_upstream(
    tmp_path, monkeypatch
):
    """#2287: X-Daari-Deadline-Ms: 0 on generations returns 504 and skips upstream."""
    seen = _patch_httpx_seen(monkeypatch)
    settings = _frontier_images_settings(tmp_path)
    app = _app(settings)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/v1/images/generations",
            json={"prompt": "a red cube", "model": "dall-e-3"},
            headers={"X-Daari-Deadline-Ms": "0"},
        )

    assert response.status_code == 504
    body = response.json()["error"]
    assert body["type"] == "request_deadline_exceeded"
    assert body["deadline_seconds"] == 0
    assert seen == []
    assert app.state.ctx.metrics.deadline_exhausted == 1


@pytest.mark.asyncio
async def test_billed_web_search_increments_server_tool_fee_counters(
    settings, monkeypatch
):
    """#2288: a billed web_search settle increments Prom/stats tool-fee counters."""
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    settings.frontier.enabled = True
    settings.frontier.provider = "openai"
    settings.frontier.model = "gpt-4o-mini"
    settings.frontier.base_url = "https://api.openai.com/v1"
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    settings.observability.prometheus = True
    app = _app(settings)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "id": "resp_ws",
                "object": "response",
                "status": "completed",
                "model": "gpt-4o-mini",
                "output": [
                    {
                        "type": "web_search_call",
                        "id": "ws_1",
                        "status": "completed",
                        "action": {"type": "search", "query": "headlines"},
                    },
                    {
                        "type": "message",
                        "id": "msg_1",
                        "status": "completed",
                        "role": "assistant",
                        "content": [
                            {
                                "type": "output_text",
                                "text": "Headlines from the web search hop.",
                                "annotations": [],
                            }
                        ],
                    },
                ],
                "usage": {"input_tokens": 1000, "output_tokens": 100},
            },
        )

    executor = FrontierExecutor(
        base_url="https://api.openai.com/v1",
        default_model="gpt-4o-mini",
        api_key="sk-test",
        provider="openai",
        transport=httpx.MockTransport(handler),
        retry=_zero_retry(),
    )
    app.state.ctx.router.frontier = FrontierPool.from_single(executor)
    app.state.ctx.router.frontier_enabled = True

    async def short_local(_request: InternalRequest) -> InternalResponse:
        return InternalResponse(
            content="no",
            model="llama3.2:3b",
            daari_meta=DaariMeta(
                tier="L3", executor="ollama", latency_ms=1, confidence=0.1
            ),
        )

    mock_all_ollama_executors(monkeypatch, app.state.ctx.router, short_local)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        before = await client.get("/metrics")
        response = await client.post(
            "/v1/responses",
            json={
                "model": "gpt-4o-mini",
                "input": "latest headlines?",
                "web_search_options": {"search_context_size": "low"},
            },
            headers={
                **META_HEADERS,
                "X-Daari-No-Cache": "true",
                "X-Daari-Tier-Override": "L6",
            },
        )
        after = await client.get("/metrics")

    assert before.status_code == 200, before.text
    assert 'daari_server_tool_cost_usd_total{tool="web_search"}' not in before.text
    assert response.status_code == 200, response.text
    meta = response.json()["daari_meta"]
    assert meta.get("tool_usage", {}).get("web_search") == 1
    assert float(meta.get("tool_cost_usd") or 0) > 0
    assert after.status_code == 200, after.text
    assert 'daari_server_tool_cost_usd_total{tool="web_search"}' in after.text
    fee_line = next(
        line
        for line in after.text.splitlines()
        if line.startswith('daari_server_tool_cost_usd_total{tool="web_search"}')
    )
    assert float(fee_line.split()[-1]) == pytest.approx(float(meta["tool_cost_usd"]))
    snap = app.state.ctx.metrics.snapshot(include_histograms=True)
    assert snap["server_tool_cost_usd"]["web_search"] == pytest.approx(
        float(meta["tool_cost_usd"])
    )


@pytest.mark.asyncio
async def test_local_path_leaves_server_tool_fee_counters_flat(settings, monkeypatch):
    """#2288: a $0 local hop must not move server-tool fee counters."""
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    settings.observability.prometheus = True
    app = _app(settings)

    async def local_ok(_request: InternalRequest) -> InternalResponse:
        return InternalResponse(
            content="local answer with enough detail here",
            model="llama3.2:3b",
            daari_meta=DaariMeta(tier="L3", executor="ollama", latency_ms=1),
        )

    mock_all_ollama_executors(monkeypatch, app.state.ctx.router, local_ok)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/v1/chat/completions",
            json={
                "model": "llama3.2:3b",
                "messages": [{"role": "user", "content": "hello local"}],
            },
            headers={"X-Daari-No-Cache": "true"},
        )
        metrics = await client.get("/metrics")

    assert response.status_code == 200, response.text
    assert metrics.status_code == 200, metrics.text
    assert 'daari_server_tool_cost_usd_total{tool=' not in metrics.text
    snap = app.state.ctx.metrics.snapshot(include_histograms=True)
    assert snap.get("server_tool_cost_usd") in ({}, None)


def test_grafana_dashboard_includes_budget_reservation_denied_panel():
    """#2289: overview Grafana JSON charts budget-reservation denials."""
    payload = json.loads(DASHBOARD.read_text(encoding="utf-8"))
    panel = next(
        (p for p in payload["panels"] if "budget reservation" in p.get("title", "").lower()),
        None,
    )
    assert panel is not None, "expected a budget-reservation-denials panel"
    exprs = [t.get("expr", "") for t in panel.get("targets", [])]
    assert any("daari_budget_reservation_denied_total" in expr for expr in exprs)
    assert any("rate(" in expr or "increase(" in expr for expr in exprs)
    description = (panel.get("description") or "").lower()
    assert "reserve_in_flight" in description
    assert "budget_reservation" in description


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
