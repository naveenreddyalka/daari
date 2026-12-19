"""F3: Prometheus exposition format for /metrics (issue #107)."""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient

from daari.observability.metrics import Metrics
from daari.observability.prometheus import render_prometheus
from daari.router.router import AppContext
from daari.server.app import create_app


class TestRenderPrometheus:
    def test_empty_metrics_emits_zeros(self):
        text = render_prometheus(Metrics())
        assert "daari_requests_total" in text
        assert 'daari_errors_total{status="0"} 0' in text
        assert "# HELP daari_requests_total" in text
        assert "# TYPE daari_requests_total counter" in text

    def test_tier_labels_and_cache_hits(self):
        metrics = Metrics()
        metrics.record("L3", latency_ms=100)
        metrics.record("L3", latency_ms=200)
        metrics.record("L0", cache_hit=True, latency_ms=1)
        metrics.record_error()
        metrics.record_escalation()
        text = render_prometheus(metrics)
        assert 'daari_requests_total{tier="L3"} 2' in text
        assert 'daari_requests_total{tier="L0"} 1' in text
        assert 'daari_cache_hits_total{tier="L0"} 1' in text
        assert 'daari_errors_total{status="0"} 1' in text
        assert "daari_escalations_total 1" in text
        assert "daari_request_latency_ms_sum" in text
        assert 'daari_request_latency_ms_bucket{tier="L3",le="250"}' in text
        assert 'daari_request_latency_ms_bucket{tier="L3",le="+Inf"} 2' in text

    def test_errors_total_status_label(self):
        """Labeled error counter for Errors-tab parity (#1661)."""
        metrics = Metrics()
        metrics.record_error(status=503)
        metrics.record_error(status=503)
        metrics.record_error(status=500)
        text = render_prometheus(metrics)
        assert 'daari_errors_total{status="503"} 2' in text
        assert 'daari_errors_total{status="500"} 1' in text
        assert "daari_errors_total 3" not in text  # unlabeled series retired

    def test_ttft_histogram_by_tier(self):
        metrics = Metrics()
        metrics.record_ttft("L3", ttft_ms=40)
        metrics.record_ttft("L3", ttft_ms=80)
        metrics.record_ttft("L6", ttft_ms=300)
        text = render_prometheus(metrics)
        assert "# TYPE daari_ttft_ms histogram" in text
        assert 'daari_ttft_ms_bucket{tier="L3",le="50"} 1' in text
        assert 'daari_ttft_ms_bucket{tier="L3",le="100"} 2' in text
        assert 'daari_ttft_ms_sum{tier="L3"} 120' in text
        assert 'daari_ttft_ms_count{tier="L3"} 2' in text
        assert 'daari_ttft_ms_count{tier="L6"} 1' in text
        # Non-stream latency recording alone must not invent TTFT series.
        only_latency = Metrics()
        only_latency.record("L3", latency_ms=100)
        assert "daari_ttft_ms" not in render_prometheus(only_latency)

    def test_budget_and_false_hit_gauges(self):
        text = render_prometheus(
            Metrics(),
            budget_state={"daily_spend_usd": 0.42, "daily_budget_usd": 1.0, "state": "ok"},
            false_hit_rate=0.05,
        )
        assert 'daari_frontier_spend_usd{window="daily"} 0.42' in text
        assert 'daari_frontier_budget_usd{window="daily"} 1.0' in text
        assert 'daari_frontier_budget_state{state="ok"} 1' in text
        assert "daari_cache_false_hit_rate 0.05" in text

    def test_guardrail_trips_counter(self):
        metrics = Metrics()
        metrics.record_guardrail("block")
        metrics.record_guardrail("warn")
        text = render_prometheus(metrics)
        assert 'daari_guardrail_trips_total{action="block",kind="deny"} 1' in text
        assert 'daari_guardrail_trips_total{action="warn",kind="deny"} 1' in text

    def test_boundary_decisions_counter(self):
        """Prometheus must export boundary decisions with stage/label (#691)."""
        metrics = Metrics()
        metrics.record_boundary("tools", "pre")
        metrics.record_boundary("tools", "pre")
        metrics.record_boundary("json", "post")
        text = render_prometheus(metrics)
        assert "# TYPE daari_boundary_decisions_total counter" in text
        assert 'daari_boundary_decisions_total{stage="pre",label="tools"} 2' in text
        assert 'daari_boundary_decisions_total{stage="post",label="json"} 1' in text

    def test_compact_to_fit_applied_zero_on_empty_metrics(self):
        """Exporter must emit compact_to_fit series even when unused (#1379)."""
        text = render_prometheus(Metrics())
        assert "daari_compact_to_fit_applied_total 0" in text
        assert "daari_compact_to_fit_tokens_dropped_total 0" in text

    def test_compact_to_fit_applied_increments_on_record(self):
        """A recorded trim must increment the Prometheus counter (#1379)."""
        metrics = Metrics()
        metrics.record_compact_to_fit_applied(tokens_dropped=12)
        text = render_prometheus(metrics)
        assert "daari_compact_to_fit_applied_total 1" in text
        assert "daari_compact_to_fit_tokens_dropped_total 12" in text

    def test_compact_to_fit_tokens_dropped_noop_without_tokens(self):
        """Applied without tokens_dropped must leave the tokens series at 0 (#1392)."""
        metrics = Metrics()
        metrics.record_compact_to_fit_applied()
        text = render_prometheus(metrics)
        assert "daari_compact_to_fit_applied_total 1" in text
        assert "daari_compact_to_fit_tokens_dropped_total 0" in text

    def test_responses_truncation_zero_on_empty_metrics(self):
        """Exporter must emit Responses truncation series even when unused (#2306)."""
        text = render_prometheus(Metrics())
        assert "# TYPE daari_responses_truncation_auto_total counter" in text
        assert "daari_responses_truncation_auto_total 0" in text
        assert "# TYPE daari_responses_truncation_rejected_total counter" in text
        assert "daari_responses_truncation_rejected_total 0" in text
        assert "# TYPE daari_responses_truncation_tokens_dropped_total counter" in text
        assert "daari_responses_truncation_tokens_dropped_total 0" in text

    def test_responses_truncation_increments_on_record(self):
        """Auto compaction and hard rejects increment their own series (#2306)."""
        metrics = Metrics()
        metrics.record_responses_truncation_auto(tokens_dropped=30)
        metrics.record_responses_truncation_auto()
        metrics.record_responses_truncation_rejected()
        text = render_prometheus(metrics)
        assert "daari_responses_truncation_auto_total 2" in text
        assert "daari_responses_truncation_tokens_dropped_total 30" in text
        assert "daari_responses_truncation_rejected_total 1" in text
        snap = metrics.snapshot(include_histograms=True)
        assert snap["responses_truncation_auto"] == 2
        assert snap["responses_truncation_tokens_dropped"] == 30
        assert snap["responses_truncation_rejected"] == 1

    def test_auto_caching_zero_on_empty_metrics(self):
        """Exporter must emit auto_caching series even when unused (#2322)."""
        text = render_prometheus(Metrics())
        assert "# TYPE daari_auto_caching_applied_total counter" in text
        assert "daari_auto_caching_applied_total 0" in text
        assert "# TYPE daari_auto_caching_client_preserved_total counter" in text
        assert "daari_auto_caching_client_preserved_total 0" in text

    def test_auto_caching_help_documents_both_outcomes(self):
        text = render_prometheus(Metrics())
        applied_help = next(
            line
            for line in text.splitlines()
            if line.startswith("# HELP daari_auto_caching_applied_total")
        )
        preserved_help = next(
            line
            for line in text.splitlines()
            if line.startswith("# HELP daari_auto_caching_client_preserved_total")
        )
        assert "auto_caching" in applied_help and "cache_control" in applied_help
        assert "client" in preserved_help.lower() and "cache_control" in preserved_help

    def test_auto_caching_increments_on_record(self):
        """Dial injects vs client-supplied wins increment their own series (#2322)."""
        metrics = Metrics()
        metrics.record_auto_caching_applied()
        metrics.record_auto_caching_applied()
        metrics.record_auto_caching_client_preserved()
        text = render_prometheus(metrics)
        assert "daari_auto_caching_applied_total 2" in text
        assert "daari_auto_caching_client_preserved_total 1" in text
        snap = metrics.snapshot(include_histograms=True)
        assert snap["auto_caching_applied"] == 2
        assert snap["auto_caching_client_preserved"] == 1

    def test_decisions_cache_hits_zero_on_empty_metrics(self):
        """Exporter must emit decisions L0 cache-hit series even when unused (#1987)."""
        text = render_prometheus(Metrics())
        assert "# HELP daari_decisions_cache_hits_total" in text
        assert "# TYPE daari_decisions_cache_hits_total counter" in text
        assert "daari_decisions_cache_hits_total 0" in text

    def test_decisions_cache_hits_increments_on_record(self):
        """A recorded decisions L0 hit must bump stats + Prometheus (#1987)."""
        metrics = Metrics()
        metrics.record_decisions_cache_hit()
        metrics.record_decisions_cache_hit()
        snap = metrics.snapshot(include_histograms=True)
        assert snap["decisions_cache_hits"] == 2
        text = render_prometheus(metrics)
        assert "daari_decisions_cache_hits_total 2" in text

    def test_mcp_grant_denied_zero_on_empty_metrics(self):
        """Exporter must emit mcp_grant_denied series even when unused (#1390)."""
        text = render_prometheus(Metrics())
        assert "daari_mcp_grant_denied_total 0" in text

    def test_mcp_grant_denied_increments_on_record(self):
        """A recorded fail-closed grant deny must increment the series (#1390)."""
        metrics = Metrics()
        metrics.record_mcp_grant_denied()
        text = render_prometheus(metrics)
        assert "daari_mcp_grant_denied_total 1" in text

    def test_agent_access_denied_zero_on_empty_metrics(self):
        """Exporter must emit agent_access_denied series even when unused (#2004)."""
        text = render_prometheus(Metrics())
        assert "daari_agent_access_denied_total 0" in text

    def test_agent_access_denied_increments_on_record(self):
        """A recorded fail-closed agent deny must increment the series (#2004)."""
        metrics = Metrics()
        metrics.record_agent_access_denied()
        text = render_prometheus(metrics)
        assert "daari_agent_access_denied_total 1" in text

    def test_decision_classifier_outcome_and_latency(self):
        """Classifier outcome counter + latency histogram (#1452)."""
        metrics = Metrics()
        metrics.record_decision_classifier(outcome="success", latency_ms=40)
        metrics.record_decision_classifier(outcome="heuristic_fallback", latency_ms=80)
        metrics.record_decision_classifier(outcome="skipped")
        metrics.record_decision_classifier(outcome="error", latency_ms=5)
        text = render_prometheus(metrics)
        assert "# TYPE daari_decision_classifier_total counter" in text
        assert 'daari_decision_classifier_total{outcome="success"} 1' in text
        assert 'daari_decision_classifier_total{outcome="heuristic_fallback"} 1' in text
        assert 'daari_decision_classifier_total{outcome="skipped"} 1' in text
        assert 'daari_decision_classifier_total{outcome="error"} 1' in text
        assert "# TYPE daari_decision_classifier_latency_ms histogram" in text
        assert 'daari_decision_classifier_latency_ms_bucket{le="50"} 2' in text
        assert "daari_decision_classifier_latency_ms_sum 125" in text
        assert "daari_decision_classifier_latency_ms_count 3" in text

    def test_schema_ok_gauge(self):
        """Schema lag is scrapeable as daari_schema_ok (#1805 / #1966)."""
        ok = render_prometheus(Metrics(), schema_ok=True)
        assert "# TYPE daari_schema_ok gauge" in ok
        assert "daari_schema_ok 1" in ok
        help_line = next(
            line for line in ok.splitlines() if line.startswith("# HELP daari_schema_ok")
        )
        # HELP must cover SQLite and Postgres (not SQLite-only wording).
        assert "SQLite" in help_line
        assert "Postgres" in help_line or "postgres" in help_line.lower()
        assert "only" not in help_line.lower() or "SQLite only" not in help_line
        bad = render_prometheus(Metrics(), schema_ok=False)
        assert "daari_schema_ok 0" in bad
        assert "daari_schema_ok" not in render_prometheus(Metrics())


