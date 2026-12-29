"""Prometheus exposition format for /metrics (Roadmap F3 / issue #107).

Hand-rolled — no prometheus-client dependency. Scrapers only need the
text/plain; version=0.0.4 content type and the HELP/TYPE/sample lines.
"""

from __future__ import annotations

from typing import Any

from daari.observability.metrics import (
    DECISION_CLASSIFIER_LATENCY_BUCKETS_MS,
    LATENCY_BUCKETS_MS,
    TTFT_BUCKETS_MS,
    Metrics,
)


def _escape_label(value: str) -> str:
    return value.replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')


def _labels(**kwargs: str) -> str:
    if not kwargs:
        return ""
    parts = [f'{key}="{_escape_label(str(value))}"' for key, value in kwargs.items()]
    return "{" + ",".join(parts) + "}"


def render_prometheus(
    metrics: Metrics,
    *,
    budget_state: dict[str, Any] | None = None,
    budget_degrade: dict[str, Any] | None = None,
    false_hit_rate: float | None = None,
    rate_limit: dict[str, Any] | None = None,
    backend_pool: dict[str, Any] | None = None,
    team_budgets: list[dict[str, Any]] | None = None,
    team_rate_limits: list[dict[str, Any]] | None = None,
    key_rate_limits: list[dict[str, Any]] | None = None,
    in_flight_scopes: list[dict[str, Any]] | None = None,
    virtual_keys: dict[str, Any] | None = None,
    schema_ok: bool | None = None,
    anthropic_enforced_profiles: int | None = None,
    team_metrics: bool | None = None,
    key_metrics: bool | None = None,
) -> str:
    """Render the current Metrics snapshot (plus optional gauges) as exposition text."""
    snap = metrics.snapshot(include_histograms=True)
    lines: list[str] = []
    # Opt-in team label on request/error series (#1997). Latency stays team-less.
    team_on = (
        bool(team_metrics)
        if team_metrics is not None
        else bool(getattr(metrics, "team_metrics", False))
    )
    # Opt-in key label on request/token/cost series (#2199). Latency stays key-less.
    key_on = (
        bool(key_metrics)
        if key_metrics is not None
        else bool(getattr(metrics, "key_metrics", False))
    )

    lines.append("# HELP daari_requests_total Total requests handled, by tier.")
    lines.append("# TYPE daari_requests_total counter")
    if key_on:
        key_requests = snap.get("key_requests") or {}
        if not key_requests and not snap["tiers"]:
            lines.append(f"daari_requests_total{_labels(key='-')} 0")
        elif not key_requests:
            for tier, stats in snap["tiers"].items():
                lines.append(f"daari_requests_total{_labels(tier=tier, key='-')} {stats['count']}")
        else:
            for key, count in sorted(key_requests.items()):
                tier, _, key_id = str(key).partition(":")
                if not tier:
                    continue
                lines.append(
                    f"daari_requests_total{_labels(tier=tier, key=key_id or '-')} {int(count)}"
                )
        # Additive modality label stays key-less (cardinality guard companion to latency).
        for key, count in (snap.get("modality_requests") or {}).items():
            modality, _, tier = str(key).partition(":")
            if modality and tier:
                lines.append(
                    f"daari_requests_total{_labels(tier=tier, modality=modality)} {int(count)}"
                )
    elif team_on:
        team_requests = snap.get("team_requests") or {}
        if not team_requests and not snap["tiers"]:
            lines.append(f"daari_requests_total{_labels(team='-')} 0")
        elif not team_requests:
            # Flag on but no team dims yet — attribute legacy tier totals to "-".
            for tier, stats in snap["tiers"].items():
                lines.append(f"daari_requests_total{_labels(tier=tier, team='-')} {stats['count']}")
        else:
            for key, count in sorted(team_requests.items()):
                tier, _, team = str(key).partition(":")
                if not tier:
                    continue
                lines.append(
                    f"daari_requests_total{_labels(tier=tier, team=team or '-')} {int(count)}"
                )
        # Additive modality label stays team-less (cardinality guard companion to latency).
        for key, count in (snap.get("modality_requests") or {}).items():
            modality, _, tier = str(key).partition(":")
            if modality and tier:
                lines.append(
                    f"daari_requests_total{_labels(tier=tier, modality=modality)} {int(count)}"
                )
    elif not snap["tiers"]:
        lines.append("daari_requests_total 0")
    else:
        for tier, stats in snap["tiers"].items():
            lines.append(f"daari_requests_total{_labels(tier=tier)} {stats['count']}")
        # Additive modality label — existing {tier} series stay intact (#1106).
        for key, count in (snap.get("modality_requests") or {}).items():
            modality, _, tier = str(key).partition(":")
            if modality and tier:
                lines.append(
                    f"daari_requests_total{_labels(tier=tier, modality=modality)} {int(count)}"
                )

    lines.append("# HELP daari_cache_hits_total Cache hits recorded, by tier.")
    lines.append("# TYPE daari_cache_hits_total counter")
    for tier, stats in snap["tiers"].items():
        lines.append(f"daari_cache_hits_total{_labels(tier=tier)} {stats['cache_hits']}")

    tokens = snap.get("tokens") or {}
    lines.append("# HELP daari_tokens_total Tokens handled by modality, tier, and direction.")
    lines.append("# TYPE daari_tokens_total counter")
    if key_on:
        key_tokens = snap.get("key_tokens") or {}
        if not key_tokens and not tokens:
            lines.append(f"daari_tokens_total{_labels(key='-')} 0")
        elif not key_tokens:
            for key, count in tokens.items():
                parts = str(key).split(":")
                if len(parts) != 3:
                    continue
                modality, tier, direction = parts
                lines.append(
                    f"daari_tokens_total"
                    f"{_labels(modality=modality, tier=tier, direction=direction, key='-')} "
                    f"{int(count)}"
                )
        else:
            for key, count in key_tokens.items():
                parts = str(key).split(":")
                if len(parts) != 4:
                    continue
                modality, tier, direction, key_id = parts
                lines.append(
                    f"daari_tokens_total"
                    f"{_labels(modality=modality, tier=tier, direction=direction, key=key_id)} "
                    f"{int(count)}"
                )
    elif not tokens:
        lines.append("daari_tokens_total 0")
    else:
        for key, count in tokens.items():
            parts = str(key).split(":")
            if len(parts) != 3:
                continue
            modality, tier, direction = parts
            lines.append(
                f"daari_tokens_total"
                f"{_labels(modality=modality, tier=tier, direction=direction)} {int(count)}"
            )

    lines.append("# HELP daari_errors_total Gateway/router errors by HTTP status.")
    lines.append("# TYPE daari_errors_total counter")
    errors_by_status = snap.get("errors_by_status") or {}
    if team_on:
        team_errors = snap.get("team_errors") or {}
        if not team_errors and not errors_by_status:
            lines.append(f"daari_errors_total{_labels(status='0', team='-')} 0")
        elif not team_errors:
            for status, count in sorted(errors_by_status.items(), key=lambda item: str(item[0])):
                lines.append(
                    f"daari_errors_total{_labels(status=str(status), team='-')} {int(count)}"
                )
        else:
            for key, count in sorted(team_errors.items()):
                status, _, team = str(key).partition(":")
                lines.append(
                    f"daari_errors_total{_labels(status=str(status), team=team or '-')} "
                    f"{int(count)}"
                )
    elif not errors_by_status:
        # Zero sample keeps the status label in the series set for scrapers (#1661).
        lines.append(f"daari_errors_total{_labels(status='0')} 0")
    else:
        for status, count in sorted(errors_by_status.items(), key=lambda item: str(item[0])):
            lines.append(f"daari_errors_total{_labels(status=str(status))} {int(count)}")

    lines.append("# HELP daari_escalations_total Local→frontier (L6) escalations.")
    lines.append("# TYPE daari_escalations_total counter")
    lines.append(f"daari_escalations_total {snap['escalations']}")
    lines.append("# HELP daari_cache_false_hits_avoided_total L1 hits vetoed by verification.")
    lines.append("# TYPE daari_cache_false_hits_avoided_total counter")
    lines.append(f"daari_cache_false_hits_avoided_total {snap.get('cache_false_hits_avoided', 0)}")
    lines.append(
        "# HELP daari_decisions_cache_hits_total POST /v1/decisions served "
        "from L0 exact cache (local judgment reuse; distinct from chat L0)."
    )
    lines.append("# TYPE daari_decisions_cache_hits_total counter")
    lines.append(f"daari_decisions_cache_hits_total {snap.get('decisions_cache_hits', 0)}")

    cache_invalidate = snap.get("cache_invalidate") or {}
    lines.append(
        "# HELP daari_cache_invalidate_total Admin cache invalidate ops "
        "(scope=model|hash|team|key|speed|all, result=ok|error)."
    )
    lines.append("# TYPE daari_cache_invalidate_total counter")
    if not cache_invalidate:
        lines.append("daari_cache_invalidate_total 0")
    else:
        for key, count in sorted(cache_invalidate.items()):
            scope, _, result = str(key).partition(":")
            if not scope or not result:
                continue
            lines.append(
                f"daari_cache_invalidate_total{_labels(scope=scope, result=result)} {int(count)}"
            )

    entries_removed = snap.get("cache_invalidate_entries_removed") or {}
    lines.append(
        "# HELP daari_cache_invalidate_entries_removed_total "
        "Entries removed by admin invalidate, by cache layer (l0|l1)."
    )
    lines.append("# TYPE daari_cache_invalidate_entries_removed_total counter")
    if not entries_removed:
        lines.append("daari_cache_invalidate_entries_removed_total 0")
    else:
        for layer, count in sorted(entries_removed.items()):
            lines.append(
                f"daari_cache_invalidate_entries_removed_total{_labels(layer=str(layer))} "
                f"{int(count)}"
            )
    gzip = snap.get("gzip") or {}
    lines.append(
        "# HELP daari_gzip_total Buffered JSON gzip outcomes "
        "(result=compressed|skipped; skipped reasons: below_min|not_json|already_encoded|streaming)."
    )
    lines.append("# TYPE daari_gzip_total counter")
    if not gzip:
        lines.append("daari_gzip_total 0")
    else:
        for key, count in sorted(gzip.items()):
            if key == "compressed":
                lines.append(f"daari_gzip_total{_labels(result='compressed')} {int(count)}")
                continue
            result, _, reason = str(key).partition(":")
            if result != "skipped" or not reason:
                continue
            lines.append(f"daari_gzip_total{_labels(result=result, reason=reason)} {int(count)}")
    lines.append(
        "# HELP daari_gzip_uncompressed_bytes_total "
        "Uncompressed JSON bytes on responses that were gzip-compressed."
    )
    lines.append("# TYPE daari_gzip_uncompressed_bytes_total counter")
    lines.append(f"daari_gzip_uncompressed_bytes_total {int(snap.get('gzip_bytes_before', 0))}")
    lines.append(
        "# HELP daari_gzip_compressed_bytes_total "
        "Compressed JSON bytes after gzip (compressed responses only)."
    )
    lines.append("# TYPE daari_gzip_compressed_bytes_total counter")
    lines.append(f"daari_gzip_compressed_bytes_total {int(snap.get('gzip_bytes_after', 0))}")

    cache_writes = snap.get("cache_write_tokens") or {}
    lines.append(
        "# HELP daari_cache_write_tokens_total "
        "Provider cache-write tokens by TTL class "
        "(ttl=30m|12h|1h|unset)."
    )
    lines.append("# TYPE daari_cache_write_tokens_total counter")
    if not cache_writes:
        lines.append("daari_cache_write_tokens_total 0")
    else:
        for ttl, count in sorted(cache_writes.items()):
            lines.append(f"daari_cache_write_tokens_total{_labels(ttl=str(ttl))} {int(count)}")

    lines.append(
        "# HELP daari_cost_input_usd_total "
        "Cumulative input-side USD (billable + cached-read + cache-write, "
        "after service-tier / region / Anthropic speed multipliers)."
    )
    lines.append("# TYPE daari_cost_input_usd_total counter")
    if key_on:
        key_cost_in = snap.get("key_cost_input_usd") or {}
        if not key_cost_in:
            lines.append(f"daari_cost_input_usd_total{_labels(key='-')} 0.0")
        else:
            for key_id, amount in sorted(key_cost_in.items()):
                lines.append(
                    f"daari_cost_input_usd_total{_labels(key=str(key_id))} {float(amount)}"
                )
    else:
        lines.append(f"daari_cost_input_usd_total {float(snap.get('cost_input_usd') or 0.0)}")
    lines.append(
        "# HELP daari_cost_output_usd_total "
        "Cumulative output-side USD after the same multipliers; "
        "sums with daari_cost_input_usd_total to priced spend."
    )
    lines.append("# TYPE daari_cost_output_usd_total counter")
    if key_on:
        key_cost_out = snap.get("key_cost_output_usd") or {}
        if not key_cost_out:
            lines.append(f"daari_cost_output_usd_total{_labels(key='-')} 0.0")
        else:
            for key_id, amount in sorted(key_cost_out.items()):
                lines.append(
                    f"daari_cost_output_usd_total{_labels(key=str(key_id))} {float(amount)}"
                )
    else:
        lines.append(f"daari_cost_output_usd_total {float(snap.get('cost_output_usd') or 0.0)}")

    lines.append(
        "# HELP daari_server_tool_cost_usd_total "
        "Cumulative server-side tool fee USD by tool type "
        "(pricing.server_tools keys: web_search, file_search, …)."
    )
    lines.append("# TYPE daari_server_tool_cost_usd_total counter")
    tool_costs = snap.get("server_tool_cost_usd") or {}
    for tool, amount in sorted(tool_costs.items()):
        usd = float(amount or 0.0)
        if usd <= 0.0:
            continue
        lines.append(f"daari_server_tool_cost_usd_total{_labels(tool=str(tool))} {usd}")

    lines.append(
        "# HELP daari_regional_processing_applied_total Frontier requests billed "
        "at the OpenAI regional-processing 1.10x uplift, by residency pin "
        "(regional_processing_factor == 1.10 only)."
    )
    lines.append("# TYPE daari_regional_processing_applied_total counter")
    regional_applied = snap.get("regional_processing_applied") or {}
    for region, count in sorted(regional_applied.items()):
        lines.append(
            f"daari_regional_processing_applied_total{_labels(region=str(region))} {int(count)}"
        )
    lines.append(
        "# HELP daari_regional_processing_uplift_usd_total Cumulative USD surcharge "
        "attributable to the 1.10x regional-processing uplift "
        "(billed - billed / 1.10), by residency pin."
    )
    lines.append("# TYPE daari_regional_processing_uplift_usd_total counter")
    regional_usd = snap.get("regional_processing_uplift_usd") or {}
    for region, amount in sorted(regional_usd.items()):
        lines.append(
            f"daari_regional_processing_uplift_usd_total{_labels(region=str(region))} "
            f"{float(amount or 0.0)}"
        )

    lines.append(
        "# HELP daari_batch_discount_applied_total Frontier batch items billed "
        "at the provider batch discount, by provider."
    )
    lines.append("# TYPE daari_batch_discount_applied_total counter")
    for provider, count in sorted((snap.get("batch_discount_applied") or {}).items()):
        lines.append(
            f"daari_batch_discount_applied_total{_labels(provider=str(provider))} {int(count)}"
        )
    lines.append(
        "# HELP daari_batch_discount_usd_total Cumulative USD waived by the provider "
        "batch discount (billed / factor - billed), by provider."
    )
    lines.append("# TYPE daari_batch_discount_usd_total counter")
    for provider, amount in sorted((snap.get("batch_discount_usd") or {}).items()):
        lines.append(
            f"daari_batch_discount_usd_total{_labels(provider=str(provider))} "
            f"{float(amount or 0.0)}"
        )

    lines.append("# HELP daari_upstream_retries_total Transient upstream failures retried.")
    lines.append("# TYPE daari_upstream_retries_total counter")
    lines.append(f"daari_upstream_retries_total {snap.get('upstream_retries', 0)}")
    lines.append(
        "# HELP daari_http_5xx_failover_total Retries taken only because "
        "upstream.retry.failover_on_http_5xx made an HTTP 5xx outside the "
        "default RETRYABLE_STATUS set retryable, labeled by status."
    )
    lines.append("# TYPE daari_http_5xx_failover_total counter")
    hops = snap.get("http_5xx_failover") or {}
    if not hops:
        lines.append("daari_http_5xx_failover_total 0")
    else:
        for status, count in sorted(hops.items()):
            lines.append(f"daari_http_5xx_failover_total{_labels(status=str(status))} {int(count)}")
    lines.append(
        "# HELP daari_performance_alerts_total Performance spikes newly fired "
        "against the prior 7 days, by kind (spend, traffic, latency, error_rate)."
    )
    lines.append("# TYPE daari_performance_alerts_total counter")
    performance = snap.get("performance_alerts") or {}
    if not performance:
        lines.append("daari_performance_alerts_total 0")
    else:
        for kind, count in sorted(performance.items()):
            lines.append(f"daari_performance_alerts_total{_labels(kind=str(kind))} {int(count)}")
    lines.append(
        "# HELP daari_request_deadline_exceeded_total "
        "Requests that hit the wall-clock deadline before a tier succeeded."
    )
    lines.append("# TYPE daari_request_deadline_exceeded_total counter")
    lines.append(f"daari_request_deadline_exceeded_total {snap.get('deadline_exhausted', 0)}")
    lines.append(
        "# HELP daari_compact_to_fit_applied_total Chat histories actually "
        "trimmed before L6 (messages_before != messages_after)."
    )
    lines.append("# TYPE daari_compact_to_fit_applied_total counter")
    lines.append(f"daari_compact_to_fit_applied_total {snap.get('compact_to_fit_applied', 0)}")
    lines.append(
        "# HELP daari_compact_to_fit_tokens_dropped_total Estimated tokens "
        "removed by compact-to-fit before L6 (tokens_before - tokens_after)."
    )
    lines.append("# TYPE daari_compact_to_fit_tokens_dropped_total counter")
    lines.append(
        f"daari_compact_to_fit_tokens_dropped_total {snap.get('compact_to_fit_tokens_dropped', 0)}"
    )
    lines.append(
        "# HELP daari_responses_truncation_auto_total Responses truncation=auto "
        "requests whose oversized input was compacted to the serving-tier window."
    )
    lines.append("# TYPE daari_responses_truncation_auto_total counter")
    lines.append(
        f"daari_responses_truncation_auto_total {snap.get('responses_truncation_auto', 0)}"
    )
    lines.append(
        "# HELP daari_responses_truncation_rejected_total Responses requests "
        "rejected with context_length_exceeded (truncation disabled/omitted, "
        "or auto could not fit the window)."
    )
    lines.append("# TYPE daari_responses_truncation_rejected_total counter")
    lines.append(
        f"daari_responses_truncation_rejected_total {snap.get('responses_truncation_rejected', 0)}"
    )
    lines.append(
        "# HELP daari_responses_truncation_tokens_dropped_total Estimated tokens "
        "removed by Responses truncation=auto (tokens_before - tokens_after)."
    )
    lines.append("# TYPE daari_responses_truncation_tokens_dropped_total counter")
    lines.append(
        "daari_responses_truncation_tokens_dropped_total "
        f"{snap.get('responses_truncation_tokens_dropped', 0)}"
    )
    lines.append(
        "# HELP daari_auto_caching_applied_total Anthropic L6 hops where "
        "frontier.auto_caching injected top-level cache_control because the "
        "client sent none."
    )
    lines.append("# TYPE daari_auto_caching_applied_total counter")
    lines.append(f"daari_auto_caching_applied_total {snap.get('auto_caching_applied', 0)}")
    lines.append(
        "# HELP daari_auto_caching_client_preserved_total Anthropic L6 hops where "
        "a client-supplied top-level cache_control was forwarded verbatim "
        "(client wins over frontier.auto_caching)."
    )
    lines.append("# TYPE daari_auto_caching_client_preserved_total counter")
    lines.append(
        f"daari_auto_caching_client_preserved_total {snap.get('auto_caching_client_preserved', 0)}"
    )
    lines.append(
        "# HELP daari_stream_fallback_continue_total Streaming hops that "
        "continued on the next tier/slot after mid-stream upstream death."
    )
    lines.append("# TYPE daari_stream_fallback_continue_total counter")
    lines.append(f"daari_stream_fallback_continue_total {snap.get('stream_fallback_continue', 0)}")
    lines.append(
        "# HELP daari_virtual_model_failover_total Virtual-model candidate hops "
        "when a prior candidate was backend-unavailable or circuit-open."
    )
    lines.append("# TYPE daari_virtual_model_failover_total counter")
    lines.append(f"daari_virtual_model_failover_total {snap.get('virtual_model_failover', 0)}")
    lines.append(
        "# HELP daari_virtual_model_daily_quota_skip_total Virtual-model "
        "candidates skipped solely for model-scope daily rpd/tpd (not a client 429)."
    )
    lines.append("# TYPE daari_virtual_model_daily_quota_skip_total counter")
    lines.append(
        "daari_virtual_model_daily_quota_skip_total "
        f"{snap.get('virtual_model_daily_quota_skip', 0)}"
    )
    lines.append(
        "# HELP daari_virtual_model_selection_total Virtual-model candidate "
        "list orderings by mode (ordered|performance)."
    )
    lines.append("# TYPE daari_virtual_model_selection_total counter")
    selections = snap.get("virtual_model_selection") or {}
    if not selections:
        lines.append("daari_virtual_model_selection_total 0")
    else:
        for mode, count in sorted(selections.items()):
            lines.append(
                f"daari_virtual_model_selection_total{_labels(mode=str(mode))} {int(count)}"
            )
    lines.append(
        "# HELP daari_virtual_model_slo_demotion_total Performance-mode "
        "latency-SLO demotions (outcome=demoted|within). No virtual-model "
        "name label — names are operator-defined and unbounded; inventory "
        "snapshot already carries per-candidate slo_demoted."
    )
    lines.append("# TYPE daari_virtual_model_slo_demotion_total counter")
    slo_demotions = snap.get("virtual_model_slo_demotion") or {}
    if not slo_demotions:
        lines.append("daari_virtual_model_slo_demotion_total 0")
    else:
        for outcome, count in sorted(slo_demotions.items()):
            lines.append(
                f"daari_virtual_model_slo_demotion_total"
                f"{_labels(outcome=str(outcome))} {int(count)}"
            )
    lines.append(
        "# HELP daari_anthropic_message_thread_total Anthropic message-threads "
        "create/continue outcomes (kind=create|continue|continue_soft_ignored|"
        "continue_rejected). Fixed four-kind enum — no message-id labels."
    )
    lines.append("# TYPE daari_anthropic_message_thread_total counter")
    thread_kinds = snap.get("anthropic_message_thread") or {}
    if not thread_kinds:
        lines.append("daari_anthropic_message_thread_total 0")
    else:
        for kind, count in sorted(thread_kinds.items()):
            lines.append(
                f"daari_anthropic_message_thread_total{_labels(kind=str(kind))} {int(count)}"
            )
    lines.append(
        "# HELP daari_signal_override_total routing.signal_overrides matches "
        "that applied a category / max_tier / tier_pin lever."
    )
    lines.append("# TYPE daari_signal_override_total counter")
    signal_overrides = snap.get("signal_override") or {}
    if not signal_overrides:
        lines.append("daari_signal_override_total 0")
    else:
        for key, count in sorted(signal_overrides.items()):
            raw = str(key)
            if ":" in raw:
                rule, scope = raw.rsplit(":", 1)
                if scope not in {"key", "team", "global"}:
                    rule, scope = raw, "global"
            else:
                rule, scope = raw, "global"
            lines.append(
                f"daari_signal_override_total{_labels(rule=rule, scope=scope)} {int(count)}"
            )
    lines.append(
        "# HELP daari_mcp_grant_denied_total MCP initialize, tools/list, or "
        "tools/call rejected because the virtual key has no MCP grant."
    )
    lines.append("# TYPE daari_mcp_grant_denied_total counter")
    lines.append(f"daari_mcp_grant_denied_total {snap.get('mcp_grant_denied', 0)}")
    lines.append(
        "# HELP daari_agent_access_denied_total Responses multi_agent rejected "
        "because the virtual key has no agent grant under "
        "agent_access_default_deny."
    )
    lines.append("# TYPE daari_agent_access_denied_total counter")
    lines.append(f"daari_agent_access_denied_total {snap.get('agent_access_denied', 0)}")
    lines.append(
        "# HELP daari_frontier_binding_total Team/key BYOK frontier bindings "
        "consumed at L6 (source=key|team, outcome=signed|pin_unmatched|"
        "unresolvable|exclusive_miss|byok_only_skip|byok_only_miss|"
        "is_required_skip|is_required_miss). "
        "Global-key traffic does not count; no tenant labels."
    )
    lines.append("# TYPE daari_frontier_binding_total counter")
    bindings = snap.get("frontier_binding") or {}
    if not bindings:
        lines.append("daari_frontier_binding_total 0")
    else:
        for key, count in sorted(bindings.items()):
            raw = str(key)
            source, _, outcome = raw.partition(":")
            if not outcome:
                source, outcome = "-", raw
            lines.append(
                f"daari_frontier_binding_total"
                f"{_labels(source=source, outcome=outcome)} {int(count)}"
            )

    lines.append(
        "# HELP daari_finish_reason_total Settled chat, messages, and responses "
        "turns by honest finish_reason / stop_reason (stop, tool_calls, length, "
        "pause_turn, refusal, content_filter; max_tokens / end_turn / tool_use / "
        "stop_sequence collapse onto those labels so truncation, pause, and "
        "refusal stay distinct from a finished stop). Unknown tokens bucket as "
        "other. One increment per finalized non-stream response or stream terminal."
    )
    lines.append("# TYPE daari_finish_reason_total counter")
    finish_reasons = snap.get("finish_reason") or {}
    if not finish_reasons:
        lines.append("daari_finish_reason_total 0")
    else:
        for reason, count in sorted(finish_reasons.items()):
            lines.append(f"daari_finish_reason_total{_labels(reason=str(reason))} {int(count)}")

    lines.append(
        "# HELP daari_tier_shadow_samples_total Local-tier answers replayed at a "
        "comparison tier, by whether the answers agreed."
    )
    lines.append("# TYPE daari_tier_shadow_samples_total counter")
    shadow = snap.get("tier_shadow") or {}
    for key, label in (("agree", "true"), ("disagree", "false")):
        if key in shadow:
            lines.append(f"daari_tier_shadow_samples_total{_labels(agreed=label)} {shadow[key]}")

    lines.append("# HELP daari_guardrail_trips_total Guardrail actions taken.")
    lines.append("# TYPE daari_guardrail_trips_total counter")
    for key, count in snap["guardrails"].items():
        if ":" in str(key):
            action, kind = str(key).split(":", 1)
        else:
            # Legacy action-only keys from older snapshots / callers.
            action, kind = str(key), "deny"
        lines.append(f"daari_guardrail_trips_total{_labels(action=action, kind=kind)} {count}")

    lines.append("# HELP daari_boundary_decisions_total Product-boundary classifications.")
    lines.append("# TYPE daari_boundary_decisions_total counter")
    for key, count in (snap.get("boundaries") or {}).items():
        if ":" in key:
            stage, label = key.split(":", 1)
        else:
            stage, label = "unknown", key
        lines.append(f"daari_boundary_decisions_total{_labels(stage=stage, label=label)} {count}")

    lines.append(
        "# HELP daari_request_latency_ms Request latency histogram in milliseconds, by tier."
    )
    lines.append("# TYPE daari_request_latency_ms histogram")
    for tier, stats in snap["tiers"].items():
        buckets = stats.get("latency_buckets") or {}
        cumulative = 0
        for bound in LATENCY_BUCKETS_MS:
            cumulative += buckets.get(bound, 0)
            lines.append(
                f"daari_request_latency_ms_bucket{_labels(tier=tier, le=str(bound))} {cumulative}"
            )
        cumulative += buckets.get("+Inf", 0)
        lines.append(f"daari_request_latency_ms_bucket{_labels(tier=tier, le='+Inf')} {cumulative}")
        lines.append(
            f"daari_request_latency_ms_sum{_labels(tier=tier)} {stats['total_latency_ms']}"
        )
        lines.append(f"daari_request_latency_ms_count{_labels(tier=tier)} {stats['count']}")

    ttft = snap.get("ttft") or {}
    if ttft:
        lines.append(
            "# HELP daari_ttft_ms Stream time-to-first-token histogram in milliseconds, by tier."
        )
        lines.append("# TYPE daari_ttft_ms histogram")
        for tier, stats in ttft.items():
            buckets = stats.get("buckets") or {}
            cumulative = 0
            for bound in TTFT_BUCKETS_MS:
                cumulative += buckets.get(bound, 0)
                lines.append(
                    f"daari_ttft_ms_bucket{_labels(tier=tier, le=str(bound))} {cumulative}"
                )
            cumulative += buckets.get("+Inf", 0)
            lines.append(f"daari_ttft_ms_bucket{_labels(tier=tier, le='+Inf')} {cumulative}")
            lines.append(f"daari_ttft_ms_sum{_labels(tier=tier)} {stats['total_ttft_ms']}")
            lines.append(f"daari_ttft_ms_count{_labels(tier=tier)} {stats['count']}")

    if budget_state is not None:
        lines.append("# HELP daari_frontier_spend_usd Estimated frontier spend in USD.")
        lines.append("# TYPE daari_frontier_spend_usd gauge")
        daily = float(budget_state.get("daily_spend_usd") or 0.0)
        monthly = float(budget_state.get("monthly_spend_usd") or 0.0)
        lines.append(f"daari_frontier_spend_usd{_labels(window='daily')} {daily}")
        lines.append(f"daari_frontier_spend_usd{_labels(window='monthly')} {monthly}")
        lines.append("# HELP daari_frontier_budget_usd Configured frontier budget in USD.")
        lines.append("# TYPE daari_frontier_budget_usd gauge")
        lines.append(
            f"daari_frontier_budget_usd{_labels(window='daily')} "
            f"{float(budget_state.get('daily_budget_usd') or 0.0)}"
        )
        lines.append(
            f"daari_frontier_budget_usd{_labels(window='monthly')} "
            f"{float(budget_state.get('monthly_budget_usd') or 0.0)}"
        )
        state = str(budget_state.get("state") or "ok")
        lines.append("# HELP daari_frontier_budget_state Budget state as a one-hot gauge.")
        lines.append("# TYPE daari_frontier_budget_state gauge")
        for candidate in ("ok", "soft", "exceeded"):
            lines.append(
                f"daari_frontier_budget_state{_labels(state=candidate)} "
                f"{1 if candidate == state else 0}"
            )

    if team_budgets:
        lines.append("# HELP daari_team_budget_remaining_usd Team USD budget remaining by window.")
        lines.append("# TYPE daari_team_budget_remaining_usd gauge")
        lines.append("# HELP daari_team_budget_limit_usd Team USD budget limit by window.")
        lines.append("# TYPE daari_team_budget_limit_usd gauge")
        lines.append(
            "# HELP daari_team_budget_remaining_hours Hours until the team budget window resets."
        )
        lines.append("# TYPE daari_team_budget_remaining_hours gauge")
        for row in team_budgets:
            team = str(row.get("team") or "unknown")
            window = str(row.get("window") or "day")
            labels = _labels(team=team, window=window)
            lines.append(
                f"daari_team_budget_remaining_usd{labels} {float(row.get('remaining_usd') or 0.0)}"
            )
            lines.append(
                f"daari_team_budget_limit_usd{labels} {float(row.get('limit_usd') or 0.0)}"
            )
            if "remaining_hours" in row:
                lines.append(
                    f"daari_team_budget_remaining_hours{labels} "
                    f"{float(row.get('remaining_hours') or 0.0)}"
                )

    if false_hit_rate is not None:
        lines.append("# HELP daari_cache_false_hit_rate Shadow-sampled L1 false-hit rate (0..1).")
        lines.append("# TYPE daari_cache_false_hit_rate gauge")
        lines.append(f"daari_cache_false_hit_rate {float(false_hit_rate)}")

    if rate_limit is not None:
        lines.append("# HELP daari_rate_limit_limit Configured rate / concurrency limits.")
        lines.append("# TYPE daari_rate_limit_limit gauge")
        lines.append(
            f"daari_rate_limit_limit{_labels(kind='rpm')} {int(rate_limit.get('rpm_limit') or 0)}"
        )
        lines.append(
            f"daari_rate_limit_limit{_labels(kind='tpm')} {int(rate_limit.get('tpm_limit') or 0)}"
        )
        lines.append("# HELP daari_rate_limit_in_flight Current in-flight requests.")
        lines.append("# TYPE daari_rate_limit_in_flight gauge")
        lines.append(f"daari_rate_limit_in_flight {int(rate_limit.get('in_flight') or 0)}")
        lines.append("# HELP daari_rate_limit_in_flight_max Configured in-flight cap.")
        lines.append("# TYPE daari_rate_limit_in_flight_max gauge")
        lines.append(f"daari_rate_limit_in_flight_max {int(rate_limit.get('in_flight_max') or 0)}")
        lines.append("# HELP daari_rate_limit_queued Requests waiting on the concurrency gate.")
        lines.append("# TYPE daari_rate_limit_queued gauge")
        lines.append(f"daari_rate_limit_queued {int(rate_limit.get('queued') or 0)}")
        lines.append(
            "# HELP daari_rate_limit_degraded 1 when Redis rate-limit counting has"
            " fallen back (sqlite_fallback) or fail-opened."
        )
        lines.append("# TYPE daari_rate_limit_degraded gauge")
        degraded = bool(rate_limit.get("degraded"))
        mode = str(rate_limit.get("degrade_mode") or "")
        for candidate in ("sqlite_fallback", "fail_open"):
            value = 1 if degraded and mode == candidate else 0
            lines.append(f"daari_rate_limit_degraded{_labels(mode=candidate)} {value}")

    if budget_degrade is not None:
        lines.append(
            "# HELP daari_budget_degraded 1 when usage-ledger spend reads failed"
            " and budget pre-checks soft-allow."
        )
        lines.append("# TYPE daari_budget_degraded gauge")
        degraded_budget = bool(budget_degrade.get("degraded"))
        budget_mode = str(budget_degrade.get("degrade_mode") or "")
        for candidate in ("soft_allow",):
            value = 1 if degraded_budget and budget_mode == candidate else 0
            lines.append(f"daari_budget_degraded{_labels(mode=candidate)} {value}")

    if schema_ok is not None:
        lines.append(
            "# HELP daari_schema_ok 1 when configured store backends (SQLite and"
            " Postgres) match the running build; 0 when any SQLite file lags"
            " STORE_SCHEMA_VERSIONS or a Postgres store is missing required"
            " tables/columns."
        )
        lines.append("# TYPE daari_schema_ok gauge")
        lines.append(f"daari_schema_ok {1 if schema_ok else 0}")

    if team_rate_limits:
        lines.append(
            "# HELP daari_team_rate_limit_remaining Team RPM/TPM/RPD/TPD remaining in the current window."
        )
        lines.append("# TYPE daari_team_rate_limit_remaining gauge")
        lines.append("# HELP daari_team_rate_limit_limit Configured team RPM/TPM/RPD/TPD ceilings.")
        lines.append("# TYPE daari_team_rate_limit_limit gauge")
        for row in team_rate_limits:
            team = str(row.get("team") or "unknown")
            kind = str(row.get("kind") or "rpm")
            labels = _labels(team=team, kind=kind, scope="team")
            lines.append(
                f"daari_team_rate_limit_remaining{labels} {int(row.get('remaining') or 0)}"
            )
            lines.append(f"daari_team_rate_limit_limit{labels} {int(row.get('limit') or 0)}")

    if key_rate_limits:
        lines.append(
            "# HELP daari_key_rate_limit_remaining Virtual-key RPD/TPD remaining in the current UTC day."
        )
        lines.append("# TYPE daari_key_rate_limit_remaining gauge")
        lines.append("# HELP daari_key_rate_limit_limit Configured virtual-key RPD/TPD ceilings.")
        lines.append("# TYPE daari_key_rate_limit_limit gauge")
        for row in key_rate_limits:
            key = str(row.get("key") or "unknown")
            kind = str(row.get("kind") or "rpd")
            labels = _labels(key=key, kind=kind)
            lines.append(f"daari_key_rate_limit_remaining{labels} {int(row.get('remaining') or 0)}")
            lines.append(f"daari_key_rate_limit_limit{labels} {int(row.get('limit') or 0)}")

    if in_flight_scopes:
        lines.append(
            "# HELP daari_in_flight Current in-flight requests for a scoped concurrency cap."
        )
        lines.append("# TYPE daari_in_flight gauge")
        lines.append(
            "# HELP daari_in_flight_max Configured in-flight cap for a key, team, or model."
        )
        lines.append("# TYPE daari_in_flight_max gauge")
        for row in in_flight_scopes:
            scope = str(row.get("scope") or "unknown")
            sid = str(row.get("id") or "unknown")
            labels = _labels(scope=scope, id=sid)
            lines.append(f"daari_in_flight{labels} {int(row.get('used') or 0)}")
            lines.append(f"daari_in_flight_max{labels} {int(row.get('limit') or 0)}")

    if virtual_keys is not None:
        from daari.auth.virtual_keys import KEY_EXPIRY_BUCKETS

        lines.append(
            "# HELP daari_virtual_keys Virtual keys by lifecycle status "
            "(active|expired|expiring_soon|revoked)."
        )
        lines.append("# TYPE daari_virtual_keys gauge")
        for status in KEY_EXPIRY_BUCKETS:
            lines.append(
                f"daari_virtual_keys{_labels(status=status)} {int(virtual_keys.get(status) or 0)}"
            )

    if anthropic_enforced_profiles is not None:
        lines.append(
            "# HELP daari_anthropic_enforced_profiles "
            "Mapped Anthropic user profiles currently restricted or banned (#1866)."
        )
        lines.append("# TYPE daari_anthropic_enforced_profiles gauge")
        lines.append(f"daari_anthropic_enforced_profiles {int(anthropic_enforced_profiles)}")

    pool = backend_pool or {}
    backends = list(pool.get("backends") or [])
    recorded = snap.get("backends") or {}
    if backends or recorded:
        lines.append("# HELP daari_backend_up 1 if the local backend last health-check succeeded.")
        lines.append("# TYPE daari_backend_up gauge")
        lines.append("# HELP daari_backend_outstanding In-flight requests on this backend.")
        lines.append("# TYPE daari_backend_outstanding gauge")
        lines.append("# HELP daari_backend_requests_total Requests served by this backend.")
        lines.append("# TYPE daari_backend_requests_total counter")
        seen: set[str] = set()
        for entry in backends:
            backend_id = str(entry.get("id") or "unknown")
            seen.add(backend_id)
            circuit = str(entry.get("circuit") or "closed")
            labels = _labels(backend=backend_id, circuit=circuit)
            lines.append(f"daari_backend_up{labels} {1 if entry.get('healthy') else 0}")
            lines.append(f"daari_backend_outstanding{labels} {int(entry.get('outstanding') or 0)}")
            count = int(entry.get("requests") or recorded.get(backend_id) or 0)
            lines.append(f"daari_backend_requests_total{labels} {count}")
        for backend_id, count in recorded.items():
            if backend_id in seen:
                continue
            lines.append(
                f"daari_backend_requests_total{_labels(backend=backend_id, circuit='closed')} "
                f"{int(count)}"
            )

    alerts = snap.get("budget_alerts") or {}
    if alerts:
        lines.append(
            "# HELP daari_budget_alerts_total Budget threshold crossings notified, by scope and threshold."
        )
        lines.append("# TYPE daari_budget_alerts_total counter")
        for key, count in alerts.items():
            scope, _, threshold = str(key).partition(":")
            lines.append(
                f"daari_budget_alerts_total{_labels(scope=scope, threshold=threshold)} {int(count)}"
            )

    responses_webhooks = snap.get("responses_webhooks") or {}
    if responses_webhooks:
        lines.append(
            "# HELP daari_responses_webhooks_total Background Responses completion "
            "webhook deliveries, by result (ok, error, skipped, deduped)."
        )
        lines.append("# TYPE daari_responses_webhooks_total counter")
        for result, count in sorted(responses_webhooks.items()):
            lines.append(f"daari_responses_webhooks_total{_labels(result=result)} {int(count)}")

    jobs_reclaimed = int(snap.get("responses_jobs_reclaimed") or 0)
    if jobs_reclaimed:
        lines.append(
            "# HELP daari_responses_jobs_reclaimed_total Background Responses jobs "
            "marked failed after an expired owner lease (orphan reclaim)."
        )
        lines.append("# TYPE daari_responses_jobs_reclaimed_total counter")
        lines.append(f"daari_responses_jobs_reclaimed_total {jobs_reclaimed}")

    at_rest_decrypt = snap.get("at_rest_decrypt_failures") or {}
    if at_rest_decrypt:
        lines.append(
            "# HELP daari_at_rest_decrypt_failures_total At-rest ciphertext open "
            "failures (wrong/missing key or AEAD auth), by store."
        )
        lines.append("# TYPE daari_at_rest_decrypt_failures_total counter")
        for store, count in sorted(at_rest_decrypt.items()):
            lines.append(
                f"daari_at_rest_decrypt_failures_total{_labels(store=str(store))} {int(count)}"
            )

    offline_egress = snap.get("offline_egress_refused") or {}
    if offline_egress:
        lines.append(
            "# HELP daari_offline_egress_refused_total Off-box egress attempts "
            "refused while security.offline_mode is enabled, by surface."
        )
        lines.append("# TYPE daari_offline_egress_refused_total counter")
        for surface, count in sorted(offline_egress.items()):
            lines.append(
                f"daari_offline_egress_refused_total{_labels(surface=str(surface))} "
                f"{int(count)}"
            )

    batch_webhooks = snap.get("batch_webhooks") or {}
    if batch_webhooks:
        lines.append(
            "# HELP daari_batch_webhooks_total /v1/batches completion webhook "
            "deliveries, by result (ok, error, skipped, deduped)."
        )
        lines.append("# TYPE daari_batch_webhooks_total counter")
        for result, count in sorted(batch_webhooks.items()):
            lines.append(f"daari_batch_webhooks_total{_labels(result=result)} {int(count)}")

    org_enforcement_webhooks = snap.get("org_enforcement_webhooks") or {}
    if org_enforcement_webhooks:
        lines.append(
            "# HELP daari_org_enforcement_webhooks_total Anthropic org enforcement "
            "webhook ingest outcomes (ingested, ignored, unauthorized, duplicate)."
        )
        lines.append("# TYPE daari_org_enforcement_webhooks_total counter")
        for result, count in sorted(org_enforcement_webhooks.items()):
            lines.append(
                f"daari_org_enforcement_webhooks_total{_labels(result=result)} {int(count)}"
            )

    soft_warnings = snap.get("soft_warnings") or {}
    if soft_warnings:
        lines.append(
            "# HELP daari_soft_warnings_total Soft-band warnings before hard 402/429, by kind."
        )
        lines.append("# TYPE daari_soft_warnings_total counter")
        for kind, count in soft_warnings.items():
            lines.append(f"daari_soft_warnings_total{_labels(kind=kind)} {int(count)}")

    auth_grace = int(snap.get("auth_grace_served") or 0)
    if auth_grace:
        lines.append(
            "# HELP daari_auth_grace_served_total Virtual-key resolves served from "
            "in-process last-known-good cache during Postgres blips."
        )
        lines.append("# TYPE daari_auth_grace_served_total counter")
        lines.append(f"daari_auth_grace_served_total {auth_grace}")

    admission_priority = snap.get("admission_priority") or {}
    if admission_priority:
        lines.append(
            "# HELP daari_admission_priority_total X-Daari-Priority admission "
            "outcomes (raised|lowered|ignored|baseline)."
        )
        lines.append("# TYPE daari_admission_priority_total counter")
        for outcome, count in admission_priority.items():
            lines.append(
                f"daari_admission_priority_total{_labels(outcome=str(outcome))} {int(count)}"
            )

    phonon_coerced = snap.get("tts_phonon_format_coerced") or {}
    if phonon_coerced:
        lines.append(
            "# HELP daari_tts_phonon_format_coerced_total "
            "Phonon TTS response_format rewrites (unsupported OpenAI formats → wav/pcm)."
        )
        lines.append("# TYPE daari_tts_phonon_format_coerced_total counter")
        for key, count in sorted(phonon_coerced.items()):
            requested, _, served = str(key).partition(":")
            lines.append(
                f"daari_tts_phonon_format_coerced_total"
                f"{_labels(requested=requested, served=served)} {int(count)}"
            )

    tts_requests = snap.get("tts_requests") or {}
    if tts_requests:
        lines.append(
            "# HELP daari_tts_requests_total "
            "Successful TTS speech finalize requests by voice and format."
        )
        lines.append("# TYPE daari_tts_requests_total counter")
        for key, count in sorted(tts_requests.items()):
            voice, _, fmt = str(key).partition(":")
            lines.append(f"daari_tts_requests_total{_labels(voice=voice, format=fmt)} {int(count)}")

    tts_audio_bytes = snap.get("tts_audio_bytes") or {}
    if tts_audio_bytes:
        lines.append(
            "# HELP daari_tts_audio_bytes_total "
            "Audio bytes returned by successful TTS speech finalize, by voice and format."
        )
        lines.append("# TYPE daari_tts_audio_bytes_total counter")
        for key, total in sorted(tts_audio_bytes.items()):
            voice, _, fmt = str(key).partition(":")
            lines.append(
                f"daari_tts_audio_bytes_total{_labels(voice=voice, format=fmt)} {int(total)}"
            )

    rejects = snap.get("rejects") or {}
    if rejects:
        lines.append(
            "# HELP daari_rejects_total Hard 400/402/403/429/410/413 denials, by kind "
            "(budget, request_quota, rate_limit, body_too_large, auth_throttled, "
            "retired, service_tier_not_allowed, zdr_retention_required)."
        )
        lines.append("# TYPE daari_rejects_total counter")
        for kind, count in rejects.items():
            lines.append(f"daari_rejects_total{_labels(kind=kind)} {int(count)}")

    reservation_denied = int(snap.get("budget_reservation_denied") or 0)
    if reservation_denied:
        lines.append(
            "# HELP daari_budget_reservation_denied_total "
            "Admissions denied because settled plus in-flight reserved spend "
            "would exceed a USD budget window (#2198)."
        )
        lines.append("# TYPE daari_budget_reservation_denied_total counter")
        lines.append(f"daari_budget_reservation_denied_total {reservation_denied}")

    ttft_prefs = snap.get("ttft_preferences") or {}
    if ttft_prefs:
        lines.append(
            "# HELP daari_ttft_preference_total TTFT-aware routing rewrote the "
            "heuristic local tier pick, by from/to."
        )
        lines.append("# TYPE daari_ttft_preference_total counter")
        for key, count in sorted(ttft_prefs.items()):
            from_tier, _, to_tier = str(key).partition(":")
            lines.append(
                f"daari_ttft_preference_total{_labels(**{'from': from_tier, 'to': to_tier})} "
                f"{int(count)}"
            )

    mcp_calls = snap.get("mcp_tool_calls") or {}
    if mcp_calls:
        lines.append(
            "# HELP daari_mcp_tool_calls_total MCP ingress/proxy tools/call outcomes "
            "by tool and outcome (ok, deny, error, guardrail)."
        )
        lines.append("# TYPE daari_mcp_tool_calls_total counter")
        for key, count in sorted(mcp_calls.items()):
            tool, _, outcome = str(key).partition(":")
            lines.append(
                f"daari_mcp_tool_calls_total{_labels(tool=tool, outcome=outcome)} {int(count)}"
            )

    mcp_tasks = snap.get("mcp_tasks") or {}
    if mcp_tasks:
        lines.append(
            "# HELP daari_mcp_tasks_total MCP task lifecycle outcomes "
            "(created, polled, cancelled, completed, failed)."
        )
        lines.append("# TYPE daari_mcp_tasks_total counter")
        for outcome, count in sorted(mcp_tasks.items()):
            lines.append(f"daari_mcp_tasks_total{_labels(outcome=str(outcome))} {int(count)}")

    mcp_egress = snap.get("mcp_egress") or {}
    if mcp_egress:
        lines.append(
            "# HELP daari_mcp_egress_total MCP egress outcomes by server, "
            "outcome, and circuit-breaker state."
        )
        lines.append("# TYPE daari_mcp_egress_total counter")
        for key, count in sorted(mcp_egress.items()):
            server, _, rest = str(key).partition(":")
            outcome, _, circuit = rest.partition(":")
            lines.append(
                f"daari_mcp_egress_total"
                f"{_labels(server=server, outcome=outcome, circuit=circuit or 'closed')} "
                f"{int(count)}"
            )

    mcp_trunc = snap.get("mcp_egress_result_truncated") or {}
    if mcp_trunc:
        lines.append(
            "# HELP daari_mcp_egress_result_truncated_total MCP egress tools/call "
            "results truncated at max_result_chars (#2180)."
        )
        lines.append("# TYPE daari_mcp_egress_result_truncated_total counter")
        for server, count in sorted(mcp_trunc.items()):
            lines.append(
                f"daari_mcp_egress_result_truncated_total{_labels(server=str(server))} {int(count)}"
            )

    mcp_pii = snap.get("mcp_egress_pii_scrubbed") or {}
    if mcp_pii:
        lines.append(
            "# HELP daari_mcp_egress_pii_scrubbed_total PII values scrubbed from "
            "outbound MCP tools/call arguments, by type (#2783)."
        )
        lines.append("# TYPE daari_mcp_egress_pii_scrubbed_total counter")
        for kind, count in sorted(mcp_pii.items()):
            lines.append(
                f"daari_mcp_egress_pii_scrubbed_total{_labels(kind=str(kind))} {int(count)}"
            )

    systemone_breaker = snap.get("systemone_breaker") or {}
    if systemone_breaker:
        lines.append(
            "# HELP daari_systemone_breaker_total Systemone upstream circuit "
            "breaker events (open, trip, reject)."
        )
        lines.append("# TYPE daari_systemone_breaker_total counter")
        for event, count in sorted(systemone_breaker.items()):
            lines.append(f"daari_systemone_breaker_total{_labels(event=str(event))} {int(count)}")

    breaker_events = snap.get("breaker_events") or {}
    if breaker_events:
        lines.append(
            "# HELP daari_breaker_total Circuit breaker events by family "
            "(frontier, local_pool, mcp_egress, systemone)."
        )
        lines.append("# TYPE daari_breaker_total counter")
        for key, count in sorted(breaker_events.items()):
            family, _, event = str(key).partition(":")
            lines.append(
                f"daari_breaker_total"
                f"{_labels(family=family or 'unknown', event=event or 'trip')} "
                f"{int(count)}"
            )

    systemone_state = snap.get("systemone_breaker_state") or []
    if systemone_state:
        lines.append(
            "# HELP daari_systemone_breaker_state Systemone upstream circuit "
            "breaker state (1=open, 0=closed/half_open)."
        )
        lines.append("# TYPE daari_systemone_breaker_state gauge")
        for row in systemone_state:
            if not isinstance(row, dict):
                continue
            base = str(row.get("base") or "systemone")
            state = str(row.get("state") or "closed")
            value = 1 if state == "open" else 0
            lines.append(f"daari_systemone_breaker_state{_labels(base=base, state=state)} {value}")

    breaker_state = snap.get("breaker_state") or []
    if breaker_state:
        lines.append(
            "# HELP daari_breaker_state Circuit breaker open state by family "
            "and target (1=open, 0=closed/half_open)."
        )
        lines.append("# TYPE daari_breaker_state gauge")
        for row in breaker_state:
            if not isinstance(row, dict):
                continue
            family = str(row.get("family") or "unknown")
            target = str(row.get("target") or row.get("base") or "default")
            state = str(row.get("state") or "closed")
            value = 1 if state == "open" else 0
            lines.append(
                f"daari_breaker_state{_labels(family=family, target=target, state=state)} {value}"
            )

    cancelled = snap.get("cancelled") or {}
    if cancelled:
        lines.append("# HELP daari_cancelled_requests_total Client-abandoned requests, by phase.")
        lines.append("# TYPE daari_cancelled_requests_total counter")
        for phase, count in sorted(cancelled.items()):
            lines.append(f"daari_cancelled_requests_total{_labels(phase=phase)} {int(count)}")

    classifier = snap.get("decision_classifier") or {}
    if classifier:
        lines.append(
            "# HELP daari_decision_classifier_total Optional /v1/systemone "
            "difficulty hop outcomes "
            "(success, heuristic_fallback, error, skipped)."
        )
        lines.append("# TYPE daari_decision_classifier_total counter")
        for outcome, count in sorted(classifier.items()):
            lines.append(
                f"daari_decision_classifier_total{_labels(outcome=str(outcome))} {int(count)}"
            )

    clf_latency = snap.get("decision_classifier_latency") or {}
    if clf_latency and int(clf_latency.get("count") or 0) > 0:
        lines.append(
            "# HELP daari_decision_classifier_latency_ms Optional /v1/systemone "
            "difficulty hop latency in milliseconds."
        )
        lines.append("# TYPE daari_decision_classifier_latency_ms histogram")
        buckets = clf_latency.get("buckets") or {}
        cumulative = 0
        for bound in DECISION_CLASSIFIER_LATENCY_BUCKETS_MS:
            cumulative += buckets.get(bound, 0)
            lines.append(
                f"daari_decision_classifier_latency_ms_bucket{_labels(le=str(bound))} {cumulative}"
            )
        cumulative += buckets.get("+Inf", 0)
        lines.append(
            f"daari_decision_classifier_latency_ms_bucket{_labels(le='+Inf')} {cumulative}"
        )
        lines.append(
            f"daari_decision_classifier_latency_ms_sum {int(clf_latency.get('total_ttft_ms') or 0)}"
        )
        lines.append(
            f"daari_decision_classifier_latency_ms_count {int(clf_latency.get('count') or 0)}"
        )

    return "\n".join(lines) + "\n"
