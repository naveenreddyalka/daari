from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from threading import Lock
from typing import Any

# Prometheus histogram upper bounds (ms). Keep sorted; +Inf is implicit.
LATENCY_BUCKETS_MS: tuple[float, ...] = (5, 25, 50, 100, 250, 500, 1000, 2500, 5000, 10000)
# TTFT tends to be shorter than full request latency; reuse the same bounds.
TTFT_BUCKETS_MS: tuple[float, ...] = LATENCY_BUCKETS_MS
# Decision-classifier hop latency (#1452); same bounds as request latency.
DECISION_CLASSIFIER_LATENCY_BUCKETS_MS: tuple[float, ...] = LATENCY_BUCKETS_MS

DECISION_CLASSIFIER_OUTCOMES = frozenset({"success", "heuristic_fallback", "error", "skipped"})

# Bounded TTL classes for cache-write token counters (#1872).
CACHE_WRITE_TTL_LABELS = frozenset({"30m", "12h", "1h", "unset"})


def cache_write_ttl_label(ttl: str | None) -> str:
    """Map request cache TTL to a low-cardinality Prometheus label (#1872)."""
    label = (ttl or "").strip().lower()
    if label in ("30m", "12h", "1h"):
        return label
    return "unset"


# Honest finish_reason / stop_reason labels (#2338). ``other`` bounds unknowns.
_FINISH_REASON_LABELS = frozenset(
    {
        "stop",
        "tool_calls",
        "length",
        "pause_turn",
        "refusal",
        "content_filter",
        "schema_enforcement_failed",
        "server_timeout",
        "model_context_window_exceeded",
        "other",
    }
)
# Anthropic stop_reason (and Ollama max_tokens) → OpenAI-shaped finish_reason.
_FINISH_REASON_ALIASES = {
    "end_turn": "stop",
    "stop_sequence": "stop",
    "max_tokens": "length",
    "tool_use": "tool_calls",
}


def _finish_reason_label(reason: str | None) -> str:
    """Bucket a settled finish_reason or stop_reason. Blank is the wire default."""
    token = (reason or "").strip().lower()
    if not token:
        return "stop"
    token = _FINISH_REASON_ALIASES.get(token, token)
    if token not in _FINISH_REASON_LABELS:
        return "other"
    return token


# Prometheus modality label values (#1106).
MODALITIES = frozenset(
    {
        "chat",
        "embed",
        "tts",
        "asr",
        "images",
        "moderations",
        "rerank",
        "systemone",
        "decisions",
        "ocr",
        "mcp",
    }
)

# GenAI semantic-convention operation.name per modality.
GENAI_OPERATION_NAMES: dict[str, str] = {
    "chat": "chat",
    "embed": "embeddings",
    "tts": "text_to_speech",
    "asr": "transcription",
    "images": "image_generation",
    "moderations": "moderation",
    "rerank": "rerank",
    "systemone": "systemone",
    "decisions": "decisions",
    "ocr": "ocr",
    "mcp": "mcp",
}


def cache_invalidate_scope(
    *,
    model: str | None = None,
    entry_hash: str | None = None,
    team_id: str | None = None,
    key_id: str | None = None,
    speed: str | None = None,
) -> str:
    """Bounded scope label for admin cache invalidate metrics (#1639)."""
    if entry_hash:
        return "hash"
    if model:
        return "model"
    if team_id:
        return "team"
    if key_id:
        return "key"
    if speed:
        return "speed"
    return "all"


def infer_modality(tier: str, modality: str | None = None) -> str:
    """Map a metrics tier (or explicit tag) to a stable modality label."""
    if modality and modality in MODALITIES:
        return modality
    t = (tier or "").strip().lower()
    if t == "embed":
        return "embed"
    if t == "tts":
        return "tts"
    if t.startswith("asr"):
        return "asr"
    if t == "images":
        return "images"
    if t == "moderations":
        return "moderations"
    if t == "rerank":
        return "rerank"
    if t == "systemone":
        return "systemone"
    if t == "decisions":
        return "decisions"
    if t == "ocr":
        return "ocr"
    if t == "mcp":
        return "mcp"
    return "chat"


def genai_operation_name(modality: str | None = None, *, tier: str = "") -> str:
    return GENAI_OPERATION_NAMES.get(infer_modality(tier, modality), "chat")


def error_status_label(status: int | str | None = None) -> str:
    """Bounded HTTP status label for ``daari_errors_total`` (#1661).

    Unlabeled / invalid call sites bucket as ``"0"`` (unknown).
    """
    if status is None or status == "":
        return "0"
    try:
        code = int(status)
    except (TypeError, ValueError):
        return "0"
    if code < 100 or code > 599:
        return "0"
    return str(code)


def _is_server_error_status(status: int | str | None) -> bool:
    """True for HTTP 5xx. Unlabeled errors are not performance-spike samples."""
    if isinstance(status, bool) or not isinstance(status, (int, str)):
        return False
    try:
        code = int(status)
    except ValueError:
        return False
    return 500 <= code <= 599


def team_metric_label(team: str | None, *, allowed: frozenset[str] | None = None) -> str:
    """Bounded ``team`` label for opt-in request/error series (#1997).

    Empty / unknown / not-in-allowlist values collapse to ``"-"`` so scrapers
    never see unbounded request-input cardinality.
    """
    raw = (team or "").strip()
    if not raw:
        return "-"
    if allowed is not None and raw not in allowed:
        return "-"
    return raw


KEY_METRICS_OVERFLOW = "-overflow"
KEY_METRICS_PLACEHOLDER = "-"
DEFAULT_KEY_METRICS_MAX_KEYS = 100


def key_metric_label(
    key_id: str | None,
    *,
    max_keys: int = DEFAULT_KEY_METRICS_MAX_KEYS,
    seen: dict[str, None] | None = None,
) -> str:
    """Bounded ``key`` label for opt-in request/token/cost series (#2199).

    Empty / unauthenticated → ``"-"``. First-seen key_ids up to ``max_keys``
    keep their id; further new ids aggregate under ``"-overflow"`` so scrapers
    never mint unbounded series. ``seen`` is an insertion-ordered map of
    accepted key_ids (mutated in place when provided).
    """
    raw = (key_id or "").strip()
    if not raw:
        return KEY_METRICS_PLACEHOLDER
    cap = max(0, int(max_keys))
    if seen is None:
        return raw if cap > 0 else KEY_METRICS_OVERFLOW
    if raw in seen:
        return raw
    if len(seen) >= cap:
        return KEY_METRICS_OVERFLOW
    seen[raw] = None
    return raw


