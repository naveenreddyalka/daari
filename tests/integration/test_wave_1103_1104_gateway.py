"""Hermetic gateway fence for the 2026-11-03 overnight / 11-04 morning wave (#2126).

Pins PATCH ``security.offline_mode``, org-default ``/v1/batches`` completion
webhook URL, ``X-Daari-Tags`` matching ``signal_overrides``, OTel key/team
export on a completed request (spy, not a process-global TracerProvider),
and ``virtual_model_latency_slo_ms`` performance selection. Same convention
as other non-@integration modules under ``tests/integration/``.
"""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest
import yaml
from httpx import ASGITransport, AsyncClient

from daari.auth.virtual_keys import VirtualKeyStore
from daari.gateway.internal import DaariMeta, InternalRequest, InternalResponse
from daari.observability.batch_webhooks import wait_batch_webhooks
from daari.router.router import AppContext
from daari.security.offline_mode import (
    OfflineEgressBlocked,
    assert_offline_url_allowed,
    configure_offline_mode,
    offline_mode_enabled,
)
from daari.server.app import create_app
from tests.conftest import META_HEADERS, MOCK_MODEL_CONTENT, mock_all_ollama_executors

CHAT = {"model": "daari", "messages": [{"role": "user", "content": "hello there"}]}
WEBHOOK_URL = "https://hooks.example/org-batches"


class _CaptureTransport(httpx.BaseTransport):
    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return httpx.Response(200)


def _app(settings):
    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)
    return application


def _fake_chat(content: str = MOCK_MODEL_CONTENT, *, tier: str = "L3"):
    async def fake(request: InternalRequest) -> InternalResponse:
        return InternalResponse(
            content=content,
            model="llama3.2:3b",
            daari_meta=DaariMeta(
                tier=tier,
                executor="ollama",
                provider_id="ollama",
                latency_ms=1,
                cost_usd=0.0042,
            ),
        )

    return fake


def _bind_keys(settings, tmp_path, app) -> VirtualKeyStore:
    settings.server.api_key = "master"
    settings.server.virtual_keys.path = str(tmp_path / "vk.sqlite3")
    settings.server.virtual_keys.enabled = True
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    store = VirtualKeyStore(settings.virtual_keys_path)
    app.state.virtual_key_store = store
    app.state.ctx.virtual_key_store = store
    return store


@pytest.fixture(autouse=True)
def _reset_offline_mode():
    configure_offline_mode(enabled=False, allow_hosts=())
    yield
    configure_offline_mode(enabled=False, allow_hosts=())


@pytest.mark.asyncio
async def test_patch_offline_mode_refuses_off_box(settings, tmp_path, monkeypatch):
    """#2076: PATCH security.offline_mode arms air-gap; GET and egress agree."""
    settings.observability.config_editor = True
    assert settings.security.offline_mode is False
    monkeypatch.setenv("HOME", str(tmp_path))
    daari_dir = tmp_path / ".daari"
    daari_dir.mkdir()
    (daari_dir / "config.yaml").write_text(
        yaml.safe_dump({"security": {"offline_mode": False, "offline_allow_hosts": []}}),
        encoding="utf-8",
    )
    app = _app(settings)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        patched = await client.patch(
            "/v1/daari/config",
            json={"security": {"offline_mode": True}},
        )
        assert patched.status_code == 200, patched.text
        got = await client.get("/v1/daari/config")
        assert got.status_code == 200
        assert got.json()["security"]["offline_mode"] is True

    assert settings.security.offline_mode is True
    assert offline_mode_enabled() is True
    with pytest.raises(OfflineEgressBlocked, match="offline_mode"):
        assert_offline_url_allowed(
            "https://api.openai.com/v1",
            resolver=lambda _h: ["93.184.216.34"],
        )


@pytest.mark.asyncio
async def test_org_default_batches_webhook_when_callback_omitted(settings, monkeypatch):
    """#2069 follow-through: POST /v1/batches without callback_url uses org default."""
    settings.alerts.batches_completion_webhook_url = WEBHOOK_URL
    settings.alerts.batches_completion_webhook_secret = "whsec_org"
    app = _app(settings)

    async def fake_execute(request: InternalRequest) -> InternalResponse:
        last = request.messages[-1].content if request.messages else ""
        return InternalResponse(
            content=f"batch-ok:{last}",
            model="llama3.2:3b",
            daari_meta=DaariMeta(tier="L3", executor="ollama", latency_ms=1),
        )

    mock_all_ollama_executors(monkeypatch, app.state.ctx.router, fake_execute)

    capture = _CaptureTransport()
    from daari.gateway import batches as batches_mod

    original = batches_mod.schedule_batch_completion_webhook

    def wrapped(**kwargs):
        kwargs["transport"] = capture
        return original(**kwargs)

    monkeypatch.setattr(batches_mod, "schedule_batch_completion_webhook", wrapped)

    payload = {
        "endpoint": "/v1/chat/completions",
        "completion_window": "24h",
        "requests": [
            {
                "custom_id": "r1",
                "method": "POST",
                "url": "/v1/chat/completions",
                "body": {
                    "model": "llama3.2:3b",
                    "messages": [{"role": "user", "content": "one"}],
                },
            }
        ],
    }
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        created = await client.post("/v1/batches", json=payload)
        assert created.status_code == 200, created.text
        batch_id = created.json()["id"]
        final = None
        for _ in range(80):
            retrieved = await client.get(f"/v1/batches/{batch_id}")
            assert retrieved.status_code == 200
            final = retrieved.json()
            if final["status"] in {"completed", "failed", "cancelled"}:
                break
            await asyncio.sleep(0.02)
        assert final is not None
        assert final["status"] == "completed"
        wait_batch_webhooks()

    assert len(capture.requests) == 1
    req = capture.requests[0]
    assert str(req.url) == WEBHOOK_URL
    body = json.loads(req.content)
    assert body["id"] == batch_id
    assert body["status"] == "completed"


