"""Hermetic gateway fence for the 2026-11-02 afternoon wave (#2097).

Pins tokens-per-day admission (estimated-token debit, soft band then hard
deny, Prometheus/stats ``kind="tpd"``) and the OpenRouter rebuilt
performance-router compare pin. Same convention as other non-@integration
modules under ``tests/integration/``.
"""

from __future__ import annotations

import time
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient

from daari.auth.rate_limit import (
    MemoryCounterBackend,
    RateLimiter,
    RATELIMIT_WARNING_HEADER,
)
from daari.auth.virtual_keys import VirtualKeyStore
from daari.gateway.internal import DaariMeta, InternalRequest, InternalResponse
from daari.router.router import AppContext
from daari.server.app import create_app

CHAT = {"model": "daari", "messages": [{"role": "user", "content": "hi"}]}
FROZEN = 1_700_000_030.0
ROOT = Path(__file__).resolve().parents[2]
COMPARE = ROOT / "docs/developer/resources/compare-openrouter.md"


def _freeze(monkeypatch, clock: dict[str, float]) -> None:
    monkeypatch.setattr(time, "time", lambda: clock["now"])
    monkeypatch.setattr("daari.auth.rate_limit.time.time", lambda: clock["now"])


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
            content="ok",
            model="llama3.2:3b",
            daari_meta=DaariMeta(tier="L3", executor="ollama", latency_ms=1),
        )

    app.state.ctx.router.ollama.execute = fake
    return app, store


@pytest.mark.asyncio
async def test_tpd_day_cap_429_and_prometheus_gauge(settings, tmp_path, monkeypatch):
    """#2056: estimated-token TPD debit hits 429 and emits a tpd gauge."""
    _freeze(monkeypatch, {"now": FROZEN})
    settings.frontier.soft_budget_ratio = 0.0
    app, store = _app_with_keys(
        settings, tmp_path, limiter=RateLimiter(MemoryCounterBackend())
    )
    created = store.create("capped", tpd=1)
    headers = {
        "Authorization": f"Bearer {created.plaintext}",
        "X-Daari-No-Cache": "true",
    }
    master = {"Authorization": "Bearer master"}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        before = await client.get("/metrics", headers=master)
        ok = await client.post("/v1/chat/completions", json=CHAT, headers=headers)
        after_ok = await client.get("/metrics", headers=master)
        stats = await client.get("/v1/daari/stats", headers=master)
        denied = await client.post("/v1/chat/completions", json=CHAT, headers=headers)
        after_deny = await client.get("/metrics", headers=master)

    assert ok.status_code == 200
    assert denied.status_code == 429
    assert "tpd" in denied.json()["error"]["message"]
    assert denied.headers.get("x-ratelimit-limit") == "1"

    assert 'daari_key_rate_limit_limit{key="capped",kind="tpd"} 1' in before.text
    assert 'daari_key_rate_limit_remaining{key="capped",kind="tpd"} 1' in before.text
    assert 'daari_key_rate_limit_remaining{key="capped",kind="tpd"} 0' in after_ok.text

    rows = stats.json()["key_rate_limits"]
    assert {"key": "capped", "kind": "tpd", "limit": 1, "remaining": 0} in rows
    assert created.plaintext not in stats.text

    assert 'daari_rejects_total{kind="rate_limit_tpd"} 1' in after_deny.text


@pytest.mark.asyncio
async def test_tpd_soft_band_then_hard_deny(settings, tmp_path, monkeypatch):
    """#2056: TPD soft-band warning, then hard 429 on the next estimated debit."""
    _freeze(monkeypatch, {"now": FROZEN})
    settings.frontier.soft_budget_ratio = 0.8
    # estimate_request_tokens("hi") = 1; tpd=2 → second allowed request enters soft band.
    app, store = _app_with_keys(
        settings, tmp_path, limiter=RateLimiter(MemoryCounterBackend())
    )
    created = store.create("soft", tpd=2)
    headers = {
        "Authorization": f"Bearer {created.plaintext}",
        "X-Daari-No-Cache": "true",
    }
    master = {"Authorization": "Bearer master"}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        first = await client.post("/v1/chat/completions", json=CHAT, headers=headers)
        second = await client.post("/v1/chat/completions", json=CHAT, headers=headers)
        denied = await client.post("/v1/chat/completions", json=CHAT, headers=headers)
        metrics = await client.get("/metrics", headers=master)

    assert first.status_code == 200
    assert first.headers.get(RATELIMIT_WARNING_HEADER) is None
    assert second.status_code == 200
    assert second.headers.get(RATELIMIT_WARNING_HEADER) == "soft"
    assert denied.status_code == 429
    assert "tpd" in denied.json()["error"]["message"]
    assert 'daari_soft_warnings_total{kind="rate_limit_tpd"} 1' in metrics.text
    assert 'daari_rejects_total{kind="rate_limit_tpd"} 1' in metrics.text
    assert 'daari_key_rate_limit_remaining{key="soft",kind="tpd"} 0' in metrics.text


def test_compare_openrouter_pins_rebuilt_performance_router() -> None:
    """#2057: compare-openrouter still names rebuilt routing and on-box virtual models."""
    text = COMPARE.read_text(encoding="utf-8")
    lower = text.lower()
    assert "rebuilt" in lower and "provider routing" in lower
    assert "openrouter.ai/blog/announcements/how-we-rebuilt-provider-routing" in text
    assert "virtual_models" in text
    assert "virtual_model_selection" in text
    assert "performance" in text
    assert "ordered" in lower