def _team_from_spend_context() -> str:
    try:
        from daari.observability.spend import current_spend_context

        ctx = current_spend_context()
        if ctx is None:
            return ""
        return str(getattr(ctx, "team_id", "") or "")
    except Exception:
        return ""


def _key_from_spend_context() -> str:
    try:
        from daari.observability.spend import current_spend_context

        ctx = current_spend_context()
        if ctx is None:
            return ""
        return str(getattr(ctx, "key_id", "") or "")
    except Exception:
        return ""


def sync_team_metrics_allowlist(metrics: Metrics, store: Any | None) -> None:
    """Refresh Metrics team allowlist from the virtual-key teams store (#1997)."""
    if metrics is None or not getattr(metrics, "team_metrics", False):
        return
    allowed: set[str] = set()
    if store is not None:
        try:
            list_teams = getattr(store, "list_teams", None)
            for team in list(list_teams()) if callable(list_teams) else []:
                tid = getattr(team, "team_id", None) or getattr(team, "id", None) or team
                name = str(tid or "").strip()
                if name:
                    allowed.add(name)
        except Exception:
            allowed = set()
    metrics.configure_team_metrics(enabled=True, allowed=allowed)


def histogram_percentile_ms(
    buckets: dict[float | str, int],
    *,
    count: int,
    percentile: float,
) -> float | None:
    """Approximate a percentile from exclusive histogram buckets (#529).

    ``buckets`` maps upper bound → count in that exclusive bucket (same shape
    as ``TtftStats.buckets``). Returns the bucket upper bound covering the
    target rank, or None when there are no samples.
    """
    if count <= 0:
        return None
    mark = max(0.0, min(1.0, float(percentile)))
    # Ceiling of mark * count without importing math.
    target = int(mark * count)
    if target < mark * count:
        target += 1
    target = max(1, target)
    cumulative = 0
    for bound in TTFT_BUCKETS_MS:
        cumulative += int(buckets.get(bound, 0))
        if cumulative >= target:
            return float(bound)
    if int(buckets.get("+Inf", 0)) > 0:
        return float("inf")
    return float(TTFT_BUCKETS_MS[-1]) if cumulative else None


@dataclass
class TierStats:
    count: int = 0
    cache_hits: int = 0
    total_latency_ms: int = 0
    latency_buckets: dict[float | str, int] = field(default_factory=dict)

    @property
    def avg_latency_ms(self) -> float:
        if self.count == 0:
            return 0.0
        return self.total_latency_ms / self.count

    def observe_latency(self, latency_ms: int) -> None:
        for bound in LATENCY_BUCKETS_MS:
            if latency_ms <= bound:
                self.latency_buckets[bound] = self.latency_buckets.get(bound, 0) + 1
                return
        self.latency_buckets["+Inf"] = self.latency_buckets.get("+Inf", 0) + 1


@dataclass
class TtftStats:
    """Stream time-to-first-token histogram for one tier (#508)."""

    count: int = 0
    total_ttft_ms: int = 0
    buckets: dict[float | str, int] = field(default_factory=dict)

    def observe(self, ttft_ms: int) -> None:
        self.count += 1
        self.total_ttft_ms += max(0, int(ttft_ms))
        for bound in TTFT_BUCKETS_MS:
            if ttft_ms <= bound:
                self.buckets[bound] = self.buckets.get(bound, 0) + 1
                return
        self.buckets["+Inf"] = self.buckets.get("+Inf", 0) + 1


