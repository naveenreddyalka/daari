from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field, PrivateAttr, model_validator

from daari.gateway.provider_prefs import ProviderPreferences, has_tee_suffix, with_tee
from daari.gateway.sampling import SamplingParams


class ContentImage(BaseModel):
    """One image the client sent. `data` is raw base64; `url` may be a data: or https URL."""

    media_type: str = "image/png"
    data: str | None = None
    url: str | None = None

    def as_base64(self) -> str | None:
        if self.data:
            return self.data
        if self.url and self.url.startswith("data:") and "," in self.url:
            return self.url.split(",", 1)[1]
        return None

    def as_data_url(self) -> str | None:
        if self.url:
            return self.url
        if self.data:
            return f"data:{self.media_type};base64,{self.data}"
        return None

    def cache_token(self) -> str:
        import hashlib

        raw = self.as_base64() or self.url or ""
        return hashlib.sha256(raw.encode()).hexdigest()[:16]


class ContentAudio(BaseModel):
    """One OpenAI ``input_audio`` part. ``data`` is raw base64; ``format`` is wav/mp3."""

    data: str
    format: str = "wav"

    def cache_token(self) -> str:
        import hashlib

        raw = f"{self.format}:{self.data}"
        return hashlib.sha256(raw.encode()).hexdigest()[:16]

    def as_openai_part(self) -> dict[str, Any]:
        return {
            "type": "input_audio",
            "input_audio": {"data": self.data, "format": self.format},
        }


class Message(BaseModel):
    role: str
    content: str | None = None
    tool_calls: list[Any] | None = None
    images: list[ContentImage] = Field(default_factory=list)
    # OpenAI input_audio parts (#981). Empty by default so cache keys stay stable.
    audio: list[ContentAudio] = Field(default_factory=list)
    # Anthropic tool_result blocks carry tool_use_id; OpenAI uses this as
    # tool_call_id. Absent on ordinary turns so cache keys stay stable.
    tool_call_id: str | None = None
    # Ollama addresses tool results by function name (#2405). Absent on
    # OpenAI/Anthropic turns so those payloads and cache keys stay stable.
    tool_name: str | None = None
    # Signed thinking / redacted_thinking blocks for Anthropic L6 replay (#431).
    # Empty by default so cache keys stay stable when absent.
    thinking_blocks: list[dict[str, Any]] = Field(default_factory=list)
    # Ordered thinking+text blocks when a later thinking follows text (#2749).
    # Empty on simple prefix-thinking turns so those cache keys stay stable.
    anthropic_replay_blocks: list[dict[str, Any]] = Field(default_factory=list)
    # Anthropic prompt-cache marker (system / tool blocks). Preserved on L6
    # Messages egress so ttl 5m vs 1h reaches the provider (#434).
    cache_control: dict[str, Any] | None = None
    # Opaque Responses input item (configuration_update / additional_tools)
    # forwarded as-is on the L6 Responses path (#2455). None when absent so
    # cache keys stay stable.
    responses_passthrough_item: dict[str, Any] | None = None
    # Raw Anthropic tool_result carrying async ``status`` (running / complete),
    # replayed verbatim on L6 Messages egress (#2767). None on status-less results.
    anthropic_tool_result: dict[str, Any] | None = None
    # Mid-conversation Anthropic ``clear_at`` and tool_addition/tool_removal
    # blocks, replayed only on L6 Messages egress (#2789). None when absent.
    anthropic_system_extras: dict[str, Any] | None = None