@pytest.mark.asyncio
async def test_request_tags_match_signal_overrides(settings, monkeypatch):
    """#2078: X-Daari-Tags matches a signal_overrides tag rule at the gateway."""
    from daari.config.settings import SignalOverrideRule

    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    settings.routing.signal_overrides = [
        SignalOverrideRule(
            id="eval-doc",
            match={"tags": ["eval"]},
            category="doc_qa",
            max_tier="L3",
        )
    ]
    app = _app(settings)
    mock_all_ollama_executors(monkeypatch, app.state.ctx.router, _fake_chat())

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        tagged = await client.post(
            "/v1/chat/completions",
            json=CHAT,
            headers={**META_HEADERS, "X-Daari-Tags": "eval"},
        )
        untagged = await client.post(
            "/v1/chat/completions",
            json=CHAT,
            headers=META_HEADERS,
        )

    assert tagged.status_code == 200, tagged.text
    meta = tagged.json()["daari_meta"]
    assert meta.get("task_type") == "doc_qa"
    assert "eval" in (meta.get("signals") or {}).get("tags", [])
    snap = app.state.ctx.metrics.snapshot(include_histograms=True)
    so = snap.get("signal_override", {}) or {}
    assert so.get("eval-doc:global", 0) >= 1 or so.get("eval-doc", 0) >= 1

    assert untagged.status_code == 200, untagged.text
    assert untagged.json()["daari_meta"].get("task_type") != "doc_qa"


@pytest.mark.asyncio
async def test_completed_request_exports_otel_key_team_and_cost(
    settings, tmp_path, monkeypatch
):
    """#2085: completed chat with OTel enabled exports key/team (and cost) attrs.

    Spies on ``export_trace`` so this module does not install a process-global
    TracerProvider (that polluted sibling OTel unit tests).
    """
    settings.observability.otel = True
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    app = _app(settings)
    store = _bind_keys(settings, tmp_path, app)
    created = store.create("chargeback")
    mock_all_ollama_executors(monkeypatch, app.state.ctx.router, _fake_chat())
    app.state.ctx.router.otel_enabled = True

    captured: list[dict] = []
    from daari.observability import otel as otel_mod

    original = otel_mod.export_trace

    def spy(trace, **kwargs):
        captured.append({"trace": trace, **kwargs})
        return original(trace, **kwargs)

    monkeypatch.setattr("daari.router.router.export_trace", spy, raising=False)
    monkeypatch.setattr(otel_mod, "export_trace", spy)

    headers = {
        "Authorization": f"Bearer {created.plaintext}",
        "X-Daari-No-Cache": "true",
    }
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post("/v1/chat/completions", json=CHAT, headers=headers)

    assert response.status_code == 200, response.text
    assert captured, "expected export_trace on a completed OTel request"
    call = captured[-1]
    request = call.get("request")
    exported = call.get("response")
    assert request is not None
    assert getattr(request.meta, "key_id", None) == created.key.key_id
    assert exported is not None
    assert getattr(exported.daari_meta, "cost_usd", None) == pytest.approx(0.0042)


@pytest.mark.asyncio
async def test_virtual_model_latency_slo_prefers_within_slo(settings, monkeypatch):
    """#2086: gateway performance selection ranks within-SLO ahead of over-SLO.

    Layer: full gateway ``POST /v1/chat/completions`` with a seeded in-process
    EWMA tracker (same ranking as ``order_virtual_candidates``).
    """
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    settings.routing.virtual_models = {"chat-slo": ["L4", "L3"]}
    settings.routing.virtual_model_selection = "performance"
    settings.routing.virtual_model_latency_slo_ms = {"chat-slo": 1000.0}
    app = _app(settings)
    tracker = app.state.ctx.router.virtual_model_perf
    # L4: always succeeds, far over SLO, lower error. Without SLO it would win.
    for _ in range(10):
        tracker.observe_success("chat-slo", "L4", latency_ms=9000.0)
    # L3: within SLO, one error → higher error_rate.
    for _ in range(3):
        tracker.observe_success("chat-slo", "L3", latency_ms=400.0)
    tracker.observe_error("chat-slo", "L3")

    async def fake_l3(request: InternalRequest) -> InternalResponse:
        return InternalResponse(
            content=MOCK_MODEL_CONTENT,
            model=settings.models.l3,
            daari_meta=DaariMeta(tier="L3", executor="ollama", provider_id="ollama"),
        )

    async def fake_l4(request: InternalRequest) -> InternalResponse:
        return InternalResponse(
            content=MOCK_MODEL_CONTENT,
            model=getattr(settings.models, "l4", "llama3.1:8b"),
            daari_meta=DaariMeta(tier="L4", executor="ollama", provider_id="ollama"),
        )

    monkeypatch.setattr(app.state.ctx.router.ollama_l3, "execute", fake_l3)
    monkeypatch.setattr(app.state.ctx.router.ollama_l4, "execute", fake_l4)
    if getattr(app.state.ctx.router, "ollama", None) is not None:
        monkeypatch.setattr(app.state.ctx.router.ollama, "execute", fake_l3)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/v1/chat/completions",
            json={
                "model": "chat-slo",
                "messages": [{"role": "user", "content": "rank please"}],
            },
            headers=META_HEADERS,
        )

    assert response.status_code == 200, response.text
    meta = response.json()["daari_meta"]
    assert meta["tier"] == "L3"
    assert meta.get("virtual_model") == "chat-slo"
    assert meta.get("virtual_candidate") == "L3"
