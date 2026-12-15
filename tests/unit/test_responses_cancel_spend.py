"""Bill cancelled native Responses streams from provider-reported usage (#2555)."""

from __future__ import annotations

from pathlib import Path

import pytest

from daari.cache.exact import ExactCache
from daari.cache.semantic import SemanticCache
from daari.gateway.internal import DaariMeta, InternalRequest, InternalResponse, Message, RequestMeta
from daari.gateway.streaming import stream_with_keepalive
from daari.observability.metrics import Metrics
from daari.observability.prometheus import render_prometheus
from daari.observability.usage import UsageLedger
from daari.router.router import OllamaExecutor, Router
from tests.conftest import NoopEmbedder


def _request(*, responses: bool = True) -> InternalRequest:
    return InternalRequest(
        messages=[Message(role="user", content="explain quantum decoherence carefully")],
        model="daari",
        meta=RequestMeta(responses_cancel_provider_usage_only=responses),
    )


class _FiniteFrontier:
    """Many deltas so the client can aclose mid-relay after prefetch."""

    def __init__(self, *, with_usage: bool) -> None:
        self.api_key = "sk-test"
        self.default_model = "gpt-4o-mini"
        self.provider = "openai"
        self.last_stream_input_tokens = 100 if with_usage else None
        self.last_stream_output_tokens = 50 if with_usage else None
        self.last_stream_cache_write_tokens = None
        self.last_stream_cached_tokens = None
        self.last_stream_usage_speed = None

    async def execute(self, request, escalated_from=None, local_confidence=None):
        raise AssertionError("buffered escalate must not run")

    async def stream(self, request, escalated_from=None, local_confidence=None):
        for i in range(40):
            yield f"token-{i} "


class _LowConfLocal(OllamaExecutor):
    async def execute(self, request, model=None, **kwargs):  # type: ignore[override]
        return InternalResponse(
            content="no",
            model=self.default_model,
            daari_meta=DaariMeta(tier="L3", executor="ollama", provider_id="ollama"),
        )

    async def stream(self, request, **kwargs):  # type: ignore[override]
        yield {"message": {"content": "idk"}}
        yield {"done": True}


def _router(
    tmp_path: Path, frontier, *, ledger: UsageLedger, metrics: Metrics | None = None
) -> Router:
    local = _LowConfLocal(base_url="http://test", default_model="llama3.2:3b")
    return Router(
        cache=ExactCache(str(tmp_path / "l0"), enabled=False),
        semantic_cache=SemanticCache(str(tmp_path / "l1"), NoopEmbedder(), enabled=False),
        ollama=local,
        ollama_l3=local,
        ollama_l4=local,
        ollama_l5=local,
        metrics=metrics or Metrics(),
        frontier=frontier,
        frontier_enabled=True,
        confidence_threshold=0.99,
        usage_ledger=ledger,
        frontier_price_per_1k_tokens=0.002,
    )


@pytest.mark.asyncio
async def test_responses_cancel_with_provider_usage_bills_catalog_rates(tmp_path, monkeypatch):
    events: list[tuple[str, dict]] = []

    def capture(event: str, payload: dict) -> None:
        events.append((event, dict(payload)))

    monkeypatch.setattr("daari.gateway.request_log.log_gateway_event", capture)

    ledger = UsageLedger(tmp_path / "usage.sqlite3")
    metrics = Metrics()
    router = _router(tmp_path, _FiniteFrontier(with_usage=True), ledger=ledger, metrics=metrics)

    agen = router.stream_openai_chunks(_request(responses=True))
    seen = 0
    async for chunk in agen:
        if '"content"' in chunk:
            seen += 1
        if seen >= 3:
            break
    await agen.aclose()

    spend = ledger.frontier_spend_usd(price_per_1k_tokens=0.002)
    # 100 + 50 tokens at $0.002 / 1k
    assert spend == pytest.approx(0.0003, abs=1e-9)
    abandon = next(e for e in events if e[0] == "stream_abandon_settled")
    assert abandon[1].get("usage_estimated") is False
    assert abandon[1].get("input_tokens") == 100
    assert abandon[1].get("output_tokens") == 50
    assert abandon[1].get("tier") == "L6"
    assert metrics.cost_input_usd + metrics.cost_output_usd > 0