@pytest.mark.asyncio
async def test_metrics_endpoint_open_without_auth(settings):
    settings.observability.prometheus = True
    app = create_app(settings)
    app.state.ctx = AppContext.from_settings(settings)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/metrics")
    assert response.status_code == 200
    assert "text/plain" in response.headers["content-type"]
    assert "daari_requests_total" in response.text


@pytest.mark.asyncio
async def test_metrics_endpoint_requires_auth_when_api_key_set(settings):
    settings.server.api_key = "sekret"
    settings.observability.prometheus = True
    app = create_app(settings)
    app.state.ctx = AppContext.from_settings(settings)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        denied = await client.get("/metrics")
        assert denied.status_code == 401
        ok = await client.get("/metrics", headers={"Authorization": "Bearer sekret"})
    assert ok.status_code == 200
    assert "daari_errors_total" in ok.text


@pytest.mark.asyncio
async def test_metrics_disabled_returns_404(settings):
    settings.observability.prometheus = False
    app = create_app(settings)
    app.state.ctx = AppContext.from_settings(settings)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/metrics")
    assert response.status_code == 404


def test_team_budget_gauges_in_render():
    text = render_prometheus(
        Metrics(),
        team_budgets=[
            {
                "team": "alpha",
                "window": "daily",
                "remaining_usd": 0.6,
                "limit_usd": 1.0,
                "remaining_hours": 12.0,
            }
        ],
    )
    assert 'daari_team_budget_remaining_usd{team="alpha",window="daily"} 0.6' in text
    assert 'daari_team_budget_limit_usd{team="alpha",window="daily"} 1.0' in text
    assert 'daari_team_budget_remaining_hours{team="alpha",window="daily"} 12.0' in text