class RequestMeta(BaseModel):
    no_cache: bool = False
    # RFC 9111 Cache-Control on the request (#2419). no-cache skips reads but
    # still allows puts; no-store skips both. X-Daari-No-Cache sets no_cache
    # (full bypass) for back-compat.
    cache_control_no_cache: bool = False
    cache_control_no_store: bool = False
    tier_override: str | None = None
    tier_cap: str | None = None
    # Max acceptable local-model latency in ms (X-Daari-Latency-Budget).
    latency_budget_ms: int | None = None
    # Wall-clock budget for the whole escalation chain (X-Daari-Deadline-Ms).
    # None means the request has no header deadline; the setting may still apply.
    deadline_ms: int | None = None
    client_id: str | None = None
    # Raw User-Agent (gateway sniff). Used for classify_user_turn agent shortcut.
    user_agent: str | None = None
    # OpenAI `user` or an explicit session id. Used only when session affinity
    # is on; absent values leave cache keys unchanged.
    user: str | None = None
    session_id: str | None = None
    # Set when a continuation replayed a pin. Not part of the cache key.
    session_pinned_tier: str | None = None
    no_frontier: bool = False
    confirm_tool: bool = False
    rerun_command: bool = False
    stream_include_usage: bool = False
    # Named boundaries.profiles overlay (X-Daari-Boundary-Profile / #171).
    boundary_profile: str | None = None
    # Named guardrails.profiles binding from the virtual key / team (#1548).
    # Never header-selectable: a client must not pick a looser profile.
    guardrail_profile: str | None = None
    # Operator / guardrail-profile floor for OpenRouter provisional providers (#2513).
    allow_provisional_providers: bool | None = None
    # Key/team/guardrail floor for OpenAI Safety Retention under ZDR (#2540).
    allow_safety_retention_openai: bool | None = None
    allow_safety_retention_google: bool | None = None
    allow_safety_retention_other: bool | None = None
    # L6 residency pin from virtual key / team (#466).
    region_pin: str | None = None
    # Anthropic per-request inference geography: us | global (#2792).
    inference_geo: str | None = None
    # Expanded model allowlist (#708). None = that side does not restrict.
    key_model_patterns: list[str] | None = None
    team_model_patterns: list[str] | None = None
    # Resolved per-server MCP tool-name allowlist (#1288). None = unrestricted;
    # the egress client falls back to the global mcp_policy.server_tools block.
    mcp_server_tools: dict[str, list[str]] | None = None
    # Chargeback attribution (#709). Folded into cache keys only when
    # cache_scope is team or key (#768); global leaves hashes unchanged.
    key_id: str | None = None
    team_id: str | None = None
    app_group_id: str | None = None
    # Per-key/team opt-in: do not persist this tenant's prompt bytes (#2347).
    zero_retention: bool = False
    # Key / team scoped routing.signal_overrides (#2050). None = none bound.
    key_signal_overrides: list[Any] | None = None
    team_signal_overrides: list[Any] | None = None
    # Request tags from X-Daari-Tags and/or metadata.tags (#2078).
    tags: list[str] = Field(default_factory=list)
    # Effective isolation: global (default) | team | key. Set from the virtual
    # key and team; unauthenticated requests stay global.
    cache_scope: str = "global"
    # Client anthropic-beta / anthropic-version forwarded on the L6 Anthropic leg (#455).
    anthropic_beta: str | None = None
    anthropic_version: str | None = None
    # Prior Anthropic model id when failover / mid-conversation switch left 5.2 (#2205).
    anthropic_prior_model: str | None = None
    # Anthropic message-threads create/continue body (#2093). None when omitted.
    anthropic_thread: dict | None = None
    # Soft-ignored continue on local tiers (anthropic.thread_continue_soft) (#2093).
    anthropic_thread_soft_ignored: bool = False
    # Readable Responses content parts flattened away (e.g. input_file) (#2105).
    # Not part of L0/L1 cache keys; surfaces as daari_meta.warning.
    dropped_content_parts: list[str] = Field(default_factory=list)
    # Anthropic user profile id for end-customer safety isolation (#1844).
    anthropic_user_profile_id: str | None = None
    # Linked billing policy forwarded on Anthropic L6 only (#2403).
    # Shape: {"type": "billing_policy", "bill_to": "self"|"user_profile"}.
    billing_policy: dict | None = None
    # Anthropic Resumable Messages beta body (#2759). L6-only; not model input.
    anthropic_resumption: dict | None = None
    anthropic_server_timeout_minutes: int | None = None
    # Messages context_management / compaction / fallbacks, L6-only (#2803).
    anthropic_passthrough: dict[str, Any] | None = None
    # Anthropic async ``wait`` server tools, appended verbatim on L6 only (#2767).
    anthropic_async_wait_tools: list[dict[str, Any]] | None = None
    # Sanitized X-Request-ID (or generated) for spend/log correlation (#965).
    request_id: str | None = None
    # Decision-classifier hint (#1292). Not part of the L0/L1 cache key.
    decision_tier: str | None = None
    decision_classifier: dict | None = None
    # Compact-to-fit honesty when history was actually trimmed before L6 (#1351).
    compact_to_fit: dict | None = None
    # Unsupported context_management shapes warned on local legs (#2464).
    context_management_warning: str | None = None
    # Inbound Authorization bearer for MCP egress OBO token exchange (#1319).
    # Never logged; excluded from L0/L1 cache keys (explicit field lists).
    authorization_bearer: str | None = None
    # Opt-in team/key BYOK frontier credential (#2216). Plain or secret:// ref;
    # never logged. Unset keeps the global frontier key.
    frontier_api_key: str | None = None
    # Optional named frontier.providers slot id for this tenant (#2216).
    frontier_pool: str | None = None
    # Which layer supplied each binding side (key | team) for outcome counters (#2316).
    frontier_api_key_source: str | None = None
    frontier_pool_source: str | None = None
    # Origin of frontier_api_key for ledger attribution: team | key (#2314).
    frontier_credential_source: str | None = None
    # OpenRouter-shaped exclusive BYOK: no shared-pool fallthrough (#2510).
    frontier_is_exclusive: bool = False
    # OpenRouter-shaped is_byok_only: block shared capacity for the failed provider (#2541).
    frontier_is_byok_only: bool = False
    # OpenRouter-shaped is_required: block shared capacity for covered models (#2552).
    # byok_only wins when both are true. None coverage means every model.
    frontier_is_required: bool = False
    frontier_allowed_models: list[str] | None = None
    # Per-turn Responses ``instructions`` kept off the cacheable input prefix (#2376).
    responses_instructions: str | None = None
    # Background Responses ``completion_window`` (``2h`` / ``8h``) for ledger (#2377).
    completion_window: str | None = None
    # Set only by the batches facade so L6 serves bill at the batch rate (#2771).
    batch_pricing: bool = False
    # The client slug ended in ``:tee``; kept after routing rewrites the model (#2773).
    tee_slug: bool = False
    # Responses cancel/disconnect: settle only when the provider already reported
    # usage — never invent spend from character estimates (#2555).
    responses_cancel_provider_usage_only: bool = False

    @property
    def skip_cache_read(self) -> bool:
        return bool(
            self.no_cache or self.cache_control_no_cache or self.cache_control_no_store
        )

    @property
    def skip_cache_put(self) -> bool:
        return bool(self.no_cache or self.cache_control_no_store)

    @property
    def cache_bypass(self) -> str | None:
        if self.skip_cache_read or self.skip_cache_put:
            return "bypass"
        return None