@dataclass
class Metrics:
    tiers: dict[str, TierStats] = field(default_factory=dict)
    ttft: dict[str, TtftStats] = field(default_factory=dict)
    # (modality, tier) → request count for additive modality-labeled series (#1106).
    modality_requests: dict[tuple[str, str], int] = field(default_factory=dict)
    # (modality, tier, direction) → token count; direction is input|output.
    tokens: dict[tuple[str, str, str], int] = field(default_factory=dict)
    errors: int = 0
    # status label → count; "0" = unlabeled/unknown (#1661).
    errors_by_status: dict[str, int] = field(default_factory=dict)
    escalations: int = 0
    guardrails: dict[str, int] = field(default_factory=dict)
    boundaries: dict[str, int] = field(default_factory=dict)
    cache_false_hits_avoided: int = 0
    upstream_retries: int = 0
    backends: dict[str, int] = field(default_factory=dict)
    tier_shadow: dict[str, int] = field(default_factory=dict)
    # rule id → {samples, agree, disagree} for routing.shadow_rules (#2782).
    shadow_rules: dict[str, dict[str, int]] = field(default_factory=dict)
    budget_alerts: dict[str, int] = field(default_factory=dict)
    # kind → count of performance-spike webhooks newly fired (#2360).
    performance_alerts: dict[str, int] = field(default_factory=dict)
    responses_webhooks: dict[str, int] = field(default_factory=dict)
    # Orphan background Responses jobs reclaimed after lease expiry (#1981).
    responses_jobs_reclaimed: int = 0
    # store → count of AtRestDecryptError on payload reads (#1981).
    at_rest_decrypt_failures: dict[str, int] = field(default_factory=dict)
    # surface → count of security.offline_mode refused off-box egress (#2072).
    offline_egress_refused: dict[str, int] = field(default_factory=dict)
    batch_webhooks: dict[str, int] = field(default_factory=dict)
    org_enforcement_webhooks: dict[str, int] = field(default_factory=dict)
    soft_warnings: dict[str, int] = field(default_factory=dict)
    # Last-known-good VK serves during Postgres resolve blips (#2163).
    auth_grace_served: int = 0
    # outcome → count for X-Daari-Priority admission resolution (#2113).
    admission_priority: dict[str, int] = field(default_factory=dict)
    # requested:served → count when Phonon coerces response_format (#1961).
    tts_phonon_format_coerced: dict[str, int] = field(default_factory=dict)
    # voice:format → successful TTS finalize count / audio byte sum (#1955).
    tts_requests: dict[str, int] = field(default_factory=dict)
    tts_audio_bytes: dict[str, int] = field(default_factory=dict)
    rejects: dict[str, int] = field(default_factory=dict)
    # In-flight budget reservation denials (#2198).
    budget_reservation_denied: int = 0
    ttft_preferences: dict[str, int] = field(default_factory=dict)
    mcp_tool_calls: dict[str, int] = field(default_factory=dict)
    mcp_tasks: dict[str, int] = field(default_factory=dict)
    # server:outcome:circuit → count for MCP egress resilience (#1203).
    mcp_egress: dict[str, int] = field(default_factory=dict)
    # server → count when tools/call result text hits max_result_chars (#2180).
    mcp_egress_result_truncated: dict[str, int] = field(default_factory=dict)
    mcp_egress_pii_scrubbed: dict[str, int] = field(default_factory=dict)
    # event (open|trip|reject) → count for systemone upstream breaker (#1801).
    systemone_breaker: dict[str, int] = field(default_factory=dict)
    # family:event → count for fleet-wide breaker trips (#1932).
    breaker_events: dict[str, int] = field(default_factory=dict)
    cancelled: dict[str, int] = field(default_factory=dict)
    deadline_exhausted: int = 0
    compact_to_fit_applied: int = 0
    compact_to_fit_tokens_dropped: int = 0
    # Responses ``truncation`` dial: auto compactions vs context_length_exceeded
    # 400s, plus estimated tokens dropped by auto (#2306).
    responses_truncation_auto: int = 0
    responses_truncation_rejected: int = 0
    responses_truncation_tokens_dropped: int = 0
    # Anthropic L6 top-level cache_control: frontier.auto_caching injected vs a
    # caller-supplied one forwarded verbatim (#2322). Non-Anthropic hops: neither.
    auto_caching_applied: int = 0
    auto_caching_client_preserved: int = 0
    stream_fallback_continue: int = 0
    # Virtual-model candidate hops (failed → next) — no per-candidate labels (#2023).
    virtual_model_failover: int = 0
    # Virtual-model candidate skipped solely for model-scope daily quota (#2240).
    # Distinct from hard 429 rejects (rate_limit_rpd / rate_limit_tpd).
    virtual_model_daily_quota_skip: int = 0
    # mode (ordered|performance) → count of virtual-model selection decisions (#2052).
    virtual_model_selection: dict[str, int] = field(default_factory=dict)
    # outcome (demoted|within) → performance-mode SLO bucketing pressure (#2123).
    # Fixed two-label enum — no virtual-model name label (operator-defined cardinality).
    virtual_model_slo_demotion: dict[str, int] = field(default_factory=dict)
    # kind → Anthropic message-threads pressure (#2133). Fixed enum cardinality:
    # create | continue | continue_soft_ignored | continue_rejected.
    anthropic_message_thread: dict[str, int] = field(default_factory=dict)
    # rule id → count for routing.signal_overrides (#1996).
    signal_override: dict[str, int] = field(default_factory=dict)
    mcp_grant_denied: int = 0
    agent_access_denied: int = 0
    # POST /v1/decisions L0 exact-cache hits (#1987). Distinct from chat L0.
    decisions_cache_hits: int = 0
    # outcome → count for optional systemone decision classifier (#1452).
    decision_classifier: dict[str, int] = field(default_factory=dict)
    decision_classifier_latency: TtftStats = field(default_factory=TtftStats)
    # scope:result → count for admin cache invalidate (#1639).
    cache_invalidate: dict[str, int] = field(default_factory=dict)
    # layer (l0|l1) → entries removed across invalidate calls (#1639).
    cache_invalidate_entries_removed: dict[str, int] = field(default_factory=dict)
    # Gzip JSON middleware outcomes (#1830): "compressed" or "skipped:<reason>".
    gzip: dict[str, int] = field(default_factory=dict)
    gzip_bytes_before: int = 0
    gzip_bytes_after: int = 0
    # Cache-write tokens by TTL class (30m|12h|1h|unset) (#1872).
    cache_write_tokens: dict[str, int] = field(default_factory=dict)
    # Process-lifetime input/output USD (Kong 2.3.0 split; sums to priced total) (#2189).
    cost_input_usd: float = 0.0
    cost_output_usd: float = 0.0
    # Server-side tool fee USD by tool type (pricing.server_tools keys) (#2288).
    server_tool_cost_usd: dict[str, float] = field(default_factory=dict)
    # OpenAI regional-processing 1.10× uplift by residency pin: request count
    # and billed − pre-uplift USD (#2323).
    regional_processing_applied: dict[str, int] = field(default_factory=dict)
    regional_processing_uplift_usd: dict[str, float] = field(default_factory=dict)
    batch_discount_applied: dict[str, int] = field(default_factory=dict)
    batch_discount_usd: dict[str, float] = field(default_factory=dict)
    # source:outcome → count for team/key BYOK frontier bindings (#2316).
    # Fixed enums (key|team|- × signed|pin_unmatched|unresolvable|exclusive_miss).
    frontier_binding: dict[str, int] = field(default_factory=dict)
    # HTTP status → retries taken only because failover_on_http_5xx widened
    # the allowlist (501/522/…, not the default RETRYABLE_STATUS set) (#2337).
    http_5xx_failover: dict[str, int] = field(default_factory=dict)
    # Honest finish_reason / stop_reason → count for settled turns (#2338).
    # Fixed enum — see _FINISH_REASON_LABELS. Unknown tokens bucket as other.
    finish_reason: dict[str, int] = field(default_factory=dict)
    # Opt-in per-team request/error counters (#1997). Off → no team dims.
    team_metrics: bool = False
    team_allowlist: frozenset[str] = field(default_factory=frozenset)
    # (tier, team) → count; (status, team) → count when team_metrics is on.
    team_requests: dict[tuple[str, str], int] = field(default_factory=dict)
    team_errors: dict[tuple[str, str], int] = field(default_factory=dict)
    # Opt-in per-key request/token/cost counters (#2199). Off → no key dims.
    key_metrics: bool = False
    key_metrics_max_keys: int = DEFAULT_KEY_METRICS_MAX_KEYS
    # Insertion-ordered accepted key_ids (cardinality cap).
    key_seen: dict[str, None] = field(default_factory=dict)
    # (tier, key) → count; (mod, tier, direction, key) → tokens; key → usd.
    key_requests: dict[tuple[str, str], int] = field(default_factory=dict)
    key_tokens: dict[tuple[str, str, str, str], int] = field(default_factory=dict)
    key_cost_input_usd: dict[str, float] = field(default_factory=dict)
    key_cost_output_usd: dict[str, float] = field(default_factory=dict)
    # Optional full-fleet inventory provider (set by AppContext) (#1932).
    breaker_inventory_fn: Callable[[], list[dict[str, Any]]] | None = field(
        default=None, repr=False
    )
    _lock: Lock = field(default_factory=Lock, repr=False)

    def configure_team_metrics(
        self,
        *,
        enabled: bool,
        allowed: frozenset[str] | set[str] | list[str] | None = None,
    ) -> None:
        """Enable/disable team-labeled series and refresh the allowlist (#1997)."""
        with self._lock:
            self.team_metrics = bool(enabled)
            if allowed is None:
                self.team_allowlist = frozenset()
            else:
                self.team_allowlist = frozenset(str(t).strip() for t in allowed if str(t).strip())

    def configure_key_metrics(
        self,
        *,
        enabled: bool,
        max_keys: int | None = None,
    ) -> None:
        """Enable/disable key-labeled series and set the cardinality cap (#2199)."""
        with self._lock:
            self.key_metrics = bool(enabled)
            if max_keys is not None:
                self.key_metrics_max_keys = max(0, int(max_keys))

    def _bound_team(self, team: str | None) -> str:
        raw = team if team is not None else _team_from_spend_context()
        return team_metric_label(raw, allowed=self.team_allowlist)

    def _bound_key(self, key: str | None) -> str:
        raw = key if key is not None else _key_from_spend_context()
        return key_metric_label(raw, max_keys=self.key_metrics_max_keys, seen=self.key_seen)

    def record(
        self,
        tier: str,
        *,
        cache_hit: bool = False,
        latency_ms: int = 0,
        backend_id: str | None = None,
        modality: str | None = None,
        input_tokens: int = 0,
        output_tokens: int = 0,
        team: str | None = None,
        key: str | None = None,
    ) -> None:
        mod = infer_modality(tier, modality)
        with self._lock:
            stats = self.tiers.setdefault(tier, TierStats())
            stats.count += 1
            if cache_hit:
                stats.cache_hits += 1
            stats.total_latency_ms += latency_ms
            if latency_ms > 0:
                stats.observe_latency(latency_ms)
            if backend_id:
                self.backends[backend_id] = self.backends.get(backend_id, 0) + 1
            mkey = (mod, tier)
            self.modality_requests[mkey] = self.modality_requests.get(mkey, 0) + 1
            if input_tokens:
                tok_key = (mod, tier, "input")
                self.tokens[tok_key] = self.tokens.get(tok_key, 0) + max(0, int(input_tokens))
            if output_tokens:
                tok_key = (mod, tier, "output")
                self.tokens[tok_key] = self.tokens.get(tok_key, 0) + max(0, int(output_tokens))
            if self.team_metrics:
                team_label = self._bound_team(team)
                tkey = (tier, team_label)
                self.team_requests[tkey] = self.team_requests.get(tkey, 0) + 1
            if self.key_metrics:
                key_label = self._bound_key(key)
                kreq = (tier, key_label)
                self.key_requests[kreq] = self.key_requests.get(kreq, 0) + 1
                if input_tokens:
                    ktok = (mod, tier, "input", key_label)
                    self.key_tokens[ktok] = self.key_tokens.get(ktok, 0) + max(0, int(input_tokens))
                if output_tokens:
                    ktok = (mod, tier, "output", key_label)
                    self.key_tokens[ktok] = self.key_tokens.get(ktok, 0) + max(
                        0, int(output_tokens)
                    )

    def record_ttft(self, tier: str, *, ttft_ms: int) -> None:
        """Record stream time-to-first-token. Non-stream requests omit TTFT (#508)."""
        with self._lock:
            self.ttft.setdefault(tier, TtftStats()).observe(ttft_ms)

    def record_error(self, status: int | str | None = None, *, team: str | None = None) -> None:
        """Count a gateway/router error; optional HTTP status for Prom labels (#1661)."""
        label = error_status_label(status)
        with self._lock:
            self.errors += 1
            self.errors_by_status[label] = self.errors_by_status.get(label, 0) + 1
            if self.team_metrics:
                team_label = self._bound_team(team)
                ekey = (label, team_label)
                self.team_errors[ekey] = self.team_errors.get(ekey, 0) + 1
        observer = getattr(self, "performance_observer", None)
        if observer is not None and _is_server_error_status(status):
            try:
                observer(status)
            except Exception:
                pass

    def record_escalation(self) -> None:
        with self._lock:
            self.escalations += 1

    def record_guardrail(self, action: str, *, kind: str = "deny") -> None:
        """Count a guardrail trip keyed as ``action:kind`` for Prometheus (#1610)."""
        label_kind = (kind or "deny").strip() or "deny"
        key = f"{action}:{label_kind}"
        with self._lock:
            self.guardrails[key] = self.guardrails.get(key, 0) + 1

    def record_boundary(self, label: str, stage: str) -> None:
        key = f"{stage}:{label}"
        with self._lock:
            self.boundaries[key] = self.boundaries.get(key, 0) + 1

    def record_false_hit_avoided(self) -> None:
        """An L1 candidate that cleared cosine but failed verification (#168)."""
        with self._lock:
            self.cache_false_hits_avoided += 1

    def record_upstream_retry(self) -> None:
        """A transient upstream failure that was retried rather than surfaced (#159).

        A rising count means backoff is absorbing instability the client never
        saw; a flat count with rising errors means failures are not retryable.
        """
        with self._lock:
            self.upstream_retries += 1

    def record_http_5xx_failover(self, status: int) -> None:
        """A retry taken only because ``failover_on_http_5xx`` widened the set (#2337)."""
        label = str(int(status))
        with self._lock:
            self.http_5xx_failover[label] = self.http_5xx_failover.get(label, 0) + 1

    def record_tier_shadow(self, *, agreed: bool) -> None:
        """A sampled local-tier answer was replayed at a comparison tier (#318)."""
        key = "agree" if agreed else "disagree"
        with self._lock:
            self.tier_shadow[key] = self.tier_shadow.get(key, 0) + 1

    def record_shadow_rule(self, *, rule_id: str, agreed: bool) -> None:
        """A shadow_rules copy finished; counters are per rule (#2782)."""
        key = (rule_id or "").strip() or "unnamed"
        with self._lock:
            row = self.shadow_rules.setdefault(
                key, {"samples": 0, "agree": 0, "disagree": 0}
            )
            row["samples"] += 1
            row["agree" if agreed else "disagree"] += 1

    def record_performance_alert(self, kind: str) -> None:
        """A newly fired spend/traffic/latency/error spike (#2360)."""
        label = (kind or "").strip().lower() or "unknown"
        with self._lock:
            self.performance_alerts[label] = self.performance_alerts.get(label, 0) + 1

    def record_budget_alert(self, *, scope: str, threshold: float) -> None:
        key = f"{scope}:{threshold:g}"
        with self._lock:
            self.budget_alerts[key] = self.budget_alerts.get(key, 0) + 1

    def record_responses_webhook(self, result: str) -> None:
        """Responses completion webhook delivery outcome (#1913)."""
        label = (result or "").strip().lower() or "error"
        with self._lock:
            self.responses_webhooks[label] = self.responses_webhooks.get(label, 0) + 1

    def record_responses_job_reclaimed(self) -> None:
        """Background Responses job orphaned after lease expiry (#1981)."""
        with self._lock:
            self.responses_jobs_reclaimed += 1

    def record_at_rest_decrypt_failure(self, store: str) -> None:
        """At-rest ciphertext could not be opened (wrong/missing key, #1981)."""
        label = (store or "").strip().lower() or "unknown"
        with self._lock:
            self.at_rest_decrypt_failures[label] = (
                self.at_rest_decrypt_failures.get(label, 0) + 1
            )

    def record_offline_egress_refused(self, surface: str) -> None:
        """security.offline_mode refused an off-box egress attempt (#2072)."""
        label = (surface or "").strip().lower() or "httpx"
        with self._lock:
            self.offline_egress_refused[label] = (
                self.offline_egress_refused.get(label, 0) + 1
            )

    def record_batch_webhook(self, result: str) -> None:
        """Batch completion webhook delivery outcome (#2069)."""
        label = (result or "").strip().lower() or "error"
        with self._lock:
            self.batch_webhooks[label] = self.batch_webhooks.get(label, 0) + 1

    def record_org_enforcement_webhook(self, result: str) -> None:
        """Anthropic org enforcement webhook ingest outcome (#1914)."""
        label = (result or "").strip().lower() or "error"
        with self._lock:
            self.org_enforcement_webhooks[label] = self.org_enforcement_webhooks.get(label, 0) + 1

    def record_soft_warning(self, kind: str) -> None:
        """Soft band before hard 402/429 (request_quota or rate_limit, #526)."""
        with self._lock:
            self.soft_warnings[kind] = self.soft_warnings.get(kind, 0) + 1

    def record_auth_grace_served(self) -> None:
        """Postgres VK resolve grace served a cached key (#2163)."""
        with self._lock:
            self.auth_grace_served += 1

    def record_admission_priority(self, outcome: str) -> None:
        """X-Daari-Priority admission resolution (raised|lowered|ignored|baseline, #2113)."""
        label = (outcome or "").strip().lower() or "baseline"
        with self._lock:
            self.admission_priority[label] = self.admission_priority.get(label, 0) + 1

    def record_tts_phonon_format_coerced(self, *, requested: str, served: str) -> None:
        """Phonon rewrote an unsupported OpenAI TTS response_format (#1961)."""
        key = f"{requested}:{served}"
        with self._lock:
            self.tts_phonon_format_coerced[key] = self.tts_phonon_format_coerced.get(key, 0) + 1

    def record_tts_volume(self, *, voice: str, format: str, audio_bytes: int) -> None:
        """Successful speech finalize: request count + audio byte sum (#1955)."""
        voice_label = (voice or "").strip() or "unknown"
        format_label = (format or "").strip() or "unknown"
        key = f"{voice_label}:{format_label}"
        nbytes = max(0, int(audio_bytes))
        with self._lock:
            self.tts_requests[key] = self.tts_requests.get(key, 0) + 1
            self.tts_audio_bytes[key] = self.tts_audio_bytes.get(key, 0) + nbytes

    def record_reject(self, kind: str) -> None:
        """Hard 402/429/410 deny (budget, request_quota, rate_limit, body_too_large, retired)."""
        with self._lock:
            self.rejects[kind] = self.rejects.get(kind, 0) + 1

    def record_budget_reservation_denied(self) -> None:
        """Admission denied because settled + reserved would exceed a USD cap (#2198)."""
        with self._lock:
            self.budget_reservation_denied += 1
            self.rejects["budget_reservation"] = self.rejects.get("budget_reservation", 0) + 1

    def record_ttft_preference(self, *, from_tier: str, to_tier: str) -> None:
        """TTFT-aware routing rewrote the heuristic pick (#539)."""
        key = f"{from_tier}:{to_tier}"
        with self._lock:
            self.ttft_preferences[key] = self.ttft_preferences.get(key, 0) + 1

    def record_mcp_tool_call(self, *, tool: str, outcome: str) -> None:
        """MCP ingress tools/call outcome (ok, deny, error, guardrail) (#603)."""
        key = f"{tool}:{outcome}"
        with self._lock:
            self.mcp_tool_calls[key] = self.mcp_tool_calls.get(key, 0) + 1

    def record_mcp_task(self, *, outcome: str) -> None:
        """MCP task create/poll/cancel/complete/fail outcomes (#1632)."""
        label = (outcome or "").strip().lower() or "error"
        with self._lock:
            self.mcp_tasks[label] = self.mcp_tasks.get(label, 0) + 1

    def record_mcp_egress(self, *, server: str, outcome: str, circuit: str = "closed") -> None:
        """MCP egress call outcome with circuit-breaker state (#1203)."""
        key = f"{server}:{outcome}:{circuit}"
        with self._lock:
            self.mcp_egress[key] = self.mcp_egress.get(key, 0) + 1

    def record_mcp_egress_result_truncated(self, *, server: str) -> None:
        """tools/call result truncated at integrations.mcp_egress.max_result_chars (#2180)."""
        label = (server or "").strip() or "unknown"
        with self._lock:
            self.mcp_egress_result_truncated[label] = (
                self.mcp_egress_result_truncated.get(label, 0) + 1
            )

    def record_mcp_egress_pii_scrub(self, counts: dict[str, int]) -> None:
        """PII values scrubbed from outbound MCP tools/call arguments (#2783)."""
        with self._lock:
            for kind, count in counts.items():
                self.mcp_egress_pii_scrubbed[kind] = (
                    self.mcp_egress_pii_scrubbed.get(kind, 0) + int(count)
                )

    def record_systemone_breaker(self, *, event: str) -> None:
        """Systemone upstream breaker trip / open / reject (#1801)."""
        label = (event or "").strip().lower() or "trip"
        with self._lock:
            self.systemone_breaker[label] = self.systemone_breaker.get(label, 0) + 1
            key = f"systemone:{label}"
            self.breaker_events[key] = self.breaker_events.get(key, 0) + 1

    def record_breaker(self, *, family: str, event: str) -> None:
        """Fleet breaker event counter by family (#1932)."""
        fam = (family or "").strip().lower() or "unknown"
        label = (event or "").strip().lower() or "trip"
        key = f"{fam}:{label}"
        with self._lock:
            self.breaker_events[key] = self.breaker_events.get(key, 0) + 1

    def _systemone_breaker_state(self) -> list[dict[str, Any]]:
        """Live per-upstream open/closed (+ rejects) for exporters (#1822)."""
        try:
            from daari.gateway.systemone import breaker_snapshot

            return list(breaker_snapshot())
        except Exception:
            return []

    def _breaker_state(self) -> list[dict[str, Any]]:
        """Fleet inventory for ``daari_breaker_state`` (#1932)."""
        try:
            if self.breaker_inventory_fn is not None:
                return list(self.breaker_inventory_fn())
            from daari.router.breaker_inventory import collect_breaker_inventory

            return collect_breaker_inventory()
        except Exception:
            return []

    def record_cancelled(self, phase: str) -> None:
        """Client abandoned the request before upstream work finished (#769)."""
        with self._lock:
            self.cancelled[phase] = self.cancelled.get(phase, 0) + 1

    def record_deadline_exhausted(self) -> None:
        """A request-scoped deadline ran out before a tier could finish (#771)."""
        with self._lock:
            self.deadline_exhausted += 1

    def record_compact_to_fit_applied(self, *, tokens_dropped: int = 0) -> None:
        """History was actually trimmed before an L6 hop (#1351, #1392)."""
        with self._lock:
            self.compact_to_fit_applied += 1
            self.compact_to_fit_tokens_dropped += max(0, int(tokens_dropped))

    def record_responses_truncation_auto(self, *, tokens_dropped: int = 0) -> None:
        """Responses ``truncation: auto`` actually compacted oversized input (#2306)."""
        with self._lock:
            self.responses_truncation_auto += 1
            self.responses_truncation_tokens_dropped += max(0, int(tokens_dropped))

    def record_responses_truncation_rejected(self) -> None:
        """Responses input rejected with ``context_length_exceeded`` 400 (#2306)."""
        with self._lock:
            self.responses_truncation_rejected += 1

    def record_auto_caching_applied(self) -> None:
        """``frontier.auto_caching`` injected top-level ``cache_control`` on an Anthropic hop."""
        with self._lock:
            self.auto_caching_applied += 1

    def record_auto_caching_client_preserved(self) -> None:
        """Caller-supplied top-level ``cache_control`` forwarded on an Anthropic hop (#2322)."""
        with self._lock:
            self.auto_caching_client_preserved += 1

    def record_stream_fallback_continue(self) -> None:
        """Mid-stream death continued on the next tier/slot (#2003)."""
        with self._lock:
            self.stream_fallback_continue += 1

    def record_virtual_model_failover(self) -> None:
        """A virtual-model candidate failed; router continued to the next (#2023)."""
        with self._lock:
            self.virtual_model_failover += 1

    def record_virtual_model_daily_quota_skip(self) -> None:
        """Candidate skipped for model-scope daily rpd/tpd; not a client 429 (#2240)."""
        with self._lock:
            self.virtual_model_daily_quota_skip += 1

    def record_virtual_model_selection(self, mode: str) -> None:
        """Record how a virtual-model candidate list was ordered (#2052, #2164)."""
        label = (mode or "ordered").strip().lower() or "ordered"
        if label not in {"ordered", "performance", "cost"}:
            label = "ordered"
        with self._lock:
            self.virtual_model_selection[label] = self.virtual_model_selection.get(label, 0) + 1

    def record_virtual_model_slo_demotion(self, outcome: str) -> None:
        """Record performance-mode latency-SLO demotion pressure (#2123).

        ``demoted``: ≥1 over-SLO candidate ranked behind ≥1 within-SLO peer.
        ``within``: SLO configured and no demotion occurred (ratio companion).
        """
        label = (outcome or "").strip().lower() or "within"
        if label not in {"demoted", "within"}:
            label = "within"
        with self._lock:
            self.virtual_model_slo_demotion[label] = (
                self.virtual_model_slo_demotion.get(label, 0) + 1
            )

    def record_anthropic_message_thread(self, kind: str) -> None:
        """Record Anthropic message-threads create/continue outcomes (#2133).

        Fixed ``kind`` enum keeps Prom cardinality bounded (no message ids).
        """
        label = (kind or "").strip().lower() or "create"
        allowed = {
            "create",
            "continue",
            "continue_soft_ignored",
            "continue_rejected",
        }
        if label not in allowed:
            label = "create"
        with self._lock:
            self.anthropic_message_thread[label] = self.anthropic_message_thread.get(label, 0) + 1

    def record_signal_override(self, *, rule: str, scope: str = "global") -> None:
        """A signal_overrides rule matched and applied a lever (#1996/#2050)."""
        label = (rule or "anonymous").strip() or "anonymous"
        # Bound cardinality: truncate long ids.
        if len(label) > 64:
            label = label[:64]
        scope_label = (scope or "global").strip().lower() or "global"
        if scope_label not in {"key", "team", "global"}:
            scope_label = "global"
        # Composite key so Prometheus can emit rule + scope labels.
        key = f"{label}:{scope_label}"
        with self._lock:
            self.signal_override[key] = self.signal_override.get(key, 0) + 1

    def record_mcp_grant_denied(self) -> None:
        """Fail-closed MCP grant missing on initialize / list / call (#1390)."""
        with self._lock:
            self.mcp_grant_denied += 1

    def record_agent_access_denied(self) -> None:
        """Fail-closed agent grant missing on multi_agent (#2004)."""
        with self._lock:
            self.agent_access_denied += 1

    def record_decisions_cache_hit(self) -> None:
        """POST /v1/decisions served from L0 exact cache (#1987)."""
        with self._lock:
            self.decisions_cache_hits += 1

    def record_cache_invalidate(
        self,
        *,
        scope: str,
        result: str = "ok",
        l0_removed: int = 0,
        l1_removed: int = 0,
    ) -> None:
        """Admin cache invalidate op; labels stay bounded (no per-hash) (#1639)."""
        scope_label = (scope or "all").strip().lower() or "all"
        if scope_label not in ("model", "hash", "team", "key", "speed", "all"):
            scope_label = "all"
        result_label = (result or "ok").strip().lower() or "ok"
        if result_label not in ("ok", "error"):
            result_label = "error"
        key = f"{scope_label}:{result_label}"
        with self._lock:
            self.cache_invalidate[key] = self.cache_invalidate.get(key, 0) + 1
            if l0_removed:
                self.cache_invalidate_entries_removed["l0"] = (
                    self.cache_invalidate_entries_removed.get("l0", 0) + max(0, int(l0_removed))
                )
            if l1_removed:
                self.cache_invalidate_entries_removed["l1"] = (
                    self.cache_invalidate_entries_removed.get("l1", 0) + max(0, int(l1_removed))
                )

    def record_decision_classifier(self, *, outcome: str, latency_ms: int = 0) -> None:
        """Optional /v1/systemone difficulty hop outcome + latency (#1452)."""
        label = (outcome or "").strip().lower() or "error"
        if label not in DECISION_CLASSIFIER_OUTCOMES:
            label = "error"
        with self._lock:
            self.decision_classifier[label] = self.decision_classifier.get(label, 0) + 1
            # Skipped bypasses the hop — do not invent latency samples.
            if label != "skipped" and latency_ms >= 0:
                self.decision_classifier_latency.observe(max(0, int(latency_ms)))

    def record_gzip(
        self,
        *,
        result: str,
        reason: str | None = None,
        bytes_before: int = 0,
        bytes_after: int = 0,
    ) -> None:
        """Buffered JSON gzip middleware outcome; labels stay bounded (#1830)."""
        result_label = (result or "").strip().lower() or "skipped"
        if result_label not in ("compressed", "skipped"):
            result_label = "skipped"
        reason_label = (reason or "").strip().lower() or ""
        if result_label == "skipped":
            if reason_label not in ("below_min", "not_json", "already_encoded", "streaming"):
                reason_label = "below_min"
            key = f"skipped:{reason_label}"
        else:
            key = "compressed"
        with self._lock:
            self.gzip[key] = self.gzip.get(key, 0) + 1
            if result_label == "compressed":
                self.gzip_bytes_before += max(0, int(bytes_before))
                self.gzip_bytes_after += max(0, int(bytes_after))

    def record_cache_write(self, *, tokens: int, ttl: str | None = None) -> None:
        """Accumulate provider cache-write tokens by TTL class (#1872)."""
        amount = max(0, int(tokens))
        if amount == 0:
            return
        label = cache_write_ttl_label(ttl)
        with self._lock:
            self.cache_write_tokens[label] = self.cache_write_tokens.get(label, 0) + amount

    def record_cost(
        self,
        *,
        input_usd: float = 0.0,
        output_usd: float = 0.0,
        key: str | None = None,
    ) -> None:
        """Accumulate input/output USD; local/zero paths may pass 0/0 (#2189).

        When ``key_metrics`` is on, also attribute to a bounded ``key`` label (#2199).
        """
        in_usd = max(0.0, float(input_usd or 0.0))
        out_usd = max(0.0, float(output_usd or 0.0))
        with self._lock:
            self.cost_input_usd += in_usd
            self.cost_output_usd += out_usd
            if self.key_metrics:
                key_label = self._bound_key(key)
                self.key_cost_input_usd[key_label] = (
                    self.key_cost_input_usd.get(key_label, 0.0) + in_usd
                )
                self.key_cost_output_usd[key_label] = (
                    self.key_cost_output_usd.get(key_label, 0.0) + out_usd
                )

    def record_server_tool_cost(self, tool_usd: dict[str, float] | None) -> None:
        """Accumulate server-tool fee USD by tool type; omit non-positive (#2288)."""
        if not tool_usd:
            return
        with self._lock:
            for tool, amount in tool_usd.items():
                name = str(tool or "").strip()
                usd = max(0.0, float(amount or 0.0))
                if not name or usd <= 0.0:
                    continue
                self.server_tool_cost_usd[name] = self.server_tool_cost_usd.get(name, 0.0) + usd

    def record_regional_processing(self, *, region: str | None, uplift_usd: float) -> None:
        """One request billed at the regional-processing 1.10× under ``region`` (#2323).

        ``uplift_usd`` is billed − pre-uplift (``total - total / 1.10``).
        """
        label = str(region or "").strip().lower()
        if not label:
            return
        usd = max(0.0, float(uplift_usd or 0.0))
        with self._lock:
            self.regional_processing_applied[label] = (
                self.regional_processing_applied.get(label, 0) + 1
            )
            self.regional_processing_uplift_usd[label] = (
                self.regional_processing_uplift_usd.get(label, 0.0) + usd
            )

    def record_batch_discount(self, *, provider: str | None, discount_usd: float) -> None:
        """One frontier request billed at ``provider``'s batch rate (#2771)."""
        label = str(provider or "").strip().lower()
        if not label:
            return
        usd = max(0.0, float(discount_usd or 0.0))
        with self._lock:
            self.batch_discount_applied[label] = self.batch_discount_applied.get(label, 0) + 1
            self.batch_discount_usd[label] = self.batch_discount_usd.get(label, 0.0) + usd

    def record_frontier_binding(self, *, outcome: str, source: str | None) -> None:
        """Team/key BYOK binding consumed at L6 (#2316 / #2510 / #2541).

        Outcomes: ``signed``, ``pin_unmatched``, ``unresolvable``, ``exclusive_miss``,
        ``byok_only_skip``, ``byok_only_miss``, ``is_required_skip``, ``is_required_miss``.
        ``source`` is the layer that supplied the binding side (``key`` | ``team``);
        anything else buckets as ``-``. Unknown outcomes bucket as ``unresolvable``.
        """
        outcome_label = (outcome or "").strip().lower()
        if outcome_label not in {
            "signed",
            "pin_unmatched",
            "unresolvable",
            "exclusive_miss",
            "byok_only_skip",
            "byok_only_miss",
            "is_required_skip",
            "is_required_miss",
        }:
            outcome_label = "unresolvable"
        source_label = (source or "").strip().lower()
        if source_label not in {"key", "team"}:
            source_label = "-"
        key = f"{source_label}:{outcome_label}"
        with self._lock:
            self.frontier_binding[key] = self.frontier_binding.get(key, 0) + 1

    def record_finish_reason(self, reason: str | None) -> None:
        """One settled chat / messages / responses turn (#2338).

        Anthropic ``stop_reason`` aliases (``end_turn``, ``max_tokens``,
        ``tool_use``, ``stop_sequence``) collapse onto the OpenAI-shaped
        label so truncation, pause, and refusal share one series. Blank is
        the wire default (``stop``). Unknown tokens bucket as ``other``.
        """
        label = _finish_reason_label(reason)
        with self._lock:
            self.finish_reason[label] = self.finish_reason.get(label, 0) + 1

    def snapshot(self, *, include_histograms: bool = False) -> dict[str, Any]:
        """Tier map for /v1/daari/stats. With include_histograms=True also
        returns {"tiers", "errors", "escalations", "guardrails"} for exporters."""
        with self._lock:
            tiers: dict[str, dict[str, Any]] = {}
            for tier, stats in sorted(self.tiers.items()):
                entry: dict[str, Any] = {
                    "count": stats.count,
                    "cache_hits": stats.cache_hits,
                    "avg_latency_ms": round(stats.avg_latency_ms, 1),
                }
                if include_histograms:
                    entry["total_latency_ms"] = stats.total_latency_ms
                    entry["latency_buckets"] = dict(stats.latency_buckets)
                tiers[tier] = entry
            if not include_histograms:
                return tiers
            ttft: dict[str, dict[str, Any]] = {}
            for tier, stats in sorted(self.ttft.items()):
                ttft[tier] = {
                    "count": stats.count,
                    "total_ttft_ms": stats.total_ttft_ms,
                    "buckets": dict(stats.buckets),
                }
            return {
                "tiers": tiers,
                "ttft": ttft,
                "errors": self.errors,
                "errors_by_status": dict(self.errors_by_status),
                "escalations": self.escalations,
                "guardrails": dict(self.guardrails),
                "boundaries": dict(self.boundaries),
                "cache_false_hits_avoided": self.cache_false_hits_avoided,
                "upstream_retries": self.upstream_retries,
                "http_5xx_failover": dict(sorted(self.http_5xx_failover.items())),
                "backends": dict(self.backends),
                "tier_shadow": dict(self.tier_shadow),
                "shadow_rules": {
                    rule_id: dict(row) for rule_id, row in self.shadow_rules.items()
                },
                "budget_alerts": dict(self.budget_alerts),
                "performance_alerts": dict(sorted(self.performance_alerts.items())),
                "responses_webhooks": dict(self.responses_webhooks),
                "responses_jobs_reclaimed": self.responses_jobs_reclaimed,
                "at_rest_decrypt_failures": dict(self.at_rest_decrypt_failures),
                "offline_egress_refused": dict(self.offline_egress_refused),
                "batch_webhooks": dict(self.batch_webhooks),
                "org_enforcement_webhooks": dict(self.org_enforcement_webhooks),
                "soft_warnings": dict(self.soft_warnings),
                "auth_grace_served": self.auth_grace_served,
                "admission_priority": dict(self.admission_priority),
                "tts_phonon_format_coerced": dict(self.tts_phonon_format_coerced),
                "tts_requests": dict(self.tts_requests),
                "tts_audio_bytes": dict(self.tts_audio_bytes),
                "rejects": dict(self.rejects),
                "budget_reservation_denied": self.budget_reservation_denied,
                "ttft_preferences": dict(self.ttft_preferences),
                "mcp_tool_calls": dict(self.mcp_tool_calls),
                "mcp_tasks": dict(self.mcp_tasks),
                "mcp_egress": dict(self.mcp_egress),
                "mcp_egress_result_truncated": dict(self.mcp_egress_result_truncated),
                "mcp_egress_pii_scrubbed": dict(self.mcp_egress_pii_scrubbed),
                "systemone_breaker": dict(self.systemone_breaker),
                "systemone_breaker_state": self._systemone_breaker_state(),
                "breaker_events": dict(self.breaker_events),
                "breaker_state": self._breaker_state(),
                "cancelled": dict(self.cancelled),
                "deadline_exhausted": self.deadline_exhausted,
                "compact_to_fit_applied": self.compact_to_fit_applied,
                "compact_to_fit_tokens_dropped": self.compact_to_fit_tokens_dropped,
                "responses_truncation_auto": self.responses_truncation_auto,
                "responses_truncation_rejected": self.responses_truncation_rejected,
                "responses_truncation_tokens_dropped": self.responses_truncation_tokens_dropped,
                "auto_caching_applied": self.auto_caching_applied,
                "auto_caching_client_preserved": self.auto_caching_client_preserved,
                "stream_fallback_continue": self.stream_fallback_continue,
                "virtual_model_failover": self.virtual_model_failover,
                "virtual_model_daily_quota_skip": self.virtual_model_daily_quota_skip,
                "virtual_model_selection": dict(self.virtual_model_selection),
                "virtual_model_slo_demotion": dict(self.virtual_model_slo_demotion),
                "anthropic_message_thread": dict(self.anthropic_message_thread),
                "signal_override": dict(self.signal_override),
                "mcp_grant_denied": self.mcp_grant_denied,
                "agent_access_denied": self.agent_access_denied,
                "decisions_cache_hits": self.decisions_cache_hits,
                "cache_invalidate": dict(self.cache_invalidate),
                "cache_invalidate_entries_removed": dict(self.cache_invalidate_entries_removed),
                "gzip": dict(self.gzip),
                "gzip_bytes_before": self.gzip_bytes_before,
                "gzip_bytes_after": self.gzip_bytes_after,
                "cache_write_tokens": dict(self.cache_write_tokens),
                "cost_input_usd": float(self.cost_input_usd),
                "cost_output_usd": float(self.cost_output_usd),
                "server_tool_cost_usd": dict(sorted(self.server_tool_cost_usd.items())),
                "regional_processing_applied": dict(
                    sorted(self.regional_processing_applied.items())
                ),
                "regional_processing_uplift_usd": dict(
                    sorted(self.regional_processing_uplift_usd.items())
                ),
                "batch_discount_applied": dict(sorted(self.batch_discount_applied.items())),
                "batch_discount_usd": dict(sorted(self.batch_discount_usd.items())),
                "frontier_binding": dict(sorted(self.frontier_binding.items())),
                "finish_reason": dict(sorted(self.finish_reason.items())),
                "decision_classifier": dict(self.decision_classifier),
                "decision_classifier_latency": {
                    "count": self.decision_classifier_latency.count,
                    "total_ttft_ms": self.decision_classifier_latency.total_ttft_ms,
                    "buckets": dict(self.decision_classifier_latency.buckets),
                },
                "modality_requests": {
                    f"{mod}:{tier}": count
                    for (mod, tier), count in sorted(self.modality_requests.items())
                },
                "tokens": {
                    f"{mod}:{tier}:{direction}": count
                    for (mod, tier, direction), count in sorted(self.tokens.items())
                },
                "team_requests": {
                    f"{tier}:{team}": count
                    for (tier, team), count in sorted(self.team_requests.items())
                },
                "team_errors": {
                    f"{status}:{team}": count
                    for (status, team), count in sorted(self.team_errors.items())
                },
                "key_requests": {
                    f"{tier}:{key}": count
                    for (tier, key), count in sorted(self.key_requests.items())
                },
                "key_tokens": {
                    f"{mod}:{tier}:{direction}:{key}": count
                    for (mod, tier, direction, key), count in sorted(self.key_tokens.items())
                },
                "key_cost_input_usd": dict(sorted(self.key_cost_input_usd.items())),
                "key_cost_output_usd": dict(sorted(self.key_cost_output_usd.items())),
            }
