"""Stats / Prometheus counters for zdr_retention_required refusals (#2441)."""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient

from daari.config.settings import Settings
from daari.gateway.internal import DaariMeta, InternalRequest, InternalResponse
from daari.observability.metrics import Metrics
from daari.observability.prometheus import render_prometheus
from daari.router.router import AppContext
from daari.server.app import create_app

CHAT = {
    "model": "claude-fable-5-2",
    "messages": [{"role": "user", "content": "hi"}],
    "provider": {"zdr": True},
}

ANTHROPIC = {
    "model": "claude-fable-5-2",
    "max_tokens": 16,
    "messages": [{"role": "user", "content": "hi"}],
    "provider": {"zdr": True},
}


def test_prometheus_renders_zdr_retention_required_kind() -> None:
    metrics = Metrics()
    metrics.record_reject("zdr_retention_required")
    text = render_prometheus(metrics)
    assert "# TYPE daari_rejects_total counter" in text
    assert 'daari_rejects_total{kind="zdr_retention_required"} 1' in text


def _mock_execute(app) -> None:
    async def fake(request: InternalRequest) -> InternalResponse:
        return InternalResponse(
            content="ok",
            model=request.model or "llama3.2:3b",
            daari_meta=DaariMeta(tier="L3", executor="ollama", latency_ms=1),
        )

    app.state.ctx.router.route = fake
    app.state.ctx.router.ollama.execute = fake


def _frontier_zdr_settings(tmp_path, *, authorized: list[str] | None = None) -> Settings:
    settings = Settings.model_validate(
        {
            "server": {"host": "127.0.0.1", "port": 11435, "api_key": "master"},
            "models": {
                "l3": "llama3.2:3b",
                "retention_authorized": list(authorized or []),
            },
            "cache": {
                "l0": {"enabled": False, "path": str(tmp_path / "l0")},
                "l1": {"enabled": False, "path": str(tmp_path / "l1")},
            },
            "observability": {"prometheus": True},
            "frontier": {
                "enabled": True,
                "provider": "anthropic",
                "model": "claude-opus-5-5",
                "providers": [
                    {
                        "id": "anthropic",
                        "base_url": "https://api.anthropic.com",
                        "model": "claude-opus-5-5",
                        "zdr": True,
                    }
                ],
            },
        }
    )
    return settings


def _app(settings: Settings):
    app = create_app(settings)
    app.state.ctx = AppContext.from_settings(settings)
    _mock_execute(app)
    return app


@pytest.mark.asyncio
async def test_chat_zdr_fable_bumps_reject_counter(tmp_path) -> None:
    settings = _frontier_zdr_settings(tmp_path)
    app = _app(settings)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        denied = await client.post(
            "/v1/chat/completions",
            json=CHAT,
            headers={"Authorization": "Bearer master", "X-Daari-No-Cache": "true"},
        )
        assert denied.status_code == 400
        metrics = await client.get("/metrics", headers={"Authorization": "Bearer master"})
        stats = await client.get(
            "/v1/daari/stats", headers={"Authorization": "Bearer master"}
        )
    assert metrics.status_code == 200
    assert 'daari_rejects_total{kind="zdr_retention_required"} 1' in metrics.text
    assert app.state.ctx.metrics.rejects.get("zdr_retention_required") == 1
    assert stats.status_code == 200
    assert stats.json().get("rejects", {}).get("zdr_retention_required") == 1


@pytest.mark.asyncio
async def test_messages_zdr_fable_bumps_reject_counter(tmp_path) -> None:
    settings = _frontier_zdr_settings(tmp_path)
    app = _app(settings)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        denied = await client.post(
            "/v1/messages",
            json=ANTHROPIC,
            headers={
                "Authorization": "Bearer master",
                "anthropic-version": "2023-06-01",
                "X-Daari-No-Cache": "true",
            },
        )
        assert denied.status_code == 400
        metrics = await client.get("/metrics", headers={"Authorization": "Bearer master"})
    assert 'daari_rejects_total{kind="zdr_retention_required"} 1' in metrics.text
    assert app.state.ctx.metrics.rejects.get("zdr_retention_required") == 1


@pytest.mark.asyncio
async def test_authorized_override_does_not_bump(tmp_path) -> None:
    settings = _frontier_zdr_settings(tmp_path, authorized=["claude-fable-5-2"])
    app = _app(settings)
    before = dict(app.state.ctx.metrics.rejects)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        ok = await client.post(
            "/v1/chat/completions",
            json=CHAT,
            headers={"Authorization": "Bearer master", "X-Daari-No-Cache": "true"},
        )
        assert ok.status_code == 200
        metrics = await client.get("/metrics", headers={"Authorization": "Bearer master"})
    assert 'daari_rejects_total{kind="zdr_retention_required"}' not in metrics.text
    assert app.state.ctx.metrics.rejects.get("zdr_retention_required") is None
    assert app.state.ctx.metrics.rejects == before


@pytest.mark.asyncio
async def test_zdr_ok_non_retention_model_does_not_bump(tmp_path) -> None:
    settings = _frontier_zdr_settings(tmp_path)
    app = _app(settings)
    payload = {
        "model": "claude-opus-5-5",
        "messages": [{"role": "user", "content": "hi"}],
        "provider": {"zdr": True},
    }
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        ok = await client.post(
            "/v1/chat/completions",
            json=payload,
            headers={"Authorization": "Bearer master", "X-Daari-No-Cache": "true"},
        )
        assert ok.status_code == 200
        metrics = await client.get("/metrics", headers={"Authorization": "Bearer master"})
    assert 'daari_rejects_total{kind="zdr_retention_required"}' not in metrics.text
    assert app.state.ctx.metrics.rejects.get("zdr_retention_required") is None


def test_metrics_prometheus_docs_name_zdr_retention_kind() -> None:
    from pathlib import Path

    text = (
        Path(__file__).resolve().parents[2]
        / "docs/developer/guides/observability/metrics-prometheus.md"
    ).read_text(encoding="utf-8")
    assert "zdr_retention_required" in text
