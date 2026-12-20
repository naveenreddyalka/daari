"""Hermetic gateway fence for the 2026-11-05/11-06 overnight wave (#2148).

Pins omitted-vs-explicit ``temperature`` on the chat wire and L0 cache keys,
scoped ``rate_limit_rpd`` / ``rate_limit_tpd`` reject kinds versus rpm/tpm,
facade ``/api/show`` context and output-token limits, and the ``batches``
webhook secret family through rotation CLI + doctor. Same convention as
other non-@integration modules under ``tests/integration/``.
"""

from __future__ import annotations

import time
from datetime import datetime

import httpx
import pytest
import yaml
from httpx import ASGITransport, AsyncClient
from typer.testing import CliRunner

from daari.auth.rate_limit import MemoryCounterBackend, RateLimiter
from daari.auth.virtual_keys import VirtualKeyStore
from daari.cli.app import app as cli_app
from daari.config.settings import Settings
from daari.gateway.internal import DaariMeta, InternalRequest, InternalResponse
from daari.router.router import AppContext
from daari.server.app import create_app
from daari.setup.doctor import (
    _check_batches_completion_webhook_secret,
    _check_webhook_secret_previous_stale,
)
from tests.conftest import META_HEADERS, MOCK_MODEL_CONTENT

CHAT = {"model": "daari", "messages": [{"role": "user", "content": "hi"}]}
FROZEN = 1_700_000_030.0


def _app(settings):
    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)
    return application


def _freeze(monkeypatch, clock: dict[str, float]) -> None:
    monkeypatch.setattr(time, "time", lambda: clock["now"])
    monkeypatch.setattr("daari.auth.rate_limit.time.time", lambda: clock["now"])


def _recording_transport(content: str = MOCK_MODEL_CONTENT):
    bodies: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        import json as _json

        if request.content:
            bodies.append(_json.loads(request.content))
        return httpx.Response(200, json={"message": {"content": content}})

    return httpx.MockTransport(handler), bodies


