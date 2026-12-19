"""metrics-prometheus.md series table stays contiguous (#679)."""

from __future__ import annotations

from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
DOC = REPO_ROOT / "docs/developer/guides/observability/metrics-prometheus.md"


def test_metrics_prometheus_series_table_is_contiguous() -> None:
    lines = DOC.read_text(encoding="utf-8").splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith("| Series |"))
    sep = start + 1
    assert lines[sep].startswith("|---"), lines[sep]
    body: list[str] = []
    for line in lines[sep + 1 :]:
        if not line.startswith("|"):
            break
        body.append(line)
    assert body, "expected series table body rows"
    assert any("daari_rejects_total" in row for row in body)
    assert any("daari_ttft_preference_total" in row for row in body)
    assert any("daari_team_rate_limit_remaining" in row for row in body)
    assert any("daari_tier_shadow_samples_total" in row for row in body)
    assert any("daari_cancelled_requests_total" in row for row in body)
    assert any("daari_request_deadline_exceeded_total" in row for row in body)
    assert any("daari_escalations_total" in row for row in body)
    assert any("daari_errors_total" in row for row in body)
    assert any("daari_compact_to_fit_applied_total" in row for row in body)
    assert any("daari_compact_to_fit_tokens_dropped_total" in row for row in body)
    assert any("daari_mcp_grant_denied_total" in row for row in body)
    assert any("daari_decision_classifier_total" in row for row in body)
    assert any("daari_decision_classifier_latency_ms" in row for row in body)
    assert any("daari_cache_write_tokens_total" in row for row in body)
    assert any("daari_decisions_cache_hits_total" in row for row in body)
    assert any("daari_signal_override_total" in row for row in body)
    assert any("daari_cost_input_usd_total" in row for row in body)
    assert any("daari_cost_output_usd_total" in row for row in body)
    assert any("daari_responses_truncation_auto_total" in row for row in body)
    assert any("daari_responses_truncation_rejected_total" in row for row in body)
    assert any("daari_server_tool_cost_usd_total" in row for row in body)
    assert any("daari_tts_phonon_format_coerced_total" in row for row in body)
    assert any("daari_responses_jobs_reclaimed_total" in row for row in body)
    assert any("daari_at_rest_decrypt_failures_total" in row for row in body)
    assert any("daari_offline_egress_refused_total" in row for row in body)
    assert any("daari_regional_processing_applied_total" in row for row in body)
    assert any("daari_regional_processing_uplift_usd_total" in row for row in body)
    assert any("daari_frontier_binding_total" in row for row in body)
    assert any("daari_finish_reason_total" in row for row in body)
    assert any("daari_auto_caching_applied_total" in row for row in body)
    assert any("daari_auto_caching_client_preserved_total" in row for row in body)
    assert any("daari_http_5xx_failover_total" in row for row in body)
    # Orphaned mid-table prose would end the contiguous body early.
    assert body[-1].startswith("| `daari_escalations_total")

    text = DOC.read_text(encoding="utf-8")
    assert "soft_warnings" in text
    assert "rejects" in text
    assert "backend_summary" in text
    assert "traces-stats.md" in text
    assert "daari_tier_shadow_samples_total" in text
    assert "routing-tiers.md" in text
    assert "daari_escalations_total" in text
    assert "daari_errors_total" in text
    assert "Escalations & errors" in text
    assert "Compact-to-fit applied" in text
    cancelled_row = next(row for row in body if "daari_cancelled_requests_total" in row)
    assert "`tts`" in cancelled_row
    assert "`mcp`" in cancelled_row
    compact_row = next(row for row in body if "daari_compact_to_fit_applied_total" in row)
    assert "trim" in compact_row.lower()
    assert "Compact-to-fit applied" in compact_row or "Grafana" in compact_row
    tokens_row = next(
        row for row in body if "daari_compact_to_fit_tokens_dropped_total" in row
    )
    assert "token" in tokens_row.lower()
    grant_row = next(row for row in body if "daari_mcp_grant_denied_total" in row)
    assert "grant" in grant_row.lower()
    gzip_row = next(row for row in body if "daari_gzip_total" in row)
    assert "Grafana" in gzip_row or "gzip" in gzip_row.lower()
    cache_write_row = next(row for row in body if "daari_cache_write_tokens_total" in row)
    assert "ttl" in cache_write_row.lower()
    assert "30m" in cache_write_row
    assert "12h" in cache_write_row
    cost_row = next(row for row in body if "daari_cost_input_usd_total" in row)
    assert "output" in cost_row.lower()
    assert "stats" in cost_row.lower() or "cost_input_usd" in cost_row
    regional_row = next(
        row for row in body if "daari_regional_processing_applied_total" in row
    )
    assert "region" in regional_row
    assert "1.10" in regional_row
    assert "regional_processing_uplift_usd" in regional_row
    binding_row = next(row for row in body if "daari_frontier_binding_total" in row)
    for token in (
        "signed",
        "pin_unmatched",
        "unresolvable",
        "exclusive_miss",
        "`key`",
        "`team`",
    ):
        assert token in binding_row
    assert "frontier_binding" in binding_row
    finish_row = next(row for row in body if "daari_finish_reason_total" in row)
    for token in (
        "stop",
        "tool_calls",
        "length",
        "pause_turn",
        "refusal",
        "content_filter",
        "other",
        "max_tokens",
        "finish_reason",
    ):
        assert token in finish_row
    truncation_row = next(row for row in body if "daari_responses_truncation_auto_total" in row)
    assert "context_length_exceeded" in truncation_row
    assert "responses_truncation_auto" in truncation_row
    assert "responses_truncation_rejected" in truncation_row
    auto_caching_row = next(row for row in body if "daari_auto_caching_applied_total" in row)
    assert "frontier.auto_caching" in auto_caching_row
    assert "cache_control" in auto_caching_row
    assert "auto_caching_applied" in auto_caching_row
    assert "auto_caching_client_preserved" in auto_caching_row
    assert "anthropic" in auto_caching_row.lower()
