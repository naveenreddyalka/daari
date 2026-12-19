"""Hermetic gateway fence for the 2026-11-02/03 overnight wave (#2106).

Pins ``X-Daari-Priority`` admission with the ``allow_request_priority_boost``
gate, signed ``/v1/batches`` completion webhooks (current + previous secret,
no duplicate on re-poll), and the LiteLLM compare version-floor string.
Same convention as other non-@integration modules under
``tests/integration/``.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import httpx
import pytest
from httpx import ASGITransport, AsyncClient

from daari.auth.virtual_keys import VirtualKeyStore
from daari.gateway.internal import DaariMeta, InternalRequest, InternalResponse
from daari.observability.batch_webhooks import wait_batch_webhooks
from daari.observability.budget_alerts import (
    SIGNATURE_HEADER,
    TIMESTAMP_HEADER,
    verify_webhook_signature,
)
from daari.router.router import AppContext
from daari.server.app import create_app
from tests.conftest import mock_all_ollama_executors

CHAT = {"model": "daari", "messages": [{"role": "user", "content": "hi"}]}
ROOT = Path(__file__).resolve().parents[2]
COMPARE_LITELLM = ROOT / "docs/developer/resources/compare-litellm.md"
WEBHOOK_URL = "https://hooks.example/batches"
CURRENT_SECRET = "whsec_current"
PREVIOUS_SECRET = "whsec_previous"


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


def _mock_chat(app) -> None:
    async def fake(request: InternalRequest) -> InternalResponse:
        return InternalResponse(
            content="ok",
            model="llama3.2:3b",
            daari_meta=DaariMeta(tier="L3", executor="ollama", latency_ms=1),
        )

    app.state.ctx.router.ollama.execute = fake


def _spy_acquire(app) -> list[str]:
    limiter = app.state.rate_limiter
    calls: list[str] = []
    original = limiter.acquire

    async def wrapped(*, priority: str = "normal", **kwargs):
        calls.append(priority)
        return await original(priority=priority, **kwargs)

    limiter.acquire = wrapped  # type: ignore[method-assign]
    return calls


def _bind_keys(settings, tmp_path, app) -> VirtualKeyStore:
    settings.server.api_key = "master"
    settings.server.virtual_keys.path = str(tmp_path / "vk.sqlite3")
    settings.server.virtual_keys.enabled = True
    store = VirtualKeyStore(settings.virtual_keys_path)
    app.state.virtual_key_store = store
    app.state.ctx.virtual_key_store = store
    return store


@pytest.mark.asyncio
async def test_priority_boost_grant_raises_admission(settings, tmp_path):
    """#2060: X-Daari-Priority high with boost grant changes admission class."""
    settings.server.virtual_keys.allow_request_priority_boost = True
    settings.rate_limit.max_in_flight = 4
    app = _app(settings)
    _mock_chat(app)
    store = _bind_keys(settings, tmp_path, app)
    created = store.create("ide", priority="normal")
    calls = _spy_acquire(app)
    headers = {
        "Authorization": f"Bearer {created.plaintext}",
        "X-Daari-Priority": "high",
        "X-Daari-No-Cache": "true",
    }
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post("/v1/chat/completions", json=CHAT, headers=headers)
    assert response.status_code == 200
    assert calls, "acquire not called"
    assert calls[0] == "high"


@pytest.mark.asyncio
async def test_priority_boost_denied_without_grant(settings, tmp_path):
    """#2060: same header without the grant stays at the key ceiling."""
    settings.server.virtual_keys.allow_request_priority_boost = False
    settings.rate_limit.max_in_flight = 4
    app = _app(settings)
    _mock_chat(app)
    store = _bind_keys(settings, tmp_path, app)
    created = store.create("ide", priority="normal")
    calls = _spy_acquire(app)
    headers = {
        "Authorization": f"Bearer {created.plaintext}",
        "X-Daari-Priority": "high",
        "X-Daari-No-Cache": "true",
    }
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post("/v1/chat/completions", json=CHAT, headers=headers)
        invalid = await client.post(
            "/v1/chat/completions",
            json=CHAT,
            headers={**headers, "X-Daari-Priority": "nope"},
        )
    assert response.status_code == 200
    assert calls[0] == "normal"
    assert invalid.status_code == 200
    assert calls[1] == "normal"
    assert "invalid_x_daari_priority" in (invalid.headers.get("x-daari-warning") or "")


@pytest.mark.asyncio
async def test_batches_completion_webhook_signed_once(settings, monkeypatch):
    """#2069: completed batch emits one signed callback; re-poll does not duplicate."""
    settings.alerts.batches_completion_webhook_url = WEBHOOK_URL
    settings.alerts.batches_completion_webhook_secret = CURRENT_SECRET
    settings.alerts.batches_completion_webhook_secret_previous = PREVIOUS_SECRET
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
        assert created.status_code == 200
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
        again = await client.get(f"/v1/batches/{batch_id}")
        assert again.status_code == 200
        wait_batch_webhooks()

    assert len(capture.requests) == 1
    req = capture.requests[0]
    assert str(req.url) == WEBHOOK_URL
    raw = req.content
    ts = req.headers[TIMESTAMP_HEADER]
    sig = req.headers[SIGNATURE_HEADER]
    assert verify_webhook_signature(raw, sig, CURRENT_SECRET, ts)
    assert verify_webhook_signature(
        raw, sig, CURRENT_SECRET, ts, previous_secret=PREVIOUS_SECRET
    )
    assert verify_webhook_signature(raw, sig, PREVIOUS_SECRET, ts)
    body = json.loads(raw)
    assert body["id"] == batch_id
    assert body["status"] == "completed"


def test_compare_litellm_pins_version_floor_and_1109_dev2() -> None:
    """#2058: compare-litellm still carries the floor and the 1.109.0-dev.2 watch string."""
    text = COMPARE_LITELLM.read_text(encoding="utf-8")
    assert "1.109.0-dev.2" in text
    assert "1.111.0" in text
    lower = text.lower()
    assert "stable comparison floor" in lower or "comparison floor" in lower
