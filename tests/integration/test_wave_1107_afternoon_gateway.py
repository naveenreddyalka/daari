"""Hermetic gateway fence for the 2026-11-07 afternoon wave (#2173).

Pins performance-mode virtual-model latency-SLO demotion counters on
``/metrics`` and ``/v1/daari/stats``, and opt-in ``daari.request.tags``
on the root GenAI span. Same convention as other non-@integration
modules under ``tests/integration/``.
"""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient

from daari.gateway.internal import DaariMeta, InternalRequest, InternalResponse
from daari.router.router import AppContext
from daari.server.app import create_app
from tests.conftest import META_HEADERS, MOCK_MODEL_CONTENT, mock_all_ollama_executors

CHAT = {"model": "daari", "messages": [{"role": "user", "content": "hi"}]}


def _app(settings):
    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)
    return application


def _fake_local(content: str = MOCK_MODEL_CONTENT, *, tier: str = "L3"):
    async def fake(request: InternalRequest) -> InternalResponse:
        return InternalResponse(
            content=content,
            model=request.model or "llama3.2:3b",
            daari_meta=DaariMeta(tier=tier, executor="ollama", provider_id="ollama", latency_ms=1),
        )

    return fake


def _isolate_tracer(monkeypatch):
    pytest.importorskip("opentelemetry.sdk")
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import (
        InMemorySpanExporter,
    )

    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))

    def get_tracer(name: str, *args, **kwargs):
        return provider.get_tracer(name)

    monkeypatch.setattr("opentelemetry.trace.get_tracer", get_tracer)
    return exporter


@pytest.mark.asyncio
async def test_slo_demotion_increments_metrics_and_stats(settings, monkeypatch):
    """#2123: over-SLO peer loses rank and the demotion counter is visible."""
    settings.server.api_key = "master"
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    settings.observability.prometheus = True
    settings.routing.virtual_models = {"chat-slo": ["L4", "L3"]}
    settings.routing.virtual_model_selection = "performance"
    settings.routing.virtual_model_latency_slo_ms = {"chat-slo": 1000.0}
    app = _app(settings)
    tracker = app.state.ctx.router.virtual_model_perf
    for _ in range(10):
        tracker.observe_success("chat-slo", "L4", latency_ms=9000.0)
    for _ in range(3):
        tracker.observe_success("chat-slo", "L3", latency_ms=400.0)
    tracker.observe_error("chat-slo", "L3")

    monkeypatch.setattr(app.state.ctx.router.ollama_l3, "execute", _fake_local(tier="L3"))
    monkeypatch.setattr(app.state.ctx.router.ollama_l4, "execute", _fake_local(tier="L4"))
    if getattr(app.state.ctx.router, "ollama", None) is not None:
        monkeypatch.setattr(app.state.ctx.router.ollama, "execute", _fake_local(tier="L3"))

    master = {"Authorization": "Bearer master"}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/v1/chat/completions",
            json={
                "model": "chat-slo",
                "messages": [{"role": "user", "content": "rank please"}],
            },
            headers={**META_HEADERS, **master, "X-Daari-No-Cache": "true"},
        )
        metrics = await client.get("/metrics", headers=master)
        stats = await client.get("/v1/daari/stats", headers=master)

    assert response.status_code == 200, response.text
    meta = response.json()["daari_meta"]
    assert meta.get("virtual_candidate") == "L3"
    assert 'daari_virtual_model_slo_demotion_total{outcome="demoted"} 1' in metrics.text
    assert (stats.json().get("virtual_model_slo_demotion") or {}).get("demoted") == 1


@pytest.mark.asyncio
async def test_otel_request_tags_opt_in_on_root_span(settings, monkeypatch):
    """#2124: tagged request copies daari.request.tags only when the flag is on."""
    exporter = _isolate_tracer(monkeypatch)
    settings.observability.otel = True
    settings.observability.otel_include_request_tags = True
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    app = _app(settings)
    app.state.ctx.router.otel_enabled = True
    app.state.ctx.router.otel_include_request_tags = True
    mock_all_ollama_executors(monkeypatch, app.state.ctx.router, _fake_local())

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        tagged = await client.post(
            "/v1/chat/completions",
            json=CHAT,
            headers={
                **META_HEADERS,
                "X-Daari-Tags": "eval,canary",
                "X-Daari-No-Cache": "true",
            },
        )

    assert tagged.status_code == 200, tagged.text
    roots = [span for span in exporter.get_finished_spans() if span.parent is None]
    assert roots, "expected a root GenAI span"
    attrs = dict(roots[-1].attributes or {})
    assert list(attrs["daari.request.tags"]) == ["canary", "eval"]

    exporter.clear()
    settings.observability.otel_include_request_tags = False
    app_off = _app(settings)
    app_off.state.ctx.router.otel_enabled = True
    app_off.state.ctx.router.otel_include_request_tags = False
    mock_all_ollama_executors(monkeypatch, app_off.state.ctx.router, _fake_local())

    async with AsyncClient(transport=ASGITransport(app=app_off), base_url="http://test") as client:
        untagged_flag = await client.post(
            "/v1/chat/completions",
            json={"model": "daari", "messages": [{"role": "user", "content": "flag off"}]},
            headers={
                **META_HEADERS,
                "X-Daari-Tags": "eval,canary",
                "X-Daari-No-Cache": "true",
            },
        )

    assert untagged_flag.status_code == 200, untagged_flag.text
    roots_off = [span for span in exporter.get_finished_spans() if span.parent is None]
    assert roots_off, "expected a root GenAI span with the flag off"
    assert "daari.request.tags" not in dict(roots_off[-1].attributes or {})