@pytest.mark.asyncio
async def test_metrics_endpoint_exposes_team_budget_remaining(settings, tmp_path):
    from daari.auth.virtual_keys import BudgetWindow, VirtualKeyStore
    from daari.observability.usage import UsageLedger

    settings.server.api_key = ""
    settings.observability.prometheus = True
    settings.server.virtual_keys.path = str(tmp_path / "vk.sqlite3")
    settings.usage.path = str(tmp_path / "usage.sqlite3")
    store = VirtualKeyStore(settings.virtual_keys_path)
    store.create_team(
        "alpha",
        budget_windows=[BudgetWindow("day", 1.0)],
    )
    store.create("k1", client_id="cid-1", team="alpha")
    ledger = UsageLedger(tmp_path / "usage.sqlite3")
    # $0.40 spend at $0.002 / 1k tokens → 200_000 input tokens
    ledger.record(
        tier="L6",
        client_id="cid-1",
        model="",
        input_tokens=200_000,
        output_tokens=0,
    )

    app = create_app(settings)
    app.state.ctx = AppContext.from_settings(settings)
    app.state.virtual_key_store = store
    app.state.ctx.virtual_key_store = store
    app.state.ctx.router.usage_ledger = ledger

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/metrics")
    assert response.status_code == 200
    text = response.text
    assert 'daari_team_budget_limit_usd{team="alpha",window="daily"} 1.0' in text
    assert 'daari_team_budget_remaining_usd{team="alpha",window="daily"} 0.6' in text
    assert 'daari_team_budget_remaining_hours{team="alpha",window="daily"}' in text


