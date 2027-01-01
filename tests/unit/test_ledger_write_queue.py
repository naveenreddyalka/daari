"""Queued usage-ledger writes stay off the serving hot path (issue #2833)."""

from __future__ import annotations

import sqlite3
import time

import pytest
from httpx import ASGITransport, AsyncClient

from daari.auth.virtual_keys import VirtualKeyStore
from daari.gateway.internal import DaariMeta, InternalRequest, InternalResponse
from daari.observability.usage import (
    LEDGER_FLUSH_BOUND_RECORDS,
    LEDGER_WRITE_QUEUE_MAX,
    UsageLedger,
)
from daari.router.router import AppContext
from daari.server.app import create_app
from tests.conftest import META_HEADERS, mock_all_ollama_executors

CHAT = {"model": "daari", "messages": [{"role": "user", "content": "hi"}]}


def _count_connects(ledger: UsageLedger) -> list[int]:
    hits: list[int] = []
    original = ledger._connect

    def wrapped():
        hits.append(1)
        return original()

    ledger._connect = wrapped  # type: ignore[method-assign]
    return hits


def test_record_does_not_connect_or_commit(tmp_path):
    ledger = UsageLedger(tmp_path / "ledger.sqlite3")
    ledger.hold_drain()
    connects = _count_connects(ledger)

    ledger.record(tier="L3", prompt_chars=40, completion_chars=8, client_id="c")

    assert connects == []
    with sqlite3.connect(ledger.path) as conn:
        row = conn.execute("SELECT requests FROM usage").fetchone()
    assert row is None
    ledger.release_drain()
    ledger.close()


def test_flush_persists_queued_upserts(tmp_path):
    ledger = UsageLedger(tmp_path / "ledger.sqlite3")
    ledger.hold_drain()
    ledger.record(tier="L0", cache_hit=True, prompt_chars=10, day="2026-07-10")
    ledger.record(tier="L0", cache_hit=True, prompt_chars=10, day="2026-07-10")
    ledger.flush()

    report = ledger.report(days=365)
    assert report["totals"]["requests"] == 2
    assert report["totals"]["cache_hits"] == 2
    ledger.close()


def test_budget_read_sees_pending_spend(tmp_path):
    ledger = UsageLedger(tmp_path / "ledger.sqlite3")
    ledger.hold_drain()
    ledger.record(
        tier="L6",
        client_id="key-a",
        model="",
        input_tokens=int(1.0 / 0.002 * 1000),
        output_tokens=0,
    )

    spend = ledger.frontier_spend_usd_for_client("key-a")
    assert spend == pytest.approx(1.0, abs=1e-6)
    ledger.close()


def test_request_quota_sees_pending_records(tmp_path):
    ledger = UsageLedger(tmp_path / "ledger.sqlite3")
    ledger.hold_drain()
    ledger.record(tier="L3", client_id="key-a", cache_hit=False)
    ledger.record(tier="L0", client_id="key-a", cache_hit=True)

    assert ledger.request_count_for_client("key-a") == 1
    ledger.close()


def test_notify_recorded_fires_once_per_request_before_flush(tmp_path):
    ledger = UsageLedger(tmp_path / "ledger.sqlite3")
    ledger.hold_drain()
    seen: list[dict] = []
    ledger.on_recorded = lambda **payload: seen.append(payload)

    ledger.record(tier="L3", client_id="c", prompt_chars=8, completion_chars=4)
    ledger.record(tier="L0", cache_hit=True, client_id="c", prompt_chars=8)

    assert len(seen) == 2
    assert seen[0]["tier"] == "L3"
    assert seen[1]["cache_hit"] is True
    ledger.close()


def test_close_flushes_pending_writes(tmp_path):
    path = tmp_path / "ledger.sqlite3"
    ledger = UsageLedger(path)
    ledger.hold_drain()
    ledger.record(tier="L3", prompt_chars=12, completion_chars=4, day="2026-07-10")
    ledger.close()

    with sqlite3.connect(path) as conn:
        row = conn.execute("SELECT requests FROM usage WHERE day = '2026-07-10'").fetchone()
    assert row == (1,)


