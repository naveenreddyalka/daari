"""Hermetic gateway fence for the 2026-10-30/31 overnight wave (#2054).

Pins virtual-model ordered failover, live PATCH of routing.signal_overrides
steering a chat request, spend report ``bucket=hour`` keys, and PATCH of
observability.team_metrics flipping Prometheus ``team=`` labels. Does not
duplicate #2041 (mid-stream continue, agent deny, pricing alias, static
team_metrics). Same convention as other non-@integration modules under
``tests/integration/``.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from httpx import ASGITransport, AsyncClient

from daari.auth.virtual_keys import VirtualKeyStore
from daari.gateway.internal import DaariMeta, InternalRequest, InternalResponse
from daari.observability.metrics import sync_team_metrics_allowlist
from daari.observability.spend import SpendLedger
from daari.router.local_pool import BackendUnavailable
from daari.router.router import AppContext
from daari.server.app import create_app
from tests.conftest import META_HEADERS

SINCE = "2026-01-01T00:00:00+00:00"


def _app(settings):
    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)
    return application


@pytest.mark.asyncio
async def test_virtual_model_failover_candidate1_to_candidate2(settings, monkeypatch):
    """#2023/#2047: chat to a virtual model fails over candidate 1 → 2."""
    settings.routing.virtual_models = {"chat-default": ["L3", "L4"]}
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    app = _app(settings)

    async def ok_l4(request: InternalRequest) -> InternalResponse:
        return InternalResponse(
            content="from-l4-enough-length-for-confidence",
            model=settings.models.l4,
            daari_meta=DaariMeta(tier="L4", executor="ollama", provider_id="ollama"),
        )

    monkeypatch.setattr(app.state.ctx.router.ollama_l4, "execute", ok_l4)
    original_run = app.state.ctx.router._run_model_tier

    async def run_with_fail(tier: str, request: InternalRequest):
        if tier == "L3":
            raise BackendUnavailable("L3", "circuit open")
        return await original_run(tier, request)

    monkeypatch.setattr(app.state.ctx.router, "_run_model_tier", run_with_fail)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/v1/chat/completions",
            json={
                "model": "chat-default",
                "messages": [{"role": "user", "content": "failover please"}],
            },
            headers=META_HEADERS,
        )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["daari_meta"]["tier"] == "L4"
    assert body["daari_meta"]["virtual_model"] == "chat-default"
    assert body["daari_meta"]["virtual_candidate"] == "L4"
    assert app.state.ctx.metrics.virtual_model_failover == 1


@pytest.mark.asyncio
async def test_patch_signal_overrides_steers_chat_request(
    settings, tmp_path, monkeypatch
):
    """#1996/#2044: PATCH routing.signal_overrides then a matching chat is steered."""
    settings.observability.config_editor = True
    settings.server.api_key = "master"
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    settings.routing.signal_overrides = []
    monkeypatch.setenv("HOME", str(tmp_path))
    daari_dir = tmp_path / ".daari"
    daari_dir.mkdir()
    (daari_dir / "config.yaml").write_text(
        yaml.safe_dump({"routing": {"signal_overrides": []}}),
        encoding="utf-8",
    )

    app = _app(settings)

    async def fake_execute(request: InternalRequest) -> InternalResponse:
        return InternalResponse(
            content="A confident answer with plenty of length to avoid escalation.",
            model=settings.models.l3,
            daari_meta=DaariMeta(
                tier="L3", executor="ollama", provider_id="ollama", latency_ms=1
            ),
        )

    for attr in ("ollama", "ollama_l3", "ollama_l4", "ollama_l5"):
        executor = getattr(app.state.ctx.router, attr, None)
        if executor is not None:
            monkeypatch.setattr(executor, "execute", fake_execute)

    rule = {
        "id": "img-doc",
        "match": {"has_images": True},
        "category": "doc_qa",
        "max_tier": "L3",
    }
    headers = {"Authorization": "Bearer master"}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        patched = await client.patch(
            "/v1/daari/config",
            headers=headers,
            json={"routing": {"signal_overrides": [rule]}, "persist": True},
        )
        assert patched.status_code == 200, patched.text
        assert app.state.ctx.router.signal_overrides[0].id == "img-doc"

        chat = await client.post(
            "/v1/chat/completions",
            json={
                "model": "daari",
                "messages": [
                    {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": "describe this"},
                            {
                                "type": "image_url",
                                "image_url": {
                                    "url": "data:image/png;base64,AAAA",
                                },
                            },
                        ],
                    }
                ],
            },
            headers={**META_HEADERS, **headers},
        )
    assert chat.status_code == 200, chat.text
    meta = chat.json()["daari_meta"]
    assert meta.get("task_type") == "doc_qa"
    assert meta.get("signals", {}).get("has_images") is True
    snap = app.state.ctx.metrics.snapshot(include_histograms=True)
    so = snap.get("signal_override", {}) or {}
    assert so.get("img-doc:global", 0) >= 1 or so.get("img-doc", 0) >= 1