def test_team_rate_limit_gauges_in_render():
    text = render_prometheus(
        Metrics(),
        team_rate_limits=[
            {"team": "eng", "kind": "rpm", "limit": 10, "remaining": 7},
            {"team": "eng", "kind": "rpd", "limit": 100, "remaining": 40},
        ],
    )
    assert 'daari_team_rate_limit_remaining{team="eng",kind="rpm",scope="team"} 7' in text
    assert 'daari_team_rate_limit_limit{team="eng",kind="rpm",scope="team"} 10' in text
    assert 'daari_team_rate_limit_remaining{team="eng",kind="rpd",scope="team"} 40' in text
    assert 'daari_team_rate_limit_limit{team="eng",kind="rpd",scope="team"} 100' in text
    assert "RPM/TPM/RPD" in text


def test_key_rpd_gauge_omits_unlimited_and_does_not_consume(tmp_path):
    from daari.auth.rate_limit import MemoryCounterBackend, RateLimiter
    from daari.auth.virtual_keys import VirtualKeyStore

    store = VirtualKeyStore(tmp_path / "vk.sqlite3")
    capped = store.create("alice", rpd=5)
    store.create("idle", rpd=0)
    limiter = RateLimiter(MemoryCounterBackend())
    assert limiter.check(key_id=capped.key.key_id, model="m", tokens=1, rpd=5).allowed
    rows = limiter.key_rate_gauges(store.list())
    assert rows == [{"key": "alice", "kind": "rpd", "limit": 5, "remaining": 4}]
    again = limiter.key_rate_gauges(store.list())
    assert again[0]["remaining"] == 4
    text = render_prometheus(Metrics(), key_rate_limits=rows)
    assert 'daari_key_rate_limit_remaining{key="alice",kind="rpd"} 4' in text
    assert 'daari_key_rate_limit_limit{key="alice",kind="rpd"} 5' in text
    assert "idle" not in text
    assert capped.plaintext not in text