def _patch_async_client_transport(monkeypatch, transport) -> None:
    real = httpx.AsyncClient

    def factory(*args, **kwargs):
        if kwargs.get("transport") is None:
            kwargs["transport"] = transport
        return real(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", factory)


def _app_with_keys(settings, tmp_path, *, limiter: RateLimiter):
    settings.server.api_key = "master"
    settings.server.virtual_keys.path = str(tmp_path / "vk.sqlite3")
    settings.usage.path = str(tmp_path / "usage.sqlite3")
    settings.observability.prometheus = True
    store = VirtualKeyStore(settings.virtual_keys_path)
    app = create_app(settings)
    app.state.ctx = AppContext.from_settings(settings)
    app.state.virtual_key_store = store
    app.state.ctx.virtual_key_store = store
    app.state.rate_limiter = limiter

    async def fake(request: InternalRequest) -> InternalResponse:
        return InternalResponse(
            content="ok enough length here",
            model="llama3.2:3b",
            daari_meta=DaariMeta(tier="L3", executor="ollama", latency_ms=1),
        )

    app.state.ctx.router.ollama.execute = fake
    return app, store


@pytest.mark.asyncio
async def test_omitted_temperature_absent_and_cache_keys_differ(
    settings, monkeypatch
):
    """#2140: omit temperature on the backend; explicit value still forwards; L0 keys differ."""
    settings.cache.l0.enabled = True
    settings.cache.l1.enabled = False
    settings.routing.max_tier_for_chat = "L3"
    transport, bodies = _recording_transport()
    _patch_async_client_transport(monkeypatch, transport)
    app = _app(settings)

    omitted = {
        "model": "daari",
        "messages": [{"role": "user", "content": "temp fence prompt"}],
    }
    explicit = {**omitted, "temperature": 0.55}

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        first = await client.post("/v1/chat/completions", json=omitted, headers=META_HEADERS)
        repeat = await client.post("/v1/chat/completions", json=omitted, headers=META_HEADERS)
        with_temp = await client.post(
            "/v1/chat/completions", json=explicit, headers=META_HEADERS
        )

    assert first.status_code == 200, first.text
    assert repeat.status_code == 200, repeat.text
    assert with_temp.status_code == 200, with_temp.text
    assert first.json()["daari_meta"]["tier"] == "L3"
    assert repeat.json()["daari_meta"]["tier"] == "L0"
    assert with_temp.json()["daari_meta"]["tier"] == "L3"
    assert "temperature" not in bodies[0].get("options", {})
    assert "temperature" not in bodies[0]
    assert bodies[-1].get("options", {}).get("temperature") == 0.55


@pytest.mark.asyncio
async def test_rpd_and_tpd_rejects_use_scoped_kinds_vs_rpm(
    settings, tmp_path, monkeypatch
):
    """#2139: rpd/tpd cliffs emit scoped kinds; rpm stays on rate_limit_rpm."""
    _freeze(monkeypatch, {"now": FROZEN})
    settings.frontier.soft_budget_ratio = 0.0
    master = {"Authorization": "Bearer master"}

    rpm_app, rpm_store = _app_with_keys(
        settings, tmp_path, limiter=RateLimiter(MemoryCounterBackend())
    )
    rpm_key = rpm_store.create("rpm-cap", rpm=1)
    rpm_headers = {
        "Authorization": f"Bearer {rpm_key.plaintext}",
        "X-Daari-No-Cache": "true",
    }
    async with AsyncClient(
        transport=ASGITransport(app=rpm_app), base_url="http://test"
    ) as client:
        assert (
            await client.post("/v1/chat/completions", json=CHAT, headers=rpm_headers)
        ).status_code == 200
        denied = await client.post("/v1/chat/completions", json=CHAT, headers=rpm_headers)
        metrics = await client.get("/metrics", headers=master)
        stats = await client.get("/v1/daari/stats", headers=master)
    assert denied.status_code == 429
    assert 'daari_rejects_total{kind="rate_limit_rpm"} 1' in metrics.text
    assert 'daari_rejects_total{kind="rate_limit_rpd"}' not in metrics.text
    assert 'daari_rejects_total{kind="rate_limit_tpd"}' not in metrics.text
    assert 'daari_rejects_total{kind="rate_limit"}' not in metrics.text
    assert stats.status_code == 200
    assert (stats.json().get("rejects") or {}).get("rate_limit_rpm") == 1

    rpd_path = tmp_path / "rpd"
    rpd_path.mkdir()
    rpd_app, rpd_store = _app_with_keys(
        settings, rpd_path, limiter=RateLimiter(MemoryCounterBackend())
    )
    rpd_key = rpd_store.create("rpd-cap", rpd=1)
    rpd_headers = {
        "Authorization": f"Bearer {rpd_key.plaintext}",
        "X-Daari-No-Cache": "true",
    }
    async with AsyncClient(
        transport=ASGITransport(app=rpd_app), base_url="http://test"
    ) as client:
        assert (
            await client.post("/v1/chat/completions", json=CHAT, headers=rpd_headers)
        ).status_code == 200
        denied = await client.post("/v1/chat/completions", json=CHAT, headers=rpd_headers)
        metrics = await client.get("/metrics", headers=master)
    assert denied.status_code == 429
    assert 'daari_rejects_total{kind="rate_limit_rpd"} 1' in metrics.text
    assert 'daari_rejects_total{kind="rate_limit_rpm"}' not in metrics.text
    assert 'daari_rejects_total{kind="rate_limit_tpm"}' not in metrics.text

    tpd_path = tmp_path / "tpd"
    tpd_path.mkdir()
    tpd_app, tpd_store = _app_with_keys(
        settings, tpd_path, limiter=RateLimiter(MemoryCounterBackend())
    )
    tpd_key = tpd_store.create("tpd-cap", tpd=1)
    tpd_headers = {
        "Authorization": f"Bearer {tpd_key.plaintext}",
        "X-Daari-No-Cache": "true",
    }
    async with AsyncClient(
        transport=ASGITransport(app=tpd_app), base_url="http://test"
    ) as client:
        assert (
            await client.post("/v1/chat/completions", json=CHAT, headers=tpd_headers)
        ).status_code == 200
        denied = await client.post("/v1/chat/completions", json=CHAT, headers=tpd_headers)
        metrics = await client.get("/metrics", headers=master)
    assert denied.status_code == 429
    assert 'daari_rejects_total{kind="rate_limit_tpd"} 1' in metrics.text
    assert 'daari_rejects_total{kind="rate_limit_rpm"}' not in metrics.text
    assert 'daari_rejects_total{kind="rate_limit_tpm"}' not in metrics.text


@pytest.mark.asyncio
async def test_api_show_reports_context_and_output_limits(settings):
    """#2143: /api/show for a routed model includes context and output-token limits."""
    settings.routing.context_windows = {"L3": 8192, "L4": 32768, "L5": 131072}
    settings.models.l3 = "llama3.2:3b"
    settings.frontier.model = "claude-haiku-5-5"
    settings.frontier.providers = []
    settings.routing.virtual_models = {"haiku-proxy": ["claude-haiku-5-5"]}
    app = _app(settings)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        local = await client.post("/api/show", json={"model": "llama3.2:3b"})
        routed = await client.post("/api/show", json={"model": "haiku-proxy"})

    assert local.status_code == 200, local.text
    local_body = local.json()
    assert local_body["model_info"]["daari-router.context_length"] == 8192
    assert local_body["details"]["context_length"] == 8192
    assert "num_ctx" in local_body["parameters"]

    assert routed.status_code == 200, routed.text
    routed_body = routed.json()
    assert routed_body["model_info"]["daari-router.max_output_tokens"] == 128_000
    assert routed_body["max_output_tokens"] == 128_000
    assert "num_predict" in routed_body["parameters"]


def test_batches_family_rotates_and_doctor_reports_healthy(tmp_path, monkeypatch):
    """#2142: batches webhook family round-trips rotation CLI; doctor stays healthy."""
    path = tmp_path / "config.yaml"
    path.write_text(
        "alerts:\n"
        "  batches_completion_webhook_url: https://hooks.example/batches\n"
        "  batches_completion_webhook_secret: old-secret\n",
        encoding="utf-8",
    )
    settings = Settings()
    settings.enterprise.audit_path = str(tmp_path / "audit.sqlite3")
    monkeypatch.setattr("daari.cli.app.get_settings", lambda: settings)
    runner = CliRunner(env={"NO_COLOR": "1", "TERM": "dumb", "COLUMNS": "120"})
    result = runner.invoke(
        cli_app,
        [
            "alerts",
            "rotate-secret",
            "batches",
            "--secret",
            "new-secret",
            "--config",
            str(path),
        ],
    )
    assert result.exit_code == 0, result.output
    loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert loaded["alerts"]["batches_completion_webhook_secret"] == "new-secret"
    assert loaded["alerts"]["batches_completion_webhook_secret_previous"] == "old-secret"
    rotated_at = loaded["alerts"]["batches_completion_webhook_secret_rotated_at"]
    assert rotated_at
    datetime.fromisoformat(rotated_at.replace("Z", "+00:00"))

    doctor_settings = Settings.model_validate(loaded)
    check = _check_batches_completion_webhook_secret(doctor_settings)
    assert check.ok is True
    assert check.name == "batches_completion_webhook_secret"
    stale = _check_webhook_secret_previous_stale(doctor_settings)
    assert stale is None