@pytest.mark.asyncio
async def test_spend_report_bucket_hour_yyyy_mm_dd_thh(settings, tmp_path):
    """#2030/#2048: GET spend/report bucket=hour returns YYYY-MM-DDTHH keys."""
    settings.usage.spend.enabled = True
    settings.usage.spend.path = str(tmp_path / "spend.sqlite3")
    settings.server.api_key = "master"
    settings.enterprise.sso.enabled = False
    settings.enterprise.audit_path = str(tmp_path / "audit.sqlite3")
    settings.usage.path = str(tmp_path / "usage.sqlite3")

    ledger = SpendLedger(Path(settings.usage.spend.path), enabled=True)

    def _seed(**overrides):
        payload = {
            "ts": "2026-06-15T14:05:00+00:00",
            "request_id": "req-a",
            "key_id": "key-1",
            "team_id": "team-x",
            "client_id": "client-a",
            "user_id": "alice",
            "model": "claude-haiku-4-5",
            "provider": "",
            "tier": "L6",
            "input_tokens": 100,
            "output_tokens": 20,
            "cost_usd": 0.10,
            "cost_avoided_usd": 0.0,
            "cache_hit": False,
            "usage_speed": "standard",
            "service_tier": "default",
        }
        payload.update(overrides)
        ledger.record(**payload)

    _seed(request_id="h1", ts="2026-06-15T14:05:00+00:00", cost_usd=0.10)
    _seed(request_id="h2", ts="2026-06-15T14:55:00+00:00", cost_usd=0.05)
    _seed(request_id="h3", ts="2026-06-15T15:01:00+00:00", cost_usd=0.20)

    app = _app(settings)
    app.state.ctx.router.spend_ledger = ledger
    headers = {"Authorization": "Bearer master"}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.get(
            "/v1/daari/spend/report",
            params={"since": SINCE, "group_by": "model", "bucket": "hour"},
            headers=headers,
        )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["bucket"] == "hour"
    by_bucket = {row["bucket"]: row for row in body["rows"]}
    assert set(by_bucket) == {"2026-06-15T14", "2026-06-15T15"}
    for key in by_bucket:
        assert len(key) == 13  # YYYY-MM-DDTHH
        assert key[10] == "T"
    assert by_bucket["2026-06-15T14"]["requests"] == 2
    assert abs(by_bucket["2026-06-15T14"]["cost_usd"] - 0.15) < 1e-9
    assert by_bucket["2026-06-15T15"]["requests"] == 1


@pytest.mark.asyncio
async def test_patch_team_metrics_flips_prometheus_team_label(
    settings, tmp_path, monkeypatch
):
    """#2021/#2046: PATCH observability.team_metrics flips team= on /metrics."""
    settings.observability.config_editor = True
    settings.observability.prometheus = True
    settings.observability.team_metrics = False
    settings.server.api_key = "master"
    settings.server.virtual_keys.path = str(tmp_path / "vk.sqlite3")
    settings.usage.spend.enabled = True
    settings.usage.spend.path = str(tmp_path / "spend.sqlite3")
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    monkeypatch.setenv("HOME", str(tmp_path))
    daari_dir = tmp_path / ".daari"
    daari_dir.mkdir()
    (daari_dir / "config.yaml").write_text(
        yaml.safe_dump({"observability": {"team_metrics": False}}),
        encoding="utf-8",
    )

    store = VirtualKeyStore(settings.virtual_keys_path)
    team = store.create_team("acme")
    key = store.create("alice", client_id="alice", team="acme")
    app = _app(settings)
    app.state.virtual_key_store = store
    app.state.ctx.virtual_key_store = store
    sync_team_metrics_allowlist(app.state.ctx.metrics, store)

    async def fake_stream(_request: InternalRequest):
        yield {
            "message": {"content": "ok from fence enough length here"},
            "done": False,
        }
        yield {"message": {"content": ""}, "done": True}

    for attr in ("ollama", "ollama_l3", "ollama_l4", "ollama_l5"):
        executor = getattr(app.state.ctx.router, attr, None)
        if executor is not None:
            monkeypatch.setattr(executor, "stream", fake_stream)

    master = {"Authorization": "Bearer master"}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        off_scrape = await client.get("/metrics", headers=master)
        assert off_scrape.status_code == 200
        assert 'team="' not in off_scrape.text

        on = await client.patch(
            "/v1/daari/config",
            headers=master,
            json={"observability": {"team_metrics": True}, "persist": True},
        )
        assert on.status_code == 200, on.text
        assert settings.observability.team_metrics is True

        chat = await client.post(
            "/v1/chat/completions",
            json={
                "model": "llama3.2:3b",
                "stream": True,
                "messages": [{"role": "user", "content": "team fence patch"}],
            },
            headers={
                "Authorization": f"Bearer {key.plaintext}",
                "X-Daari-No-Cache": "true",
            },
        )
        assert chat.status_code == 200, chat.text

        on_scrape = await client.get("/metrics", headers=master)
        assert on_scrape.status_code == 200
        assert f'daari_requests_total{{tier="L3",team="{team.team_id}"}}' in on_scrape.text
        assert 'daari_requests_total{tier="L3"} ' not in on_scrape.text

        off = await client.patch(
            "/v1/daari/config",
            headers=master,
            json={"observability": {"team_metrics": False}},
        )
        assert off.status_code == 200
        assert settings.observability.team_metrics is False
        restored = await client.get("/metrics", headers=master)
        assert restored.status_code == 200
        assert 'team="' not in restored.text