def test_phonon_response_format_coerced_render_path():
    """Phonon format rewrite counter HELP/TYPE + requested/served labels (#1967)."""
    metrics = Metrics()
    metrics.record_tts_phonon_format_coerced(requested="mp3", served="wav")
    metrics.record_tts_phonon_format_coerced(requested="opus", served="wav")
    metrics.record_tts_phonon_format_coerced(requested="mp3", served="wav")
    text = render_prometheus(metrics)
    assert "# HELP daari_tts_phonon_format_coerced_total" in text
    assert "# TYPE daari_tts_phonon_format_coerced_total counter" in text
    assert 'daari_tts_phonon_format_coerced_total{requested="mp3",served="wav"} 2' in text
    assert 'daari_tts_phonon_format_coerced_total{requested="opus",served="wav"} 1' in text
    # Flat scrape until first coercion (tiny cardinality: known format tokens only).
    assert "daari_tts_phonon_format_coerced_total" not in render_prometheus(Metrics())


def test_orphan_reclaim_and_at_rest_decrypt_render_path():
    """Orphan reclaim + at-rest decrypt failure counters (#1981)."""
    metrics = Metrics()
    metrics.record_responses_job_reclaimed()
    metrics.record_at_rest_decrypt_failure("responses")
    metrics.record_at_rest_decrypt_failure("cache")
    text = render_prometheus(metrics)
    assert "# HELP daari_responses_jobs_reclaimed_total" in text
    assert "# TYPE daari_responses_jobs_reclaimed_total counter" in text
    assert "daari_responses_jobs_reclaimed_total 1" in text
    assert "# HELP daari_at_rest_decrypt_failures_total" in text
    assert "# TYPE daari_at_rest_decrypt_failures_total counter" in text
    assert 'daari_at_rest_decrypt_failures_total{store="responses"} 1' in text
    assert 'daari_at_rest_decrypt_failures_total{store="cache"} 1' in text
    empty = render_prometheus(Metrics())
    assert "daari_responses_jobs_reclaimed_total" not in empty
    assert "daari_at_rest_decrypt_failures_total" not in empty


def test_offline_egress_refused_render_path():
    """Offline-mode refused egress counter by surface (#2072)."""
    metrics = Metrics()
    metrics.record_offline_egress_refused("webhook")
    metrics.record_offline_egress_refused("mcp")
    metrics.record_offline_egress_refused("webhook")
    text = render_prometheus(metrics)
    assert "# HELP daari_offline_egress_refused_total" in text
    assert "# TYPE daari_offline_egress_refused_total counter" in text
    assert 'daari_offline_egress_refused_total{surface="webhook"} 2' in text
    assert 'daari_offline_egress_refused_total{surface="mcp"} 1' in text
    assert "daari_offline_egress_refused_total" not in render_prometheus(Metrics())