@pytest.mark.asyncio
async def test_responses_cancel_without_provider_usage_does_not_invent_spend(tmp_path, monkeypatch):
    events: list[tuple[str, dict]] = []

    def capture(event: str, payload: dict) -> None:
        events.append((event, dict(payload)))

    monkeypatch.setattr("daari.gateway.request_log.log_gateway_event", capture)

    ledger = UsageLedger(tmp_path / "usage.sqlite3")
    router = _router(tmp_path, _FiniteFrontier(with_usage=False), ledger=ledger)

    agen = router.stream_openai_chunks(_request(responses=True))
    seen = 0
    async for chunk in agen:
        if '"content"' in chunk:
            seen += 1
        if seen >= 3:
            break
    await agen.aclose()

    report = ledger.report(days=1)
    assert report["totals"]["frontier_requests"] == 0
    assert ledger.frontier_spend_usd(price_per_1k_tokens=0.002) == 0.0
    assert not any(e[0] == "stream_abandon_settled" for e in events)
    assert any(
        e[0] == "stream_abandon_skipped"
        and e[1].get("reason") == "responses_cancel_no_provider_usage"
        for e in events
    )


@pytest.mark.asyncio
async def test_chat_abandon_without_flag_still_estimates(tmp_path):
    """#2266 behavior: chat/messages abandon without the Responses flag still estimates."""
    ledger = UsageLedger(tmp_path / "usage.sqlite3")
    router = _router(tmp_path, _FiniteFrontier(with_usage=False), ledger=ledger)
    agen = router.stream_openai_chunks(_request(responses=False))
    seen = 0
    async for chunk in agen:
        if '"content"' in chunk:
            seen += 1
        if seen >= 3:
            break
    await agen.aclose()
    assert ledger.frontier_spend_usd(price_per_1k_tokens=0.002) > 0


@pytest.mark.asyncio
async def test_responses_keepalive_cancel_notes_metric_and_settles(tmp_path, monkeypatch):
    """on_cancel notes the stream cancel while aclose settles provider usage (#2555)."""
    events: list[tuple[str, dict]] = []

    def capture(event: str, payload: dict) -> None:
        events.append((event, dict(payload)))

    monkeypatch.setattr("daari.gateway.request_log.log_gateway_event", capture)
    monkeypatch.setattr("daari.gateway.disconnect.log_gateway_event", capture)

    ledger = UsageLedger(tmp_path / "usage.sqlite3")
    metrics = Metrics()
    router = _router(tmp_path, _FiniteFrontier(with_usage=True), ledger=ledger, metrics=metrics)

    from daari.gateway.disconnect import note_request_cancelled

    agen = stream_with_keepalive(
        router.stream_openai_chunks(_request(responses=True)),
        interval_seconds=0,
        on_cancel=lambda: note_request_cancelled(metrics, "stream", model="daari"),
    )
    seen = 0
    async for chunk in agen:
        if '"content"' in chunk:
            seen += 1
        if seen >= 3:
            break
    await agen.aclose()

    assert metrics.cancelled.get("stream", 0) == 1
    assert any(e[0] == "request_cancelled" for e in events)
    assert any(e[0] == "stream_abandon_settled" for e in events)
    assert ledger.frontier_spend_usd(price_per_1k_tokens=0.002) == pytest.approx(0.0003, abs=1e-9)
    text = render_prometheus(metrics)
    assert 'daari_cancelled_requests_total{phase="stream"} 1' in text
    assert metrics.cost_input_usd + metrics.cost_output_usd > 0


@pytest.mark.asyncio
async def test_background_cancel_after_provider_usage_settles(tmp_path):
    """Background Responses cancel that already has provider usage settles the same way."""
    ledger = UsageLedger(tmp_path / "usage.sqlite3")
    metrics = Metrics()
    router = _router(tmp_path, _FiniteFrontier(with_usage=True), ledger=ledger, metrics=metrics)

    request = _request(responses=True)
    router._settle_abandoned_stream(
        request,
        tier="L6",
        prompt_chars=40,
        completion_text="partial",
        started=0.0,
        fallback_model="gpt-4o-mini",
        provider_id="openai",
    )
    spend = ledger.frontier_spend_usd(price_per_1k_tokens=0.002)
    assert spend == pytest.approx(0.0003, abs=1e-9)
    metrics.record_cancelled("responses")
    assert metrics.cancelled.get("responses", 0) == 1
    assert 'daari_cancelled_requests_total{phase="responses"} 1' in render_prometheus(metrics)