class PiiScrubState:
    """Per-request PII placeholder map shared by every copy of a request (#2783)."""

    def __init__(self) -> None:
        self.seen: dict[str, str] = {}
        self.pending_steps: list[tuple[str, dict[str, Any]]] = []

    def __copy__(self) -> PiiScrubState:
        return self

    def __deepcopy__(self, memo: dict[int, Any]) -> PiiScrubState:
        return self


class InternalRequest(BaseModel):
    messages: list[Message]
    model: str
    # None when the client omitted temperature (#1849 chat/Anthropic; #2102 OpenAI).
    temperature: float | None = None
    tools: list[Any] | None = None
    stream: bool = False
    # Generation controls the client asked for; previously dropped (#161).
    sampling: SamplingParams = Field(default_factory=SamplingParams)
    meta: RequestMeta = Field(default_factory=RequestMeta)
    # OpenRouter-shaped routing constraints (G2 / #224). None when omitted.
    provider: ProviderPreferences | None = None
    _pii_scrub: PiiScrubState = PrivateAttr(default_factory=PiiScrubState)

    @property
    def pii_scrub(self) -> PiiScrubState:
        return self._pii_scrub

    @model_validator(mode="after")
    def _tee_slug_implies_tee(self) -> InternalRequest:
        if has_tee_suffix(self.model):
            self.meta.tee_slug = True
            self.provider = with_tee(self.provider)
        return self

    @property
    def has_tool_calls_in_history(self) -> bool:
        for message in self.messages:
            if message.tool_calls:
                return True
        return False


