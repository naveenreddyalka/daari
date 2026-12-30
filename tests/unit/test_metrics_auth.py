"""Admin-gate main-port GET /metrics and dedicated scrape token (#2805)."""

from __future__ import annotations

from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient

from daari.auth.virtual_keys import VirtualKeyStore
from daari.config.settings import ObservabilitySettings
from daari.enterprise.postgres_audit import audit_log_from_settings
from daari.observability.metrics_listen import start_metrics_listener
from daari.router.router import AppContext
from daari.server.app import create_app
from daari.setup.doctor import run_doctor

REPO_ROOT = Path(__file__).resolve().parents[2]
METRICS_DOC = REPO_ROOT / "docs/developer/guides/observability/metrics-prometheus.md"
HELM_DOC = REPO_ROOT / "docs/developer/guides/operations/capacity-helm.md"


def _app_with_vk(settings, tmp_path, *, master: str = "master"):
    settings.server.api_key = master
    settings.server.virtual_keys.path = str(tmp_path / "vk.sqlite3")
    settings.observability.prometheus = True
    store = VirtualKeyStore(settings.virtual_keys_path)
    created = store.create("tenant", client_id="tenant")
    app = create_app(settings)
    app.state.ctx = AppContext.from_settings(settings)
    app.state.virtual_key_store = store
    app.state.ctx.virtual_key_store = store
    return app, created


@pytest.mark.asyncio
async def test_metrics_open_without_master_or_vk(settings):
    settings.server.api_key = ""
    settings.observability.prometheus = True
    app = create_app(settings)
    app.state.ctx = AppContext.from_settings(settings)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/metrics")
    assert response.status_code == 200
    assert "daari_requests_total" in response.text


@pytest.mark.asyncio
async def test_virtual_key_cannot_scrape_main_port_metrics(settings, tmp_path):
    app, created = _app_with_vk(settings, tmp_path)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        denied = await client.get(
            "/metrics",
            headers={"Authorization": f"Bearer {created.plaintext}"},
        )
        master = await client.get(
            "/metrics",
            headers={"Authorization": "Bearer master"},
        )
    assert denied.status_code == 403
    assert master.status_code == 200
    assert "daari_requests_total" in master.text


@pytest.mark.asyncio
async def test_refused_tenant_scrape_is_audited(settings, tmp_path):
    app, created = _app_with_vk(settings, tmp_path)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        denied = await client.get(
            "/metrics",
            headers={"Authorization": f"Bearer {created.plaintext}"},
        )
        master_metrics = await client.get(
            "/metrics",
            headers={"Authorization": "Bearer master"},
        )
    assert denied.status_code == 403
    audit = audit_log_from_settings(settings)
    actions = {row["action"] for row in audit.list(limit=50)}
    assert "auth.metrics_forbidden" in actions
    assert master_metrics.status_code == 200
    assert 'daari_rejects_total{kind="metrics_forbidden"}' in master_metrics.text


@pytest.mark.asyncio
async def test_metrics_token_scrapes_metrics_only(settings, tmp_path):
    settings.observability.metrics_token = "scrape-sekret"
    app, created = _app_with_vk(settings, tmp_path)
    transport = ASGITransport(app=app)
    scrape = {"Authorization": "Bearer scrape-sekret"}
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        ok = await client.get("/metrics", headers=scrape)
        other = await client.get("/v1/models", headers=scrape)
        vk = await client.get(
            "/metrics",
            headers={"Authorization": f"Bearer {created.plaintext}"},
        )
        master = await client.get(
            "/metrics",
            headers={"Authorization": "Bearer master"},
        )
    assert ok.status_code == 200
    assert "daari_requests_total" in ok.text
    assert other.status_code == 401
    assert vk.status_code == 403
    assert master.status_code == 200


@pytest.mark.asyncio
async def test_metrics_token_resolves_secret_ref(settings, tmp_path):
    secret_file = tmp_path / "metrics.env"
    secret_file.write_text("METRICS_TOKEN=from-secret-ref\n", encoding="utf-8")
    settings.server.api_key = "master"
    settings.observability.prometheus = True
    settings.observability.metrics_token = (
        f"secret://env-file/{secret_file}#METRICS_TOKEN"
    )
    app = create_app(settings)
    app.state.ctx = AppContext.from_settings(settings)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        ok = await client.get(
            "/metrics",
            headers={"Authorization": "Bearer from-secret-ref"},
        )
        denied = await client.get(
            "/metrics",
            headers={"Authorization": f"Bearer secret://env-file/{secret_file}#METRICS_TOKEN"},
        )
    assert ok.status_code == 200
    assert denied.status_code == 401


@pytest.mark.asyncio
async def test_metrics_port_listener_stays_auth_free(settings):
    settings.server.api_key = "sekret"
    settings.observability.prometheus = True
    settings.observability.metrics_token = "scrape-sekret"
    settings.observability.metrics_port = 0
    app = create_app(settings)
    app.state.ctx = AppContext.from_settings(settings)
    bound, stop = await start_metrics_listener(app, host="127.0.0.1", port=0)
    try:
        async with AsyncClient() as http:
            open_scrape = await http.get(f"http://127.0.0.1:{bound}/metrics")
        assert open_scrape.status_code == 200
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            denied = await client.get("/metrics")
            token_ok = await client.get(
                "/metrics",
                headers={"Authorization": "Bearer scrape-sekret"},
            )
        assert denied.status_code == 401
        assert token_ok.status_code == 200
    finally:
        await stop()


def test_observability_metrics_token_defaults_empty():
    assert ObservabilitySettings().metrics_token == ""


def test_doctor_tips_scrape_token_when_tenant_metrics_and_virtual_keys(settings, tmp_path):
    settings.server.virtual_keys.path = str(tmp_path / "vk.sqlite3")
    store = VirtualKeyStore(settings.virtual_keys_path)
    store.create("tenant")
    settings.observability.key_metrics = True
    settings.observability.metrics_token = ""
    rows = run_doctor(settings)
    tip = next((row for row in rows if row.name == "metrics_scrape"), None)
    assert tip is not None
    assert tip.ok is True
    assert tip.optional is True
    assert "metrics_token" in tip.detail

    settings.observability.metrics_token = "already-set"
    quiet = run_doctor(settings)
    assert not any(row.name == "metrics_scrape" for row in quiet)

    settings.observability.metrics_token = ""
    settings.observability.key_metrics = False
    settings.observability.team_metrics = False
    off = run_doctor(settings)
    assert not any(row.name == "metrics_scrape" for row in off)


def test_metrics_docs_describe_who_can_scrape_and_token():
    metrics = METRICS_DOC.read_text(encoding="utf-8")
    helm = HELM_DOC.read_text(encoding="utf-8")
    assert "metrics_token" in metrics
    assert "virtual key" in metrics.lower() or "virtual-key" in metrics.lower()
    assert "master" in metrics.lower()
    assert "metrics_token" in helm
    assert "bearerTokenSecret" in helm