def test_full_queue_falls_back_to_synchronous_write(tmp_path):
    ledger = UsageLedger(tmp_path / "ledger.sqlite3", queue_max=1)
    ledger.hold_drain()
    ledger.record(tier="L3", prompt_chars=4, day="2026-07-10")
    ledger.record(tier="L3", prompt_chars=4, day="2026-07-10")

    with sqlite3.connect(ledger.path) as conn:
        row = conn.execute("SELECT requests FROM usage WHERE day = '2026-07-10'").fetchone()
    assert row is not None and row[0] >= 1
    ledger.flush()
    report = ledger.report(days=365)
    assert report["totals"]["requests"] == 2
    ledger.close()


def test_flush_bound_is_documented():
    assert LEDGER_WRITE_QUEUE_MAX >= 1
    assert LEDGER_FLUSH_BOUND_RECORDS == 0


def _mock_execute(app):
    async def fake(request: InternalRequest) -> InternalResponse:
        return InternalResponse(
            content=f"ok:{request.meta.client_id}",
            model="llama3.2:3b",
            daari_meta=DaariMeta(
                tier="L3", executor="ollama", provider_id="ollama", latency_ms=1
            ),
        )

    app.state.ctx.router.ollama.execute = fake


def _spend(ledger: UsageLedger, client_id: str, usd: float) -> None:
    ledger.record(
        tier="L6",
        client_id=client_id,
        model="",
        input_tokens=int(usd / 0.002 * 1000),
        output_tokens=0,
    )


@pytest.mark.asyncio
async def test_key_cannot_overspend_window_beyond_flush_bound(settings, tmp_path):
    settings.server.api_key = "master"
    settings.server.virtual_keys.path = str(tmp_path / "vk.sqlite3")
    settings.usage.path = str(tmp_path / "usage.sqlite3")
    store = VirtualKeyStore(settings.virtual_keys_path)
    app = create_app(settings)
    app.state.ctx = AppContext.from_settings(settings)
    app.state.virtual_key_store = store
    app.state.ctx.virtual_key_store = store
    _mock_execute(app)
    ledger = UsageLedger(tmp_path / "usage.sqlite3")
    ledger.hold_drain()
    app.state.ctx.router.usage_ledger = ledger
    key = store.create("a", client_id="key-a", daily_budget_usd=1.0)
    _spend(ledger, "key-a", 1.0 + LEDGER_FLUSH_BOUND_RECORDS)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        blocked = await client.post(
            "/v1/chat/completions",
            json=CHAT,
            headers={"Authorization": f"Bearer {key.plaintext}"},
        )

    assert blocked.status_code == 402
    ledger.close()


@pytest.mark.asyncio
async def test_cache_hit_records_without_waiting_for_disk(settings, tmp_path, monkeypatch):
    settings.usage.path = str(tmp_path / "usage.sqlite3")
    app = create_app(settings)
    app.state.ctx = AppContext.from_settings(settings)
    _mock_execute(app)
    ledger = app.state.ctx.router.usage_ledger
    assert isinstance(ledger, UsageLedger)
    ledger.hold_drain()

    async def fake(request: InternalRequest) -> InternalResponse:
        return InternalResponse(
            content="cached-body",
            model="llama3.2:3b",
            daari_meta=DaariMeta(
                tier="L3", executor="ollama", provider_id="ollama", latency_ms=1
            ),
        )

    mock_all_ollama_executors(monkeypatch, app.state.ctx.router, fake)
    payload = {
        "model": "llama3.2:3b",
        "messages": [{"role": "user", "content": "queue ledger cache hit"}],
    }
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        first = await client.post(
            "/v1/chat/completions", json=payload, headers=META_HEADERS
        )
        connects = _count_connects(ledger)
        started = time.perf_counter()
        second = await client.post(
            "/v1/chat/completions", json=payload, headers=META_HEADERS
        )
        elapsed_ms = (time.perf_counter() - started) * 1000

    assert first.status_code == 200
    assert second.status_code == 200
    assert second.json()["daari_meta"]["tier"] == "L0"
    assert connects == []
    with sqlite3.connect(ledger.path) as conn:
        row = conn.execute("SELECT requests FROM usage").fetchone()
    assert row is None
    ledger.flush()
    report = ledger.report(days=1)
    assert report["totals"]["requests"] >= 2
    assert report["totals"]["cache_hits"] >= 1
    assert elapsed_ms < 500
    ledger.close()