class DaariMeta(BaseModel):
    tier: str
    cache_hit: bool = False
    # An L1 near-miss was injected as a draft to steer generation (#21);
    # surfaced as `x-daari-cache: draft` (#278).
    draft: bool = False
    # Request opted out of cache via Cache-Control / X-Daari-No-Cache (#2419).
    # Surfaced as `x-daari-cache: bypass`.
    cache_bypass: str | None = None
    executor: str
    provider_id: str | None = None
    # L6 slot region label when a frontier provider served the request (#466).
    region: str | None = None
    # Which credential signed L6: global | team | key, plus the winning
    # frontier.providers slot id (#2314). None on non-frontier responses.
    credential_source: str | None = None
    frontier_slot_id: str | None = None
    tool: str | None = None
    latency_ms: int = 0
    model: str | None = None
    task_type: str | None = None
    complexity: str | None = None
    trace_id: str | None = None
    confidence: float | None = None
    # Chars actually sent to the provider when it differs from the client
    # request (e.g. frontier prompt slimming); used for ledger accounting.
    prompt_chars: int | None = None
    # Token counts as reported by the provider. usage_estimated stays True when
    # they had to be derived from character length instead (#156).
    input_tokens: int | None = None
    output_tokens: int | None = None
    usage_estimated: bool = True
    escalated_from: str | None = None
    rule_id: str | None = None
    warning: str | None = None
    # Client params the serving tier could not honor (#1013).
    dropped_params: list[str] | None = None
    policy: str | None = None
    pending_command: str | None = None
    confirmation_prompt: str | None = None
    confirmation_header: str | None = None
    # Product boundary decision (F6): {label, stage, confidence, reason, mode}
    boundary: dict | None = None
    # Decision-classifier hop (#1292): {model, answer, complexity, tier}.
    decision: dict | None = None
    # Compact-to-fit trim before L6 (#1351): {messages_before, messages_after}.
    compact_to_fit: dict | None = None
    # Local pool host that served the request (issue #170).
    backend_id: str | None = None
    # G2: OpenRouter usage.cost, cached prompt tokens, and the client
    # `provider` constraint that was honored or refused.
    cost_usd: float | None = None
    # Kong-style input/output USD split next to cost_usd (#2182).
    cost_input_usd: float | None = None
    cost_output_usd: float | None = None
    # Server-side tool fees added on top of token cost when the provider did
    # not send usage.cost (#1770 / #2197). None when there is nothing to bill.
    tool_cost_usd: float | None = None
    # Per-tool call counts billed into tool_cost_usd (#2197), e.g.
    # {web_search: 2, file_search: 1}. None when empty.
    tool_usage: dict[str, int] | None = None
    cached_tokens: int | None = None
    # Anthropic cache_creation_input_tokens / cache writes for cost_usd (#1105).
    cache_write_tokens: int | None = None
    provider_prefs: dict | None = None
    # Where a `provider.tee` constraint was satisfied: on_box | frontier (#2773).
    tee_enforced: str | None = None

    # G3: local path is always $0; L6 rows keep upstream cost in cost_usd.
    daari_cost_usd: float | None = None
    # Client reasoning_effort when present (#297).
    reasoning_effort: str | None = None
    # Client service_tier when present (#430).
    service_tier: str | None = None
    # True when service_tier was copied from the upstream response body.
    service_tier_from_upstream: bool = False
    # Provider-reported Anthropic usage.speed (fast|standard) (#1702).
    usage_speed: str | None = None
    # Key/team residency pin for regional-processing cost uplift (#1531).
    region_pin: str | None = None
    # Requested, upstream-reported, and billed Anthropic inference_geo (#2792).
    inference_geo: str | None = None
    usage_inference_geo: str | None = None
    billed_inference_geo: str | None = None
    # True when tools / tool history make this an agent turn (ADR-0004 / #604).
    agent_turn: bool | None = None
    # Per-agent usage breakdown for multi_agent L6 (attribution only; totals
    # stay on input_tokens/output_tokens/cost_usd — never double-billed) (#1500).
    agent_usage: list[dict] | None = None
    # GenAI operation.name override for non-chat modalities (#1106).
    operation_name: str | None = None
    # Forwarded Anthropic user-profile id (audit; id only) (#1844).
    anthropic_user_profile_id: str | None = None
    # Who pays the Anthropic leg: platform | user_profile (#2403).
    bill_to: str | None = None
    # Bounded request-fact signals (#1996): has_images, has_tools, tool_count,
    # approx_context_tokens bucket, client_agent, category, complexity, phase.
    signals: dict | None = None
    # Named virtual model that resolved this response (#2023).
    virtual_model: str | None = None
    # Candidate id from routing.virtual_models that actually served (#2023).
    virtual_candidate: str | None = None


class InternalResponse(BaseModel):
    content: str
    model: str
    daari_meta: DaariMeta
    finish_reason: str = "stop"
    tool_calls: list[Any] | None = None
    # Responses `reasoning` item text when the backend produced chain-of-thought (#1133).
    reasoning_content: str | None = None
    reasoning_encrypted: str | None = None
    # OpenAI structured-output refusal text, kept apart from `content` (#2816).
    refusal: str | None = None
    # Ordered Responses `output` items when the frontier path must not flatten
    # interleaved reasoning / function_call / message turns (#2298).
    output_items: list[dict[str, Any]] | None = None
    # OpenRouter/OpenAI chat message annotations (citations) for batch results (#2542).
    annotations: list[Any] | None = None
    # Provider Messages content (signed thinking + text) in written order (#2749).
    anthropic_content: list[dict[str, Any]] | None = None
    # Anthropic Resumable Messages pause fields from L6 (#2759). None on local tiers.
    stop_details: dict[str, Any] | None = None
    incomplete_content: list[dict[str, Any]] | None = None
    # Anthropic context-management results from L6 (#2803).
    anthropic_context_management: dict[str, Any] | None = None
    anthropic_usage_iterations: list[Any] | None = None
    # Provider Messages `id` and cache `diagnostics` from Anthropic L6 (#2834).
    anthropic_message_id: str | None = None
    anthropic_diagnostics: Any | None = None
    anthropic_has_diagnostics: bool = False
    # MCP egress tools/call image items kept for a vision-capable tier (#2768).
    tool_images: list[ContentImage] | None = None
