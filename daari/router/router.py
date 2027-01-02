from __future__ import annotations

import asyncio
import hashlib
import json
import os
import random
import re
import time
import uuid
from fnmatch import fnmatchcase
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, AsyncIterator, Awaitable, Callable

import httpx

from daari.cache.command_context import CommandContextStore
from daari.cache.exact import ExactCache, cache_key
from daari.cache.semantic import OllamaEmbedder, SemanticCache, cosine_similarity
from daari.cache.singleflight import SingleFlight
from daari.cache.verify import build_verifier
from daari.config.settings import Settings
from daari.enterprise.cache import resolve_org_scoped_path
from daari.enterprise.client import OrgCacheClient, OrgLearningClient, OrgLearningFeedback
from daari.gateway.cost_headers import (
    FRONTIER_TIER,
    SessionAvoidedStore,
    StreamOutcome,
    stream_cached_tokens,
    stream_usage_cost_breakdown,
)
from daari.gateway.internal import DaariMeta, InternalRequest, InternalResponse, Message
from daari.gateway.provider_prefs import (
    ProvisionalProvidersUnavailable,
    RegionUnavailable,
    TeeUnavailable,
    ZdrRetentionConflict,
    ZdrUnavailable,
)
from daari.gateway.sampling import model_supports_thinking
from daari.observability.metrics import Metrics
from daari.observability.trace import TraceStore, add_step, end_trace, start_trace
from daari.observability.tokens import ollama_token_usage, response_token_usage
from daari.observability.usage import UsageLedger
from daari.policy.engine import PolicyEngine
from daari.pricing import (
    batch_factor,
    batch_pricing_provider,
    cost_breakdown,
    cost_usd,
    is_ollama_cloud_model,
    regional_processing_factor,
    multi_agent_cost_breakdown,
)
from daari.providers.integrations import (
    GitHubEnterpriseProvider,
    GitLabProvider,
    SourcegraphProvider,
)
from daari.providers.registry import ProviderRegistry
from daari.rules.dev_commands import DevCommandMatch, match_dev_command
from daari.rules.engine import apply_l2_rules
from daari.router.confidence import score_l3_confidence
from daari.router.frontier import FrontierExecutor
from daari.router.retry import RetryPolicy, run_upstream
from daari.router.mlx_executor import MLXExecutor
from daari.router.context_optimizer import optimize_messages
from daari.router.profile import PromptProfile, build_prompt_profile, categorize, strip_harness_text
from daari.tools.shell import ShellExecutor


def _openai_stream_error_frame(*, error_type: str, message: str) -> str:
    """In-band OpenAI SSE error (matches stream_idle_timeout shape; #973)."""
    return "data: " + json.dumps({"error": {"type": error_type, "message": message}}) + "\n\n"


def _anthropic_stream_error_frame(*, error_type: str, message: str) -> str:
    """In-band Anthropic SSE error event (#973)."""
    payload = {"type": "error", "error": {"type": error_type, "message": message}}
    return f"event: error\ndata: {json.dumps(payload)}\n\n"


def _guardrails_from_settings(settings: Settings) -> Any | None:
    from daari.gateway.guardrails import engine_from_settings

    return engine_from_settings(settings)


def _guardrail_profiles_from_settings(settings: Settings) -> dict[str, Any]:
    from daari.gateway.guardrails import profile_engines_from_settings

    return profile_engines_from_settings(settings)


def _boundaries_from_settings(settings: Settings, *, embedder: Any = None) -> Any | None:
    from daari.gateway.boundaries import (
        BoundaryEngine,
        default_local_judge,
        engine_from_settings,
    )

    engine = engine_from_settings(settings, judge=default_local_judge)
    if engine is None:
        # Dormant engine: global gate off, but named profiles remain selectable via
        # X-Daari-Boundary-Profile for the browser extension (#171).
        block = settings.boundaries
        if block.profiles:
            engine = BoundaryEngine.from_settings(block, judge=default_local_judge)
    if engine is not None and embedder is not None:
        engine.embedder = embedder
    return engine


def _build_l0_cache(settings: Settings, l0_path: Path) -> ExactCache:
    if getattr(settings.cache, "backend", "disk") == "redis":
        from daari.cache.redis_exact import RedisExactCache

        return RedisExactCache(
            settings.cache.redis_url,
            prefix=settings.cache.redis_prefix,
            enabled=settings.cache.l0.enabled,
            ttl_seconds=settings.cache.l0.ttl_seconds,
            timeout_seconds=float(getattr(settings.cache, "redis_timeout_seconds", 2.0) or 2.0),
        )
    return ExactCache(
        path=str(l0_path),
        enabled=settings.cache.l0.enabled,
        ttl_seconds=settings.cache.l0.ttl_seconds,
    )


def _build_l1_cache(
    settings: Settings,
    l1_path: Path,
    embedder: OllamaEmbedder,
    metrics: Any = None,
) -> SemanticCache:
    """diskcache default, or Redis when cache.backend=redis (issue #135)."""
    verifier = build_verifier(getattr(settings.cache.l1, "verify", "lexical"))
    if getattr(settings.cache, "backend", "disk") == "redis":
        from daari.cache.redis_semantic import RedisSemanticCache

        return RedisSemanticCache(
            settings.cache.redis_url,
            embedder,
            prefix=getattr(settings.cache, "redis_l1_prefix", "daari:l1:"),
            enabled=settings.cache.l1.enabled,
            similarity_threshold=settings.cache.l1.similarity_threshold,
            max_entries=settings.cache.l1.max_entries,
            ttl_seconds=settings.cache.l1.ttl_seconds,
            normalize_inputs=settings.cache.l1.normalize_inputs,
            verifier=verifier,
            metrics=metrics,
            timeout_seconds=float(getattr(settings.cache, "redis_timeout_seconds", 2.0) or 2.0),
        )
    return SemanticCache(
        path=str(l1_path),
        embedder=embedder,
        enabled=settings.cache.l1.enabled,
        similarity_threshold=settings.cache.l1.similarity_threshold,
        max_entries=settings.cache.l1.max_entries,
        ttl_seconds=settings.cache.l1.ttl_seconds,
        normalize_inputs=settings.cache.l1.normalize_inputs,
        verifier=verifier,
        metrics=metrics,
    )


def _catalog_from_settings(settings: Settings) -> Any:
    from daari.router.capabilities import catalog_from_settings

    return catalog_from_settings(settings)


def _openai_tool_call_deltas(tool_calls: list[Any]) -> list[dict[str, Any]]:
    """Convert Ollama-native tool calls (dict arguments, no id) to OpenAI delta shape."""
    deltas: list[dict[str, Any]] = []
    for index, call in enumerate(tool_calls):
        if not isinstance(call, dict):
            continue
        function = call.get("function") or {}
        arguments = function.get("arguments")
        if not isinstance(arguments, str):
            arguments = json.dumps(arguments or {})
        deltas.append(
            {
                "index": index,
                "id": call.get("id") or f"call_{uuid.uuid4().hex[:24]}",
                "type": "function",
                "function": {"name": function.get("name", ""), "arguments": arguments},
            }
        )
    return deltas


def _openai_deltas_from_anthropic_tool_event(event: dict[str, Any]) -> list[dict[str, Any]]:
    """Map Anthropic tool SSE payloads to OpenAI ``delta.tool_calls`` chunks (#934)."""
    event_type = event.get("type")
    if event_type == "content_block_start":
        block = event.get("content_block") or {}
        if not isinstance(block, dict) or block.get("type") != "tool_use":
            return []
        index = int(event.get("index") or 0)
        return [
            {
                "tool_calls": [
                    {
                        "index": index,
                        "id": block.get("id") or f"call_{uuid.uuid4().hex[:24]}",
                        "type": "function",
                        "function": {"name": block.get("name") or "", "arguments": ""},
                    }
                ]
            }
        ]
    if event_type == "content_block_delta":
        delta = event.get("delta") or {}
        if not isinstance(delta, dict) or delta.get("type") != "input_json_delta":
            return []
        index = int(event.get("index") or 0)
        partial = delta.get("partial_json") or ""
        return [
            {
                "tool_calls": [
                    {
                        "index": index,
                        "function": {"arguments": partial},
                    }
                ]
            }
        ]
    return []


def _draft_hint(draft: str, similarity: float) -> str:
    return (
        f"A previous answer to a similar question (similarity {similarity:.2f}) is provided "
        "below. Reuse whatever is still correct; reformat or correct it as needed rather "
        f"than writing from scratch.\n\n---\n{draft}"
    )


def estimate_num_ctx(prompt_chars: int, *, floor: int = 4096, ceiling: int = 32768) -> int:
    """Pick an Ollama num_ctx large enough for the prompt plus completion headroom.

    Ollama's default context silently truncates big prompts (issue #88 —
    Claude Code system prompts alone are >10k tokens), which manifests as
    empty streams. chars/4 approximates tokens; 2048 headroom for output.
    """
    estimated_tokens = max(0, prompt_chars) // 4 + 2048
    num_ctx = floor
    while num_ctx < estimated_tokens and num_ctx < ceiling:
        num_ctx *= 2
    return min(num_ctx, ceiling)


def _cacheable_turn(response: InternalResponse) -> bool:
    """Shared L0/L1 write gate: only complete turns are cached (#2330).

    A ``length`` / ``pause_turn`` / ``refusal`` turn served honestly to the
    client must not be replayed forever as a clean ``stop``.
    """
    from daari.router.stream_terminal import is_cacheable_finish_reason

    if not is_cacheable_finish_reason(response.finish_reason):
        return False
    if getattr(response, "refusal", None):
        return False
    from daari.gateway.content import has_compaction_block

    if has_compaction_block(getattr(response, "anthropic_content", None)):
        return False
    details = getattr(response, "stop_details", None)
    if isinstance(details, dict):
        resumption = details.get("resumption")
        if isinstance(resumption, dict) and resumption.get("type") == "available":
            return False
    return True


def _skip_prompt_cache_put(request: InternalRequest) -> bool:
    """Zero-retention / Cache-Control no-store / X-Daari-No-Cache skip puts (#2347, #2419)."""
    meta = getattr(request, "meta", None)
    if meta is None:
        return False
    if bool(getattr(meta, "zero_retention", False)):
        return True
    return bool(getattr(meta, "skip_cache_put", False))


def _zdr_enforced(request: InternalRequest) -> bool:
    prefs = getattr(request, "provider", None)
    return bool(prefs is not None and getattr(prefs, "zdr", False))


def _tee_requested(request: InternalRequest) -> bool:
    prefs = getattr(request, "provider", None)
    return bool(prefs is not None and getattr(prefs, "tee", False))


def _stamp_cache_bypass(request: InternalRequest, response: InternalResponse) -> InternalResponse:
    bypass = getattr(getattr(request, "meta", None), "cache_bypass", None)
    if bypass:
        response.daari_meta.cache_bypass = bypass
    return response


class OllamaRequestError(RuntimeError):
    """Ollama HTTP error with the response body preserved for diagnosis."""

    def __init__(self, status_code: int, url: str, body: str):
        self.status_code = status_code
        self.body = body[:500]
        super().__init__(f"Ollama {status_code} at {url}: {self.body}")


class OllamaStreamError(OllamaRequestError):
    """Generation failure Ollama reports inside an HTTP 200 stream (#2815)."""

    def __init__(self, detail: str):
        # 500 is what Ollama returns for the same failure on a non-stream call.
        super().__init__(500, "/api/chat", detail)
        self.args = (f"Ollama stream error: {self.body}",)


@dataclass
class OllamaExecutor:
    base_url: str
    default_model: str
    tier: str = "L3"
    timeout: float = 120.0
    retry: RetryPolicy | None = None
    metrics: Any = None
    pool_limits: Any = None
    _http: Any = field(default=None, init=False, repr=False)

    def _client(self) -> httpx.AsyncClient:
        if self._http is None or getattr(self._http, "is_closed", False):
            from daari.router.http_pool import PoolLimits, build_async_client

            self._http = build_async_client(
                httpx,
                base_url=self.base_url,
                limits=self.pool_limits or PoolLimits(),
            )
        return self._http

    async def aclose(self) -> None:
        if self._http is not None and not getattr(self._http, "is_closed", True):
            await self._http.aclose()
        self._http = None

    def _payload(self, request: InternalRequest, model: str, *, stream: bool) -> dict[str, Any]:
        # Claude Code trailing system messages must lead for llama templates
        # (#94); hoist only on the local Ollama path so Anthropic egress keeps
        # mid-conversation system turns (#1154).
        from daari.gateway.anthropic import hoist_system_messages

        ordered = hoist_system_messages(list(request.messages))
        messages: list[dict[str, Any]] = []
        for m in ordered:
            data = m.model_dump(
                exclude_none=True, exclude={"images", "audio", "anthropic_system_extras"}
            )
            tool_calls = data.get("tool_calls")
            image_b64 = [img.as_base64() for img in m.images if img.as_base64()]
            if tool_calls:
                # Ollama requires function.arguments as an object; OpenAI/Anthropic
                # conversions carry JSON strings (issue #88).
                for call in tool_calls:
                    function = call.get("function") if isinstance(call, dict) else None
                    if isinstance(function, dict) and isinstance(function.get("arguments"), str):
                        try:
                            function["arguments"] = json.loads(function["arguments"] or "{}")
                        except json.JSONDecodeError:
                            function["arguments"] = {}
            elif not data.get("content") and not image_b64:
                # Content-less non-tool-call messages make Ollama reject the batch.
                continue
            if image_b64:
                data["images"] = image_b64
            messages.append(data)
        payload: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "stream": stream,
        }
        prompt_chars = sum(len(m.content or "") for m in request.messages)
        from daari.gateway.sampling import filter_tools_by_allowed

        tools = filter_tools_by_allowed(request.tools, request.sampling.tool_choice)
        if tools:
            payload["tools"] = tools
            prompt_chars += len(json.dumps(tools))
        options: dict[str, Any] = {"num_ctx": estimate_num_ctx(prompt_chars)}
        # Client-requested generation controls (#161). num_ctx stays ours: it is
        # sized from the prompt, not something the client asks for.
        options.update(request.sampling.ollama_options())
        if request.temperature is not None:
            options["temperature"] = request.temperature
        payload["options"] = options
        response_format = request.sampling.ollama_format()
        if response_format:
            payload["format"] = response_format
        # reasoning_effort / facade think → top-level think when supported (#297/#1011).
        think = request.sampling.ollama_think()
        if think is not None and model_supports_thinking(model):
            payload["think"] = think
        if request.sampling.keep_alive is not None:
            payload["keep_alive"] = request.sampling.keep_alive
        if request.sampling.tool_search is not None:
            payload["tool_search"] = request.sampling.tool_search
        if request.sampling.response_compaction is not None:
            payload["response_compaction"] = request.sampling.response_compaction
        return payload

    @staticmethod
    def _with_hoisted_system(request: InternalRequest) -> InternalRequest:
        from daari.gateway.anthropic import hoist_system_messages

        hoisted = hoist_system_messages(list(request.messages))
        if hoisted is request.messages or hoisted == request.messages:
            return request
        return request.model_copy(update={"messages": hoisted})

    async def execute(self, request: InternalRequest) -> InternalResponse:
        request = self._with_hoisted_system(request)
        model = request.model or self.default_model
        started = time.perf_counter()
        payload = self._payload(request, model, stream=False)
        from daari.router.deadline import nonstream_timeout

        timeout = nonstream_timeout(self.timeout, self.tier)

        async def attempt() -> dict[str, Any]:
            from daari.observability.otel import inject_trace_headers

            response = await self._client().post(
                "/api/chat",
                json=payload,
                headers=inject_trace_headers(),
                timeout=timeout,
            )
            if response.status_code >= 400:
                raise OllamaRequestError(
                    response.status_code, str(response.request.url), response.text
                )
            return response.json()

        data = await run_upstream(
            attempt,
            upstream=f"ollama:{self.tier}",
            policy=self.retry,
            timeout=timeout,
            metrics=self.metrics,
        )
        message = data.get("message") or {}
        content = message.get("content") or ""
        tool_calls = message.get("tool_calls") or None
        thinking = message.get("thinking")
        reasoning_content = (
            thinking.strip() if isinstance(thinking, str) and thinking.strip() else None
        )
        latency_ms = int((time.perf_counter() - started) * 1000)
        input_tokens, output_tokens, estimated = ollama_token_usage(data, request, content)
        from daari.observability.tokens import ollama_cached_tokens

        cached_tokens = ollama_cached_tokens(data)
        from daari.router.stream_terminal import normalize_stream_finish_reason

        # Honest non-stream done_reason (length / pause_turn / refusal) so the
        # cache gate and the client see truncation (#2330); abort stays a stop
        # here because the non-stream failure path is the HTTP error itself.
        done_reason = normalize_stream_finish_reason(data.get("done_reason"))
        if tool_calls:
            finish_reason = "tool_calls"
        elif done_reason in {
            "length",
            "pause_turn",
            "refusal",
            "schema_enforcement_failed",
            "model_context_window_exceeded",
        }:
            finish_reason = done_reason
        else:
            finish_reason = "stop"
        return InternalResponse(
            content=content,
            model=model,
            finish_reason=finish_reason,
            tool_calls=tool_calls,
            reasoning_content=reasoning_content,
            daari_meta=DaariMeta(
                tier=self.tier,
                cache_hit=False,
                executor="ollama",
                provider_id=f"ollama:{self.tier.lower()}",
                latency_ms=latency_ms,
                model=model,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                usage_estimated=estimated,
                cached_tokens=cached_tokens,
            ),
        )

    async def stream(self, request: InternalRequest) -> AsyncIterator[dict]:
        request = self._with_hoisted_system(request)
        model = request.model or self.default_model
        payload = self._payload(request, model, stream=True)
        from daari.observability.otel import inject_trace_headers
        from daari.router.deadline import (
            aiter_with_ttft_deadline,
            deadline_bounded_stream,
            guard_upstream,
        )

        guard_upstream(self.tier)
        async with deadline_bounded_stream(
            self._client(),
            "POST",
            "/api/chat",
            json=payload,
            headers=inject_trace_headers(),
            timeout=self.timeout,
        ) as response:
            if response.status_code >= 400:
                body = (await response.aread()).decode("utf-8", errors="replace")
                raise OllamaRequestError(response.status_code, str(response.request.url), body)
            async for line in aiter_with_ttft_deadline(response.aiter_lines()):
                if not line:
                    continue
                event = json.loads(line)
                error = event.get("error") if isinstance(event, dict) else None
                if error:
                    detail = (error if isinstance(error, str) else json.dumps(error)).strip()
                    if detail:
                        raise OllamaStreamError(detail)
                yield event


@dataclass
class CallableProvider:
    id: str
    tier: str
    execute_fn: Callable[[InternalRequest], Awaitable[InternalResponse]]

    async def health(self) -> bool:
        return True

    async def execute(self, request: InternalRequest) -> InternalResponse:
        return await self.execute_fn(request)


@dataclass
class _InputPolicy:
    """Outcome of the pre-generation boundary and guardrail gate."""

    refusal: InternalResponse | None = None
    refusal_tier: str | None = None
    boundary_meta: dict | None = None
    warning: str | None = None


class Router:
    def __init__(
        self,
        cache: ExactCache,
        semantic_cache: SemanticCache,
        metrics: Metrics,
        ollama_l3: OllamaExecutor | MLXExecutor | None = None,
        ollama_l4: OllamaExecutor | MLXExecutor | None = None,
        ollama_l5: OllamaExecutor | MLXExecutor | None = None,
        ollama: OllamaExecutor | None = None,
        frontier: FrontierExecutor | None = None,
        command_context: CommandContextStore | None = None,
        shell_executor: ShellExecutor | None = None,
        policy: PolicyEngine | None = None,
        provider_registry: ProviderRegistry | None = None,
        model_preference: str = "balanced",
        model_weights: dict[str, dict[str, float]] | None = None,
        integration_triggers: dict[str, list[str]] | None = None,
        skills_system_prefix: str = "",
        org_cache_client: OrgCacheClient | None = None,
        org_learning_client: OrgLearningClient | None = None,
        org_learning_enabled: bool = False,
        usage_ledger: UsageLedger | None = None,
        category_policies: dict[str, Any] | None = None,
        signal_overrides: list[Any] | None = None,
        trace_store: TraceStore | None = None,
        feedback_store: Any | None = None,
        tuner: Any | None = None,
        example_store: Any | None = None,
        shadow_rng: Any | None = None,
        model_profile_store: Any | None = None,
        warm_tracker: Any | None = None,
        learned_router: Any | None = None,
        *,
        l1_shadow_sample_rate: float = 0.0,
        tier_shadow_sample_rate: float = 0.0,
        tier_shadow_compare_tier: str = "",
        tier_shadow_daily_usd: float = 0.0,
        shadow_rules: list[Any] | None = None,
        latency_budget_ms: int = 0,
        request_deadline_seconds: float | None = None,
        ttft_aware: bool = False,
        ttft_percentile: float = 0.95,
        ttft_min_samples: int = 20,
        frontier_enabled: bool = False,
        confidence_threshold: float = 0.7,
        l1_draft_threshold: float = 0.75,
        context_optimizer_enabled: bool = True,
        context_max_history: int = 20,
        context_squeeze_whitespace: bool = True,
        context_compact: bool = False,
        stream_fallback_continue: bool = False,
        compact_to_fit_enabled: bool = False,
        compact_to_fit_max_messages: int = 32,
        compact_to_fit_max_tokens: int = 0,
        frontier_compress: bool = False,
        frontier_compress_ratio: float = 0.6,
        max_tier_for_chat: str | None = None,
        frontier_daily_budget_usd: float = 0.0,
        frontier_monthly_budget_usd: float = 0.0,
        frontier_soft_budget_ratio: float = 0.8,
        frontier_price_per_1k_tokens: float = 0.002,
        pricing: Any = None,
        frontier_scrub_pii: bool = False,
        frontier_slim_prompts: bool = True,
        frontier_max_history: int = 8,
        guardrails: Any | None = None,
        guardrail_profiles: dict[str, Any] | None = None,
        audit: Any | None = None,
        boundaries: Any | None = None,
        capability_catalog: Any | None = None,
        otel_enabled: bool = False,
        otel_include_request_tags: bool = False,
        otel_include_user_agent: bool = False,
        org_pool: OllamaExecutor | MLXExecutor | None = None,
        local_pool: Any | None = None,
        local_pool_frontier_fallback: bool = False,
        virtual_models: dict[str, list[str]] | None = None,
        virtual_model_selection: str = "ordered",
        virtual_model_latency_slo_ms: dict[str, float] | None = None,
        virtual_classify_settings: Any | None = None,
        reasoning_effort_escalation: bool = False,
        stall_escalation: bool = False,
        stall_repeats: int = 3,
        stall_window: int = 6,
        phase_routing: bool = False,
        phase_window: int = 6,
        phase_map: dict[str, int | str] | None = None,
        session_affinity: bool = False,
        session_affinity_ttl_seconds: float = 1800.0,
        session_affinity_redis_client: Any | None = None,
        session_affinity_redis_url: str | None = None,
        session_affinity_redis_timeout_seconds: float = 2.0,
        classify_user_turn: bool = False,
        classify_user_turn_agents: bool = True,
        harness_aware_profile: bool = True,
        context_window_escalation: bool = True,
        context_window_buffer: float = 0.95,
        context_windows: dict[str, int] | None = None,
        decision_classifier_enabled: bool = False,
        decision_classifier_model: str = "nimble",
        decision_classifier_timeout_seconds: float = 5.0,
        decision_classifier_agent_turns: bool = False,
        systemone_base_url: str = "",
        systemone_api_key: str = "",
        models_lifecycle: dict[str, Any] | None = None,
    ) -> None:
        self.cache = cache
        self._l0_singleflight = SingleFlight()
        self.semantic_cache = semantic_cache
        self.ollama_l3 = (
            ollama_l3
            or ollama
            or OllamaExecutor(
                base_url="http://127.0.0.1:11434",
                default_model="llama3.2:3b",
                tier="L3",
            )
        )
        self.ollama_l4 = (
            ollama_l4
            or ollama_l3
            or ollama
            or OllamaExecutor(
                base_url=self.ollama_l3.base_url,
                default_model=self.ollama_l3.default_model,
                tier="L4",
            )
        )
        self.ollama_l5 = (
            ollama_l5
            or ollama_l4
            or ollama_l3
            or ollama
            or OllamaExecutor(
                base_url=self.ollama_l3.base_url,
                default_model=self.ollama_l4.default_model,
                tier="L5",
            )
        )
        self.metrics = metrics
        self.frontier = frontier
        self.command_context = command_context
        self.shell_executor = shell_executor or ShellExecutor()
        self.policy = policy or PolicyEngine()
        self.provider_registry = provider_registry or ProviderRegistry()
        self.model_preference = model_preference
        self.model_weights = model_weights or {}
        self.integration_triggers = integration_triggers or {}
        self.skills_system_prefix = skills_system_prefix.strip()
        self.org_cache_client = org_cache_client
        self.org_learning_client = org_learning_client
        self.org_learning_enabled = org_learning_enabled
        self.frontier_enabled = frontier_enabled
        self.confidence_threshold = confidence_threshold
        self.usage_ledger = usage_ledger
        self.category_policies = category_policies or {}
        self.signal_overrides = list(signal_overrides or [])
        self.trace_store = trace_store
        self.feedback_store = feedback_store
        self.tuner = tuner
        self.example_store = example_store
        self.model_profile_store = model_profile_store
        self.warm_tracker = warm_tracker
        self.learned_router = learned_router
        self.latency_budget_ms = latency_budget_ms
        self.request_deadline_seconds = request_deadline_seconds
        self.ttft_aware = bool(ttft_aware)
        self.ttft_percentile = float(ttft_percentile)
        self.ttft_min_samples = max(1, int(ttft_min_samples))
        self._warm_models: set[str] = set()
        self.l1_shadow_sample_rate = max(0.0, min(1.0, l1_shadow_sample_rate))
        self._shadow_rng = shadow_rng or random.random
        self._shadow_tasks: set[Any] = set()
        self._shadow_stats_cache: tuple[float, dict[str, Any]] | None = None
        # Tier shadow evals (#318): share the rng and task set with the L1 check.
        self.tier_shadow_sample_rate = max(0.0, min(1.0, tier_shadow_sample_rate))
        self.tier_shadow_compare_tier = (tier_shadow_compare_tier or "").upper()
        self.tier_shadow_daily_usd = max(0.0, float(tier_shadow_daily_usd))
        self._tier_shadow_spend: tuple[str, float] = ("", 0.0)
        self.shadow_rules = self._normalize_shadow_rules(shadow_rules)
        self.l1_draft_threshold = l1_draft_threshold
        self.context_optimizer_enabled = context_optimizer_enabled
        self.context_max_history = context_max_history
        self.context_squeeze_whitespace = context_squeeze_whitespace
        self.context_compact = context_compact
        self.stream_fallback_continue = bool(stream_fallback_continue)
        self.compact_to_fit_enabled = bool(compact_to_fit_enabled)
        self.compact_to_fit_max_messages = max(1, int(compact_to_fit_max_messages))
        self.compact_to_fit_max_tokens = max(0, int(compact_to_fit_max_tokens))
        self.frontier_compress = frontier_compress
        self.frontier_compress_ratio = frontier_compress_ratio
        # Compaction summaries keyed by prefix hash (Trust PRD T2b).
        self._compaction_cache: dict[str, str] = {}
        self.max_tier_for_chat = max_tier_for_chat
        self.frontier_daily_budget_usd = frontier_daily_budget_usd
        self.frontier_monthly_budget_usd = frontier_monthly_budget_usd
        self.frontier_soft_budget_ratio = frontier_soft_budget_ratio
        self.frontier_price_per_1k_tokens = frontier_price_per_1k_tokens
        self.pricing = pricing
        self.frontier_scrub_pii = frontier_scrub_pii
        self.frontier_slim_prompts = frontier_slim_prompts
        self.frontier_max_history = frontier_max_history
        self.guardrails = guardrails
        # Named guardrails.profiles engines keyed by name (#1548). None value =
        # profile declared with enabled: false (bound tenants exempt).
        self.guardrail_profiles: dict[str, Any] = dict(guardrail_profiles or {})
        self.audit = audit
        self.boundaries = boundaries
        self.capability_catalog = capability_catalog
        self.otel_enabled = otel_enabled
        self.otel_include_request_tags = bool(otel_include_request_tags)
        self.otel_include_user_agent = bool(otel_include_user_agent)
        self.org_pool = org_pool
        self.reasoning_effort_escalation = reasoning_effort_escalation
        self.stall_escalation = bool(stall_escalation)
        self.stall_repeats = max(1, int(stall_repeats))
        self.stall_window = max(1, int(stall_window))
        self.phase_routing = bool(phase_routing)
        self.phase_window = max(1, int(phase_window))
        from daari.router.phase import default_phase_map

        self.phase_map = dict(phase_map) if phase_map is not None else default_phase_map()
        self.session_affinity = bool(session_affinity)
        from daari.router.session_affinity import ProfilePinStore, SessionPinStore

        self.session_pins = SessionPinStore(
            ttl_seconds=session_affinity_ttl_seconds,
            redis_client=session_affinity_redis_client,
            redis_url=session_affinity_redis_url,
            redis_timeout_seconds=session_affinity_redis_timeout_seconds,
        )
        self.session_savings = SessionAvoidedStore(
            ttl_seconds=session_affinity_ttl_seconds,
            redis_client=session_affinity_redis_client,
            redis_url=session_affinity_redis_url,
            redis_timeout_seconds=session_affinity_redis_timeout_seconds,
        )
        self.classify_user_turn = bool(classify_user_turn)
        self.classify_user_turn_agents = bool(classify_user_turn_agents)
        self.harness_aware_profile = bool(harness_aware_profile)
        self.profile_pins = ProfilePinStore(
            ttl_seconds=session_affinity_ttl_seconds,
            redis_client=session_affinity_redis_client,
            redis_url=session_affinity_redis_url,
            redis_timeout_seconds=session_affinity_redis_timeout_seconds,
        )
        self.context_window_escalation = bool(context_window_escalation)
        self.context_window_buffer = float(context_window_buffer)
        self.context_windows = dict(context_windows) if context_windows else {}
        self.decision_classifier_enabled = bool(decision_classifier_enabled)
        self.decision_classifier_model = (decision_classifier_model or "nimble").strip() or "nimble"
        self.decision_classifier_timeout_seconds = float(decision_classifier_timeout_seconds or 5.0)
        self.decision_classifier_agent_turns = bool(decision_classifier_agent_turns)
        self.systemone_base_url = (systemone_base_url or "").strip().rstrip("/")
        self.systemone_api_key = (systemone_api_key or "").strip()
        self.models_lifecycle = dict(models_lifecycle) if models_lifecycle else {}
        self.local_pool = local_pool
        self.local_pool_frontier_fallback = bool(local_pool_frontier_fallback)
        self.virtual_models = dict(virtual_models or {})
        sel = (virtual_model_selection or "ordered").strip().lower() or "ordered"
        self.virtual_model_selection = (
            sel if sel in {"ordered", "performance", "cost"} else "ordered"
        )
        self.virtual_model_latency_slo_ms = {
            str(k).strip(): float(v)
            for k, v in dict(virtual_model_latency_slo_ms or {}).items()
            if str(k).strip() and float(v) > 0
        }
        from daari.router.virtual_models import VirtualModelPerformanceTracker

        self.virtual_model_perf = VirtualModelPerformanceTracker()
        self.virtual_classify_settings = virtual_classify_settings

    @property
    def ollama(self) -> OllamaExecutor:
        return self.ollama_l3

    def _apply_lifecycle_warning(
        self, request: InternalRequest, response: InternalResponse
    ) -> None:
        """Attach daari_meta.warning when the requested model is deprecated (#1521).

        Shipped lifecycle rows merge under the operator map, so an empty
        ``models.lifecycle`` still warns for stock deprecated ids (#2439).
        """
        from types import SimpleNamespace

        from daari.router.capabilities import anthropic_lifecycle_fields

        configured = getattr(
            getattr(self, "virtual_classify_settings", None), "models", None
        )
        settings = SimpleNamespace(
            models=SimpleNamespace(
                lifecycle=self.models_lifecycle,
                lifecycle_as_of=getattr(configured, "lifecycle_as_of", None),
            )
        )
        stage = anthropic_lifecycle_fields(request.model or "", settings).get("lifecycle")
        if stage != "deprecated":
            return
        existing = response.daari_meta.warning
        if existing and "model_deprecated" in existing:
            return
        response.daari_meta.warning = (
            f"{existing}; model_deprecated" if existing else "model_deprecated"
        )

    def _gate_client_tiers(self, request: InternalRequest) -> str | None:
        """Clear unsupported Ultrafast / Anthropic fast mode before egress (#1519, #1702, #2053)."""
        from daari.pricing import (
            resolve_anthropic_speed,
            resolve_anthropic_speed_lifecycle,
            resolve_service_tier_for_request,
        )

        tier_decision = resolve_service_tier_for_request(
            model=request.model,
            service_tier=getattr(request.sampling, "service_tier", None),
            region_pin=getattr(request.meta, "region_pin", None),
        )
        if request.sampling.service_tier != tier_decision.service_tier:
            request.sampling.service_tier = tier_decision.service_tier
        if tier_decision.dropped_params:
            names = list(request.sampling.gated_dropped_params or [])
            for name in tier_decision.dropped_params:
                if name not in names:
                    names.append(name)
            request.sampling.gated_dropped_params = names
        requested_speed = getattr(request.sampling, "speed", None)
        life = resolve_anthropic_speed_lifecycle(
            model=request.model,
            speed=requested_speed,
            settings=getattr(self, "virtual_classify_settings", None),
            anthropic_beta=getattr(request.meta, "anthropic_beta", None),
        )
        warnings: list[str] = []
        prior_warning = getattr(request.sampling, "gate_warning", None)
        if prior_warning:
            for part in str(prior_warning).split(";"):
                token = part.strip()
                if token and token not in warnings:
                    warnings.append(token)
        if tier_decision.warning:
            warnings.append(tier_decision.warning)
        if life.action == "reject":
            # Gateway should 400 before route; if we get here, strip and surface.
            request.sampling.speed = None
            if life.reject_detail:
                warnings.append(life.reject_detail)
        elif life.action == "degrade":
            request.sampling.speed = None
            if life.warning:
                warnings.append(life.warning)
            metrics = getattr(self, "metrics", None)
            if metrics is not None and hasattr(metrics, "record_soft_warning"):
                metrics.record_soft_warning("deprecated_speed_degraded")
        else:
            speed_decision = resolve_anthropic_speed(
                model=request.model,
                speed=requested_speed,
                anthropic_beta=getattr(request.meta, "anthropic_beta", None),
            )
            if request.sampling.speed != speed_decision.speed:
                request.sampling.speed = speed_decision.speed
            if speed_decision.warning:
                warnings.append(speed_decision.warning)
            if life.action == "warn" and life.warning:
                warnings.append(life.warning)
        request.sampling.gate_warning = "; ".join(warnings) or None
        return request.sampling.gate_warning

    def _merge_gate_warning(self, response: InternalResponse, warning: str | None) -> None:
        if not warning:
            return
        existing = response.daari_meta.warning
        if existing and warning in existing:
            return
        response.daari_meta.warning = f"{existing}; {warning}" if existing else warning

    def _tier_models(self) -> dict[str, str]:
        return {
            "L3": self.ollama_l3.default_model,
            "L4": self.ollama_l4.default_model,
            "L5": self.ollama_l5.default_model,
        }

    def _filter_capable_tiers(self, tiers: list[str], request: InternalRequest) -> list[str]:
        if self.capability_catalog is None:
            return tiers
        from daari.router.capabilities import filter_tiers_by_capability, required_capabilities

        required = required_capabilities(request)
        if not required:
            return tiers
        extra_models: dict[str, list[str]] = {}
        if self.local_pool is not None:
            for slot in self.local_pool.slots:
                if slot.kind == "openai" and slot.model:
                    for slot_tier in slot.tiers:
                        extra_models.setdefault(slot_tier, []).append(slot.model)
        kept = filter_tiers_by_capability(
            tiers,
            tier_models=self._tier_models(),
            catalog=self.capability_catalog,
            required=required,
            extra_models=extra_models,
        )
        if kept != tiers:
            add_step(
                "capability_filter",
                required=sorted(required),
                before=tiers,
                after=kept,
            )
            if "vision" in required or "audio" in required:
                from daari.gateway.request_log import log_gateway_event

                log_gateway_event(
                    "modality_escalation",
                    {
                        "from": next((tier for tier in tiers if tier not in kept), None),
                        "to": kept[0] if kept else None,
                        "required": sorted(required),
                    },
                )
        if not kept:
            # A vision/audio request on a text-only stack used to run anyway and
            # answer as if no media was sent (#164 / #2037). Refuse rather than
            # silently degrade. Frontier counts as a candidate when it declares
            # the required caps (audio input_audio → L6).
            if self._frontier_satisfies_capabilities(required, request):
                return kept
            from daari.router.capabilities import UnsupportedCapability

            raise UnsupportedCapability(required)
        return kept

    def ensure_capable(self, request: InternalRequest) -> None:
        """Raise before a stream starts so the client sees HTTP 422, not an SSE error."""
        self._ensure_web_search_frontier(request)
        self._ensure_multi_agent_frontier(request)
        self._filter_capable_tiers(["L3", "L4", "L5"], request)

    def _multi_agent_requested(self, request: InternalRequest) -> bool:
        multi = getattr(request.sampling, "multi_agent", None)
        return isinstance(multi, dict) and bool(multi.get("enabled"))

    def _ensure_web_search_frontier(self, request: InternalRequest) -> None:
        """Fail closed when the client asked for web search but L6 is blocked (#1295)."""
        if not request.sampling.web_search_options:
            return
        from daari.gateway.sampling import WebSearchUnavailable

        if request.meta.no_frontier:
            raise WebSearchUnavailable("no_frontier")
        if (
            not self.frontier_enabled
            or self.frontier is None
            or not bool(getattr(self.frontier, "api_key", None))
        ):
            raise WebSearchUnavailable("frontier_disabled")
        if not self._frontier_reachable(request):
            cap = self._effective_tier_cap(request)
            if cap in self._TIER_ORDER:
                raise WebSearchUnavailable(f"tier_cap:{cap}")
            raise WebSearchUnavailable("frontier_not_allowed")
        if self._frontier_budget_state() == "exceeded":
            raise WebSearchUnavailable("frontier_budget_exceeded")

    def _ensure_multi_agent_frontier(self, request: InternalRequest) -> None:
        """Fail closed when multi_agent.enabled cannot reach L6 (#1478)."""
        if not self._multi_agent_requested(request):
            return
        from daari.gateway.sampling import MultiAgentUnavailable

        if request.meta.no_frontier:
            raise MultiAgentUnavailable("no_frontier")
        if (
            not self.frontier_enabled
            or self.frontier is None
            or not bool(getattr(self.frontier, "api_key", None))
        ):
            raise MultiAgentUnavailable("frontier_disabled")
        if not self._frontier_reachable(request):
            cap = self._effective_tier_cap(request)
            if cap in self._TIER_ORDER:
                raise MultiAgentUnavailable(f"tier_cap:{cap}")
            raise MultiAgentUnavailable("frontier_not_allowed")
        if self._frontier_budget_state() == "exceeded":
            raise MultiAgentUnavailable("frontier_budget_exceeded")

    async def _serve_web_search_frontier(
        self, request: InternalRequest, started: float
    ) -> InternalResponse:
        """Skip local text tiers and answer on L6 when web_search_options is set."""
        from daari.gateway.request_log import log_gateway_event
        from daari.router.deadline import guard_upstream

        add_step("escalate", to="L6", reason="web_search_required")
        log_gateway_event("web_search_required", {"to": "L6"})
        budget_state = self._frontier_budget_state()
        if budget_state == "soft":
            add_step("budget_check", exceeded=False, soft=True)
        guard_upstream("L6")
        l6_request = await self._frontier_request(request)
        l6_response = await self.frontier.execute(
            l6_request,
            escalated_from="web_search",
            local_confidence=0.0,
        )
        l6_response.daari_meta.prompt_chars = sum(
            len(message.content or "") for message in l6_request.messages
        )
        l6_response.daari_meta.warning = "web_search_required"
        self.metrics.record_escalation()
        self._record(l6_response, started)
        return l6_response

    async def _serve_multi_agent_frontier(
        self, request: InternalRequest, started: float
    ) -> InternalResponse:
        """Skip local tiers when Responses multi_agent.enabled is set (#1478)."""
        from daari.gateway.request_log import log_gateway_event
        from daari.router.deadline import guard_upstream

        add_step("escalate", to="L6", reason="multi_agent_required")
        log_gateway_event("multi_agent_required", {"to": "L6"})
        budget_state = self._frontier_budget_state()
        if budget_state == "soft":
            add_step("budget_check", exceeded=False, soft=True)
        guard_upstream("L6")
        l6_request = await self._frontier_request(request)
        l6_response = await self.frontier.execute(
            l6_request,
            escalated_from="multi_agent",
            local_confidence=0.0,
        )
        l6_response.daari_meta.prompt_chars = sum(
            len(message.content or "") for message in l6_request.messages
        )
        l6_response.daari_meta.warning = "multi_agent_required"
        self.metrics.record_escalation()
        self._record(l6_response, started)
        return l6_response

    def _guardrails_for(self, request: InternalRequest | None, *, log_miss: bool = False) -> Any:
        """Per-request engine: bound guardrails.profiles entry, else global (#1548)."""
        engine = self._resolve_guardrails(request, log_miss=log_miss)
        if engine is not None and getattr(engine, "metrics", False) is None:
            engine.metrics = self.metrics
        return engine

    def _resolve_guardrails(
        self, request: InternalRequest | None, *, log_miss: bool = False
    ) -> Any:
        if request is None:
            return self.guardrails
        from daari.gateway.guardrails import bound_profile_name

        name = bound_profile_name(request)
        if name is None:
            return self.guardrails
        if name not in self.guardrail_profiles:
            # Renamed/removed profile keeps global coverage; surface the miss once.
            if log_miss:
                from daari.gateway.request_log import log_gateway_event

                add_step("guardrail_profile_unknown", profile=name)
                log_gateway_event("guardrail_profile_unknown", {"profile": name})
            return self.guardrails
        return self.guardrail_profiles[name]

    def _apply_guardrail_hits(
        self,
        hits: list[Any],
        *,
        warning: str | None,
        text: str | None = None,
        engine: Any = None,
    ) -> None:
        from daari.gateway.guardrails import format_blocked_content_for_log
        from daari.gateway.request_log import log_gateway_event

        engine = engine if engine is not None else self.guardrails
        log_blocked = bool(getattr(engine, "log_blocked_content", False))
        for hit in hits:
            step_kwargs: dict[str, Any] = {
                "stage": hit.stage,
                "rule": hit.rule,
                "action": hit.action,
                "detail": hit.detail,
            }
            content = None
            if text is not None:
                content = format_blocked_content_for_log(
                    text, enabled=log_blocked, action=hit.action
                )
            if content is not None:
                step_kwargs["content"] = content
            add_step("guardrail", **step_kwargs)
            if content is not None:
                # Opt-in forensics only (#2183); default-off stays add_step-only.
                log_gateway_event(
                    "guardrail",
                    {
                        "stage": hit.stage,
                        "rule": hit.rule,
                        "action": hit.action,
                        "detail": hit.detail,
                        "content": content,
                    },
                )
            if hasattr(self.metrics, "record_guardrail"):
                self.metrics.record_guardrail(hit.action, kind=getattr(hit, "kind", None) or "deny")
            if hit.action == "block":
                self._audit_guardrail_block(hit, content=content)
        if warning:
            add_step("guardrail_warning", warning=warning)

    def _audit_guardrail_block(self, hit: Any, *, content: str | None = None) -> None:
        """Write a chat guardrail block to the audit ledger (#1610)."""
        audit = self.audit
        if audit is None:
            settings = getattr(self.guardrails, "settings", None)
            if settings is not None:
                try:
                    from daari.enterprise.postgres_audit import audit_log_from_settings

                    audit = audit_log_from_settings(settings)
                except Exception:
                    return
        if audit is None or not getattr(audit, "enabled", True):
            return
        try:
            detail: dict[str, Any] = {
                "rule": hit.rule,
                "stage": hit.stage,
                "action": hit.action,
                "kind": getattr(hit, "kind", None) or "deny",
            }
            if content is not None:
                detail["content"] = content
            audit.record(
                actor="anonymous",
                role="system",
                action="guardrail.blocked",
                detail=detail,
            )
        except Exception:
            return

    def _incremental_output_scanner(self, request: InternalRequest | None = None) -> Any | None:
        """Holdback scanner when guardrails.stream_mode=incremental (#375)."""
        engine = self._guardrails_for(request)
        if engine is None or not getattr(engine, "enabled", False):
            return None
        if not getattr(engine, "output_rules", None):
            return None
        if getattr(engine, "stream_mode", "buffered") != "incremental":
            return None
        from daari.gateway.guardrails import IncrementalOutputScanner

        return IncrementalOutputScanner(
            engine,
            holdback=int(getattr(engine, "stream_holdback_chars", 256) or 256),
        )

    def _record_stream_guardrail(self, scanner: Any) -> None:
        hits = list(getattr(scanner, "hits", []) or [])
        warning = getattr(scanner, "warning", None)
        if not hits and not warning:
            return
        stream_text = getattr(scanner, "scanned_text", None)
        if not isinstance(stream_text, str) or not stream_text:
            stream_text = getattr(scanner, "_raw", None)
        if not isinstance(stream_text, str):
            stream_text = None
        self._apply_guardrail_hits(
            hits, warning=warning, text=stream_text, engine=getattr(scanner, "engine", None)
        )
        from daari.gateway.request_log import log_gateway_event

        log_gateway_event(
            "stream_guardrail",
            {
                "hits": [{"stage": h.stage, "rule": h.rule, "action": h.action} for h in hits],
                "blocked": bool(getattr(scanner, "blocked", False)),
                "warning": warning,
            },
        )

    async def _apply_input_policy(
        self, request: InternalRequest, profile: PromptProfile
    ) -> _InputPolicy:
        """Boundary and input-guardrail gate shared by every entry point.

        Streaming used to skip this, which made both features inert for IDE
        clients (#154). Any new entry point must call this before generation.
        """
        from daari.gateway.guardrails import blocked_response

        policy = _InputPolicy()
        from daari.gateway.boundaries import engine_for_request

        boundaries = engine_for_request(
            self.boundaries,
            profile=getattr(request.meta, "boundary_profile", None),
        )
        if boundaries is not None and getattr(boundaries, "enabled", False):
            decision = await boundaries.classify(request)
            mode = getattr(boundaries, "mode", "block")
            policy.boundary_meta = decision.as_meta(mode=mode)
            add_step(
                "boundary",
                label=decision.label,
                stage=decision.stage,
                confidence=decision.confidence,
                reason=decision.reason,
                mode=mode,
            )
            if hasattr(self.metrics, "record_boundary"):
                self.metrics.record_boundary(decision.label, decision.stage)
            if decision.label == "out":
                if mode == "block":
                    from daari.gateway.boundaries import refused_response

                    policy.refusal = refused_response(
                        request,
                        boundaries.settings.refuse_message,
                        decision,
                        mode=mode,
                    )
                    policy.refusal_tier = "boundary"
                    return policy
                policy.warning = f"boundary_out:{decision.reason}"
        guardrails = self._guardrails_for(request, log_miss=True)
        if guardrails is not None and getattr(guardrails, "enabled", False):
            if getattr(guardrails, "allow_provisional_providers", True) is False:
                request.meta.allow_provisional_providers = False
            if getattr(guardrails, "allow_safety_retention_openai", None) is False:
                request.meta.allow_safety_retention_openai = False
            if getattr(guardrails, "allow_safety_retention_google", None) is False:
                request.meta.allow_safety_retention_google = False
            if getattr(guardrails, "allow_safety_retention_other", None) is False:
                request.meta.allow_safety_retention_other = False
            input_text = "\n".join(m.content or "" for m in request.messages if m.role != "system")
            check_input = getattr(guardrails, "check_input_async", None)
            if check_input is not None:
                inbound = await check_input(request)
            else:
                inbound = guardrails.check_input(request)
            if inbound.hits:
                self._apply_guardrail_hits(
                    inbound.hits, warning=inbound.warning, text=input_text, engine=guardrails
                )
            if inbound.blocked:
                denial = getattr(inbound, "block_message", None) or guardrails.block_message
                policy.refusal = blocked_response(request, denial)
                policy.refusal_tier = "guardrail"
                return policy
            policy.warning = inbound.warning or policy.warning
            # Opt-in scan of role=tool / tool_result payloads (#387). Mutates
            # request in place on redact so cache keys and execute see scrubbed text.
            if getattr(guardrails, "scan_tool_results", False):
                tool_text = "\n".join(m.content or "" for m in request.messages if m.role == "tool")
                tool_scan = guardrails.check_tool_results(request)
                if tool_scan.hits:
                    self._apply_guardrail_hits(
                        tool_scan.hits, warning=tool_scan.warning, text=tool_text, engine=guardrails
                    )
                if tool_scan.blocked:
                    denial = getattr(tool_scan, "block_message", None) or guardrails.block_message
                    policy.refusal = blocked_response(request, denial)
                    policy.refusal_tier = "guardrail"
                    return policy
                policy.warning = tool_scan.warning or policy.warning
        return policy

    def _apply_output_policy(
        self, response: InternalResponse, *, request: InternalRequest | None = None
    ) -> InternalResponse:
        """Output guardrails. Returns the response the client should receive."""
        guardrails = self._guardrails_for(request)
        if guardrails is None or not getattr(guardrails, "enabled", False):
            return response
        outbound = guardrails.check_output(response)
        if outbound.hits:
            self._apply_guardrail_hits(
                outbound.hits,
                warning=outbound.warning,
                text=response.content or "",
                engine=guardrails,
            )
        if outbound.response is not None:
            response = outbound.response
        if outbound.warning and not response.daari_meta.warning:
            response.daari_meta.warning = outbound.warning
        return response

    async def _apply_output_policy_async(
        self, response: InternalResponse, *, request: InternalRequest | None = None
    ) -> InternalResponse:
        """Async output guardrails with decision-rule offload (#1610)."""
        guardrails = self._guardrails_for(request)
        if guardrails is None or not getattr(guardrails, "enabled", False):
            return response
        check_output = getattr(guardrails, "check_output_async", None)
        if check_output is not None:
            outbound = await check_output(response)
        else:
            outbound = guardrails.check_output(response)
        refusal = getattr(response, "refusal", None)
        if refusal:
            if outbound.blocked:
                outbound.response = outbound.response.model_copy(update={"refusal": None})
            else:
                probe = response.model_copy(update={"content": refusal})
                scanned = (
                    await check_output(probe)
                    if check_output is not None
                    else guardrails.check_output(probe)
                )
                outbound.hits = [*outbound.hits, *scanned.hits]
                outbound.warning = outbound.warning or scanned.warning
                if scanned.hits:
                    base = outbound.response if outbound.response is not None else response
                    update = (
                        {"content": scanned.response.content, "refusal": None}
                        if scanned.blocked
                        else {"refusal": scanned.response.content}
                    )
                    outbound.response = base.model_copy(update=update)
                    outbound.blocked = scanned.blocked
        if outbound.hits:
            self._apply_guardrail_hits(
                outbound.hits,
                warning=outbound.warning,
                text=response.content or "",
                engine=guardrails,
            )
        if outbound.response is not None:
            response = outbound.response
        if outbound.warning and not response.daari_meta.warning:
            response.daari_meta.warning = outbound.warning
        return response

    def _output_guardrails_active(self, request: InternalRequest | None) -> bool:
        engine = self._guardrails_for(request)
        return (
            engine is not None
            and bool(getattr(engine, "enabled", False))
            and bool(getattr(engine, "output_rules", None))
        )

    async def _apply_stream_output_policy(
        self, response: InternalResponse, request: InternalRequest
    ) -> InternalResponse:
        """Output guardrails for complete answers on early stream exits (#2821).

        Cached and shared answers may be raw, so every exit scans with the
        caller's own rules. The copy keeps the stored entry untouched.
        """
        if not self._output_guardrails_active(request):
            return response
        return await self._apply_output_policy_async(
            response.model_copy(deep=True), request=request
        )

    async def _scan_stream_text(
        self, text: str, request: InternalRequest, *, tier: str, model: str | None = None
    ) -> str:
        if not text.strip() or not self._output_guardrails_active(request):
            return text
        response = InternalResponse(
            content=text,
            model=model or request.model or "daari",
            daari_meta=DaariMeta(tier=tier, executor="ollama" if tier != "L6" else "frontier"),
        )
        scanned = await self._apply_output_policy_async(response, request=request)
        return scanned.content

    async def route(self, request: InternalRequest) -> InternalResponse:
        from daari.router.deadline import (
            bind_request_deadline,
            deadline_active,
            resolve_deadline_seconds,
        )

        if not deadline_active():
            seconds = resolve_deadline_seconds(
                getattr(request.meta, "deadline_ms", None),
                getattr(self, "request_deadline_seconds", None),
            )
            if seconds is not None:
                with bind_request_deadline(seconds, metrics=self.metrics):
                    return await self.route(request)
        # Ultrafast / Anthropic fast mode: gate before L6 / cost (#1519, #1702).
        ultrafast_warning = self._gate_client_tiers(request)
        profile, reused = self._resolve_prompt_profile(request)
        trace = start_trace() if self.trace_store is not None else None
        self._flush_pii_scrub_steps(request)
        if reused:
            add_step(
                "classify_user_turn",
                reused=True,
                category=profile.category,
                complexity=profile.complexity,
            )
        add_step(
            "profile",
            category=profile.category,
            complexity=profile.complexity,
            prompt_tokens_est=profile.prompt_tokens_est,
            reasoning_effort=request.sampling.reasoning_effort,
            service_tier=request.sampling.service_tier,
        )
        if not reused:
            profile = await self._apply_learned_route(request, profile)
            profile = await self._apply_decision_classifier(request, profile)
            self._remember_user_turn_profile(request, profile)
        profile, request_signals = self._apply_signal_overrides(request, profile)
        policy = await self._apply_input_policy(request, profile)
        boundary_meta = policy.boundary_meta
        input_warning = policy.warning or ultrafast_warning
        if ultrafast_warning and policy.warning and policy.warning != ultrafast_warning:
            input_warning = f"{policy.warning}; {ultrafast_warning}"
        if policy.refusal is not None:
            response = policy.refusal
            if response.daari_meta.task_type is None:
                response.daari_meta.task_type = profile.category
            if request_signals is not None and response.daari_meta.signals is None:
                response.daari_meta.signals = dict(request_signals)
            add_step("served", tier=policy.refusal_tier, cache_hit=False, latency_ms=0)
            if trace is not None:
                response.daari_meta.trace_id = trace.trace_id
                self.trace_store.save(
                    trace,
                    tier=policy.refusal_tier,
                    category=profile.category,
                    team_id=getattr(request.meta, "team_id", None) or "",
                    zdr_enforced=_zdr_enforced(request),
                )
            end_trace()
            self._record_finish_reason(response.finish_reason)
            return self._stamp_agent_turn(request, response)
        try:
            request = self._apply_compaction_trigger(request)
            response = await self._route_impl(request, profile)
        except Exception:
            end_trace()
            raise
        if boundary_meta is not None:
            response.daari_meta.boundary = boundary_meta
        response = await self._apply_output_policy_async(response, request=request)
        if input_warning and not response.daari_meta.warning:
            response.daari_meta.warning = input_warning
        self._apply_lifecycle_warning(request, response)
        # Say so when a requested parameter could not be honored, rather than
        # returning 200 as though it had been (#161). Frontier answers come from a
        # provider that does support them, so only local tiers warn. Appended
        # rather than assigned: a low-confidence answer already sets a warning,
        # and that is exactly when a client most needs to know what else was
        # dropped.
        if response.daari_meta.tier != "L6":
            on_ollama = request.sampling.presence_penalty is None or self._served_by_ollama(
                response
            )
            unsupported = request.sampling.unsupported_locally(ollama=on_ollama)
            dropped = list(request.sampling.dropped_param_names(ollama=on_ollama))
            if getattr(request.meta, "compact_to_fit", None) is not None:
                # compaction_trigger was honored on-box via compact_to_fit (#2514).
                dropped = [name for name in dropped if name != "compaction_trigger"]
                unsupported = [
                    note for note in unsupported if not note.startswith("compaction_trigger ")
                ]
            for name in request.sampling.gated_dropped_params or []:
                if name not in dropped:
                    dropped.append(name)
            for name in getattr(request.meta, "anthropic_passthrough", None) or {}:
                if name not in dropped:
                    dropped.append(name)
            # Ollama 0.34 knobs: forward on Ollama hops; declare drops otherwise (#1066).
            if response.daari_meta.executor != "ollama":
                unsupported = unsupported + request.sampling.unsupported_non_ollama()
                for name in request.sampling.ollama_034_knob_names():
                    if name not in dropped:
                        dropped.append(name)
            if unsupported:
                existing = response.daari_meta.warning
                notes = "; ".join(unsupported)
                response.daari_meta.warning = f"{existing}; {notes}" if existing else notes
            if dropped:
                response.daari_meta.dropped_params = dropped
                from daari.gateway.request_log import log_gateway_event

                log_gateway_event(
                    "dropped_params",
                    {
                        "params": dropped,
                        "request_id": getattr(request.meta, "request_id", None),
                        "tier": response.daari_meta.tier,
                    },
                )
                # Catalog capability requested on a tier that cannot honor it (#1851).
                if "thinking.between_tools" in dropped:
                    metrics = getattr(self, "metrics", None)
                    if metrics is not None and hasattr(metrics, "record_soft_warning"):
                        metrics.record_soft_warning("thinking_between_tools_stripped")
        else:
            from daari.router.anthropic_messages import served_anthropic_l6

            passthrough = getattr(request.meta, "anthropic_passthrough", None) or {}
            if "diagnostics" in passthrough and not served_anthropic_l6(response):
                dropped = list(response.daari_meta.dropped_params or [])
                if "diagnostics" not in dropped:
                    dropped.append("diagnostics")
                response.daari_meta.dropped_params = dropped
        if response.daari_meta.task_type is None:
            response.daari_meta.task_type = profile.category
        if response.daari_meta.complexity is None:
            response.daari_meta.complexity = profile.complexity
        if request_signals is not None and response.daari_meta.signals is None:
            response.daari_meta.signals = dict(request_signals)
        if request.meta.decision_classifier and response.daari_meta.decision is None:
            response.daari_meta.decision = dict(request.meta.decision_classifier)
        self._copy_compact_to_fit_meta(request, response)
        if request.sampling.reasoning_effort and response.daari_meta.reasoning_effort is None:
            response.daari_meta.reasoning_effort = request.sampling.reasoning_effort
        if request.sampling.service_tier and response.daari_meta.service_tier is None:
            response.daari_meta.service_tier = request.sampling.service_tier
        if getattr(request.meta, "region_pin", None) and response.daari_meta.region_pin is None:
            response.daari_meta.region_pin = request.meta.region_pin
        response.daari_meta.inference_geo = getattr(request.meta, "inference_geo", None)
        if response.daari_meta.cache_hit:
            response.daari_meta.usage_inference_geo = None
            response.daari_meta.billed_inference_geo = None
        profile_id = getattr(request.meta, "anthropic_user_profile_id", None)
        if profile_id and response.daari_meta.anthropic_user_profile_id is None:
            response.daari_meta.anthropic_user_profile_id = profile_id
        response.daari_meta.tee_enforced = None
        if _tee_requested(request) or (
            (response.daari_meta.provider_prefs or {}).get("tee") is True
            and response.daari_meta.tier == "L6"
        ):
            on_box = response.daari_meta.tier != "L6" or response.daari_meta.cache_hit
            response.daari_meta.tee_enforced = "on_box" if on_box else "frontier"
            if on_box:
                add_step("tee_on_box", tier=response.daari_meta.tier)
        self._maybe_shadow_rules(request, profile, response)
        add_step(
            "served",
            tier=response.daari_meta.tier,
            cache_hit=response.daari_meta.cache_hit,
            latency_ms=response.daari_meta.latency_ms,
        )
        if trace is not None:
            response.daari_meta.trace_id = trace.trace_id
            self.trace_store.save(
                trace,
                tier=response.daari_meta.tier,
                category=profile.category,
                team_id=getattr(request.meta, "team_id", None) or "",
                zdr_enforced=_zdr_enforced(request),
            )
            if getattr(self, "otel_enabled", False):
                from daari.observability.otel import export_trace

                export_trace(
                    trace,
                    request=request,
                    response=response,
                    include_request_tags=bool(getattr(self, "otel_include_request_tags", False)),
                    include_user_agent=bool(getattr(self, "otel_include_user_agent", False)),
                )
        end_trace()
        self._note_cloud_billing(response)
        self._ledger_record(request, response)
        self._feedback_record(profile, response)
        self._example_record(request, profile, response)
        self._maybe_tier_shadow(request, profile, response)
        self._record_finish_reason(response.finish_reason)
        return self._stamp_agent_turn(request, response)

    _MODEL_TIERS = {"L3", "L4", "L5", "L6"}

    @staticmethod
    def _stamp_agent_turn(request: InternalRequest, response: InternalResponse) -> InternalResponse:
        """Surface ADR-0004 agent-turn detection on daari_meta (#604)."""
        if bool(request.tools) or request.has_tool_calls_in_history:
            response.daari_meta.agent_turn = True
        return response

    def _feedback_record(self, profile: PromptProfile | None, response: InternalResponse) -> None:
        """Implicit D1 outcome capture — metadata only, best-effort."""
        if self.feedback_store is None:
            return
        meta = response.daari_meta
        if meta.tier not in self._MODEL_TIERS or meta.cache_hit:
            return
        try:
            self.feedback_store.record_outcome(
                trace_id=meta.trace_id,
                category=profile.category if profile is not None else meta.task_type,
                complexity=profile.complexity if profile is not None else meta.complexity,
                tier=meta.tier,
                confidence=meta.confidence,
                escalated=meta.tier == "L6" or meta.escalated_from is not None,
                latency_ms=meta.latency_ms,
            )
        except Exception:
            pass

    def _apply_signal_overrides(
        self, request: InternalRequest, profile: PromptProfile
    ) -> tuple[PromptProfile, dict[str, Any]]:
        """Extract request-fact signals; optionally apply first matching override (#1996/#2050)."""
        from daari.gateway.request_log import log_gateway_event
        from daari.router.phase import classify_phase
        from daari.router.signals import (
            apply_signal_override,
            extract_signals,
            match_scoped_signal_override,
            merge_scoped_signal_overrides,
        )

        phase_name: str | None = None
        if self.phase_routing and (request.tools or request.has_tool_calls_in_history):
            match = classify_phase(request.messages, window=self.phase_window)
            if match is not None:
                phase_name = match.phase
        signals = extract_signals(request, profile, phase=phase_name)
        log_gateway_event(
            "signals",
            {
                "signals": signals,
                "request_id": getattr(request.meta, "request_id", None),
            },
        )
        # Precedence: key → team → global; unauthenticated sees global only (#2050).
        scoped = merge_scoped_signal_overrides(
            key_rules=getattr(request.meta, "key_signal_overrides", None) or (),
            team_rules=getattr(request.meta, "team_signal_overrides", None) or (),
            global_rules=self.signal_overrides,
        )
        rule, scope = match_scoped_signal_override(signals, scoped)
        if rule is None:
            return profile, signals
        rule_id = str(getattr(rule, "id", None) or "anonymous")
        scope_label = scope if scope in {"key", "team", "global"} else "global"
        profile, levers = apply_signal_override(profile, request, rule)
        # Refresh category/complexity on the stamped signals after override.
        signals = {
            **signals,
            "category": profile.category,
            "complexity": profile.complexity,
        }
        detail = {
            "rule": rule_id,
            "scope": scope_label,
            "match": dict(getattr(rule, "match", None) or {}),
            "category": getattr(rule, "category", None),
            "max_tier": levers.get("max_tier"),
            "tier_pin": levers.get("tier_pin"),
            "reasoning_effort": levers.get("reasoning_effort"),
            "request_id": getattr(request.meta, "request_id", None),
        }
        add_step("signal_override", **{k: v for k, v in detail.items() if k != "request_id"})
        log_gateway_event("signal_override", detail)
        metrics = getattr(self, "metrics", None)
        if metrics is not None and hasattr(metrics, "record_signal_override"):
            metrics.record_signal_override(rule=rule_id, scope=scope_label)
        return profile, signals

    def _policy_for(self, profile: PromptProfile | None) -> Any | None:
        if profile is None:
            return None
        return self.category_policies.get(profile.category)

    def _category_cache_skip(self, profile: PromptProfile | None) -> bool:
        policy = self._policy_for(profile)
        return policy is not None and getattr(policy, "cache", "default") == "skip"

    def _category_cache_max_age(self, profile: PromptProfile | None) -> float | None:
        policy = self._policy_for(profile)
        if policy is None:
            return None
        ttl = getattr(policy, "ttl_seconds", None)
        return float(ttl) if isinstance(ttl, (int, float)) else None

    def _open_spend_context(self, request: InternalRequest, request_id: str) -> None:
        ledger = getattr(self, "spend_ledger", None)
        if ledger is None or not getattr(ledger, "enabled", False):
            return
        from daari.observability.spend import SpendContext, bind_spend_context

        meta = request.meta
        from daari.router.anthropic_messages import request_cache_ttl

        bind_spend_context(
            SpendContext(
                key_id=getattr(meta, "key_id", None) or "",
                team_id=getattr(meta, "team_id", None) or "",
                app_group_id=getattr(meta, "app_group_id", None) or "",
                client_id=meta.client_id or "",
                user_id=getattr(meta, "user", None) or "",
                request_id=request_id or "",
                requested_model=request.model or "",
                service_tier=getattr(request.sampling, "service_tier", None),
                region_pin=getattr(meta, "region_pin", None),
                completion_window=getattr(meta, "completion_window", None),
                pricing=self.pricing,
                fallback_per_1k=float(self.frontier_price_per_1k_tokens or 0.002),
                cache_ttl=request_cache_ttl(request),
                credential_source=getattr(meta, "frontier_credential_source", None) or "",
            )
        )

    def _note_cloud_billing(self, response: InternalResponse) -> None:
        """Flag an unpriced Ollama ``:cloud`` serve on daari_meta (#1707)."""
        from daari.pricing import apply_cloud_billing_warning

        apply_cloud_billing_warning(
            response.daari_meta,
            self.pricing,
            fallback_per_1k=float(self.frontier_price_per_1k_tokens or 0.002),
            model=response.daari_meta.model or response.model,
        )

    @staticmethod
    def _stamp_spend_binding(bound: Any, meta: DaariMeta | None) -> None:
        """Copy credential_source / frontier_slot_id from served meta onto the spend row (#2314)."""
        if meta is None:
            return
        source = getattr(meta, "credential_source", None)
        slot_id = getattr(meta, "frontier_slot_id", None)
        if source:
            bound.credential_source = str(source)
        if slot_id:
            bound.frontier_slot_id = str(slot_id)
        bill_to = getattr(meta, "bill_to", None)
        if bill_to:
            bound.bill_to = str(bill_to)

    def _ledger_record(self, request: InternalRequest, response: InternalResponse) -> None:
        if self.usage_ledger is None:
            return
        if response.daari_meta.prompt_chars is not None:
            prompt_chars = response.daari_meta.prompt_chars
        else:
            prompt_chars = sum(len(message.content or "") for message in request.messages)
        input_tokens, output_tokens, _ = response_token_usage(response, prompt_chars)
        self._open_spend_context(
            request,
            getattr(request.meta, "request_id", None)
            or response.daari_meta.trace_id
            or uuid.uuid4().hex[:16],
        )
        from daari.observability.spend import current_spend_context

        bound = current_spend_context()
        reported_speed = getattr(response.daari_meta, "usage_speed", None)
        if bound is not None and reported_speed:
            bound.usage_speed = reported_speed
        billed_geo = getattr(response.daari_meta, "billed_inference_geo", None)
        if bound is not None and billed_geo:
            bound.inference_geo = billed_geo
        if bound is not None:
            # Winning frontier slot + signing credential for invoice split (#2314).
            self._stamp_spend_binding(bound, response.daari_meta)
        # Bill the tier actually served (e.g. after service_tier degrade) (#1885).
        served_tier = getattr(response.daari_meta, "service_tier", None)
        if bound is not None and served_tier:
            bound.service_tier = served_tier
        from daari.router.anthropic_messages import request_cache_ttl

        cache_ttl = request_cache_ttl(request)
        write_tokens = int(response.daari_meta.cache_write_tokens or 0)
        if bound is not None:
            bound.tool_cost_usd = float(getattr(response.daari_meta, "tool_cost_usd", 0.0) or 0.0)
            usage = getattr(response.daari_meta, "tool_usage", None)
            bound.tool_usage = dict(usage) if isinstance(usage, dict) and usage else None
            bound.cache_ttl = cache_ttl
            bound.cache_write_tokens = write_tokens
            bound.cached_tokens = int(response.daari_meta.cached_tokens or 0)
        tool_usage = getattr(response.daari_meta, "tool_usage", None)
        if isinstance(tool_usage, dict) and tool_usage:
            from daari.gateway.provider_prefs import resolve_server_tool_prices

            prices = resolve_server_tool_prices(self.pricing)
            per_tool: dict[str, float] = {}
            for tool, count in tool_usage.items():
                usd = int(count or 0) * float(prices.get(str(tool), 0.0) or 0.0)
                if usd > 0.0:
                    per_tool[str(tool)] = usd
            self.metrics.record_server_tool_cost(per_tool)
        bill_tier = served_tier or getattr(request.sampling, "service_tier", None)
        confirmed_tier = (
            served_tier
            if getattr(response.daari_meta, "service_tier_from_upstream", False)
            else None
        )
        batch_provider = self._batch_provider_for(request, response)
        if bound is not None:
            bound.batch_provider = batch_provider
        if batch_provider is not None and response.daari_meta.cost_usd is not None:
            # Batch items run synchronously upstream, so a reported cost is
            # still the on-demand price.
            meta = response.daari_meta
            scale = batch_factor(batch_provider)
            meta.cost_usd = float(meta.cost_usd) * scale
            if meta.cost_input_usd is not None:
                meta.cost_input_usd = float(meta.cost_input_usd) * scale
            if meta.cost_output_usd is not None:
                meta.cost_output_usd = float(meta.cost_output_usd) * scale
        # When the provider omitted usage.cost, bill from pricing + request TTL (#1843).
        if (
            response.daari_meta.cost_usd is None
            and (response.daari_meta.tier or "").upper() == "L6"
        ):
            catalog_kwargs = dict(
                fallback_per_1k=float(self.frontier_price_per_1k_tokens or 0.002),
                cached_input_tokens=int(response.daari_meta.cached_tokens or 0),
                cache_write_tokens=write_tokens,
                cache_ttl=cache_ttl,
                service_tier=bill_tier,
                confirmed_service_tier=confirmed_tier,
                region_pin=getattr(request.meta, "region_pin", None),
                usage_speed=getattr(response.daari_meta, "usage_speed", None),
                completion_window=getattr(request.meta, "completion_window", None),
                batch_provider=batch_provider,
                inference_geo=billed_geo,
            )
            agent_usage = getattr(response.daari_meta, "agent_usage", None)
            if isinstance(agent_usage, list) and agent_usage:
                # multi_agent: each subagent at its declared model's rate (#1553).
                parts = multi_agent_cost_breakdown(
                    response.daari_meta.model or response.model,
                    input_tokens,
                    output_tokens,
                    agent_usage,
                    self.pricing,
                    **catalog_kwargs,
                )
            else:
                parts = cost_breakdown(
                    response.daari_meta.model or response.model,
                    input_tokens,
                    output_tokens,
                    self.pricing,
                    **catalog_kwargs,
                )
            response.daari_meta.cost_usd = parts.total
            response.daari_meta.cost_input_usd = parts.input_usd
            response.daari_meta.cost_output_usd = parts.output_usd
        # Provider-reported total without a split: derive input/output from
        # the pricing table and scale so they sum to cost_usd (#2182).
        elif (
            response.daari_meta.cost_usd is not None
            and response.daari_meta.cost_input_usd is None
            and response.daari_meta.cost_output_usd is None
            and (response.daari_meta.tier or "").upper() == "L6"
        ):
            parts = cost_breakdown(
                response.daari_meta.model or response.model,
                input_tokens,
                output_tokens,
                self.pricing,
                fallback_per_1k=float(self.frontier_price_per_1k_tokens or 0.002),
                cached_input_tokens=int(response.daari_meta.cached_tokens or 0),
                cache_write_tokens=write_tokens,
                cache_ttl=cache_ttl,
                service_tier=bill_tier,
                confirmed_service_tier=confirmed_tier,
                region_pin=getattr(request.meta, "region_pin", None),
                usage_speed=getattr(response.daari_meta, "usage_speed", None),
                completion_window=getattr(request.meta, "completion_window", None),
                batch_provider=batch_provider,
                inference_geo=billed_geo,
            )
            spent = float(response.daari_meta.cost_usd)
            if parts.total > 0:
                scale = spent / parts.total
                response.daari_meta.cost_input_usd = parts.input_usd * scale
                response.daari_meta.cost_output_usd = parts.output_usd * scale
            else:
                response.daari_meta.cost_input_usd = spent
                response.daari_meta.cost_output_usd = 0.0
        self.metrics.record_cache_write(tokens=write_tokens, ttl=cache_ttl)
        # Cumulative FinOps split next to cache-write counters (#2189).
        in_usd = float(getattr(response.daari_meta, "cost_input_usd", None) or 0.0)
        out_usd = float(getattr(response.daari_meta, "cost_output_usd", None) or 0.0)
        if (
            getattr(response.daari_meta, "cost_input_usd", None) is None
            and getattr(response.daari_meta, "cost_output_usd", None) is None
        ):
            in_usd, out_usd = 0.0, 0.0
        self.metrics.record_cost(input_usd=in_usd, output_usd=out_usd)
        self._record_regional_uplift(request, response)
        batch_kwargs: dict[str, float] = {}
        if batch_provider is not None:
            factor = batch_factor(batch_provider)
            billed = float(response.daari_meta.cost_usd or 0.0)
            self.metrics.record_batch_discount(
                provider=batch_provider, discount_usd=billed / factor - billed
            )
            batch_kwargs["batch_factor"] = factor
        # Linked billing: stamp bill_to; zero usage tokens so org budgets ignore
        # customer-paid legs while the spend ledger keeps catalog cost (#2403).
        from daari.router.anthropic_messages import bill_to_for_policy

        bill_to = bill_to_for_policy(getattr(request.meta, "billing_policy", None))
        if response.daari_meta.bill_to is None:
            response.daari_meta.bill_to = bill_to
        customer_paid = bill_to == "user_profile"
        if bound is not None:
            bound.bill_to = bill_to
            if customer_paid:
                bound.catalog_input_tokens = int(input_tokens)
                bound.catalog_output_tokens = int(output_tokens)
                bound.reported_cost = (
                    float(response.daari_meta.cost_usd)
                    if response.daari_meta.cost_usd is not None
                    else None
                )
        self.usage_ledger.record(
            tier=response.daari_meta.tier,
            cache_hit=response.daari_meta.cache_hit,
            prompt_chars=prompt_chars,
            completion_chars=len(response.content or ""),
            client_id=request.meta.client_id,
            user_id=request.meta.user,
            model=response.daari_meta.model or response.model,
            provider=response.daari_meta.provider_id,
            input_tokens=0 if customer_paid else input_tokens,
            output_tokens=0 if customer_paid else output_tokens,
            cached_tokens=response.daari_meta.cached_tokens,
            cache_write_tokens=response.daari_meta.cache_write_tokens,
            reported_cost=0.0 if customer_paid else response.daari_meta.cost_usd,
            **batch_kwargs,
        )
        perf = getattr(self, "performance_ledger", None)
        if perf is not None:
            try:
                perf.record(
                    cost_usd=float(response.daari_meta.cost_usd or 0.0),
                    latency_ms=int(response.daari_meta.latency_ms or 0),
                    frontier=(response.daari_meta.tier or "").upper() == "L6",
                )
                from daari.observability.performance_alerts import maybe_fire

                maybe_fire(perf, metrics=self.metrics)
            except Exception:
                pass

    def _batch_provider_for(
        self, request: InternalRequest, response: InternalResponse
    ) -> str | None:
        """Provider whose batch discount prices this serve, or None (#2771)."""
        meta = response.daari_meta
        if not getattr(request.meta, "batch_pricing", False):
            return None
        if (meta.tier or "").upper() != "L6":
            return None
        provider = meta.provider_id
        frontier = getattr(self, "frontier", None)
        slot_id = getattr(meta, "frontier_slot_id", None) or provider
        executor = None
        slots = getattr(frontier, "slots", None)
        if isinstance(slots, (list, tuple)):
            for slot in slots:
                if getattr(slot, "id", None) == slot_id:
                    executor = getattr(slot, "executor", None)
                    break
        elif frontier is not None and getattr(frontier, "provider", None) == provider:
            executor = frontier
        base_url = getattr(executor, "base_url", None)
        return batch_pricing_provider(provider, base_url if isinstance(base_url, str) else None)

    def _record_regional_uplift(
        self, request: InternalRequest, response: InternalResponse
    ) -> None:
        """Attribute the OpenAI regional-processing 1.10× surcharge by pin (#2323).

        Fires only when ``regional_processing_factor`` is above 1.0 for the
        served frontier model; the delta is billed − billed / factor, so a
        provider-reported total (which already carries the uplift) and a
        daari-priced total record the same share.
        """
        if (response.daari_meta.tier or "").upper() != "L6":
            return
        region_pin = getattr(request.meta, "region_pin", None)
        model = response.daari_meta.model or response.model
        geo = getattr(response.daari_meta, "billed_inference_geo", None)
        factor = regional_processing_factor(region_pin, model, geo)
        if factor <= 1.0:
            return
        if regional_processing_factor(region_pin, model) <= 1.0:
            region_pin = geo
        billed = float(response.daari_meta.cost_usd or 0.0)
        self.metrics.record_regional_processing(
            region=region_pin, uplift_usd=billed - billed / factor
        )

    def _settle_stream_inference_geo(
        self,
        request: InternalRequest,
        response: InternalResponse | None,
        tokens: tuple[int, int] | None = None,
    ) -> None:
        """Price and count a streamed L6 leg's inference_geo uplift (#2792)."""
        if response is None or (response.daari_meta.tier or "").upper() != "L6":
            return
        meta = response.daari_meta
        geo = getattr(meta, "billed_inference_geo", None)
        if not geo:
            return
        from daari.observability.spend import current_spend_context

        bound = current_spend_context()
        if bound is not None:
            bound.inference_geo = geo
        if regional_processing_factor(None, meta.model or response.model, geo) <= 1.0:
            return
        tokens_in, tokens_out = tokens or (int(meta.input_tokens or 0), int(meta.output_tokens or 0))
        billed = self._stream_usage_cost(
            "L6", prompt_tokens=tokens_in, completion_tokens=tokens_out, served=response
        )
        self._record_regional_uplift(
            request,
            response.model_copy(update={"daari_meta": meta.model_copy(update={"cost_usd": billed})}),
        )

    def _record_finish_reason(self, reason: str | None) -> None:
        """Count one settled turn's honest finish_reason / stop_reason (#2338)."""
        metrics = getattr(self, "metrics", None)
        record = getattr(metrics, "record_finish_reason", None)
        if record is None:
            return
        record(reason)

    def _example_record(
        self,
        request: InternalRequest,
        profile: PromptProfile | None,
        response: InternalResponse,
    ) -> None:
        """Opt-in D2a training-example capture — full text, never tool flows."""
        if self.example_store is None:
            return
        meta = response.daari_meta
        if (
            meta.tier not in self._MODEL_TIERS
            or meta.cache_hit
            or request.tools
            or request.has_tool_calls_in_history
            or not response.content.strip()
        ):
            return
        try:
            self.example_store.record(
                trace_id=meta.trace_id,
                category=profile.category if profile is not None else meta.task_type,
                complexity=profile.complexity if profile is not None else meta.complexity,
                tier=meta.tier,
                model=meta.model or response.model,
                messages=[
                    {"role": message.role, "content": message.content}
                    for message in request.messages
                    if message.content
                ],
                completion=response.content,
            )
        except Exception:
            pass

    # Trust PRD T1c: shadow-check tuning knobs.
    _SHADOW_AGREE_SIMILARITY = 0.80
    _SHADOW_MIN_SAMPLES = 20
    _SHADOW_FALSE_HIT_LIMIT = 0.10
    _L1_THRESHOLD_STEP = 0.02
    _SHADOW_STATS_TTL = 60.0

    async def _apply_learned_route(
        self, request: InternalRequest, profile: PromptProfile
    ) -> PromptProfile:
        """Trust PRD Train 4: confident learned category beats the heuristic."""
        if self.learned_router is None:
            return profile
        try:
            if not self.learned_router.available:
                return profile
            text = self._last_user_text(request.messages)
            if not text.strip():
                return profile
            embedding = await self.semantic_cache.embedder.embed(text)
            if embedding is None:
                return profile
            prediction = self.learned_router.predict(embedding)
        except Exception:
            return profile
        if prediction is None or prediction[0] == profile.category:
            return profile
        category, confidence = prediction
        add_step(
            "learned_route",
            category=category,
            confidence=confidence,
            heuristic=profile.category,
        )
        return profile.model_copy(update={"category": category})

    def _record_decision_classifier(self, *, outcome: str, latency_ms: int = 0) -> None:
        metrics = getattr(self, "metrics", None)
        if metrics is None or not hasattr(metrics, "record_decision_classifier"):
            return
        metrics.record_decision_classifier(outcome=outcome, latency_ms=latency_ms)

    async def _apply_decision_classifier(
        self, request: InternalRequest, profile: PromptProfile
    ) -> PromptProfile:
        """Optional systemone difficulty hop before heuristic tier pick (#1292)."""
        if not self.decision_classifier_enabled:
            return profile
        agent_turn = bool(request.tools) or request.has_tool_calls_in_history
        if agent_turn and not self.decision_classifier_agent_turns:
            self._record_decision_classifier(outcome="skipped")
            return profile
        # Client override wins; do not spend a classifier hop.
        if (request.meta.tier_override or "").upper() in {"L3", "L4", "L5"}:
            self._record_decision_classifier(outcome="skipped")
            return profile
        text = self._last_user_text(request.messages)
        if self.harness_aware_profile:
            text, _ = strip_harness_text(text)
        if not (text or "").strip():
            self._record_decision_classifier(outcome="skipped")
            return profile
        from daari.gateway.request_log import log_gateway_event
        from daari.router.decision_classifier import classify_via_systemone

        base_url = (
            (self.systemone_base_url or "").strip().rstrip("/")
            or getattr(self.ollama_l3, "base_url", "")
            or "http://127.0.0.1:11434"
        )
        started = time.perf_counter()
        try:
            result = await classify_via_systemone(
                base_url=base_url,
                model=self.decision_classifier_model,
                state=text,
                timeout_seconds=self.decision_classifier_timeout_seconds,
                api_key=self.systemone_api_key or None,
            )
        except Exception as exc:
            latency_ms = int((time.perf_counter() - started) * 1000)
            self._record_decision_classifier(outcome="heuristic_fallback", latency_ms=latency_ms)
            detail = {
                "error": str(exc),
                "model": self.decision_classifier_model,
                "degraded": True,
            }
            add_step("decision_classifier", **detail)
            log_gateway_event("decision_classifier_degraded", detail)
            return profile

        latency_ms = int((time.perf_counter() - started) * 1000)
        self._record_decision_classifier(outcome="success", latency_ms=latency_ms)
        request.meta.decision_tier = result.tier
        request.meta.decision_classifier = {
            "model": result.model,
            "answer": result.answer,
            "complexity": result.complexity,
            "tier": result.tier,
        }
        detail = {
            "model": result.model,
            "answer": result.answer,
            "complexity": result.complexity,
            "tier": result.tier,
            "heuristic_complexity": profile.complexity,
        }
        add_step("decision_classifier", **detail)
        log_gateway_event("decision_classifier", detail)
        if result.complexity == profile.complexity:
            return profile
        return profile.model_copy(update={"complexity": result.complexity})

    async def _refresh_warm_models(self) -> None:
        """Trust PRD T3c: keep the /api/ps warm set fresh (TTL-cached)."""
        if self.warm_tracker is None:
            return
        try:
            await self.warm_tracker.refresh()
        except Exception:
            pass

    def _shadow_stats(self) -> dict[str, Any]:
        if self.feedback_store is None:
            return {}
        now = time.monotonic()
        if (
            self._shadow_stats_cache is not None
            and now - self._shadow_stats_cache[0] < self._SHADOW_STATS_TTL
        ):
            return self._shadow_stats_cache[1]
        try:
            stats = self.feedback_store.shadow_stats(days=7)
        except Exception:
            stats = {}
        self._shadow_stats_cache = (now, stats)
        return stats

    def _l1_threshold_for_category(self, category: str | None) -> float:
        """Raise the L1 similarity bar for categories with measured false hits."""
        base = self.semantic_cache.similarity_threshold
        if category is None:
            return base
        stats = self._shadow_stats().get(category)
        if not stats or stats.get("samples", 0) < self._SHADOW_MIN_SAMPLES:
            return base
        if stats.get("false_hit_rate", 0.0) > self._SHADOW_FALSE_HIT_LIMIT:
            tuned = min(0.99, base + self._L1_THRESHOLD_STEP)
            add_step("l1_threshold", category=category, base=base, tuned=tuned)
            return tuned
        return base

    def _maybe_shadow_check(
        self,
        request: InternalRequest,
        cached_content: str,
        profile: PromptProfile | None,
    ) -> None:
        """Sample L1 hits for background verification — never blocks serving."""
        if (
            self.feedback_store is None
            or self.l1_shadow_sample_rate <= 0.0
            or not cached_content.strip()
            or self._shadow_rng() >= self.l1_shadow_sample_rate
        ):
            return
        category = (
            profile.category if profile is not None else build_prompt_profile(request).category
        )
        try:
            task = asyncio.create_task(self._shadow_check(request, cached_content, category))
        except RuntimeError:
            return
        self._shadow_tasks.add(task)
        task.add_done_callback(self._shadow_tasks.discard)

    async def _shadow_check(
        self, request: InternalRequest, cached_content: str, category: str
    ) -> None:
        try:
            fresh = await self.ollama_l3.execute(request.model_copy(deep=True))
            if not fresh.content.strip():
                return
            embedder = self.semantic_cache.embedder
            cached_vec = await embedder.embed(cached_content)
            fresh_vec = await embedder.embed(fresh.content)
            if cached_vec is None or fresh_vec is None:
                return
            similarity = cosine_similarity(cached_vec, fresh_vec)
            self.feedback_store.record_shadow(
                category=category,
                similarity=similarity,
                agreed=similarity >= self._SHADOW_AGREE_SIMILARITY,
            )
            self._shadow_stats_cache = None
        except Exception:
            pass

    # --- Tier shadow evals (#318) -------------------------------------------

    _LOCAL_TIERS = ("L3", "L4", "L5")

    @property
    def tier_shadow_spend_usd(self) -> float:
        """Estimated L6 shadow spend so far today (in-memory; never in the ledger)."""
        today = datetime.now(timezone.utc).date().isoformat()
        day, spent = self._tier_shadow_spend
        return spent if day == today else 0.0

    def _add_tier_shadow_spend(self, usd: float) -> None:
        today = datetime.now(timezone.utc).date().isoformat()
        self._tier_shadow_spend = (today, self.tier_shadow_spend_usd + max(0.0, usd))

    def _highest_local_tier(self) -> str:
        models = {tier: self._executor_for_tier(tier).default_model for tier in self._LOCAL_TIERS}
        if models["L5"] != models["L4"]:
            return "L5"
        if models["L4"] != models["L3"]:
            return "L4"
        return "L3"

    def _tier_shadow_target(self, served_tier: str) -> str | None:
        """Comparison tier for a served local tier, or None when nothing to compare."""
        target = self.tier_shadow_compare_tier or self._highest_local_tier()
        if target == "L6":
            if self.tier_shadow_daily_usd <= 0 or self.frontier is None:
                return None
            if not getattr(self.frontier, "api_key", None):
                return None
            if self.tier_shadow_spend_usd >= self.tier_shadow_daily_usd:
                return None
            return target
        if target not in self._LOCAL_TIERS or target == served_tier:
            return None
        served_model = self._executor_for_tier(served_tier).default_model
        if self._executor_for_tier(target).default_model == served_model:
            return None
        return target

    def _maybe_tier_shadow(
        self,
        request: InternalRequest,
        profile: PromptProfile | None,
        response: InternalResponse,
    ) -> None:
        """Sample local-tier answers for background replay at a comparison tier."""
        meta = response.daari_meta
        if (
            self.feedback_store is None
            or self.tier_shadow_sample_rate <= 0.0
            or meta.tier not in self._LOCAL_TIERS
            or meta.cache_hit
            or not response.content.strip()
            or request.tools
            or self._shadow_rng() >= self.tier_shadow_sample_rate
        ):
            return
        target = self._tier_shadow_target(meta.tier)
        if target is None:
            return
        category = (
            profile.category if profile is not None else build_prompt_profile(request).category
        )
        try:
            task = asyncio.create_task(
                self._tier_shadow_check(request, response.content, meta.tier, target, category)
            )
        except RuntimeError:
            return
        self._shadow_tasks.add(task)
        task.add_done_callback(self._shadow_tasks.discard)

    async def _tier_shadow_check(
        self,
        request: InternalRequest,
        served_content: str,
        served_tier: str,
        compare_tier: str,
        category: str,
    ) -> None:
        """Runs outside the serving path: executors only, so no cache write, no
        ledger row, no learned-routing outcome is produced by the shadow answer."""
        try:
            replay = request.model_copy(deep=True)
            if compare_tier == "L6":
                l6_request = await self._frontier_request(replay)
                shadow = await self.frontier.execute(
                    l6_request, escalated_from=served_tier, local_confidence=1.0
                )
                prompt_chars = sum(len(m.content or "") for m in l6_request.messages)
                tokens_in, tokens_out, _ = response_token_usage(shadow, prompt_chars)
                self._add_tier_shadow_spend(
                    cost_usd(
                        shadow.daari_meta.model or shadow.model,
                        tokens_in,
                        tokens_out,
                        self.pricing,
                        fallback_per_1k=self.frontier_price_per_1k_tokens,
                    )
                )
            else:
                executor = self._executor_for_tier(compare_tier)
                replay.model = executor.default_model
                shadow = await executor.execute(replay)
            if not shadow.content.strip():
                return
            embedder = self.semantic_cache.embedder
            served_vec = await embedder.embed(served_content)
            shadow_vec = await embedder.embed(shadow.content)
            if served_vec is None or shadow_vec is None:
                return
            similarity = cosine_similarity(served_vec, shadow_vec)
            agreed = similarity >= self._SHADOW_AGREE_SIMILARITY
            self.feedback_store.record_tier_shadow(
                category=category,
                served_tier=served_tier,
                compare_tier=compare_tier,
                similarity=similarity,
                agreed=agreed,
            )
            self.metrics.record_tier_shadow(agreed=agreed)
        except Exception:
            pass

    # --- Shadow routing rules (#2782) ---------------------------------------

    @staticmethod
    def _normalize_shadow_rules(rules: list[Any] | None) -> list[dict[str, Any]]:
        normalized: list[dict[str, Any]] = []
        for raw in rules or []:
            if hasattr(raw, "model_dump"):
                item = raw.model_dump()
            elif isinstance(raw, dict):
                item = dict(raw)
            else:
                continue
            source = str(item.get("source") or "").strip()
            target = str(item.get("target") or "").strip()
            if not source or not target:
                continue
            upper = target.upper()
            if upper in {"L3", "L4", "L5", "L6"}:
                target = upper
            rule_id = str(item.get("id") or "").strip() or f"{source}->{target}"
            try:
                sample = float(item.get("sample_percent") or 0.0)
            except (TypeError, ValueError):
                sample = 0.0
            normalized.append(
                {
                    "id": rule_id,
                    "source": source,
                    "target": target,
                    "sample_percent": max(0.0, min(100.0, sample)),
                }
            )
        return normalized

    @staticmethod
    def _shadow_rule_bucket(session_id: str, rule_id: str) -> int:
        digest = hashlib.sha256(f"{rule_id}\0{session_id}".encode()).digest()
        return int.from_bytes(digest[:4], "big") % 100

    def _shadow_rule_session_id(self, request: InternalRequest) -> str:
        session_id = str(getattr(request.meta, "session_id", None) or "").strip()
        if session_id:
            return session_id
        user = str(getattr(request.meta, "user", None) or "").strip()
        if user:
            return user
        first = next(
            (message.content or "" for message in request.messages if message.role == "user"),
            "",
        )
        return hashlib.sha256(first.encode()).hexdigest()[:16]

    def _shadow_rule_source_names(
        self, request: InternalRequest, response: InternalResponse
    ) -> list[str]:
        names = [
            request.model or "",
            response.model or "",
            getattr(response.daari_meta, "model", None) or "",
        ]
        return [name for name in names if name]

    def _select_shadow_rule(
        self, request: InternalRequest, response: InternalResponse
    ) -> dict[str, Any] | None:
        if not self.shadow_rules:
            return None
        meta = response.daari_meta
        if meta.cache_hit or request.tools or not (response.content or "").strip():
            return None
        names = self._shadow_rule_source_names(request, response)
        session_id = self._shadow_rule_session_id(request)
        for rule in self.shadow_rules:
            pattern = rule["source"].lower()
            if not any(fnmatchcase(name.lower(), pattern) for name in names):
                continue
            if self._shadow_rule_bucket(session_id, rule["id"]) >= rule["sample_percent"]:
                continue
            if not self._shadow_rule_target_ready(rule["target"], meta):
                continue
            return rule
        return None

    def _shadow_rule_target_ready(self, target: str, meta: DaariMeta) -> bool:
        served_model = (meta.model or "").strip()
        if target == "L6":
            if self.tier_shadow_daily_usd <= 0 or self.frontier is None:
                return False
            if not getattr(self.frontier, "api_key", None):
                return False
            if self.tier_shadow_spend_usd >= self.tier_shadow_daily_usd:
                return False
            return meta.tier != "L6"
        if target in self._LOCAL_TIERS:
            executor = self._executor_for_tier(target)
            if served_model and executor.default_model == served_model:
                return False
            return True
        if served_model and target == served_model:
            return False
        return True

    def _maybe_shadow_rules(
        self,
        request: InternalRequest,
        profile: PromptProfile | None,
        response: InternalResponse,
    ) -> None:
        """Copy a session-bucketed sample to the rule target; never block serving."""
        rule = self._select_shadow_rule(request, response)
        if rule is None:
            return
        add_step("shadow_rule", rule=rule["id"], target=rule["target"])
        category = (
            profile.category if profile is not None else build_prompt_profile(request).category
        )
        try:
            task = asyncio.create_task(
                self._shadow_rule_check(
                    request,
                    response.content,
                    response.daari_meta.tier,
                    rule,
                    category,
                )
            )
        except RuntimeError:
            return
        self._shadow_tasks.add(task)
        task.add_done_callback(self._shadow_tasks.discard)

    def _executor_for_shadow_target(self, target: str) -> tuple[Any, str, str]:
        if target in self._LOCAL_TIERS:
            executor = self._executor_for_tier(target)
            return executor, target, executor.default_model
        for tier in self._LOCAL_TIERS:
            executor = self._executor_for_tier(tier)
            if executor.default_model == target:
                return executor, tier, target
        executor = self.ollama_l5
        return executor, "L5", target

    async def _shadow_rule_check(
        self,
        request: InternalRequest,
        served_content: str,
        served_tier: str,
        rule: dict[str, Any],
        category: str,
    ) -> None:
        """Executor-only copy: no cache write, no ledger row, no caller billing."""
        try:
            target = rule["target"]
            replay = request.model_copy(deep=True)
            if target == "L6":
                if (
                    self.tier_shadow_daily_usd <= 0
                    or self.frontier is None
                    or self.tier_shadow_spend_usd >= self.tier_shadow_daily_usd
                ):
                    return
                l6_request = await self._frontier_request(replay)
                shadow = await self.frontier.execute(
                    l6_request, escalated_from=served_tier, local_confidence=1.0
                )
                prompt_chars = sum(len(m.content or "") for m in l6_request.messages)
                tokens_in, tokens_out, _ = response_token_usage(shadow, prompt_chars)
                self._add_tier_shadow_spend(
                    cost_usd(
                        shadow.daari_meta.model or shadow.model,
                        tokens_in,
                        tokens_out,
                        self.pricing,
                        fallback_per_1k=self.frontier_price_per_1k_tokens,
                    )
                )
            else:
                executor, _tier, model = self._executor_for_shadow_target(target)
                replay.model = model
                shadow = await executor.execute(replay)
            if not shadow.content.strip():
                return
            embedder = self.semantic_cache.embedder
            served_vec = await embedder.embed(served_content)
            shadow_vec = await embedder.embed(shadow.content)
            if served_vec is None or shadow_vec is None:
                return
            similarity = cosine_similarity(served_vec, shadow_vec)
            agreed = similarity >= self._SHADOW_AGREE_SIMILARITY
            self.metrics.record_shadow_rule(rule_id=rule["id"], agreed=agreed)
            if self.feedback_store is not None:
                self.feedback_store.record_tier_shadow(
                    category=category,
                    served_tier=served_tier or "",
                    compare_tier=target,
                    similarity=similarity,
                    agreed=agreed,
                )
        except Exception:
            pass

    async def _route_impl(
        self, request: InternalRequest, profile: PromptProfile | None = None
    ) -> InternalResponse:
        started = time.perf_counter()
        request = self._with_skills_prefix(request)
        # Client asked for web search: escalate to L6 or fail — never a local
        # answer that silently drops search (#1295). Skip cache so a prior
        # non-search hit cannot masquerade as a searched reply.
        if request.sampling.web_search_options:
            self._ensure_web_search_frontier(request)
            return await self._serve_web_search_frontier(request, started)
        if self._multi_agent_requested(request):
            self._ensure_multi_agent_frontier(request)
            return await self._serve_multi_agent_frontier(request, started)
        # Audio (and other) modality with no local candidate but a capable
        # frontier model: hop to L6 instead of running a text-only local (#2037).
        if self.capability_catalog is not None and not self._local_tiers_cover_capabilities(
            request
        ):
            from daari.router.capabilities import UnsupportedCapability, required_capabilities

            required = required_capabilities(request)
            if required and self._frontier_satisfies_capabilities(required, request):
                add_step(
                    "escalate",
                    to="L6",
                    reason="capability_frontier",
                    required=sorted(required),
                )
                from daari.gateway.request_log import log_gateway_event

                log_gateway_event(
                    "modality_escalation",
                    {"from": None, "to": "L6", "required": sorted(required)},
                )
                l6_request = await self._frontier_request(request)
                response = await self.frontier.execute(
                    l6_request,
                    escalated_from="capability",
                    local_confidence=0.0,
                )
                self.metrics.record_escalation()
                return response
            if required:
                raise UnsupportedCapability(required)
        last_user = self._last_user_text(request.messages)
        cache_skip = self._category_cache_skip(profile)
        cache_max_age = self._category_cache_max_age(profile)

        agent_turn = bool(request.tools) or request.has_tool_calls_in_history
        dev_match = match_dev_command(last_user)

        if not request.meta.skip_cache_read and not cache_skip:
            try:
                cached = self.cache.get(request, max_age=cache_max_age)
            except Exception:
                cached = None
            add_step("l0_lookup", hit=cached is not None)
            if cached is not None:
                latency_ms = int((time.perf_counter() - started) * 1000)
                cached.daari_meta.tier = "L0"
                cached.daari_meta.cache_hit = True
                cached.daari_meta.executor = "cache"
                cached.daari_meta.provider_id = "cache"
                cached.daari_meta.latency_ms = latency_ms
                self.metrics.record("L0", cache_hit=True, latency_ms=latency_ms)
                self._emit_org_feedback(last_user, cached)
                return cached
            if self.org_cache_client is not None:
                org_l0_hit = await self.org_cache_client.get_l0(request)
                if org_l0_hit is not None:
                    latency_ms = int((time.perf_counter() - started) * 1000)
                    org_l0_hit.daari_meta.tier = "L0-org"
                    org_l0_hit.daari_meta.cache_hit = True
                    org_l0_hit.daari_meta.executor = "cache"
                    org_l0_hit.daari_meta.provider_id = "org-cache"
                    org_l0_hit.daari_meta.latency_ms = latency_ms
                    self.metrics.record("L0-org", cache_hit=True, latency_ms=latency_ms)
                    self._emit_org_feedback(last_user, org_l0_hit)
                    return org_l0_hit

        # G1 / ADR-0004: exact L0 is on for agent turns (full messages + tools
        # are already in the cache key). Skip CCS / L1 / Lt — those are Ask
        # paths and must not serve a near-match over a different tool result.
        if agent_turn:
            if not request.meta.skip_cache_read and not cache_skip:
                prefix_hit = await self._agent_prefix_l1(request, profile, started, cache_max_age)
                if prefix_hit is not None:
                    return prefix_hit
            return await self._route_generation(
                request, request, profile, started, cache_skip=cache_skip
            )

        ccs_hit = self._resolve_ccs_hit(dev_match, request)
        if ccs_hit is not None:
            latency_ms = int((time.perf_counter() - started) * 1000)
            ccs_hit.daari_meta.latency_ms = latency_ms
            self.metrics.record("CCS", cache_hit=True, latency_ms=latency_ms)
            self._emit_org_feedback(last_user, ccs_hit)
            return ccs_hit

        draft_response: InternalResponse | None = None
        draft_similarity = 0.0
        if not request.meta.skip_cache_read and not cache_skip:
            try:
                (
                    nearest_response,
                    nearest_similarity,
                    nearest_source,
                ) = await self.semantic_cache.nearest_with_source(request, max_age=cache_max_age)
            except Exception:
                nearest_response, nearest_similarity, nearest_source = None, 0.0, None
            l1_threshold = self._l1_threshold_for_category(
                profile.category if profile is not None else None
            )
            semantic_hit = (
                nearest_response
                if nearest_response is not None and nearest_similarity >= l1_threshold
                else None
            )
            if semantic_hit is not None and not self.semantic_cache.verify_for_serving(
                request, nearest_source
            ):
                # #206: a cosine hit whose numbers/units/negation differ must not
                # be served; it can still assist generation via the draft band.
                add_step("l1_verification_rejected", similarity=round(nearest_similarity, 4))
                semantic_hit = None
            add_step(
                "l1_lookup", hit=semantic_hit is not None, similarity=round(nearest_similarity, 4)
            )
            if (
                semantic_hit is None
                and nearest_response is not None
                and nearest_similarity >= self.l1_draft_threshold
                and nearest_response.content.strip()
            ):
                draft_response = nearest_response
                draft_similarity = nearest_similarity
            if semantic_hit is not None:
                latency_ms = int((time.perf_counter() - started) * 1000)
                semantic_hit.daari_meta.tier = "L1"
                semantic_hit.daari_meta.cache_hit = True
                semantic_hit.daari_meta.executor = "cache"
                semantic_hit.daari_meta.provider_id = "cache"
                semantic_hit.daari_meta.latency_ms = latency_ms
                semantic_hit.daari_meta.task_type = "cache_hit"
                self.metrics.record("L1", cache_hit=True, latency_ms=latency_ms)
                self._emit_org_feedback(last_user, semantic_hit)
                self._maybe_shadow_check(request, semantic_hit.content, profile)
                return semantic_hit
            if self.org_cache_client is not None:
                org_l1_hit = await self.org_cache_client.get_l1(request)
                if org_l1_hit is not None:
                    latency_ms = int((time.perf_counter() - started) * 1000)
                    org_l1_hit.daari_meta.tier = "L1-org"
                    org_l1_hit.daari_meta.cache_hit = True
                    org_l1_hit.daari_meta.executor = "cache"
                    org_l1_hit.daari_meta.provider_id = "org-cache"
                    org_l1_hit.daari_meta.latency_ms = latency_ms
                    org_l1_hit.daari_meta.task_type = "cache_hit"
                    self.metrics.record("L1-org", cache_hit=True, latency_ms=latency_ms)
                    self._emit_org_feedback(last_user, org_l1_hit)
                    return org_l1_hit

        deterministic = await self._resolve_deterministic_tier(
            request, last_user, dev_match, started
        )
        if deterministic is not None:
            return deterministic

        # The draft only affects generation (local and frontier); cache reads
        # and writes keep using the original request so keys are unaffected.
        gen_request = request
        if draft_response is not None:
            gen_request = request.model_copy(deep=True)
            gen_request.messages = [
                *request.messages,
                Message(
                    role="system",
                    content=_draft_hint(draft_response.content, draft_similarity),
                ),
            ]
            add_step("draft_injected", similarity=round(draft_similarity, 4))
        generated = await self._route_generation(
            gen_request, request, profile, started, cache_skip=cache_skip
        )
        if draft_response is not None and not generated.daari_meta.cache_hit:
            generated.daari_meta.draft = True
        return generated

    async def _resolve_deterministic_tier(
        self,
        request: InternalRequest,
        last_user: str,
        dev_match: DevCommandMatch | None,
        started: float,
    ) -> InternalResponse | None:
        """Tiers that answer without a model: Lt tools, live fetch, L2, integrations.

        Shared with the streaming paths, which reached none of these before
        (#155). Agent turns are excluded: they carry their own tool protocol.
        """
        if dev_match is not None and dev_match.action == "execute" and dev_match.command:
            confirmed = request.meta.confirm_tool or bool(
                re.search(r"(?i)(?:^|\s)--yes(?:\s|$)", last_user)
            )
            policy = self.policy.evaluate(dev_match.command, confirmed=confirmed)
            if policy.outcome == "deny":
                denial = InternalResponse(
                    content=f"Command denied by policy: {policy.reason}",
                    model=request.model,
                    daari_meta=DaariMeta(
                        tier="Lt",
                        executor="policy",
                        provider_id="policy",
                        task_type="tool",
                        rule_id=dev_match.rule_id,
                        policy="deny",
                    ),
                )
                self._record(denial, started)
                return denial
            if policy.outcome == "ask":
                prompt = (
                    "Command requires confirmation. Re-send the same request with "
                    "header X-Daari-Confirm: yes (or X-Daari-Confirm-Tool: true)."
                )
                ask = InternalResponse(
                    content=prompt,
                    model=request.model,
                    daari_meta=DaariMeta(
                        tier="Lt",
                        executor="policy",
                        provider_id="policy",
                        task_type="tool",
                        rule_id=dev_match.rule_id,
                        policy="ask",
                        pending_command=dev_match.command,
                        confirmation_prompt=prompt,
                        confirmation_header="X-Daari-Confirm: yes",
                    ),
                )
                self._record(ask, started)
                return ask

            shell = await self.shell_executor.run(dev_match.command, cwd=os.getcwd())
            if self.command_context and not request.meta.skip_cache_put:
                try:
                    self.command_context.put(
                        repo_root=os.getcwd(),
                        cwd=os.getcwd(),
                        command=dev_match.command,
                        output=shell.output,
                        exit_code=shell.exit_code,
                        ttl_seconds=dev_match.ttl_seconds,
                    )
                except Exception:
                    # CCS failures should not fail the primary Lt execution path.
                    pass
            result = InternalResponse(
                content=shell.output or "(no output)",
                model=request.model,
                daari_meta=DaariMeta(
                    tier="Lt",
                    executor="shell",
                    provider_id="shell",
                    tool=dev_match.command,
                    task_type="tool",
                    rule_id=dev_match.rule_id,
                    latency_ms=int((time.perf_counter() - started) * 1000),
                    policy="allow",
                ),
            )
            self._record(result, started)
            return result

        fetch_url = self._match_live_fetch_url(last_user)
        if fetch_url:
            fetched = await self._run_live_fetch(request, fetch_url, started)
            self._record(fetched, started)
            return fetched

        l2_result = apply_l2_rules(last_user)
        if l2_result is not None:
            rule_id, transformed = l2_result
            out = InternalResponse(
                content=transformed,
                model=request.model,
                daari_meta=DaariMeta(
                    tier="L2",
                    executor="rules",
                    provider_id="rules",
                    task_type="rule",
                    rule_id=rule_id,
                    latency_ms=int((time.perf_counter() - started) * 1000),
                ),
            )
            self._record(out, started)
            return out

        integration_provider_id = self._match_integration_provider(last_user)
        if integration_provider_id:
            provider = self.provider_registry.get(integration_provider_id)
            if provider is not None:
                integrated = await provider.execute(request)
                self._record(integrated, started)
                return integrated

        return None

    async def _route_generation(
        self,
        gen_request: InternalRequest,
        request: InternalRequest,
        profile: PromptProfile | None,
        started: float,
        cache_skip: bool,
    ) -> InternalResponse:
        """Local model tiers, confidence escalation, and cache write-back.

        `gen_request` may carry a draft hint; `request` stays pristine so cache
        keys are unaffected. Concurrent identical L0 keys share one fill (#499).
        Ask-path same L1 embed keys also coalesce when L1 is on (#517).
        """
        if request.meta.skip_cache_put or cache_skip:
            return await self._route_generation_fill(
                gen_request, request, profile, started, cache_skip
            )

        async def _fill() -> InternalResponse:
            return await self._route_generation_fill(
                gen_request, request, profile, started, cache_skip
            )

        result = await self._l0_singleflight.do(self._fill_flight_key(request), _fill)
        # Waiters get a copy so concurrent daari_meta mutations stay isolated.
        return result.model_copy(deep=True)

    def _fill_flight_key(self, request: InternalRequest) -> str:
        """Singleflight key for generation fills (#499 / #517).

        Agent turns and L1-off stay on exact L0 keys. Ask with L1 enabled uses
        the normalized embed key so near-identical cold misses share one
        upstream + L1 put.
        """
        agent_turn = bool(request.tools) or request.has_tool_calls_in_history
        if not agent_turn and self.semantic_cache.enabled:
            return "l1:" + self.semantic_cache.flight_key(request)
        return "l0:" + cache_key(request)

    async def _route_generation_fill(
        self,
        gen_request: InternalRequest,
        request: InternalRequest,
        profile: PromptProfile | None,
        started: float,
        cache_skip: bool,
    ) -> InternalResponse:
        """Upstream execute + L0 write-back (singleflight leader only)."""
        await self._refresh_warm_models()
        response = await self._try_virtual_model(gen_request, request, started, profile)
        pool_frontier_fallback = False
        if response is None:
            initial_tier = self._choose_initial_tier(request, profile)
            try:
                response = await self._run_model_tier(initial_tier, gen_request)
            except Exception as exc:
                from daari.router.deadline import reraise_deadline

                reraise_deadline(exc)
                try:
                    from daari.router.local_pool import CloudEgressBlocked

                    if isinstance(exc, CloudEgressBlocked):
                        alt = self._alternate_non_cloud_tier(request, skip={initial_tier})
                        if alt is None:
                            raise
                        response = await self._run_model_tier(alt, gen_request)
                        response.daari_meta.warning = "cloud_egress_skipped"
                    elif initial_tier == "L3":
                        from daari.router.failover import is_context_length_error

                        if is_context_length_error(exc):
                            response = await self._failover_context_length(gen_request, exc)
                        else:
                            raise
                    elif initial_tier == "L4":
                        response = await self._run_model_tier("L3", gen_request)
                        response.daari_meta.warning = "l4_unavailable_fell_back_to_l3"
                    elif initial_tier == "L5":
                        try:
                            response = await self._run_model_tier("L4", gen_request)
                            response.daari_meta.warning = "l5_unavailable_fell_back_to_l4"
                        except Exception as nested:
                            from daari.router.deadline import reraise_deadline

                            reraise_deadline(nested)
                            response = await self._run_model_tier("L3", gen_request)
                            response.daari_meta.warning = "l5_unavailable_fell_back_to_l3"
                    else:
                        raise
                except Exception as final_exc:
                    from daari.router.deadline import reraise_deadline

                    reraise_deadline(final_exc)
                    fallback = await self._try_local_pool_frontier_fallback(
                        gen_request, from_tier=initial_tier, exc=final_exc
                    )
                    if fallback is None:
                        raise
                    response = fallback
                    pool_frontier_fallback = True
            if not pool_frontier_fallback:
                response = await self._maybe_escalate(
                    gen_request, response, started, profile=profile
                )
        self._finish_session_pin(request, response)
        # #2234: skip L0/L1 when the response carries tool_calls — parity with
        # stream put guards (`not tool_calls_sent` / `not tool_use_sent`). A
        # streamed repeat must miss rather than text-only-replay and drop tools.
        # #2330: truncated / paused / refused turns are served but never cached.
        if (
            not request.meta.skip_cache_put
            and not cache_skip
            and response.daari_meta.tier in {"L3", "L4", "L5"}
            and response.content.strip()
            and not response.tool_calls
            and _cacheable_turn(response)
        ):
            await self._write_prompt_caches(request, response)
        self._record(response, started)
        return _stamp_cache_bypass(request, response)

    async def _write_prompt_caches(self, request: InternalRequest, response: InternalResponse) -> None:
        """L0 / org / semantic / agent-prefix puts. Skipped for zero_retention (#2347)."""
        if _skip_prompt_cache_put(request):
            return
        try:
            self.cache.put(request, response)
        except Exception:
            pass
        if self.org_cache_client is not None:
            try:
                await self.org_cache_client.put_l0(request, response)
            except Exception:
                pass
        agent_turn = bool(request.tools) or request.has_tool_calls_in_history
        if agent_turn:
            try:
                await self.semantic_cache.put_agent_prefix(request, response)
            except Exception:
                pass
        else:
            try:
                await self.semantic_cache.put(request, response)
            except Exception:
                pass
            if self.org_cache_client is not None:
                try:
                    await self.org_cache_client.put_l1(request, response)
                except Exception:
                    pass

    async def _agent_prefix_l1(
        self,
        request: InternalRequest,
        profile: PromptProfile | None,
        started: float,
        cache_max_age: float | None,
    ) -> InternalResponse | None:
        """G1b: L1 over the stable tool prefix; the tool-result suffix stays exact."""
        try:
            hit, similarity, source = await self.semantic_cache.nearest_agent_prefix(
                request, max_age=cache_max_age
            )
        except Exception:
            return None
        threshold = self._l1_threshold_for_category(
            profile.category if profile is not None else None
        )
        if hit is None or similarity < threshold:
            add_step("agent_prefix_l1_lookup", hit=False, similarity=round(similarity, 4))
            return None
        if not self.semantic_cache.verify_for_serving(request, source):
            add_step("l1_verification_rejected", similarity=round(similarity, 4))
            return None
        add_step("agent_prefix_l1_lookup", hit=True, similarity=round(similarity, 4))
        latency_ms = int((time.perf_counter() - started) * 1000)
        hit.daari_meta.tier = "L1"
        hit.daari_meta.cache_hit = True
        hit.daari_meta.executor = "cache"
        hit.daari_meta.provider_id = "cache"
        hit.daari_meta.latency_ms = latency_ms
        hit.daari_meta.task_type = "cache_hit"
        self.metrics.record("L1", cache_hit=True, latency_ms=latency_ms)
        return hit

    def _with_skills_prefix(self, request: InternalRequest) -> InternalRequest:
        if not self.skills_system_prefix:
            return request
        if (
            request.messages
            and request.messages[0].role == "system"
            and request.messages[0].content == self.skills_system_prefix
        ):
            return request
        req = request.model_copy(deep=True)
        req.messages = [Message(role="system", content=self.skills_system_prefix), *req.messages]
        return req

    def _match_integration_provider(self, text: str) -> str | None:
        text_lower = text.strip().lower()
        # Longest trigger wins so "@mcp:demo" / "@open-meteo" beat shorter prefixes.
        candidates: list[tuple[int, str]] = []
        for provider_id, triggers in self.integration_triggers.items():
            for trigger in triggers or []:
                normalized = trigger.strip().lower()
                if normalized and text_lower.startswith(normalized):
                    candidates.append((len(normalized), provider_id))
        if not candidates:
            return None
        candidates.sort(reverse=True)
        return candidates[0][1]

    async def stream_openai_chunks(
        self, request: InternalRequest, *, outcome: StreamOutcome | None = None
    ) -> AsyncIterator[str]:
        """Emit OpenAI-compatible SSE chunks (strict shape for Cursor and other clients).

        `outcome`, when given, is filled with the served tier and cache state
        before the first chunk is yielded so the gateway can send them as
        response headers (#278).
        """
        from daari.gateway.content import sanitize_messages_for_ollama
        from daari.gateway.request_log import log_gateway_event
        from daari.router.deadline import (
            bind_request_deadline,
            deadline_active,
            resolve_deadline_seconds,
        )

        outcome = outcome if outcome is not None else StreamOutcome()
        if not deadline_active():
            seconds = resolve_deadline_seconds(
                getattr(request.meta, "deadline_ms", None),
                getattr(self, "request_deadline_seconds", None),
            )
            if seconds is not None:
                with bind_request_deadline(seconds, metrics=self.metrics):
                    async for chunk in self.stream_openai_chunks(request, outcome=outcome):
                        yield chunk
                return
        self._gate_client_tiers(request)
        draft_used = False
        started = time.perf_counter()
        created = int(time.time())
        chunk_id = f"chatcmpl-{int(time.time() * 1000)}"
        client_model = request.model or self.ollama_l3.default_model
        profile, reused = self._resolve_prompt_profile(request)
        trace = start_trace() if self.trace_store is not None else None
        self._flush_pii_scrub_steps(request)
        self._open_spend_context(request, trace.trace_id if trace is not None else chunk_id)
        dropped = list(request.sampling.dropped_param_names())
        if dropped:
            outcome.dropped_params = dropped
        # Ollama 0.34 knobs: declare on cache hits via note(); Ollama hops omit (#1066).
        outcome._ollama_034_knobs = request.sampling.ollama_034_knob_names()
        if reused:
            add_step(
                "classify_user_turn",
                reused=True,
                category=profile.category,
                complexity=profile.complexity,
            )
        add_step(
            "profile",
            category=profile.category,
            complexity=profile.complexity,
            prompt_tokens_est=profile.prompt_tokens_est,
            reasoning_effort=request.sampling.reasoning_effort,
            service_tier=request.sampling.service_tier,
            stream=True,
        )
        if not reused:
            profile = await self._apply_learned_route(request, profile)
            profile = await self._apply_decision_classifier(request, profile)
            self._remember_user_turn_profile(request, profile)

        def finish_trace(tier: str | None) -> None:
            if trace is not None:
                if tier and tier != "L6" and _tee_requested(request):
                    add_step("tee_on_box", tier=tier)
                self.trace_store.save(
                    trace,
                    tier=tier,
                    category=profile.category,
                    team_id=getattr(request.meta, "team_id", None) or "",
                    zdr_enforced=_zdr_enforced(request),
                )
            end_trace()

        await self._refresh_warm_models()
        tier_chain = self._stream_tier_chain(request, profile)
        if (
            request.sampling.presence_penalty is not None
            and tier_chain
            and not self._tier_is_ollama(tier_chain[0])
        ):
            outcome.dropped_params = list(request.sampling.dropped_param_names(ollama=False))
        # Agent flows (tools passed through by the gateway, or tool history)
        # keep the full tool protocol; Ask flows get plain-text sanitization.
        agent_flow = bool(request.tools) or request.has_tool_calls_in_history
        # G1 / ADR-0004: exact L0 is on for agent turns. L1 stays off — a
        # semantic near-match must not overwrite a different tool result.
        cacheable = not request.meta.skip_cache_put and not self._category_cache_skip(profile)
        # Policy gate before the copy so redactions reach cache and generation (#154, #2807).
        policy = await self._apply_input_policy(request, profile)
        stream_request = request.model_copy(deep=True)
        if not agent_flow:
            stream_request.tools = None
            stream_request.messages = sanitize_messages_for_ollama(stream_request.messages)
            stream_request = self._optimize_context(stream_request)
        prompt_chars = sum(len(message.content or "") for message in stream_request.messages)
        completion_chars = 0

        log_gateway_event(
            "stream_tier_chain",
            {
                "tiers": tier_chain,
                "model": client_model,
                "message_count": len(stream_request.messages),
            },
        )

        reasoning_exclude = bool(
            getattr(stream_request.sampling, "reasoning_exclude", False)
        )

        def chunk_payload(
            *, delta: dict[str, Any], finish_reason: str | None = None
        ) -> dict[str, Any]:
            from daari.gateway.sampling import apply_reasoning_exclude_to_delta

            filtered = apply_reasoning_exclude_to_delta(
                delta, exclude=reasoning_exclude
            )
            choice: dict[str, Any] = {"index": 0, "delta": filtered}
            if finish_reason is not None:
                choice["finish_reason"] = finish_reason
                self._record_finish_reason(finish_reason)
            return {
                "id": chunk_id,
                "object": "chat.completion.chunk",
                "created": created,
                "model": client_model,
                "choices": [choice],
            }

        def usage_chunk(
            completion_len: int,
            *,
            tokens: tuple[int, int] | None = None,
            stream_tier: str | None = None,
            served: InternalResponse | None = None,
        ) -> str:
            # `tokens` carries provider-reported (input, output) counts when the
            # backend surfaced them (#320); otherwise fall back to chars/4.
            if tokens is not None:
                prompt_tokens, completion_tokens = max(0, tokens[0]), max(0, tokens[1])
            else:
                prompt_tokens = max(1, prompt_chars // 4)
                completion_tokens = max(0, completion_len // 4)
            payload = {
                "id": chunk_id,
                "object": "chat.completion.chunk",
                "created": created,
                "model": client_model,
                "choices": [],
                "usage": {
                    "prompt_tokens": prompt_tokens,
                    "completion_tokens": completion_tokens,
                    "total_tokens": prompt_tokens + completion_tokens,
                    "cost": self._stream_usage_cost(
                        stream_tier,
                        prompt_tokens=prompt_tokens,
                        completion_tokens=completion_tokens,
                        served=served,
                    ),
                    "prompt_tokens_details": {
                        "cached_tokens": self._stream_cached_tokens(
                            stream_tier,
                            prompt_tokens=prompt_tokens,
                            served=served,
                        )
                    },
                },
            }
            rollup = self._record_session_avoided(
                getattr(request.meta, "session_id", None),
                tier=stream_tier,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                served=served,
            )
            if rollup is not None:
                payload["usage"]["session_cost_avoided"] = rollup
            return f"data: {json.dumps(payload)}\n\n"

        def terminal_stream(
            text: str, *, finish_reason: str = "stop", refusal: str | None = None
        ) -> list[str]:
            body_chunks = []
            if text or not refusal:
                body_chunks.append(
                    f"data: {json.dumps(chunk_payload(delta={'content': text}))}\n\n"
                )
            if refusal:
                body_chunks.append(
                    f"data: {json.dumps(chunk_payload(delta={'refusal': refusal}))}\n\n"
                )
            return [
                f"data: {json.dumps(chunk_payload(delta={'role': 'assistant'}))}\n\n",
                *body_chunks,
                f"data: {json.dumps(chunk_payload(delta={}, finish_reason=finish_reason))}\n\n",
                usage_chunk(len(text)),
                "data: [DONE]\n\n",
            ]

        if policy.refusal is not None:
            log_gateway_event(
                "stream_refused",
                {"tier": policy.refusal_tier, "model": client_model},
            )
            outcome.note(policy.refusal_tier)
            for chunk in terminal_stream(policy.refusal.content):
                yield chunk
            add_step("served", tier=policy.refusal_tier, cache_hit=False, latency_ms=0)
            finish_trace(policy.refusal_tier)
            return

        # web_search_options: skip cache + local tiers; answer on L6 (#1295).
        if request.sampling.web_search_options:
            self._ensure_web_search_frontier(request)
            add_step("escalate", to="L6", reason="web_search_required")
            log_gateway_event("web_search_required", {"to": "L6", "stream": True})
            served = await self._serve_web_search_frontier(stream_request, started)
            served = await self._apply_stream_output_policy(served, request)
            outcome.note("L6", draft=False)
            if served.daari_meta.dropped_params:
                outcome.dropped_params = list(served.daari_meta.dropped_params)
            refusal = getattr(served, "refusal", None)
            for chunk in terminal_stream(
                served.content,
                finish_reason=(served.finish_reason or "stop") if refusal else "stop",
                refusal=refusal,
            ):
                yield chunk
            latency_ms = int((time.perf_counter() - started) * 1000)
            add_step("served", tier="L6", cache_hit=False, latency_ms=latency_ms)
            finish_trace("L6")
            return

        # multi_agent.enabled: skip local tiers; answer on L6 (#1478).
        if self._multi_agent_requested(request):
            self._ensure_multi_agent_frontier(request)
            add_step("escalate", to="L6", reason="multi_agent_required")
            log_gateway_event("multi_agent_required", {"to": "L6", "stream": True})
            served = await self._serve_multi_agent_frontier(stream_request, started)
            served = await self._apply_stream_output_policy(served, request)
            outcome.note("L6", draft=False)
            if served.daari_meta.dropped_params:
                outcome.dropped_params = list(served.daari_meta.dropped_params)
            refusal = getattr(served, "refusal", None)
            for chunk in terminal_stream(
                served.content,
                finish_reason=(served.finish_reason or "stop") if refusal else "stop",
                refusal=refusal,
            ):
                yield chunk
            latency_ms = int((time.perf_counter() - started) * 1000)
            add_step("served", tier="L6", cache_hit=False, latency_ms=latency_ms)
            finish_trace("L6")
            return

        # Deterministic tiers (Lt tools, L2 rules, live fetch, integrations)
        # answer without a model and were unreachable while streaming (#155).
        if not agent_flow:
            last_user = self._last_user_text(request.messages)
            deterministic = await self._resolve_deterministic_tier(
                request, last_user, match_dev_command(last_user), started
            )
            if deterministic is not None:
                tier = deterministic.daari_meta.tier
                log_gateway_event(
                    "stream_deterministic_tier", {"tier": tier, "model": client_model}
                )
                outcome.note(tier, cache_hit=deterministic.daari_meta.cache_hit)
                guarded = await self._apply_stream_output_policy(deterministic, request)
                for chunk in terminal_stream(guarded.content):
                    yield chunk
                latency_ms = int((time.perf_counter() - started) * 1000)
                if self.usage_ledger is not None:
                    self.usage_ledger.record(
                        tier=tier,
                        cache_hit=deterministic.daari_meta.cache_hit,
                        prompt_chars=prompt_chars,
                        completion_chars=len(deterministic.content),
                        client_id=request.meta.client_id,
                        user_id=request.meta.user,
                    )
                add_step("served", tier=tier, cache_hit=False, latency_ms=latency_ms)
                finish_trace(tier)
                return

        if cacheable:
            try:
                cached = self.cache.get(request, max_age=self._category_cache_max_age(profile))
            except Exception:
                cached = None
            add_step("l0_lookup", hit=cached is not None)
            # #2234: never text-only-replay a tool-bearing L0 entry (legacy puts).
            if cached is not None and cached.content.strip() and not cached.tool_calls:
                latency_ms = int((time.perf_counter() - started) * 1000)
                self.metrics.record("L0", cache_hit=True, latency_ms=latency_ms)
                if self.usage_ledger is not None:
                    self.usage_ledger.record(
                        tier="L0",
                        cache_hit=True,
                        prompt_chars=prompt_chars,
                        completion_chars=len(cached.content),
                        client_id=request.meta.client_id,
                        user_id=request.meta.user,
                    )
                log_gateway_event("stream_cache_hit", {"tier": "L0", "model": client_model})
                outcome.note("L0", cache_hit=True)
                guarded = await self._apply_stream_output_policy(cached, request)
                yield f"data: {json.dumps(chunk_payload(delta={'role': 'assistant'}))}\n\n"
                yield f"data: {json.dumps(chunk_payload(delta={'content': guarded.content}))}\n\n"
                yield f"data: {json.dumps(chunk_payload(delta={}, finish_reason='stop'))}\n\n"
                yield usage_chunk(len(cached.content), stream_tier="L0")
                yield "data: [DONE]\n\n"
                add_step("served", tier="L0", cache_hit=True, latency_ms=latency_ms)
                finish_trace("L0")
                return

            if self.org_cache_client is not None:
                org_l0_hit = await self.org_cache_client.get_l0(request)
                if (
                    org_l0_hit is not None
                    and org_l0_hit.content.strip()
                    and not org_l0_hit.tool_calls
                ):
                    latency_ms = int((time.perf_counter() - started) * 1000)
                    self.metrics.record("L0-org", cache_hit=True, latency_ms=latency_ms)
                    if self.usage_ledger is not None:
                        self.usage_ledger.record(
                            tier="L0-org",
                            cache_hit=True,
                            prompt_chars=prompt_chars,
                            completion_chars=len(org_l0_hit.content),
                            client_id=request.meta.client_id,
                            user_id=request.meta.user,
                        )
                    log_gateway_event("stream_cache_hit", {"tier": "L0-org", "model": client_model})
                    outcome.note("L0-org", cache_hit=True)
                    guarded = await self._apply_stream_output_policy(org_l0_hit, request)
                    yield f"data: {json.dumps(chunk_payload(delta={'role': 'assistant'}))}\n\n"
                    yield f"data: {json.dumps(chunk_payload(delta={'content': guarded.content}))}\n\n"
                    yield f"data: {json.dumps(chunk_payload(delta={}, finish_reason='stop'))}\n\n"
                    yield usage_chunk(len(org_l0_hit.content), stream_tier="L0-org")
                    yield "data: [DONE]\n\n"
                    add_step("served", tier="L0-org", cache_hit=True, latency_ms=latency_ms)
                    finish_trace("L0-org")
                    return

            if not agent_flow:
                # L1 semantic lookup (issue #43): parity with the non-stream path.
                # One nearest() call serves both the hit path and the draft band.
                # Agent turns skip L1: a cosine near-match must not overwrite a
                # different tool result (G1 / ADR-0004).
                try:
                    (
                        nearest_response,
                        nearest_similarity,
                        nearest_source,
                    ) = await self.semantic_cache.nearest_with_source(
                        request, max_age=self._category_cache_max_age(profile)
                    )
                except Exception:
                    nearest_response, nearest_similarity, nearest_source = None, 0.0, None
                l1_hit = (
                    nearest_response is not None
                    and nearest_similarity
                    >= self._l1_threshold_for_category(
                        profile.category if profile is not None else None
                    )
                    and bool(nearest_response.content.strip())
                )
                if l1_hit and not self.semantic_cache.verify_for_serving(request, nearest_source):
                    # #206: same veto as the non-stream path — never serve a
                    # near-miss; the draft band below may still use it.
                    add_step("l1_verification_rejected", similarity=round(nearest_similarity, 4))
                    l1_hit = False
                add_step("l1_lookup", hit=l1_hit, similarity=round(nearest_similarity, 4))
                if l1_hit:
                    latency_ms = int((time.perf_counter() - started) * 1000)
                    self.metrics.record("L1", cache_hit=True, latency_ms=latency_ms)
                    if self.usage_ledger is not None:
                        self.usage_ledger.record(
                            tier="L1",
                            cache_hit=True,
                            prompt_chars=prompt_chars,
                            completion_chars=len(nearest_response.content),
                            client_id=request.meta.client_id,
                            user_id=request.meta.user,
                        )
                    log_gateway_event("stream_cache_hit", {"tier": "L1", "model": client_model})
                    outcome.note("L1", cache_hit=True)
                    guarded = await self._apply_stream_output_policy(nearest_response, request)
                    yield f"data: {json.dumps(chunk_payload(delta={'role': 'assistant'}))}\n\n"
                    yield f"data: {json.dumps(chunk_payload(delta={'content': guarded.content}))}\n\n"
                    yield f"data: {json.dumps(chunk_payload(delta={}, finish_reason='stop'))}\n\n"
                    yield usage_chunk(len(nearest_response.content), stream_tier="L1")
                    yield "data: [DONE]\n\n"
                    add_step("served", tier="L1", cache_hit=True, latency_ms=latency_ms)
                    finish_trace("L1")
                    self._maybe_shadow_check(request, nearest_response.content, profile)
                    return
                if (
                    nearest_response is not None
                    and nearest_similarity >= self.l1_draft_threshold
                    and nearest_response.content.strip()
                ):
                    # Draft only affects generation; cache keys use the original request.
                    stream_request.messages = [
                        *stream_request.messages,
                        Message(
                            role="system",
                            content=_draft_hint(nearest_response.content, nearest_similarity),
                        ),
                    ]
                    draft_used = True
                    add_step("draft_injected", similarity=round(nearest_similarity, 4))

        # Fill singleflight for stream path (#506 / #517); shares map with
        # non-stream `do()` (L0 exact or L1 embed key via `_fill_flight_key`).
        stream_flight_key: str | None = None
        stream_flight_fut: asyncio.Future | None = None
        stream_flight_result: InternalResponse | None = None
        if cacheable:
            stream_flight_key = self._fill_flight_key(request)
            stream_flight_fut, is_leader = self._l0_singleflight.begin(stream_flight_key)
            if not is_leader:
                try:
                    shared = await stream_flight_fut
                except Exception as exc:
                    yield f"data: {json.dumps({'error': f'stream failed: {exc}'})}\n\n"
                    yield "data: [DONE]\n\n"
                    add_step("served", tier=None, error=str(exc)[:120])
                    finish_trace(None)
                    return
                if isinstance(shared, InternalResponse) and (shared.content or "").strip():
                    latency_ms = int((time.perf_counter() - started) * 1000)
                    self.metrics.record("L0", cache_hit=True, latency_ms=latency_ms)
                    if self.usage_ledger is not None:
                        self.usage_ledger.record(
                            tier="L0",
                            cache_hit=True,
                            prompt_chars=prompt_chars,
                            completion_chars=len(shared.content),
                            client_id=request.meta.client_id,
                            user_id=request.meta.user,
                        )
                    log_gateway_event(
                        "stream_cache_hit",
                        {"tier": "L0", "model": client_model, "singleflight": True},
                    )
                    outcome.note("L0", cache_hit=True)
                    guarded = await self._apply_stream_output_policy(shared, request)
                    yield f"data: {json.dumps(chunk_payload(delta={'role': 'assistant'}))}\n\n"
                    yield f"data: {json.dumps(chunk_payload(delta={'content': guarded.content}))}\n\n"
                    yield f"data: {json.dumps(chunk_payload(delta={}, finish_reason='stop'))}\n\n"
                    yield usage_chunk(len(shared.content), stream_tier="L0")
                    yield "data: [DONE]\n\n"
                    add_step(
                        "served",
                        tier="L0",
                        cache_hit=True,
                        latency_ms=latency_ms,
                        singleflight=True,
                    )
                    finish_trace("L0")
                    return
                stream_flight_fut, _ = self._l0_singleflight.begin(stream_flight_key)

        last_error: Exception | None = None
        midstream_continued = False
        try:
            last_error = None
            for tier_index, tier in enumerate(tier_chain):
                tried_hosts: set[str] = set()
                content_sent = False
                tool_calls_sent = False
                pending_chunks: list[str] = []
                tier_text_parts: list[str] = []
                tier_thinking_parts: list[str] = []
                tier_tool_deltas: list[dict[str, Any]] = []
                tier_completion_chars = 0
                reported_usage: tuple[int, int] | None = None
                reported_cached: int | None = None
                first_delta_at: float | None = None
                last_delta_at: float | None = None
                delta_count = 0
                ollama_model = ""
                stream_slot = None
                host_ok = False

                while not host_ok:
                    stream_slot = None
                    stream_executor = self._executor_for_tier(tier)
                    if self.local_pool is not None:
                        try:
                            self._exclude_cloud_hosts(tier, stream_request, tried_hosts)
                            stream_slot = self.local_pool.pick(
                                tier,
                                warm_models=self._warm_models,
                                exclude=tried_hosts,
                            )
                        except Exception as pick_exc:
                            from daari.router.local_pool import (
                                BackendUnavailable,
                                CloudEgressBlocked,
                            )

                            if isinstance(pick_exc, CloudEgressBlocked):
                                raise
                            if not isinstance(pick_exc, BackendUnavailable):
                                raise
                            block_reason = self._cloud_block_reason(stream_request)
                            if (
                                block_reason
                                and block_reason != "region_pin"
                                and not self._tier_has_non_cloud_host(tier)
                                and tier_index >= len(tier_chain) - 1
                            ):
                                raise CloudEgressBlocked(block_reason, tier=tier) from pick_exc
                            last_error = pick_exc
                            if tried_hosts and tier_index < len(tier_chain) - 1:
                                add_step(
                                    "fallback",
                                    from_tier=tier,
                                    error="backend_unavailable",
                                )
                                break
                            if tier_index < len(tier_chain) - 1:
                                add_step(
                                    "fallback",
                                    from_tier=tier,
                                    error="backend_unavailable",
                                )
                                break
                            fallback = await self._try_local_pool_frontier_fallback(
                                stream_request, from_tier=tier, exc=pick_exc
                            )
                            if fallback is None:
                                raise
                            # Buffered L6 answer when no local host can stream.
                            fallback = await self._apply_stream_output_policy(fallback, request)
                            yield f"data: {json.dumps(chunk_payload(delta={'role': 'assistant'}))}\n\n"
                            if fallback.content:
                                yield f"data: {json.dumps(chunk_payload(delta={'content': fallback.content}))}\n\n"
                            if getattr(fallback, "refusal", None):
                                yield f"data: {json.dumps(chunk_payload(delta={'refusal': fallback.refusal}))}\n\n"
                            yield f"data: {json.dumps(chunk_payload(delta={}, finish_reason='stop'))}\n\n"
                            prompt_chars = sum(
                                len(m.content or "") for m in stream_request.messages
                            )
                            stream_in, stream_out, usage_estimated = response_token_usage(
                                fallback, prompt_chars
                            )
                            yield usage_chunk(
                                len(fallback.content),
                                tokens=None if usage_estimated else (stream_in, stream_out),
                                stream_tier="L6",
                                served=fallback,
                            )
                            yield "data: [DONE]\n\n"
                            latency_ms = int((time.perf_counter() - started) * 1000)
                            self.metrics.record(
                                "L6",
                                cache_hit=False,
                                latency_ms=latency_ms,
                            )
                            if self.usage_ledger is not None:
                                self._settle_stream_inference_geo(request, fallback)
                                self.usage_ledger.record(
                                    tier="L6",
                                    cache_hit=False,
                                    prompt_chars=prompt_chars,
                                    completion_chars=len(fallback.content),
                                    client_id=request.meta.client_id,
                                    user_id=request.meta.user,
                                )
                            add_step("served", tier="L6", cache_hit=False, latency_ms=latency_ms)
                            stream_flight_result = fallback
                            finish_trace("L6")
                            return
                        tried_hosts.add(stream_slot.id)
                        stream_executor = self.local_pool.bind_executor(
                            stream_slot, stream_executor
                        )
                        self.local_pool.acquire(stream_slot)
                        add_step(
                            "backend_pick",
                            tier=tier,
                            backend_id=stream_slot.id,
                            strategy=self.local_pool.strategy,
                            stream=True,
                        )
                    ollama_model = stream_executor.default_model
                    stream_request.model = ollama_model
                    add_step("tier_attempt", tier=tier, stream=True)
                    log_gateway_event(
                        "stream_attempt", {"tier": tier, "ollama_model": ollama_model}
                    )

                    role_chunk = (
                        f"data: {json.dumps(chunk_payload(delta={'role': 'assistant'}))}\n\n"
                    )
                    pending_chunks = []
                    tier_text_parts = []
                    tier_thinking_parts: list[str] = []
                    tier_tool_deltas = []
                    tier_refusal_parts: list[str] = []
                    content_sent = False
                    tool_calls_sent = False
                    tier_completion_chars = 0
                    reported_usage = None
                    reported_cached = None
                    first_delta_at = None
                    last_delta_at = None
                    delta_count = 0
                    pre_token_failover = False
                    attempt_failed = False
                    saw_terminal = False
                    stream_finish_reason: str | None = None
                    try:
                        from daari.gateway.anthropic import hoist_system_messages
                        from daari.router.deadline import guard_upstream
                        from daari.router.stream_terminal import (
                            StreamTerminalError,
                            is_abort_finish_reason,
                            normalize_stream_finish_reason,
                            stream_ended_without_terminal,
                        )

                        guard_upstream(tier)
                        ollama_request = self._maybe_scrub_cloud(
                            stream_request.model_copy(
                                update={
                                    "messages": hoist_system_messages(list(stream_request.messages))
                                }
                            ),
                            ollama_model,
                        )
                        async for event in stream_executor.stream(ollama_request):
                            if event.get("prompt_eval_count") is not None:
                                # Ollama reports real counts on the terminal event (#156).
                                reported_usage = (
                                    int(event.get("prompt_eval_count") or 0),
                                    int(event.get("eval_count") or 0),
                                )
                            if event.get("prompt_eval_cached_count") is not None:
                                reported_cached = int(event.get("prompt_eval_cached_count") or 0)
                            message = event.get("message", {})
                            delta = message.get("content", "")
                            thinking_delta = message.get("thinking") or ""
                            raw_tool_calls = message.get("tool_calls")
                            if raw_tool_calls and agent_flow:
                                if not content_sent:
                                    pending_chunks.append(role_chunk)
                                    content_sent = True
                                tool_calls_sent = True
                                deltas = _openai_tool_call_deltas(raw_tool_calls)
                                tier_tool_deltas.extend(deltas)
                                pending_chunks.append(
                                    f"data: {json.dumps(chunk_payload(delta={'tool_calls': deltas}))}\n\n"
                                )
                            elif not delta and raw_tool_calls:
                                # Ask mode: model ignored the no-tools hint; degrade to text.
                                delta = json.dumps(raw_tool_calls)
                            if thinking_delta:
                                if not content_sent:
                                    pending_chunks.append(role_chunk)
                                    content_sent = True
                                last_delta_at = time.perf_counter()
                                if first_delta_at is None:
                                    first_delta_at = last_delta_at
                                delta_count += 1
                                tier_thinking_parts.append(thinking_delta)
                                # OpenAI-compat + OpenRouter dialects (#2299/#2283).
                                pending_chunks.append(
                                    f"data: {json.dumps(chunk_payload(delta={'reasoning_content': thinking_delta, 'reasoning': thinking_delta}))}\n\n"
                                )
                            if delta:
                                if not content_sent:
                                    pending_chunks.append(role_chunk)
                                    content_sent = True
                                last_delta_at = time.perf_counter()
                                if first_delta_at is None:
                                    first_delta_at = last_delta_at
                                delta_count += 1
                                tier_completion_chars += len(delta)
                                tier_text_parts.append(delta)
                                pending_chunks.append(
                                    f"data: {json.dumps(chunk_payload(delta={'content': delta}))}\n\n"
                                )
                            refusal_delta = message.get("refusal")
                            if isinstance(refusal_delta, str) and refusal_delta:
                                if not content_sent:
                                    pending_chunks.append(role_chunk)
                                    content_sent = True
                                tier_refusal_parts.append(refusal_delta)
                                pending_chunks.append(
                                    f"data: {json.dumps(chunk_payload(delta={'refusal': refusal_delta}))}\n\n"
                                )
                            raw_done = event.get("done_reason") or event.get("finish_reason")
                            if isinstance(raw_done, str) and raw_done.strip():
                                if is_abort_finish_reason(raw_done):
                                    raise StreamTerminalError(
                                        "abort",
                                        detail="upstream finish_reason=abort",
                                    )
                                normalized = normalize_stream_finish_reason(raw_done)
                                if normalized:
                                    stream_finish_reason = normalized
                            if event.get("done"):
                                saw_terminal = True
                                break
                        if stream_ended_without_terminal(
                            had_output=content_sent or tool_calls_sent,
                            saw_terminal=saw_terminal,
                        ):
                            raise StreamTerminalError(
                                "missing_finish_reason",
                                detail="stream ended without terminal finish_reason",
                            )
                    except Exception as exc:
                        from daari.router.deadline import reraise_deadline

                        reraise_deadline(exc)
                        last_error = exc
                        attempt_failed = True
                        self._record_stream_host_failure(stream_slot)
                        log_gateway_event(
                            "stream_attempt_failed",
                            {
                                "tier": tier,
                                "ollama_model": ollama_model,
                                "error": str(exc)[:300],
                            },
                        )
                        # Pre-first-token: try the next healthy host in this tier (#974).
                        more_hosts = False
                        if (
                            not content_sent
                            and self.local_pool is not None
                            and stream_slot is not None
                        ):
                            more_hosts = any(
                                slot.id not in tried_hosts
                                for slot in self.local_pool._eligible(
                                    tier, warm_models=self._warm_models
                                )
                            )
                        # Text-only midstream continue (#2003). After any
                        # tool_calls delta, refuse continue and fail closed
                        # like last-tier incomplete (LiteLLM #51683 / #2303).
                        # Off under output rules: a value split at the seam escapes (#2821).
                        can_midstream_continue = (
                            content_sent
                            and not tier_refusal_parts
                            and not tool_calls_sent
                            and getattr(self, "stream_fallback_continue", False)
                            and not self._output_guardrails_active(request)
                            and (
                                tier_index < len(tier_chain) - 1
                                or self._can_stream_continue_frontier(stream_request)
                            )
                        )
                        refuse_after_tool_calls = (
                            content_sent
                            and tool_calls_sent
                            and getattr(self, "stream_fallback_continue", False)
                        )
                        if more_hosts:
                            add_step(
                                "backend_fail",
                                backend_id=stream_slot.id,
                                error_type=type(exc).__name__,
                                breaker=stream_slot.breaker.state,
                                stream=True,
                            )
                            add_step(
                                "host_failover",
                                tier=tier,
                                from_backend=stream_slot.id,
                                reason="pre_first_token",
                            )
                            pre_token_failover = True
                        elif can_midstream_continue:
                            for chunk in pending_chunks:
                                yield chunk
                            pending_chunks.clear()
                            partial = "".join(tier_text_parts)
                            stream_request = self._with_stream_continuation(stream_request, partial)
                            to_tier = (
                                tier_chain[tier_index + 1]
                                if tier_index < len(tier_chain) - 1
                                else "L6"
                            )
                            add_step(
                                "stream_fallback_continue",
                                from_tier=tier,
                                to_tier=to_tier,
                                partial_chars=len(partial),
                            )
                            log_gateway_event(
                                "stream_fallback_continue",
                                {
                                    "from_tier": tier,
                                    "to_tier": to_tier,
                                    "partial_chars": len(partial),
                                    "error": str(exc)[:300],
                                },
                            )
                            if hasattr(self.metrics, "record_stream_fallback_continue"):
                                self.metrics.record_stream_fallback_continue()
                            midstream_continued = True
                            if to_tier == "L6":
                                # Fall through after this host attempt to L6
                                # continuation (local chain exhausted).
                                pass
                        elif refuse_after_tool_calls or (
                            content_sent and tier_index >= len(tier_chain) - 1
                        ):
                            partial = "".join(tier_text_parts)
                            if tier_refusal_parts and self._output_guardrails_active(request):
                                pending_chunks = [role_chunk]
                            elif not tool_calls_sent:
                                guarded_text = await self._scan_stream_text(
                                    partial, request, tier=tier, model=ollama_model
                                )
                                if guarded_text != partial:
                                    pending_chunks = [
                                        role_chunk,
                                        f"data: {json.dumps(chunk_payload(delta={'content': guarded_text}))}\n\n",
                                    ]
                            for chunk in pending_chunks:
                                yield chunk
                            log_gateway_event(
                                "stream_incomplete",
                                {
                                    "tier": tier,
                                    "ollama_model": ollama_model,
                                    "error": str(exc)[:300],
                                    "partial_chars": tier_completion_chars,
                                    **(
                                        {"refuse_after_tool_calls": True}
                                        if refuse_after_tool_calls
                                        else {}
                                    ),
                                },
                            )
                            from daari.gateway.client_errors import (
                                is_upstream_overload,
                                routing_failure_detail,
                            )

                            if is_upstream_overload(exc):
                                yield _openai_stream_error_frame(
                                    error_type="server_is_overloaded",
                                    message=routing_failure_detail(exc),
                                )
                            else:
                                yield _openai_stream_error_frame(
                                    error_type="stream_incomplete",
                                    message=str(exc)[:300],
                                )
                            yield "data: [DONE]\n\n"
                            add_step("served", tier=None, error=str(exc)[:120])
                            if getattr(self, "otel_enabled", False) and trace is not None:
                                from daari.observability.otel import export_trace

                                export_trace(
                                    trace,
                                    request=request,
                                    error_type=type(exc).__name__,
                                    include_request_tags=bool(
                                        getattr(self, "otel_include_request_tags", False)
                                    ),
                                    include_user_agent=bool(
                                        getattr(self, "otel_include_user_agent", False)
                                    ),
                                )
                            finish_trace(None)
                            return
                        elif tier_index < len(tier_chain) - 1:
                            from daari.router.failover import is_context_length_error

                            if is_context_length_error(exc):
                                add_step(
                                    "context_length_failover",
                                    from_tier=tier,
                                    to_tier=tier_chain[tier_index + 1],
                                    reason="context_too_long",
                                )
                            else:
                                add_step("fallback", from_tier=tier, error=str(exc)[:120])
                        else:
                            yield f"data: {json.dumps({'error': f'stream failed: {exc}'})}\n\n"
                            yield "data: [DONE]\n\n"
                            add_step("served", tier=None, error=str(exc)[:120])
                            if getattr(self, "otel_enabled", False) and trace is not None:
                                from daari.observability.otel import export_trace

                                export_trace(
                                    trace,
                                    request=request,
                                    error_type=type(exc).__name__,
                                    include_request_tags=bool(
                                        getattr(self, "otel_include_request_tags", False)
                                    ),
                                    include_user_agent=bool(
                                        getattr(self, "otel_include_user_agent", False)
                                    ),
                                )
                            finish_trace(None)
                            return
                    finally:
                        if stream_slot is not None and self.local_pool is not None:
                            self.local_pool.release(stream_slot)

                    if (
                        attempt_failed
                        and midstream_continued
                        and tier_index >= len(tier_chain) - 1
                        and self._can_stream_continue_frontier(stream_request)
                    ):
                        # Local chain exhausted after a mid-stream continue —
                        # stream the frontier hop with the rewritten transcript.
                        async for chunk in self._stream_openai_frontier_continue(
                            stream_request,
                            chunk_payload=chunk_payload,
                            usage_chunk=usage_chunk,
                            outcome=outcome,
                            started=started,
                            draft_used=draft_used,
                            finish_trace=finish_trace,
                            from_tier=tier,
                        ):
                            yield chunk
                        return
                    if pre_token_failover:
                        continue
                    if attempt_failed:
                        break

                    if stream_slot is not None:
                        stream_slot.breaker.record_success()
                        stream_slot.requests += 1
                    last_error = None
                    host_ok = True

                if not host_ok:
                    continue

                if not content_sent and tier_index < len(tier_chain) - 1:
                    add_step("fallback", from_tier=tier, error="empty_response")
                    log_gateway_event(
                        "stream_empty_retry", {"tier": tier, "ollama_model": ollama_model}
                    )
                    continue

                if tier_index > 0 and content_sent:
                    log_gateway_event(
                        "stream_fallback_ok", {"tier": tier, "ollama_model": ollama_model}
                    )

                streamed_text = "".join(tier_text_parts)
                streamed_thinking = "".join(tier_thinking_parts).strip() or None
                streamed_refusal = "".join(tier_refusal_parts) or None
                from daari.gateway.ollama_compat import _merge_openai_tool_deltas

                streamed_tool_calls = (
                    _merge_openai_tool_deltas(tier_tool_deltas) if tier_tool_deltas else None
                )
                served = InternalResponse(
                    content=streamed_text,
                    refusal=streamed_refusal,
                    model=ollama_model,
                    finish_reason=(
                        "tool_calls" if tool_calls_sent else (stream_finish_reason or "stop")
                    ),
                    tool_calls=streamed_tool_calls,
                    reasoning_content=streamed_thinking,
                    daari_meta=DaariMeta(
                        tier=tier,
                        cache_hit=False,
                        executor="ollama",
                        provider_id=f"ollama:{tier.lower()}",
                        model=ollama_model,
                        input_tokens=reported_usage[0] if reported_usage else None,
                        output_tokens=reported_usage[1] if reported_usage else None,
                        usage_estimated=reported_usage is None,
                        cached_tokens=reported_cached,
                        backend_id=stream_slot.id if stream_slot is not None else None,
                    ),
                )
                # A low-confidence answer escalates to L6. When nothing needs the
                # complete text first, relay the frontier SSE straight through so
                # the client sees tokens as they arrive (#155).
                confidence = score_l3_confidence(streamed_text)
                threshold = self._confidence_threshold_for(stream_request, profile)
                if (
                    not midstream_continued
                    and not tool_calls_sent
                    and not streamed_refusal
                    and self._can_relay_frontier_stream(
                        stream_request, streamed_text, confidence, threshold
                    )
                ):
                    budget_state = self._frontier_budget_state()
                    add_step("escalate", to="L6", local_confidence=confidence, relay=True)
                    log_gateway_event("stream_frontier_relay", {"from": tier, "to": "L6"})
                    relayed: list[str] = []
                    scanner = self._incremental_output_scanner(request)
                    outcome.note("L6", draft=draft_used)
                    l6_first_at: float | None = None
                    relayed_tool_calls = False
                    relayed_tool_deltas: list[Any] = []
                    hold_tools = self._output_guardrails_active(request)
                    relayed_refusal = ""
                    relayed_finish: str | None = None
                    relay_incomplete = False
                    l6_settled = False
                    relayed_text = ""
                    try:
                        from daari.router.deadline import guard_upstream

                        guard_upstream("L6")
                        l6_request = await self._frontier_request(stream_request)
                        # Prefetch so usage.speed / cache_write_tokens are known
                        # before the first client chunk (cost header) (#1737 / #1865).
                        # Keep partials if upstream dies mid-stream (#973).
                        prefetched: list[Any] = []
                        prefetch_error: Exception | None = None
                        try:
                            async for event in self.frontier.stream(
                                l6_request,
                                escalated_from=tier,
                                local_confidence=confidence,
                            ):
                                prefetched.append(event)
                        except Exception as exc:
                            if not prefetched:
                                raise
                            prefetch_error = exc
                        self._note_anthropic_stream_cost(outcome)
                        stamp = getattr(self.frontier, "apply_fast_degraded_warning", None)
                        if callable(stamp):
                            stamp(outcome)
                        yield f"data: {json.dumps(chunk_payload(delta={'role': 'assistant'}))}\n\n"

                        for event in prefetched:
                            if isinstance(event, dict) and event.get("finish_reason"):
                                relayed_finish = str(event["finish_reason"])
                                continue
                            if isinstance(event, dict) and event.get("refusal"):
                                refusal_delta = str(event["refusal"])
                                relayed_refusal += refusal_delta
                                if scanner is None:
                                    yield f"data: {json.dumps(chunk_payload(delta={'refusal': refusal_delta}))}\n\n"
                                continue
                            if isinstance(event, dict) and event.get("tool_calls"):
                                relayed_tool_calls = True
                                if hold_tools:
                                    relayed_tool_deltas.extend(event["tool_calls"])
                                else:
                                    yield f"data: {json.dumps(chunk_payload(delta={'tool_calls': event['tool_calls']}))}\n\n"
                                continue
                            if isinstance(event, dict) and event.get("anthropic_event"):
                                # Anthropic L6 upstream → OpenAI client shape (#934).
                                converted = _openai_deltas_from_anthropic_tool_event(
                                    event["anthropic_event"]
                                )
                                for delta in converted:
                                    relayed_tool_calls = True
                                    if hold_tools:
                                        relayed_tool_deltas.extend(delta.get("tool_calls") or [])
                                    else:
                                        yield f"data: {json.dumps(chunk_payload(delta=delta))}\n\n"
                                continue
                            delta = event if isinstance(event, str) else ""
                            if not delta:
                                continue
                            if l6_first_at is None and delta:
                                l6_first_at = time.perf_counter()
                            relayed.append(delta)
                            if scanner is not None:
                                release = scanner.push(delta)
                                if release.text:
                                    yield f"data: {json.dumps(chunk_payload(delta={'content': release.text}))}\n\n"
                                if release.blocked:
                                    self._record_stream_guardrail(scanner)
                                    break
                            else:
                                yield f"data: {json.dumps(chunk_payload(delta={'content': delta}))}\n\n"
                        if prefetch_error is not None:
                            raise prefetch_error
                    except (asyncio.CancelledError, GeneratorExit):
                        abandon_text = "".join(relayed)
                        has_provider_usage = self._frontier_has_stream_usage()
                        if abandon_text.strip() or relayed_tool_calls or has_provider_usage:
                            self._settle_abandoned_stream(
                                request,
                                tier="L6",
                                prompt_chars=prompt_chars,
                                completion_text=abandon_text,
                                started=started,
                                fallback_model=getattr(served, "model", None),
                            )
                            l6_settled = True
                        raise
                    except Exception as exc:
                        log_gateway_event("stream_frontier_relay_failed", {"error": str(exc)[:300]})
                        # Nothing was emitted yet if the failure came before the
                        # first delta; otherwise the partial answer stands and we
                        # signal truncation so the client does not treat it as complete (#973).
                        if not relayed and not relayed_tool_calls:
                            if scanner is not None:
                                release = scanner.push(streamed_text)
                                if release.text:
                                    yield f"data: {json.dumps(chunk_payload(delta={'content': release.text}))}\n\n"
                                flush = scanner.flush()
                                if flush.text:
                                    yield f"data: {json.dumps(chunk_payload(delta={'content': flush.text}))}\n\n"
                                self._record_stream_guardrail(scanner)
                                relayed.append(scanner.scanned_text)
                            else:
                                yield f"data: {json.dumps(chunk_payload(delta={'content': streamed_text}))}\n\n"
                                relayed.append(streamed_text)
                        else:
                            self._record_frontier_stream_failure()
                            log_gateway_event(
                                "stream_incomplete",
                                {
                                    "tier": "L6",
                                    "error": str(exc)[:300],
                                    "partial_chars": sum(len(part) for part in relayed),
                                },
                            )
                            relay_incomplete = True
                    try:
                        if scanner is not None and not scanner.blocked:
                            flush = scanner.flush()
                            if flush.text:
                                yield f"data: {json.dumps(chunk_payload(delta={'content': flush.text}))}\n\n"
                            self._record_stream_guardrail(scanner)
                            relayed_text = scanner.scanned_text
                        elif scanner is not None:
                            relayed_text = scanner.scanned_text
                        else:
                            relayed_text = "".join(relayed)
                    except (asyncio.CancelledError, GeneratorExit):
                        abandon_text = "".join(relayed) or relayed_text
                        has_provider_usage = self._frontier_has_stream_usage()
                        if not l6_settled and (
                            abandon_text.strip() or relayed_tool_calls or has_provider_usage
                        ):
                            self._settle_abandoned_stream(
                                request,
                                tier="L6",
                                prompt_chars=prompt_chars,
                                completion_text=abandon_text,
                                started=started,
                                fallback_model=getattr(served, "model", None),
                            )
                        raise
                    if hold_tools and relayed_tool_deltas:
                        from daari.gateway.ollama_compat import _merge_openai_tool_deltas

                        merged_tools = _merge_openai_tool_deltas(relayed_tool_deltas)
                        scanned_tools = await self._apply_output_policy_async(
                            InternalResponse(
                                content="",
                                tool_calls=merged_tools,
                                model=served.model,
                                daari_meta=DaariMeta(tier="L6", executor="frontier"),
                            ),
                            request=request,
                        )
                        if scanned_tools.tool_calls:
                            yield f"data: {json.dumps(chunk_payload(delta={'tool_calls': _openai_tool_call_deltas(scanned_tools.tool_calls)}))}\n\n"
                        elif scanned_tools.content:
                            yield f"data: {json.dumps(chunk_payload(delta={'content': scanned_tools.content}))}\n\n"
                    if relayed_refusal and scanner is not None and not scanner.blocked:
                        scanned = await self._apply_output_policy_async(
                            InternalResponse(
                                content="",
                                refusal=relayed_refusal,
                                model=served.model,
                                daari_meta=DaariMeta(tier="L6", executor="frontier"),
                            ),
                            request=request,
                        )
                        guarded_delta = (
                            {"refusal": scanned.refusal}
                            if scanned.refusal
                            else {"content": scanned.content}
                        )
                        yield f"data: {json.dumps(chunk_payload(delta=guarded_delta))}\n\n"
                    if relay_incomplete:
                        yield _openai_stream_error_frame(
                            error_type="stream_incomplete",
                            message="frontier stream ended before a terminal event",
                        )
                        yield "data: [DONE]\n\n"
                        latency_ms = int((time.perf_counter() - started) * 1000)
                        add_step(
                            "served",
                            tier="L6",
                            cache_hit=False,
                            latency_ms=latency_ms,
                            error="stream_incomplete",
                        )
                        finish_trace("L6")
                        return
                    # Mirror the upstream terminal reason (max_tokens → length,
                    # pause_turn, refusal …) instead of a synthesized stop (#2331).
                    from daari.router.stream_terminal import resolve_stream_finish_reason

                    finish_reason = resolve_stream_finish_reason(
                        relayed_finish, tool_calls_sent=relayed_tool_calls
                    )
                    yield f"data: {json.dumps(chunk_payload(delta={}, finish_reason=finish_reason))}\n\n"
                    bill = self._anthropic_stream_bill(relayed_text, fallback_model=served.model)
                    yield usage_chunk(
                        len(relayed_text),
                        stream_tier="L6",
                        tokens=bill[1],
                        served=bill[0],
                    )
                    yield "data: [DONE]\n\n"
                    latency_ms = int((time.perf_counter() - started) * 1000)
                    self.metrics.record("L6", cache_hit=False, latency_ms=latency_ms)
                    self.metrics.record_escalation()
                    if l6_first_at is not None:
                        self.metrics.record_ttft(
                            "L6",
                            ttft_ms=max(0, int((l6_first_at - started) * 1000)),
                        )
                    if budget_state == "soft":
                        add_step("budget_check", exceeded=False, soft=True)
                    if self.usage_ledger is not None:
                        from daari.observability.spend import current_spend_context

                        bound = current_spend_context()
                        speed = getattr(self.frontier, "last_stream_usage_speed", None)
                        if bound is not None and speed:
                            bound.usage_speed = speed
                        write_tok = None
                        if bill[0] is not None:
                            write_tok = bill[0].daari_meta.cache_write_tokens
                        if bound is not None and write_tok is not None:
                            bound.cache_write_tokens = int(write_tok)
                        if bound is not None and bill[0] is not None:
                            cached_tok = bill[0].daari_meta.cached_tokens
                            if cached_tok is not None:
                                bound.cached_tokens = int(cached_tok)
                            self._stamp_spend_binding(bound, bill[0].daari_meta)
                            # Served stream tier (priority success or degrade) (#1885).
                            served_stream_tier = bill[0].daari_meta.service_tier or getattr(
                                self.frontier, "last_stream_service_tier", None
                            )
                            if served_stream_tier:
                                bound.service_tier = served_stream_tier
                        stream_ttl = getattr(bound, "cache_ttl", None) if bound else None
                        if write_tok:
                            self.metrics.record_cache_write(tokens=int(write_tok), ttl=stream_ttl)
                        record_kwargs: dict[str, Any] = {
                            "tier": "L6",
                            "cache_hit": False,
                            "prompt_chars": prompt_chars,
                            "completion_chars": len(relayed_text),
                            "client_id": request.meta.client_id,
                            "user_id": request.meta.user,
                        }
                        if bill[0] is not None and bill[1] is not None:
                            record_kwargs["model"] = bill[0].daari_meta.model
                            record_kwargs["provider"] = bill[0].daari_meta.provider_id
                            record_kwargs["input_tokens"] = bill[1][0]
                            record_kwargs["output_tokens"] = bill[1][1]
                            if write_tok is not None:
                                record_kwargs["cache_write_tokens"] = int(write_tok)
                            cached_tok = bill[0].daari_meta.cached_tokens
                            if cached_tok is not None:
                                record_kwargs["cached_tokens"] = int(cached_tok)
                            parts = self._stream_usage_cost_breakdown(
                                "L6",
                                prompt_tokens=bill[1][0],
                                completion_tokens=bill[1][1],
                                served=bill[0],
                            )
                            self.metrics.record_cost(
                                input_usd=parts.input_usd, output_usd=parts.output_usd
                            )
                        else:
                            self.metrics.record_cost(input_usd=0.0, output_usd=0.0)
                        if relayed_finish is not None or relayed_tool_calls:
                            self._settle_stream_inference_geo(request, bill[0], bill[1])
                        self.usage_ledger.record(**record_kwargs)
                    l6_settled = True
                    add_step("served", tier="L6", cache_hit=False, latency_ms=latency_ms)
                    flight_meta = DaariMeta(
                        tier="L6",
                        cache_hit=False,
                        executor="frontier",
                        provider_id="frontier",
                    )
                    if bill[0] is not None:
                        flight_meta.model = bill[0].daari_meta.model
                        flight_meta.provider_id = bill[0].daari_meta.provider_id
                        flight_meta.credential_source = bill[0].daari_meta.credential_source
                        flight_meta.frontier_slot_id = bill[0].daari_meta.frontier_slot_id
                        flight_meta.usage_speed = bill[0].daari_meta.usage_speed
                        flight_meta.input_tokens = bill[0].daari_meta.input_tokens
                        flight_meta.output_tokens = bill[0].daari_meta.output_tokens
                        flight_meta.cached_tokens = bill[0].daari_meta.cached_tokens
                        flight_meta.cache_write_tokens = bill[0].daari_meta.cache_write_tokens
                        flight_meta.service_tier = bill[0].daari_meta.service_tier
                    stream_tier = getattr(self.frontier, "last_stream_service_tier", None)
                    if stream_tier and not flight_meta.service_tier:
                        flight_meta.service_tier = stream_tier
                    if stream_tier:
                        flight_meta.service_tier_from_upstream = True
                    # Attach frontier param-compat drops/warnings for stream
                    # parity with non-stream execute (#1173).
                    apply_meta = getattr(self.frontier, "_apply_param_compat_meta", None)
                    if callable(apply_meta):
                        apply_meta(flight_meta)
                    else:
                        compat = getattr(self.frontier, "last_param_compat", None)
                        if compat is not None and getattr(compat, "dropped_params", None):
                            flight_meta.dropped_params = list(compat.dropped_params)
                            if getattr(compat, "warnings", None):
                                notes = "; ".join(compat.warnings)
                                flight_meta.warning = notes
                    note_speed = getattr(self.frontier, "note_ignored_speed", None)
                    if callable(note_speed):
                        note_speed(request, flight_meta)
                    stamp = getattr(self.frontier, "apply_fast_degraded_warning", None)
                    if callable(stamp):
                        stamp(flight_meta)
                    from daari.gateway.sampling import merge_gated_dropped_params

                    merge_gated_dropped_params(request.sampling, flight_meta)
                    if flight_meta.dropped_params:
                        outcome.dropped_params = list(flight_meta.dropped_params)
                    stream_flight_result = InternalResponse(
                        content=relayed_text,
                        refusal=relayed_refusal or None,
                        model=served.model,
                        daari_meta=flight_meta,
                    )
                    finish_trace("L6")
                    return

                if not tool_calls_sent and streamed_text.strip() and not streamed_refusal:
                    try:
                        escalated = await self._maybe_escalate(
                            stream_request, served, started, profile=profile, local_ladder=False
                        )
                    except Exception:
                        escalated = served
                    if escalated.daari_meta.tier != tier and (
                        escalated.content.strip() or getattr(escalated, "refusal", None)
                    ):
                        add_step(
                            "stream_escalated", from_tier=tier, to_tier=escalated.daari_meta.tier
                        )
                        log_gateway_event(
                            "stream_escalated",
                            {"from": tier, "to": escalated.daari_meta.tier},
                        )
                        served = escalated
                # Output guardrails: buffered scans the full answer before the first
                # client byte; incremental replays deltas through a holdback scanner
                # so secrets spanning chunks never leak (#154, #375).
                served_refusal = getattr(served, "refusal", None)
                extra_surfaces = bool(
                    tool_calls_sent or streamed_thinking or served.tool_calls
                )
                scanner = (
                    self._incremental_output_scanner(request)
                    if (
                        not extra_surfaces
                        and served.content.strip()
                        and not served_refusal
                    )
                    else None
                )
                incremental_emitted = False
                local_settled = False
                served_tier = tier
                served_model = ollama_model
                try:
                    if scanner is not None and served.content == streamed_text:
                        # Local (or non-rewritten escalate) text — scan delta-by-delta.
                        yield f"data: {json.dumps(chunk_payload(delta={'role': 'assistant'}))}\n\n"
                        for part in tier_text_parts:
                            release = scanner.push(part)
                            if release.text:
                                yield f"data: {json.dumps(chunk_payload(delta={'content': release.text}))}\n\n"
                            if release.blocked:
                                break
                        if not scanner.blocked:
                            flush = scanner.flush()
                            if flush.text:
                                yield f"data: {json.dumps(chunk_payload(delta={'content': flush.text}))}\n\n"
                        self._record_stream_guardrail(scanner)
                        served = served.model_copy(update={"content": scanner.scanned_text})
                        incremental_emitted = True
                    elif scanner is not None:
                        # Escalated answer arrived as one blob — still scan with holdback.
                        yield f"data: {json.dumps(chunk_payload(delta={'role': 'assistant'}))}\n\n"
                        release = scanner.push(served.content)
                        if release.text:
                            yield f"data: {json.dumps(chunk_payload(delta={'content': release.text}))}\n\n"
                        if not scanner.blocked:
                            flush = scanner.flush()
                            if flush.text:
                                yield f"data: {json.dumps(chunk_payload(delta={'content': flush.text}))}\n\n"
                        self._record_stream_guardrail(scanner)
                        served = served.model_copy(update={"content": scanner.scanned_text})
                        incremental_emitted = True
                    elif extra_surfaces or (
                        not tool_calls_sent and (served.content.strip() or served_refusal)
                    ):
                        served = await self._apply_output_policy_async(served, request=request)

                    served_tier = served.daari_meta.tier or tier
                    served_model = served.daari_meta.model or served.model or ollama_model
                    self._finish_session_pin(request, served)
                    rewritten = served.content != streamed_text or (
                        getattr(served, "refusal", None) != streamed_refusal
                    )
                    completion_chars = len(served.content) if rewritten else tier_completion_chars
                    outcome.note(served_tier, draft=draft_used)
                    if incremental_emitted:
                        if extra_surfaces and served.reasoning_content:
                            yield f"data: {json.dumps(chunk_payload(delta={'reasoning_content': served.reasoning_content, 'reasoning': served.reasoning_content}))}\n\n"
                    elif extra_surfaces or rewritten:
                        yield f"data: {json.dumps(chunk_payload(delta={'role': 'assistant'}))}\n\n"
                        if served.reasoning_content:
                            yield f"data: {json.dumps(chunk_payload(delta={'reasoning_content': served.reasoning_content, 'reasoning': served.reasoning_content}))}\n\n"
                        final_refusal = getattr(served, "refusal", None)
                        if served.content or not final_refusal:
                            yield f"data: {json.dumps(chunk_payload(delta={'content': served.content}))}\n\n"
                        if final_refusal:
                            yield f"data: {json.dumps(chunk_payload(delta={'refusal': final_refusal}))}\n\n"
                        if served.tool_calls:
                            yield f"data: {json.dumps(chunk_payload(delta={'tool_calls': _openai_tool_call_deltas(served.tool_calls)}))}\n\n"
                    elif content_sent:
                        for chunk in pending_chunks:
                            yield chunk
                    else:
                        yield role_chunk
                    finish_reason = (
                        "tool_calls" if tool_calls_sent else (stream_finish_reason or "stop")
                    )
                    if served_refusal and served.daari_meta.tier != tier:
                        finish_reason = served.finish_reason or "stop"
                    yield f"data: {json.dumps(chunk_payload(delta={}, finish_reason=finish_reason))}\n\n"
                    # One usage figure feeds the client-visible usage chunk and the
                    # ledger row, so both see the provider's final count once (#320).
                    stream_in, stream_out, usage_estimated = response_token_usage(
                        served, prompt_chars
                    )
                    yield usage_chunk(
                        completion_chars,
                        tokens=None if usage_estimated else (stream_in, stream_out),
                        stream_tier=served_tier,
                        served=served,
                    )
                    yield "data: [DONE]\n\n"
                except (asyncio.CancelledError, GeneratorExit):
                    if not local_settled and (served.content or tier_text_parts):
                        abort_in, abort_out, abort_est = response_token_usage(served, prompt_chars)
                        completion = served.content or "".join(tier_text_parts)
                        if self.metrics is not None:
                            self.metrics.record(
                                served_tier,
                                cache_hit=False,
                                latency_ms=max(0, int((time.perf_counter() - started) * 1000)),
                            )
                        if self.usage_ledger is not None:
                            self.usage_ledger.record(
                                tier=served_tier,
                                cache_hit=False,
                                prompt_chars=prompt_chars,
                                completion_chars=len(completion),
                                client_id=request.meta.client_id,
                                user_id=request.meta.user,
                                model=served.daari_meta.model or served.model,
                                provider=served.daari_meta.provider_id,
                                input_tokens=abort_in,
                                output_tokens=abort_out,
                                usage_estimated=abort_est,
                            )
                            local_settled = True
                        from daari.gateway.request_log import log_gateway_event

                        log_gateway_event(
                            "stream_abandon_settled",
                            {
                                "tier": served_tier,
                                "usage_estimated": abort_est,
                                "input_tokens": abort_in,
                                "output_tokens": abort_out,
                            },
                        )
                    raise

                latency_ms = int((time.perf_counter() - started) * 1000)
                tier = served_tier
                ollama_model = served_model
                streamed_text = served.content
                self.metrics.record(tier, cache_hit=False, latency_ms=latency_ms)
                if first_delta_at is not None:
                    self.metrics.record_ttft(
                        tier,
                        ttft_ms=max(0, int((first_delta_at - started) * 1000)),
                    )
                if self.usage_ledger is not None:
                    from daari.observability.spend import current_spend_context

                    bound = current_spend_context()
                    write_tok = served.daari_meta.cache_write_tokens
                    if bound is not None and write_tok is not None:
                        bound.cache_write_tokens = int(write_tok)
                    if bound is not None and served.daari_meta.cached_tokens is not None:
                        bound.cached_tokens = int(served.daari_meta.cached_tokens)
                    stream_ttl = getattr(bound, "cache_ttl", None) if bound else None
                    if write_tok:
                        self.metrics.record_cache_write(tokens=int(write_tok), ttl=stream_ttl)
                    parts = self._stream_usage_cost_breakdown(
                        served_tier,
                        prompt_tokens=stream_in,
                        completion_tokens=stream_out,
                        served=served,
                    )
                    self.metrics.record_cost(input_usd=parts.input_usd, output_usd=parts.output_usd)
                    self._settle_stream_inference_geo(request, served, (stream_in, stream_out))
                    self.usage_ledger.record(
                        tier=tier,
                        cache_hit=False,
                        prompt_chars=prompt_chars,
                        completion_chars=completion_chars,
                        client_id=request.meta.client_id,
                        user_id=request.meta.user,
                        model=served.daari_meta.model or served.model,
                        provider=served.daari_meta.provider_id,
                        input_tokens=stream_in,
                        output_tokens=stream_out,
                        cached_tokens=served.daari_meta.cached_tokens,
                        cache_write_tokens=write_tok,
                    )
                if self.feedback_store is not None:
                    try:
                        self.feedback_store.record_outcome(
                            trace_id=trace.trace_id if trace is not None else None,
                            category=profile.category,
                            complexity=profile.complexity,
                            tier=tier,
                            confidence=served.daari_meta.confidence,
                            escalated=served.daari_meta.escalated_from is not None,
                            latency_ms=latency_ms,
                        )
                    except Exception:
                        pass
                if not tool_calls_sent:
                    if not served.daari_meta.tier:
                        served.daari_meta.tier = tier
                    self._maybe_tier_shadow(request, profile, served)
                    self._maybe_shadow_rules(request, profile, served)
                if (
                    self.example_store is not None
                    and not tool_calls_sent
                    and not served_refusal
                    and not request.tools
                    and not request.has_tool_calls_in_history
                    and streamed_text.strip()
                ):
                    try:
                        self.example_store.record(
                            trace_id=trace.trace_id if trace is not None else None,
                            category=profile.category,
                            complexity=profile.complexity,
                            tier=tier,
                            model=ollama_model,
                            messages=[
                                {"role": message.role, "content": message.content}
                                for message in request.messages
                                if message.content
                            ],
                            completion=streamed_text,
                        )
                    except Exception:
                        pass
                if (
                    cacheable
                    and not tool_calls_sent
                    and streamed_text.strip()
                    and tier in {"L3", "L4", "L5"}
                    and _cacheable_turn(served)
                    and not _skip_prompt_cache_put(request)
                ):
                    streamed_response = served.model_copy(deep=True)
                    streamed_response.daari_meta.latency_ms = latency_ms
                    try:
                        self.cache.put(request, streamed_response)
                    except Exception:
                        pass
                    # L1 write-back happens after [DONE] was yielded, so it never
                    # delays chunk delivery to the client. Agent turns stay off L1.
                    if not agent_flow:
                        try:
                            await self.semantic_cache.put(request, streamed_response)
                        except Exception:
                            pass
                add_step("served", tier=tier, cache_hit=False, latency_ms=latency_ms)
                if getattr(self, "otel_enabled", False) and trace is not None:
                    from daari.observability.otel import export_trace

                    first_chunk_s = first_delta_at - started if first_delta_at is not None else None
                    per_chunk_s = None
                    if first_delta_at is not None and last_delta_at is not None and delta_count > 1:
                        per_chunk_s = (last_delta_at - first_delta_at) / (delta_count - 1)
                    served.daari_meta.latency_ms = latency_ms
                    export_trace(
                        trace,
                        request=request,
                        response=served,
                        time_to_first_chunk=first_chunk_s,
                        time_per_output_chunk=per_chunk_s,
                        include_request_tags=bool(
                            getattr(self, "otel_include_request_tags", False)
                        ),
                        include_user_agent=bool(getattr(self, "otel_include_user_agent", False)),
                    )
                stream_flight_result = served.model_copy(deep=True)
                finish_trace(tier)
                return

        finally:
            if (
                stream_flight_fut is not None
                and stream_flight_key is not None
                and not stream_flight_fut.done()
            ):
                if stream_flight_result is not None:
                    self._l0_singleflight.finish(
                        stream_flight_key, stream_flight_fut, result=stream_flight_result
                    )
                else:
                    self._l0_singleflight.finish(
                        stream_flight_key,
                        stream_flight_fut,
                        exc=last_error or RuntimeError("stream fill abandoned"),
                    )

        end_trace()
        if last_error is not None:
            raise last_error

    def _stream_tier_chain(
        self, request: InternalRequest, profile: PromptProfile | None = None
    ) -> list[str]:
        initial = self._choose_initial_tier(request, profile)
        chain = [initial]
        if initial == "L5":
            chain.extend(["L4", "L3"])
        elif initial == "L4":
            chain.append("L3")
        deduped: list[str] = []
        for tier in chain:
            if tier not in deduped:
                deduped.append(tier)
        return self._filter_capable_tiers(deduped, request)

    def _can_stream_continue_frontier(self, request: InternalRequest) -> bool:
        """True when mid-stream continue may hop to L6 (#2003)."""
        if not getattr(self, "stream_fallback_continue", False):
            return False
        if self._output_guardrails_active(request):
            return False
        if not self.frontier_enabled or self.frontier is None:
            return False
        if getattr(request.meta, "no_frontier", False):
            return False
        return True

    def _with_stream_continuation(self, request: InternalRequest, partial: str) -> InternalRequest:
        """Replay the partial assistant text and ask the next hop to continue."""
        from daari.gateway.internal import Message

        text = (partial or "").strip()
        if not text:
            return request
        messages = list(request.messages) + [
            Message(role="assistant", content=text),
            Message(
                role="user",
                content=(
                    "Continue the incomplete answer from where it left off. "
                    "Do not repeat prior text."
                ),
            ),
        ]
        return request.model_copy(update={"messages": messages})

    async def _stream_openai_frontier_continue(
        self,
        request: InternalRequest,
        *,
        chunk_payload,
        usage_chunk,
        outcome: StreamOutcome,
        started: float,
        draft_used: bool,
        finish_trace,
        from_tier: str,
    ) -> AsyncIterator[str]:
        """Stream L6 as a mid-stream continuation hop (same SSE id) (#2003)."""
        from daari.gateway.request_log import log_gateway_event
        from daari.observability.trace import add_step
        from daari.router.deadline import guard_upstream

        relayed: list[str] = []
        relayed_finish: str | None = None
        hold_for_scan = self._output_guardrails_active(request)
        try:
            guard_upstream("L6")
            l6_request = await self._frontier_request(request)
            async for event in self.frontier.stream(
                l6_request,
                escalated_from=from_tier,
                local_confidence=None,
            ):
                if isinstance(event, dict) and event.get("finish_reason"):
                    relayed_finish = str(event["finish_reason"])
                    continue
                if isinstance(event, dict) and event.get("refusal"):
                    refusal_delta = str(event["refusal"])
                    if hold_for_scan:
                        relayed.append(refusal_delta)
                    else:
                        yield f"data: {json.dumps(chunk_payload(delta={'refusal': refusal_delta}))}\n\n"
                    continue
                delta = event if isinstance(event, str) else ""
                if not delta:
                    continue
                relayed.append(delta)
                if not hold_for_scan:
                    yield f"data: {json.dumps(chunk_payload(delta={'content': delta}))}\n\n"
        except Exception as exc:
            if hold_for_scan and relayed:
                held = await self._scan_stream_text("".join(relayed), request, tier="L6")
                yield f"data: {json.dumps(chunk_payload(delta={'content': held}))}\n\n"
            log_gateway_event(
                "stream_incomplete",
                {
                    "tier": "L6",
                    "error": str(exc)[:300],
                    "partial_chars": sum(len(part) for part in relayed),
                    "midstream_continue": True,
                },
            )
            self._record_frontier_stream_failure()
            from daari.gateway.client_errors import (
                is_upstream_overload,
                routing_failure_detail,
            )

            if is_upstream_overload(exc):
                yield _openai_stream_error_frame(
                    error_type="server_is_overloaded",
                    message=routing_failure_detail(exc),
                )
            else:
                yield _openai_stream_error_frame(
                    error_type="stream_incomplete",
                    message=str(exc)[:300],
                )
            yield "data: [DONE]\n\n"
            add_step("served", tier="L6", error="stream_incomplete")
            finish_trace("L6")
            return

        relayed_text = "".join(relayed)
        if hold_for_scan and relayed_text:
            relayed_text = await self._scan_stream_text(relayed_text, request, tier="L6")
            yield f"data: {json.dumps(chunk_payload(delta={'content': relayed_text}))}\n\n"
        from daari.router.stream_terminal import resolve_stream_finish_reason

        finish_reason = resolve_stream_finish_reason(relayed_finish)
        yield f"data: {json.dumps(chunk_payload(delta={}, finish_reason=finish_reason))}\n\n"
        bill = self._anthropic_stream_bill(relayed_text, fallback_model=None)
        yield usage_chunk(
            len(relayed_text),
            stream_tier="L6",
            tokens=bill[1],
            served=bill[0],
        )
        yield "data: [DONE]\n\n"
        latency_ms = int((time.perf_counter() - started) * 1000)
        self.metrics.record("L6", cache_hit=False, latency_ms=latency_ms)
        outcome.note("L6", draft=draft_used)
        add_step("served", tier="L6", cache_hit=False, latency_ms=latency_ms)
        finish_trace("L6")

    async def stream_anthropic_events(
        self, request: InternalRequest, *, outcome: StreamOutcome | None = None
    ) -> AsyncIterator[str]:
        """Emit Anthropic-compatible SSE events with daari metadata.

        Parity with the OpenAI stream path (issue #5): tier fallback via
        _stream_tier_chain, message sanitization before Ollama, and chars/4
        usage estimates instead of hardcoded zeros. `outcome` is filled with
        the served tier before the first event (#278).
        """
        outcome = outcome if outcome is not None else StreamOutcome()
        from daari.router.deadline import (
            bind_request_deadline,
            deadline_active,
            resolve_deadline_seconds,
        )

        if not deadline_active():
            seconds = resolve_deadline_seconds(
                getattr(request.meta, "deadline_ms", None),
                getattr(self, "request_deadline_seconds", None),
            )
            if seconds is not None:
                with bind_request_deadline(seconds, metrics=self.metrics):
                    async for chunk in self.stream_anthropic_events(request, outcome=outcome):
                        yield chunk
                return
        self._gate_client_tiers(request)
        passthrough = getattr(request.meta, "anthropic_passthrough", None)
        if passthrough:
            outcome.dropped_params = list(passthrough)
        from daari.gateway.content import has_compaction_block, sanitize_messages_for_ollama
        from daari.router.anthropic_messages import fold_refusal_for_anthropic
        from daari.gateway.request_log import log_gateway_event

        message_id = f"msg_{int(time.time() * 1000)}"
        from daari.cache.exact import cache_key
        from daari.router.anthropic_messages import (
            client_anthropic_message_id,
            served_anthropic_l6,
        )

        self._open_spend_context(request, message_id)
        await self._refresh_warm_models()
        # Parity with the OpenAI stream path (issue #101): category policies,
        # learned routing, and latency step-down all key off the profile.
        profile, reused = self._resolve_prompt_profile(request)
        if not reused:
            profile = await self._apply_learned_route(request, profile)
            profile = await self._apply_decision_classifier(request, profile)
            self._remember_user_turn_profile(request, profile)
        tier_chain = self._stream_tier_chain(request, profile)
        # Agent flows (issue #84: Claude Code tool turns) keep the full tool
        # protocol; plain chat gets sanitization + context optimization.
        agent_flow = bool(request.tools) or request.has_tool_calls_in_history
        # G1 / ADR-0004: exact L0 is on for agent turns. L1 stays off on this
        # path unless a later change specifies Anthropic stream L1 (#600).
        cacheable = not request.meta.skip_cache_put and not self._category_cache_skip(profile)
        # Policy gate before the copy so redactions reach cache and generation (#154, #2807).
        policy = await self._apply_input_policy(request, profile)
        stream_request = request.model_copy(deep=True)
        if not agent_flow:
            stream_request.tools = None
            stream_request.messages = sanitize_messages_for_ollama(stream_request.messages)
            stream_request = self._optimize_context(stream_request)
        prompt_chars = sum(len(message.content or "") for message in stream_request.messages)
        input_tokens = max(1, prompt_chars // 4)

        requested_geo = getattr(request.meta, "inference_geo", None)
        reported_geo: str | None = None

        def sse(event_type: str, payload: dict[str, Any]) -> str:
            if requested_geo and isinstance(payload.get("daari_meta"), dict):
                payload["daari_meta"]["inference_geo"] = requested_geo
            if reported_geo and event_type == "message_start":
                payload["message"]["usage"]["inference_geo"] = reported_geo
            elif reported_geo and event_type == "message_delta":
                payload.setdefault("usage", {})["inference_geo"] = reported_geo
            if event_type == "message_delta":
                delta = payload.get("delta") if isinstance(payload, dict) else None
                stop = delta.get("stop_reason") if isinstance(delta, dict) else None
                if isinstance(stop, str) and stop.strip():
                    self._record_finish_reason(stop)
            return f"event: {event_type}\ndata: {json.dumps(payload)}\n\n"

        def terminal_events(
            text: str,
            tier_label: str | None,
            *,
            finish_reason: str | None = None,
            reasoning_encrypted: str | None = None,
            anthropic_content: list[Any] | None = None,
            stop_details: dict[str, Any] | None = None,
            served: InternalResponse | None = None,
        ) -> list[str]:
            """A complete Anthropic message, packing OpenAI encrypted reasoning first."""
            from daari.router.anthropic_messages import finish_reason_to_anthropic_stop
            from daari.router.openai_encrypted_reasoning import (
                pack_encrypted_reasoning_block,
            )

            event_meta = {
                "tier": tier_label,
                "executor": tier_label,
                "provider_id": tier_label,
                "stream": True,
            }
            if agent_flow:
                event_meta["agent_turn"] = True
            geo_served = (
                served
                if served is not None and getattr(served.daari_meta, "billed_inference_geo", None)
                else None
            )
            start_id = message_id
            if served is not None:
                start_id = client_anthropic_message_id(served, request, minted=message_id)
            elif (tier_label or "").startswith("L0"):
                start_id = f"msg_{cache_key(request)[:12]}"
            start_message: dict[str, Any] = {
                "id": start_id,
                "type": "message",
                "role": "assistant",
                "model": request.model or "daari",
                "content": [],
                "stop_reason": None,
                "stop_sequence": None,
                "usage": {"input_tokens": input_tokens, "output_tokens": 0},
            }
            if (
                served is not None
                and served_anthropic_l6(served)
                and getattr(served, "anthropic_has_diagnostics", False)
            ):
                start_message["diagnostics"] = getattr(served, "anthropic_diagnostics", None)
            events = [
                sse(
                    "message_start",
                    {
                        "type": "message_start",
                        "message": start_message,
                        "daari_meta": event_meta,
                    },
                ),
            ]
            managed = getattr(served, "anthropic_context_management", None)
            iterations = getattr(served, "anthropic_usage_iterations", None)

            def managed_delta(payload: dict[str, Any]) -> dict[str, Any]:
                if isinstance(managed, dict):
                    payload["context_management"] = managed
                if isinstance(iterations, list):
                    payload["usage"] = {**payload["usage"], "iterations": iterations}
                return payload

            if isinstance(anthropic_content, list) and anthropic_content:
                block_index = 0
                for block in anthropic_content:
                    if not isinstance(block, dict):
                        continue
                    block_type = block.get("type")
                    if block_type == "thinking":
                        events.append(
                            sse(
                                "content_block_start",
                                {
                                    "type": "content_block_start",
                                    "index": block_index,
                                    "content_block": {
                                        "type": "thinking",
                                        "thinking": "",
                                        "signature": "",
                                    },
                                    "daari_meta": event_meta,
                                },
                            )
                        )
                        thinking_text = block.get("thinking")
                        if isinstance(thinking_text, str) and thinking_text:
                            events.append(
                                sse(
                                    "content_block_delta",
                                    {
                                        "type": "content_block_delta",
                                        "index": block_index,
                                        "delta": {
                                            "type": "thinking_delta",
                                            "thinking": thinking_text,
                                        },
                                        "daari_meta": event_meta,
                                    },
                                )
                            )
                        signature = block.get("signature")
                        if isinstance(signature, str) and signature:
                            events.append(
                                sse(
                                    "content_block_delta",
                                    {
                                        "type": "content_block_delta",
                                        "index": block_index,
                                        "delta": {
                                            "type": "signature_delta",
                                            "signature": signature,
                                        },
                                        "daari_meta": event_meta,
                                    },
                                )
                            )
                        events.append(
                            sse(
                                "content_block_stop",
                                {
                                    "type": "content_block_stop",
                                    "index": block_index,
                                    "daari_meta": event_meta,
                                },
                            )
                        )
                        block_index += 1
                    elif block_type == "redacted_thinking":
                        events.append(
                            sse(
                                "content_block_start",
                                {
                                    "type": "content_block_start",
                                    "index": block_index,
                                    "content_block": dict(block),
                                    "daari_meta": event_meta,
                                },
                            )
                        )
                        events.append(
                            sse(
                                "content_block_stop",
                                {
                                    "type": "content_block_stop",
                                    "index": block_index,
                                    "daari_meta": event_meta,
                                },
                            )
                        )
                        block_index += 1
                    elif block_type == "compaction":
                        summary = block.get("content")
                        events.append(
                            sse(
                                "content_block_start",
                                {
                                    "type": "content_block_start",
                                    "index": block_index,
                                    "content_block": {**block, "content": None},
                                    "daari_meta": event_meta,
                                },
                            )
                        )
                        if summary is not None:
                            events.append(
                                sse(
                                    "content_block_delta",
                                    {
                                        "type": "content_block_delta",
                                        "index": block_index,
                                        "delta": {"type": "compaction_delta", "content": summary},
                                        "daari_meta": event_meta,
                                    },
                                )
                            )
                        events.append(
                            sse(
                                "content_block_stop",
                                {
                                    "type": "content_block_stop",
                                    "index": block_index,
                                    "daari_meta": event_meta,
                                },
                            )
                        )
                        block_index += 1
                    elif block_type == "text":
                        events.append(
                            sse(
                                "content_block_start",
                                {
                                    "type": "content_block_start",
                                    "index": block_index,
                                    "content_block": {"type": "text", "text": ""},
                                    "daari_meta": event_meta,
                                },
                            )
                        )
                        events.append(
                            sse(
                                "content_block_delta",
                                {
                                    "type": "content_block_delta",
                                    "index": block_index,
                                    "delta": {
                                        "type": "text_delta",
                                        "text": block.get("text") or "",
                                    },
                                    "daari_meta": event_meta,
                                },
                            )
                        )
                        events.append(
                            sse(
                                "content_block_stop",
                                {
                                    "type": "content_block_stop",
                                    "index": block_index,
                                    "daari_meta": event_meta,
                                },
                            )
                        )
                        block_index += 1
                    elif block_type == "tool_use":
                        events.append(
                            sse(
                                "content_block_start",
                                {
                                    "type": "content_block_start",
                                    "index": block_index,
                                    "content_block": {
                                        "type": "tool_use",
                                        "id": block.get("id") or "toolu_unknown",
                                        "name": block.get("name") or "",
                                        "input": {},
                                    },
                                    "daari_meta": event_meta,
                                },
                            )
                        )
                        arguments = block.get("input")
                        partial = (
                            arguments
                            if isinstance(arguments, str)
                            else json.dumps(arguments if isinstance(arguments, dict) else {})
                        )
                        events.append(
                            sse(
                                "content_block_delta",
                                {
                                    "type": "content_block_delta",
                                    "index": block_index,
                                    "delta": {
                                        "type": "input_json_delta",
                                        "partial_json": partial,
                                    },
                                    "daari_meta": event_meta,
                                },
                            )
                        )
                        events.append(
                            sse(
                                "content_block_stop",
                                {
                                    "type": "content_block_stop",
                                    "index": block_index,
                                    "daari_meta": event_meta,
                                },
                            )
                        )
                        block_index += 1
                events.extend(
                    [
                        sse(
                            "message_delta",
                            managed_delta({
                                "type": "message_delta",
                                "delta": {
                                    "stop_reason": finish_reason_to_anthropic_stop(
                                        finish_reason
                                    ),
                                    "stop_sequence": None,
                                    **(
                                        {"stop_details": stop_details}
                                        if isinstance(stop_details, dict)
                                        else {}
                                    ),
                                },
                                "usage": self._anthropic_stream_usage(
                                    tier_label,
                                    prompt_tokens=input_tokens,
                                    output_tokens=max(0, len(text) // 4),
                                    served=geo_served,
                                    session_id=getattr(request.meta, "session_id", None),
                                ),
                                "daari_meta": event_meta,
                            }),
                        ),
                        sse(
                            "message_stop",
                            {"type": "message_stop", "daari_meta": event_meta},
                        ),
                    ]
                )
                return events
            text_index = 0
            if isinstance(reasoning_encrypted, str) and reasoning_encrypted.strip():
                events.extend(
                    [
                        sse(
                            "content_block_start",
                            {
                                "type": "content_block_start",
                                "index": 0,
                                "content_block": pack_encrypted_reasoning_block(
                                    reasoning_encrypted.strip()
                                ),
                                "daari_meta": event_meta,
                            },
                        ),
                        sse(
                            "content_block_stop",
                            {
                                "type": "content_block_stop",
                                "index": 0,
                                "daari_meta": event_meta,
                            },
                        ),
                    ]
                )
                text_index = 1
            events.extend(
                [
                    sse(
                        "content_block_start",
                        {
                            "type": "content_block_start",
                            "index": text_index,
                            "content_block": {"type": "text", "text": ""},
                            "daari_meta": event_meta,
                        },
                    ),
                    sse(
                        "content_block_delta",
                        {
                            "type": "content_block_delta",
                            "index": text_index,
                            "delta": {"type": "text_delta", "text": text},
                            "daari_meta": event_meta,
                        },
                    ),
                    sse(
                        "content_block_stop",
                        {
                            "type": "content_block_stop",
                            "index": text_index,
                            "daari_meta": event_meta,
                        },
                    ),
                    sse(
                        "message_delta",
                        managed_delta({
                            "type": "message_delta",
                            "delta": {
                                "stop_reason": finish_reason_to_anthropic_stop(finish_reason),
                                "stop_sequence": None,
                                **(
                                    {"stop_details": stop_details}
                                    if isinstance(stop_details, dict)
                                    else {}
                                ),
                            },
                            "usage": self._anthropic_stream_usage(
                                tier_label,
                                prompt_tokens=input_tokens,
                                output_tokens=max(0, len(text) // 4),
                                served=geo_served,
                                session_id=getattr(request.meta, "session_id", None),
                            ),
                            "daari_meta": event_meta,
                        }),
                    ),
                    sse("message_stop", {"type": "message_stop", "daari_meta": event_meta}),
                ]
            )
            return events

        if policy.refusal is not None:
            log_gateway_event("anthropic_stream_refused", {"tier": policy.refusal_tier})
            outcome.note(policy.refusal_tier)
            for event in terminal_events(policy.refusal.content, policy.refusal_tier):
                yield event
            return

        stream_started = time.perf_counter()

        # Deterministic tiers (Lt tools, L2 rules, live fetch, integrations)
        # answer without a model and were unreachable while streaming (#155).
        if not agent_flow:
            last_user = self._last_user_text(request.messages)
            deterministic = await self._resolve_deterministic_tier(
                request, last_user, match_dev_command(last_user), stream_started
            )
            if deterministic is not None:
                tier = deterministic.daari_meta.tier
                log_gateway_event("anthropic_stream_deterministic_tier", {"tier": tier})
                outcome.note(tier, cache_hit=deterministic.daari_meta.cache_hit)
                guarded = await self._apply_stream_output_policy(deterministic, request)
                for event in terminal_events(guarded.content, tier):
                    yield event
                if self.usage_ledger is not None:
                    self.usage_ledger.record(
                        tier=tier,
                        cache_hit=deterministic.daari_meta.cache_hit,
                        prompt_chars=prompt_chars,
                        completion_chars=len(deterministic.content),
                        client_id=request.meta.client_id,
                        user_id=request.meta.user,
                    )
                return

        # Exact L0 (+ org-L0) before the model tier chain — parity with
        # stream_openai_chunks (#600 / ADR-0004).
        if cacheable:
            try:
                cached = self.cache.get(request, max_age=self._category_cache_max_age(profile))
            except Exception:
                cached = None
            add_step("l0_lookup", hit=cached is not None)
            # #2234: skip tool-bearing L0 entries on Anthropic stream (same as OpenAI).
            if cached is not None and cached.content.strip() and not cached.tool_calls:
                latency_ms = int((time.perf_counter() - stream_started) * 1000)
                self.metrics.record("L0", cache_hit=True, latency_ms=latency_ms)
                if self.usage_ledger is not None:
                    self.usage_ledger.record(
                        tier="L0",
                        cache_hit=True,
                        prompt_chars=prompt_chars,
                        completion_chars=len(cached.content),
                        client_id=request.meta.client_id,
                        user_id=request.meta.user,
                    )
                log_gateway_event("anthropic_stream_cache_hit", {"tier": "L0"})
                outcome.note("L0", cache_hit=True)
                guarded = await self._apply_stream_output_policy(cached, request)
                guarded.daari_meta.cache_hit = True
                guarded.daari_meta.tier = "L0"
                for event in terminal_events(guarded.content, "L0", served=guarded):
                    yield event
                return

            if self.org_cache_client is not None:
                org_l0_hit = await self.org_cache_client.get_l0(request)
                if (
                    org_l0_hit is not None
                    and org_l0_hit.content.strip()
                    and not org_l0_hit.tool_calls
                ):
                    latency_ms = int((time.perf_counter() - stream_started) * 1000)
                    self.metrics.record("L0-org", cache_hit=True, latency_ms=latency_ms)
                    if self.usage_ledger is not None:
                        self.usage_ledger.record(
                            tier="L0-org",
                            cache_hit=True,
                            prompt_chars=prompt_chars,
                            completion_chars=len(org_l0_hit.content),
                            client_id=request.meta.client_id,
                            user_id=request.meta.user,
                        )
                    log_gateway_event("anthropic_stream_cache_hit", {"tier": "L0-org"})
                    outcome.note("L0-org", cache_hit=True)
                    guarded = await self._apply_stream_output_policy(org_l0_hit, request)
                    guarded.daari_meta.cache_hit = True
                    guarded.daari_meta.tier = "L0-org"
                    for event in terminal_events(guarded.content, "L0-org", served=guarded):
                        yield event
                    return

        last_error: Exception | None = None
        for tier_index, tier in enumerate(tier_chain):
            tried_hosts: set[str] = set()
            any_output = False
            host_ok = False
            model_name = ""
            stream_slot = None
            pending: list[str] = []
            text_block_open = False
            thinking_block_open = False
            block_index = 0
            tool_use_sent = False
            completion_chars = 0
            tier_text_parts: list[str] = []
            tier_thinking_parts: list[str] = []
            reported_usage: tuple[int, int] | None = None
            reported_cached: int | None = None
            meta: dict[str, Any] = {}
            message_start = ""
            stream_finish_reason = "stop"

            while not host_ok:
                stream_slot = None
                stream_executor = self._executor_for_tier(tier)
                if self.local_pool is not None:
                    try:
                        self._exclude_cloud_hosts(tier, stream_request, tried_hosts)
                        stream_slot = self.local_pool.pick(
                            tier,
                            warm_models=self._warm_models,
                            exclude=tried_hosts,
                        )
                    except Exception as pick_exc:
                        from daari.router.local_pool import BackendUnavailable, CloudEgressBlocked

                        if isinstance(pick_exc, CloudEgressBlocked):
                            raise
                        if not isinstance(pick_exc, BackendUnavailable):
                            raise
                        block_reason = self._cloud_block_reason(stream_request)
                        if (
                            block_reason
                            and block_reason != "region_pin"
                            and not self._tier_has_non_cloud_host(tier)
                            and tier_index >= len(tier_chain) - 1
                        ):
                            raise CloudEgressBlocked(block_reason, tier=tier) from pick_exc
                        last_error = pick_exc
                        if tier_index < len(tier_chain) - 1:
                            break
                        fallback = await self._try_local_pool_frontier_fallback(
                            stream_request, from_tier=tier, exc=pick_exc
                        )
                        if fallback is None:
                            raise
                        fallback = fold_refusal_for_anthropic(fallback)
                        latency_ms = int((time.perf_counter() - stream_started) * 1000)
                        self.metrics.record("L6", cache_hit=False, latency_ms=latency_ms)
                        reported_geo = fallback.daari_meta.usage_inference_geo
                        if self.usage_ledger is not None:
                            self._settle_stream_inference_geo(request, fallback)
                            self.usage_ledger.record(
                                tier="L6",
                                cache_hit=False,
                                prompt_chars=prompt_chars,
                                completion_chars=len(fallback.content or ""),
                                client_id=request.meta.client_id,
                                user_id=request.meta.user,
                            )
                        outcome.note("L6")
                        fallback = await self._apply_stream_output_policy(fallback, request)
                        for event in terminal_events(
                            fallback.content,
                            "L6",
                            finish_reason=fallback.finish_reason,
                            reasoning_encrypted=getattr(
                                fallback, "reasoning_encrypted", None
                            ),
                            anthropic_content=getattr(fallback, "anthropic_content", None),
                            stop_details=getattr(fallback, "stop_details", None),
                            served=fallback,
                        ):
                            yield event
                        return
                    tried_hosts.add(stream_slot.id)
                    stream_executor = self.local_pool.bind_executor(stream_slot, stream_executor)
                    self.local_pool.acquire(stream_slot)
                    add_step(
                        "backend_pick",
                        tier=tier,
                        backend_id=stream_slot.id,
                        strategy=self.local_pool.strategy,
                        stream=True,
                    )
                model_name = stream_executor.default_model
                stream_request.model = model_name
                meta = {
                    "tier": tier,
                    "executor": "ollama",
                    "provider_id": f"ollama:{tier.lower()}",
                    "model": model_name,
                    "stream": True,
                }
                if agent_flow:
                    meta["agent_turn"] = True

                def message_start_event(prompt_tokens: int) -> str:
                    return sse(
                        "message_start",
                        {
                            "type": "message_start",
                            "message": {
                                "id": message_id,
                                "type": "message",
                                "role": "assistant",
                                "model": model_name,
                                "content": [],
                                "stop_reason": None,
                                "stop_sequence": None,
                                "usage": {
                                    "input_tokens": prompt_tokens,
                                    "output_tokens": 0,
                                },
                            },
                            "daari_meta": meta,
                        },
                    )

                message_start = message_start_event(input_tokens)

                def text_block_start(index: int) -> str:
                    return sse(
                        "content_block_start",
                        {
                            "type": "content_block_start",
                            "index": index,
                            "content_block": {"type": "text", "text": ""},
                            "daari_meta": meta,
                        },
                    )

                def block_stop(index: int) -> str:
                    return sse(
                        "content_block_stop",
                        {
                            "type": "content_block_stop",
                            "index": index,
                            "daari_meta": meta,
                        },
                    )

                pending = []
                any_output = False
                text_block_open = False
                thinking_block_open = False
                block_index = 0
                tool_use_sent = False
                tier_tool_deltas: list[dict[str, Any]] = []
                completion_chars = 0
                tier_text_parts = []
                tier_thinking_parts: list[str] = []
                refusal_seen = False
                reported_usage = None
                reported_cached = None
                stream_finish_reason = "stop"
                saw_terminal = False
                pre_token_failover = False
                attempt_failed = False
                try:
                    from daari.gateway.anthropic import hoist_system_messages
                    from daari.router.deadline import guard_upstream
                    from daari.router.stream_terminal import (
                        StreamTerminalError,
                        is_abort_finish_reason,
                        normalize_stream_finish_reason,
                        stream_ended_without_terminal,
                    )

                    guard_upstream(tier)
                    # Local llama templates need leading system turns (#94/#1154).
                    ollama_request = self._maybe_scrub_cloud(
                        stream_request.model_copy(
                            update={
                                "messages": hoist_system_messages(list(stream_request.messages))
                            }
                        ),
                        model_name,
                    )
                    async for event in stream_executor.stream(ollama_request):
                        if event.get("prompt_eval_count") is not None:
                            # Last report wins: cumulative-usage providers would
                            # otherwise be summed into a many-fold overcount (#320).
                            reported_usage = (
                                int(event.get("prompt_eval_count") or 0),
                                int(event.get("eval_count") or 0),
                            )
                        if event.get("prompt_eval_cached_count") is not None:
                            reported_cached = int(event.get("prompt_eval_cached_count") or 0)
                        message = event.get("message", {})
                        delta = message.get("content", "")
                        thinking_delta = message.get("thinking") or ""
                        raw_tool_calls = message.get("tool_calls")
                        refusal_delta = message.get("refusal")
                        if isinstance(refusal_delta, str) and refusal_delta:
                            refusal_seen = True
                            delta = (delta or "") + refusal_delta
                        if thinking_delta:
                            if not any_output:
                                pending.append(message_start)
                                any_output = True
                            if not thinking_block_open:
                                pending.append(
                                    sse(
                                        "content_block_start",
                                        {
                                            "type": "content_block_start",
                                            "index": block_index,
                                            "content_block": {
                                                "type": "thinking",
                                                "thinking": "",
                                            },
                                            "daari_meta": meta,
                                        },
                                    )
                                )
                                thinking_block_open = True
                            tier_thinking_parts.append(thinking_delta)
                            pending.append(
                                sse(
                                    "content_block_delta",
                                    {
                                        "type": "content_block_delta",
                                        "index": block_index,
                                        "delta": {
                                            "type": "thinking_delta",
                                            "thinking": thinking_delta,
                                        },
                                        "daari_meta": meta,
                                    },
                                )
                            )
                        if raw_tool_calls and agent_flow:
                            if not any_output:
                                pending.append(message_start)
                                any_output = True
                            if thinking_block_open:
                                pending.append(block_stop(block_index))
                                thinking_block_open = False
                                block_index += 1
                            if text_block_open:
                                pending.append(block_stop(block_index))
                                text_block_open = False
                                block_index += 1
                            for call in _openai_tool_call_deltas(raw_tool_calls):
                                tier_tool_deltas.append(call)
                                pending.append(
                                    sse(
                                        "content_block_start",
                                        {
                                            "type": "content_block_start",
                                            "index": block_index,
                                            "content_block": {
                                                "type": "tool_use",
                                                "id": call["id"],
                                                "name": call["function"]["name"],
                                                "input": {},
                                            },
                                            "daari_meta": meta,
                                        },
                                    )
                                )
                                pending.append(
                                    sse(
                                        "content_block_delta",
                                        {
                                            "type": "content_block_delta",
                                            "index": block_index,
                                            "delta": {
                                                "type": "input_json_delta",
                                                "partial_json": call["function"]["arguments"],
                                            },
                                            "daari_meta": meta,
                                        },
                                    )
                                )
                                pending.append(block_stop(block_index))
                                block_index += 1
                            tool_use_sent = True
                        elif not delta and raw_tool_calls:
                            # Plain chat: model ignored the no-tools hint; degrade to text.
                            delta = json.dumps(raw_tool_calls)
                        if delta:
                            if not any_output:
                                pending.append(message_start)
                                any_output = True
                            if thinking_block_open:
                                pending.append(block_stop(block_index))
                                thinking_block_open = False
                                block_index += 1
                            if not text_block_open:
                                pending.append(text_block_start(block_index))
                                text_block_open = True
                            completion_chars += len(delta)
                            tier_text_parts.append(delta)
                            pending.append(
                                sse(
                                    "content_block_delta",
                                    {
                                        "type": "content_block_delta",
                                        "index": block_index,
                                        "delta": {"type": "text_delta", "text": delta},
                                        "daari_meta": meta,
                                    },
                                )
                            )
                        raw_done = event.get("done_reason") or event.get("finish_reason")
                        if isinstance(raw_done, str) and raw_done.strip():
                            if is_abort_finish_reason(raw_done):
                                raise StreamTerminalError(
                                    "abort",
                                    detail="upstream finish_reason=abort",
                                )
                            normalized = normalize_stream_finish_reason(raw_done)
                            if normalized:
                                stream_finish_reason = normalized
                            else:
                                stream_finish_reason = "stop"
                        if event.get("done"):
                            # Ollama done_reason / OpenAI finish_reason → honest stop (#2232).
                            saw_terminal = True
                            break
                    if stream_ended_without_terminal(
                        had_output=any_output or tool_use_sent,
                        saw_terminal=saw_terminal,
                    ):
                        raise StreamTerminalError(
                            "missing_finish_reason",
                            detail="stream ended without terminal finish_reason",
                        )
                except Exception as exc:
                    from daari.router.deadline import reraise_deadline

                    reraise_deadline(exc)
                    last_error = exc
                    attempt_failed = True
                    self._record_stream_host_failure(stream_slot)
                    log_gateway_event(
                        "anthropic_stream_attempt_failed",
                        {
                            "tier": tier,
                            "ollama_model": model_name,
                            # Timeouts stringify to "" (issue #101); the type name
                            # keeps the cause diagnosable.
                            "error_type": type(exc).__name__,
                            "error": str(exc)[:300],
                        },
                    )
                    more_hosts = False
                    if not any_output and self.local_pool is not None and stream_slot is not None:
                        more_hosts = any(
                            slot.id not in tried_hosts
                            for slot in self.local_pool._eligible(
                                tier, warm_models=self._warm_models
                            )
                        )
                    if more_hosts:
                        add_step(
                            "backend_fail",
                            backend_id=stream_slot.id,
                            error_type=type(exc).__name__,
                            breaker=stream_slot.breaker.state,
                            stream=True,
                        )
                        add_step(
                            "host_failover",
                            tier=tier,
                            from_backend=stream_slot.id,
                            reason="pre_first_token",
                        )
                        pre_token_failover = True
                    elif tier_index < len(tier_chain) - 1:
                        pass
                    elif any_output:
                        partial = "".join(tier_text_parts)
                        if not tool_use_sent:
                            guarded_text = await self._scan_stream_text(
                                partial, request, tier=tier, model=model_name
                            )
                            if guarded_text != partial:
                                pending = [
                                    message_start,
                                    text_block_start(0),
                                    sse(
                                        "content_block_delta",
                                        {
                                            "type": "content_block_delta",
                                            "index": 0,
                                            "delta": {"type": "text_delta", "text": guarded_text},
                                            "daari_meta": meta,
                                        },
                                    ),
                                ]
                                block_index = 0
                                thinking_block_open = False
                                text_block_open = True
                        for event in pending:
                            yield event
                        if thinking_block_open:
                            yield block_stop(block_index)
                            thinking_block_open = False
                            block_index += 1
                        if text_block_open:
                            yield block_stop(block_index)
                        log_gateway_event(
                            "stream_incomplete",
                            {
                                "tier": tier,
                                "ollama_model": model_name,
                                "error": str(exc)[:300],
                                "partial_chars": completion_chars,
                            },
                        )
                        from daari.gateway.client_errors import (
                            is_upstream_overload,
                            routing_failure_detail,
                        )

                        if is_upstream_overload(exc):
                            yield _anthropic_stream_error_frame(
                                error_type="overloaded_error",
                                message=routing_failure_detail(exc),
                            )
                        else:
                            yield _anthropic_stream_error_frame(
                                error_type="stream_incomplete",
                                message=str(exc)[:300],
                            )
                        yield sse("message_stop", {"type": "message_stop"})
                        return
                    else:
                        raise
                finally:
                    if stream_slot is not None and self.local_pool is not None:
                        self.local_pool.release(stream_slot)

                if pre_token_failover:
                    continue
                if attempt_failed:
                    break
                if stream_slot is not None:
                    stream_slot.breaker.record_success()
                    stream_slot.requests += 1
                last_error = None
                host_ok = True

            if not host_ok:
                continue

            if not any_output and tier_index < len(tier_chain) - 1:
                log_gateway_event(
                    "anthropic_stream_empty_retry",
                    {
                        "tier": tier,
                        "ollama_model": model_name,
                        "prompt_chars": prompt_chars,
                        "num_ctx": estimate_num_ctx(prompt_chars),
                        "agent_flow": agent_flow,
                    },
                )
                continue

            streamed_text = "".join(tier_text_parts)
            streamed_thinking = "".join(tier_thinking_parts).strip() or None
            from daari.gateway.ollama_compat import _merge_openai_tool_deltas

            streamed_tool_calls = (
                _merge_openai_tool_deltas(tier_tool_deltas) if tier_tool_deltas else None
            )
            local_finish = "tool_calls" if tool_use_sent else stream_finish_reason
            if refusal_seen:
                local_finish = "refusal"
            served = InternalResponse(
                content=streamed_text,
                model=model_name,
                finish_reason=local_finish,
                tool_calls=streamed_tool_calls,
                reasoning_content=streamed_thinking,
                daari_meta=DaariMeta(
                    tier=tier,
                    cache_hit=False,
                    executor="ollama",
                    provider_id=f"ollama:{tier.lower()}",
                    model=model_name,
                    input_tokens=reported_usage[0] if reported_usage else None,
                    output_tokens=reported_usage[1] if reported_usage else None,
                    usage_estimated=reported_usage is None,
                    cached_tokens=reported_cached,
                    backend_id=stream_slot.id if stream_slot is not None else None,
                ),
            )

            anthropic_settled = False

            def record_served(
                response: InternalResponse,
                latency_ms: int,
                *,
                usage_estimated: bool = False,
            ) -> None:
                # Exactly one ledger row per streamed message, mirroring
                # stream_openai_chunks (#320).
                nonlocal anthropic_settled
                served_tier = response.daari_meta.tier or tier
                self.metrics.record(served_tier, cache_hit=False, latency_ms=latency_ms)
                anthropic_settled = True
                if self.usage_ledger is None:
                    return
                tokens_in, tokens_out, _ = response_token_usage(response, prompt_chars)
                self._settle_stream_inference_geo(request, response, (tokens_in, tokens_out))
                self.usage_ledger.record(
                    tier=served_tier,
                    cache_hit=False,
                    prompt_chars=prompt_chars,
                    completion_chars=len(response.content or ""),
                    client_id=request.meta.client_id,
                    user_id=request.meta.user,
                    model=response.daari_meta.model or response.model,
                    provider=response.daari_meta.provider_id,
                    input_tokens=tokens_in,
                    output_tokens=tokens_out,
                    usage_estimated=usage_estimated,
                )

            def write_l0_cache(response: InternalResponse, latency_ms: int) -> None:
                # Exact L0 write-back so a repeat Anthropic stream hits (#600).
                if _skip_prompt_cache_put(request):
                    return
                if not cacheable or tool_use_sent:
                    return
                if not (response.content or "").strip() or tier not in {"L3", "L4", "L5"}:
                    return
                if not _cacheable_turn(response):
                    return
                streamed_response = response.model_copy(deep=True)
                streamed_response.daari_meta.latency_ms = latency_ms
                try:
                    self.cache.put(request, streamed_response)
                except Exception:
                    pass

            # Events are buffered until the tier completes, so the confidence
            # ladder, org pool, and L6 can run before the client sees anything,
            # and output guardrails can rewrite the text (#154, #155, #375).
            if self._output_guardrails_active(request) and tool_use_sent:
                served = await self._apply_output_policy_async(served, request=request)
                outcome.note(served.daari_meta.tier or tier)
                self._finish_session_pin(request, served)
                yield message_start
                block_index = 0
                if served.reasoning_content:
                    yield sse(
                        "content_block_start",
                        {
                            "type": "content_block_start",
                            "index": block_index,
                            "content_block": {"type": "thinking", "thinking": ""},
                            "daari_meta": meta,
                        },
                    )
                    yield sse(
                        "content_block_delta",
                        {
                            "type": "content_block_delta",
                            "index": block_index,
                            "delta": {
                                "type": "thinking_delta",
                                "thinking": served.reasoning_content,
                            },
                            "daari_meta": meta,
                        },
                    )
                    yield block_stop(block_index)
                    block_index += 1
                if served.content:
                    yield text_block_start(block_index)
                    yield sse(
                        "content_block_delta",
                        {
                            "type": "content_block_delta",
                            "index": block_index,
                            "delta": {"type": "text_delta", "text": served.content},
                            "daari_meta": meta,
                        },
                    )
                    yield block_stop(block_index)
                    block_index += 1
                if served.tool_calls:
                    for call in _openai_tool_call_deltas(served.tool_calls):
                        arguments = call["function"]["arguments"]
                        try:
                            parsed = json.loads(arguments) if isinstance(arguments, str) else arguments
                        except (TypeError, ValueError, json.JSONDecodeError):
                            parsed = {}
                        yield sse(
                            "content_block_start",
                            {
                                "type": "content_block_start",
                                "index": block_index,
                                "content_block": {
                                    "type": "tool_use",
                                    "id": call["id"],
                                    "name": call["function"]["name"],
                                    "input": {},
                                },
                                "daari_meta": meta,
                            },
                        )
                        yield sse(
                            "content_block_delta",
                            {
                                "type": "content_block_delta",
                                "index": block_index,
                                "delta": {
                                    "type": "input_json_delta",
                                    "partial_json": (
                                        arguments
                                        if isinstance(arguments, str)
                                        else json.dumps(parsed if parsed is not None else {})
                                    ),
                                },
                                "daari_meta": meta,
                            },
                        )
                        yield block_stop(block_index)
                        block_index += 1
                from daari.router.anthropic_messages import finish_reason_to_anthropic_stop

                yield sse(
                    "message_delta",
                    {
                        "type": "message_delta",
                        "delta": {
                            "stop_reason": finish_reason_to_anthropic_stop(
                                "tool_calls" if served.tool_calls else served.finish_reason
                            ),
                            "stop_sequence": None,
                        },
                        "usage": self._anthropic_stream_usage(
                            served.daari_meta.tier or tier,
                            prompt_tokens=input_tokens,
                            output_tokens=max(0, len(served.content or "") // 4),
                            served=served,
                            session_id=getattr(request.meta, "session_id", None),
                        ),
                    },
                )
                yield sse("message_stop", {"type": "message_stop"})
                latency_ms = int((time.perf_counter() - stream_started) * 1000)
                record_served(served, latency_ms)
                return
            if not tool_use_sent and streamed_text.strip():
                try:
                    escalated = (
                        served
                        if refusal_seen
                        else await self._maybe_escalate(
                            stream_request,
                            served,
                            stream_started,
                            profile=profile,
                            local_ladder=False,
                        )
                    )
                    escalated = fold_refusal_for_anthropic(escalated)
                except Exception:
                    escalated = served
                compacted = has_compaction_block(getattr(escalated, "anthropic_content", None))
                if escalated.daari_meta.tier != tier and (
                    escalated.content.strip() or escalated.tool_calls or compacted
                ):
                    log_gateway_event(
                        "anthropic_stream_escalated",
                        {"from": tier, "to": escalated.daari_meta.tier},
                    )
                    served = escalated
                    reported_geo = getattr(served.daari_meta, "usage_inference_geo", None)
                    message_id = client_anthropic_message_id(
                        served, request, minted=message_id
                    )
                    if served_anthropic_l6(served) and outcome.dropped_params:
                        outcome.dropped_params = [
                            name
                            for name in outcome.dropped_params
                            if name != "diagnostics"
                        ]
                    if reported_geo or served_anthropic_l6(served):
                        message_start = message_start_event(input_tokens)
                    if compacted:
                        outcome.note(served.daari_meta.tier)
                        self._finish_session_pin(request, served)
                        served = await self._apply_output_policy_async(served, request=request)
                        for event in terminal_events(
                            served.content,
                            served.daari_meta.tier or tier,
                            finish_reason=served.finish_reason,
                            anthropic_content=served.anthropic_content,
                            stop_details=getattr(served, "stop_details", None),
                            served=served,
                        ):
                            yield event
                        latency_ms = int((time.perf_counter() - stream_started) * 1000)
                        record_served(served, latency_ms)
                        return
                    if served.tool_calls:
                        # L6 returned tools — emit Anthropic tool_use blocks (#934).
                        served = await self._apply_output_policy_async(served, request=request)
                        meta = served.daari_meta.model_dump()
                        if not served.tool_calls:
                            for event in terminal_events(
                                served.content,
                                served.daari_meta.tier or tier,
                                finish_reason=served.finish_reason,
                                served=served,
                            ):
                                yield event
                            latency_ms = int((time.perf_counter() - stream_started) * 1000)
                            record_served(served, latency_ms)
                            return
                        yield message_start
                        block_offset = 0
                        enc = getattr(served, "reasoning_encrypted", None)
                        if isinstance(enc, str) and enc.strip():
                            from daari.router.openai_encrypted_reasoning import (
                                pack_encrypted_reasoning_block,
                            )

                            yield sse(
                                "content_block_start",
                                {
                                    "type": "content_block_start",
                                    "index": 0,
                                    "content_block": pack_encrypted_reasoning_block(enc.strip()),
                                    "daari_meta": meta,
                                },
                            )
                            yield block_stop(0)
                            block_offset = 1
                        for index, call in enumerate(_openai_tool_call_deltas(served.tool_calls)):
                            yield sse(
                                "content_block_start",
                                {
                                    "type": "content_block_start",
                                    "index": index + block_offset,
                                    "content_block": {
                                        "type": "tool_use",
                                        "id": call["id"],
                                        "name": call["function"]["name"],
                                        "input": {},
                                    },
                                    "daari_meta": meta,
                                },
                            )
                            yield sse(
                                "content_block_delta",
                                {
                                    "type": "content_block_delta",
                                    "index": index + block_offset,
                                    "delta": {
                                        "type": "input_json_delta",
                                        "partial_json": call["function"]["arguments"],
                                    },
                                    "daari_meta": meta,
                                },
                            )
                            yield block_stop(index + block_offset)
                        from daari.router.anthropic_messages import (
                            finish_reason_to_anthropic_stop,
                        )

                        yield sse(
                            "message_delta",
                            {
                                "type": "message_delta",
                                "delta": {
                                    "stop_reason": finish_reason_to_anthropic_stop(
                                        served.finish_reason or "tool_calls"
                                    ),
                                    "stop_sequence": None,
                                    **(
                                        {"stop_details": served.stop_details}
                                        if isinstance(getattr(served, "stop_details", None), dict)
                                        else {}
                                    ),
                                },
                                "usage": self._anthropic_stream_usage(
                                    served.daari_meta.tier or tier,
                                    prompt_tokens=input_tokens,
                                    output_tokens=0,
                                    served=served,
                                    session_id=getattr(request.meta, "session_id", None),
                                ),
                            },
                        )
                        yield sse("message_stop", {"type": "message_stop", "daari_meta": meta})
                        latency_ms = int((time.perf_counter() - stream_started) * 1000)
                        record_served(served, latency_ms)
                        return
                scanner = self._incremental_output_scanner(request)
                structured = bool(
                    getattr(served, "anthropic_content", None)
                    or getattr(served, "incomplete_content", None)
                )
                if scanner is not None and served.content == streamed_text and not structured:
                    # Replay local deltas through the holdback scanner.
                    out_events: list[str] = [message_start, text_block_start(0)]
                    for part in tier_text_parts:
                        release = scanner.push(part)
                        if release.text:
                            out_events.append(
                                sse(
                                    "content_block_delta",
                                    {
                                        "type": "content_block_delta",
                                        "index": 0,
                                        "delta": {"type": "text_delta", "text": release.text},
                                        "daari_meta": meta,
                                    },
                                )
                            )
                        if release.blocked:
                            break
                    if not scanner.blocked:
                        flush = scanner.flush()
                        if flush.text:
                            out_events.append(
                                sse(
                                    "content_block_delta",
                                    {
                                        "type": "content_block_delta",
                                        "index": 0,
                                        "delta": {"type": "text_delta", "text": flush.text},
                                        "daari_meta": meta,
                                    },
                                )
                            )
                    self._record_stream_guardrail(scanner)
                    served = served.model_copy(update={"content": scanner.scanned_text})
                    outcome.note(served.daari_meta.tier or tier)
                    self._finish_session_pin(request, served)
                    from daari.router.anthropic_messages import (
                        finish_reason_to_anthropic_stop,
                    )

                    for event in out_events:
                        yield event
                    yield block_stop(0)
                    yield sse(
                        "message_delta",
                        {
                            "type": "message_delta",
                            "delta": {
                                "stop_reason": finish_reason_to_anthropic_stop(
                                    served.finish_reason
                                ),
                                "stop_sequence": None,
                                **(
                                    {"stop_details": served.stop_details}
                                    if isinstance(getattr(served, "stop_details", None), dict)
                                    else {}
                                ),
                            },
                            "usage": self._anthropic_stream_usage(
                                served.daari_meta.tier or tier,
                                prompt_tokens=input_tokens,
                                output_tokens=max(0, len(served.content) // 4),
                                served=served,
                                session_id=getattr(request.meta, "session_id", None),
                            ),
                        },
                    )
                    yield sse("message_stop", {"type": "message_stop"})
                    latency_ms = int((time.perf_counter() - stream_started) * 1000)
                    record_served(served, latency_ms)
                    write_l0_cache(served, latency_ms)
                    log_gateway_event(
                        "anthropic_stream_done",
                        {
                            "tier": served.daari_meta.tier or tier,
                            "ollama_model": served.daari_meta.model or model_name,
                            "latency_ms": latency_ms,
                            "completion_chars": len(served.content),
                            "rewritten": served.content != streamed_text,
                            "agent_flow": agent_flow,
                            "incremental": True,
                        },
                    )
                    return
                structured = bool(
                    getattr(served, "anthropic_content", None)
                    or getattr(served, "incomplete_content", None)
                )
                if scanner is not None and not structured:
                    scanner.push(served.content)
                    if not scanner.blocked:
                        scanner.flush()
                    self._record_stream_guardrail(scanner)
                    served = served.model_copy(update={"content": scanner.scanned_text})
                else:
                    served = await self._apply_output_policy_async(served, request=request)

            if (
                self._output_guardrails_active(request)
                and streamed_thinking
                and not tool_use_sent
            ):
                served = await self._apply_output_policy_async(served, request=request)
                outcome.note(served.daari_meta.tier or tier)
                self._finish_session_pin(request, served)
                for event in terminal_events(
                    served.content,
                    served.daari_meta.tier or tier,
                    finish_reason=served.finish_reason,
                    reasoning_encrypted=getattr(served, "reasoning_encrypted", None),
                    anthropic_content=getattr(served, "anthropic_content", None)
                    or (
                        [
                            {
                                "type": "thinking",
                                "thinking": served.reasoning_content,
                            },
                            {"type": "text", "text": served.content or ""},
                        ]
                        if served.reasoning_content
                        else None
                    ),
                    stop_details=getattr(served, "stop_details", None),
                    served=served,
                ):
                    yield event
                latency_ms = int((time.perf_counter() - stream_started) * 1000)
                record_served(served, latency_ms)
                write_l0_cache(served, latency_ms)
                return
            if served.content != streamed_text and not tool_use_sent:
                outcome.note(served.daari_meta.tier or tier)
                self._finish_session_pin(request, served)
                for event in terminal_events(
                    served.content,
                    served.daari_meta.tier or tier,
                    finish_reason=served.finish_reason,
                    reasoning_encrypted=getattr(served, "reasoning_encrypted", None),
                    anthropic_content=getattr(served, "anthropic_content", None),
                    stop_details=getattr(served, "stop_details", None),
                    served=served,
                ):
                    yield event
                latency_ms = int((time.perf_counter() - stream_started) * 1000)
                record_served(served, latency_ms)
                write_l0_cache(served, latency_ms)
                log_gateway_event(
                    "anthropic_stream_done",
                    {
                        "tier": served.daari_meta.tier or tier,
                        "ollama_model": served.daari_meta.model or model_name,
                        "latency_ms": latency_ms,
                        "completion_chars": len(served.content),
                        "rewritten": True,
                        "agent_flow": agent_flow,
                    },
                )
                return

            if not any_output:
                pending.append(message_start)
                pending.append(text_block_start(block_index))
                text_block_open = True
            outcome.note(tier)
            self._finish_session_pin(
                request,
                InternalResponse(
                    content=streamed_text,
                    model=model_name,
                    daari_meta=DaariMeta(tier=tier, executor="ollama", model=model_name),
                ),
            )
            if reported_usage is not None and pending and pending[0] == message_start:
                # Events were buffered, so the real prompt count is known
                # before message_start reaches the client.
                pending[0] = message_start_event(reported_usage[0])
            output_tokens = (
                reported_usage[1] if reported_usage is not None else max(0, completion_chars // 4)
            )
            try:
                for chunk in pending:
                    yield chunk
                if thinking_block_open:
                    yield block_stop(block_index)
                    thinking_block_open = False
                    block_index += 1
                if text_block_open:
                    yield block_stop(block_index)
                from daari.router.anthropic_messages import finish_reason_to_anthropic_stop

                stream_stop = finish_reason_to_anthropic_stop(
                    "tool_calls"
                    if tool_use_sent and (served.finish_reason or "stop") == "stop"
                    else served.finish_reason
                )
                yield sse(
                    "message_delta",
                    {
                        "type": "message_delta",
                        "delta": {
                            "stop_reason": stream_stop,
                            "stop_sequence": None,
                            **(
                                {"stop_details": served.stop_details}
                                if isinstance(getattr(served, "stop_details", None), dict)
                                else {}
                            ),
                        },
                        # Cumulative per the Anthropic contract: the single delta
                        # carries the final total.
                        "usage": self._anthropic_stream_usage(
                            served.daari_meta.tier or tier,
                            prompt_tokens=(
                                reported_usage[0] if reported_usage is not None else input_tokens
                            ),
                            output_tokens=output_tokens,
                            served=served,
                            session_id=getattr(request.meta, "session_id", None),
                        ),
                        "daari_meta": meta,
                    },
                )
                yield sse("message_stop", {"type": "message_stop", "daari_meta": meta})
            except (asyncio.CancelledError, GeneratorExit):
                if not anthropic_settled and (served.content or tier_text_parts):
                    self._settle_abandoned_stream(
                        request,
                        tier=served.daari_meta.tier or tier,
                        prompt_chars=prompt_chars,
                        completion_text=served.content or "".join(tier_text_parts),
                        started=stream_started,
                        fallback_model=served.daari_meta.model or model_name,
                        provider_id=served.daari_meta.provider_id,
                    )
                raise
            latency_ms = int((time.perf_counter() - stream_started) * 1000)
            record_served(served, latency_ms)
            write_l0_cache(served, latency_ms)
            # Mirror chat_completions_stream_done (issue #101) so the final
            # outcome of a fallback chain is visible in cursor-requests.log.
            log_gateway_event(
                "anthropic_stream_done",
                {
                    "tier": tier,
                    "ollama_model": model_name,
                    "latency_ms": latency_ms,
                    "completion_chars": completion_chars,
                    "tool_use": tool_use_sent,
                    "agent_flow": agent_flow,
                    "empty": not any_output,
                },
            )
            return

        if last_error is not None:
            raise last_error

    def _resolve_ccs_hit(
        self, dev_match: DevCommandMatch | None, request: InternalRequest
    ) -> InternalResponse | None:
        if self.command_context is None or request.meta.skip_cache_read:
            return None

        if dev_match is None:
            return None

        known_commands = ["git status", "git diff", "pytest", "eslint ."]
        if dev_match.action == "ccs_read":
            for command in known_commands:
                try:
                    entry = self.command_context.get(
                        repo_root=os.getcwd(), cwd=os.getcwd(), command=command
                    )
                except Exception:
                    return None
                if entry is not None:
                    return InternalResponse(
                        content=entry.output or "(cached command had no output)",
                        model=request.model,
                        daari_meta=DaariMeta(
                            tier="CCS",
                            cache_hit=True,
                            executor="cache",
                            provider_id="ccs",
                            task_type="tool",
                            tool=entry.command,
                            rule_id=dev_match.rule_id,
                        ),
                    )
            return None

        if (
            dev_match.action == "execute"
            and dev_match.command
            and not (dev_match.needs_rerun or request.meta.rerun_command)
        ):
            try:
                entry = self.command_context.get(
                    repo_root=os.getcwd(),
                    cwd=os.getcwd(),
                    command=dev_match.command,
                )
            except Exception:
                return None
            if entry is None:
                return None
            return InternalResponse(
                content=entry.output or "(cached command had no output)",
                model=request.model,
                daari_meta=DaariMeta(
                    tier="CCS",
                    cache_hit=True,
                    executor="cache",
                    provider_id="ccs",
                    task_type="tool",
                    tool=entry.command,
                    rule_id=dev_match.rule_id,
                ),
            )
        return None

    def _optimize_context(self, request: InternalRequest) -> InternalRequest:
        if not self.context_optimizer_enabled:
            return request
        if request.tools or request.has_tool_calls_in_history:
            return request
        optimized, chars_before, chars_after = optimize_messages(
            request.messages,
            max_history_messages=self.context_max_history,
            squeeze_whitespace=self.context_squeeze_whitespace,
        )
        if chars_after >= chars_before and len(optimized) == len(request.messages):
            return request
        trimmed = request.model_copy(deep=True)
        trimmed.messages = optimized
        add_step("context_optimized", chars_before=chars_before, chars_after=chars_after)
        return trimmed

    _COMPACTION_PROMPT = (
        "Summarize the following conversation history in at most 150 words. "
        "Preserve decisions, facts, names, and code identifiers. Output only "
        "the summary.\n\n{history}"
    )
    _COMPACTION_CACHE_MAX = 64

    async def _compact_context(self, request: InternalRequest) -> InternalRequest:
        """Trust PRD T2b: summarize over-limit history instead of dropping it."""
        if not self.context_compact or request.tools or request.has_tool_calls_in_history:
            return request
        non_system = [(i, m) for i, m in enumerate(request.messages) if m.role != "system"]
        if len(non_system) <= self.context_max_history:
            return request

        old = non_system[: -self.context_max_history]
        old_indices = {index for index, _ in old}
        history_text = "\n".join(
            f"{message.role}: {message.content}" for _, message in old if message.content
        )
        if not history_text.strip():
            return request

        import hashlib as _hashlib

        prefix_key = _hashlib.sha256(history_text.encode("utf-8")).hexdigest()
        summary = self._compaction_cache.get(prefix_key)
        if summary is None:
            try:
                summary_request = InternalRequest(
                    messages=[
                        Message(
                            role="user",
                            content=self._COMPACTION_PROMPT.format(history=history_text),
                        )
                    ],
                    model=self.ollama_l3.default_model,
                    temperature=0.0,
                )
                summary_response = await self.ollama_l3.execute(summary_request)
                summary = summary_response.content.strip()
            except Exception:
                return request
            if not summary:
                return request
            self._compaction_cache[prefix_key] = summary
            while len(self._compaction_cache) > self._COMPACTION_CACHE_MAX:
                self._compaction_cache.pop(next(iter(self._compaction_cache)))

        chars_before = sum(len(m.content or "") for m in request.messages)
        compacted = request.model_copy(deep=True)
        kept: list[Message] = []
        summary_inserted = False
        for index, message in enumerate(compacted.messages):
            if index in old_indices:
                if not summary_inserted:
                    kept.append(
                        Message(
                            role="system",
                            content=f"[Earlier conversation summary] {summary}",
                        )
                    )
                    summary_inserted = True
                continue
            kept.append(message)
        compacted.messages = kept
        chars_after = sum(len(m.content or "") for m in kept)
        add_step(
            "context_compacted",
            turns_summarized=len(old),
            chars_before=chars_before,
            chars_after=chars_after,
        )
        return compacted

    async def _failover_context_length(
        self, request: InternalRequest, exc: BaseException
    ) -> InternalResponse:
        for tier in ("L4", "L5"):
            try:
                response = await self._run_model_tier(tier, request)
            except Exception as hop_exc:
                from daari.router.deadline import reraise_deadline

                reraise_deadline(hop_exc)
                continue
            add_step(
                "context_length_failover",
                from_tier="L3",
                to_tier=tier,
                reason="context_too_long",
                error=str(exc)[:120],
            )
            response.daari_meta.escalated_from = "L3"
            response.daari_meta.warning = f"context_too_long_fell_back_to_{tier.lower()}"
            return response
        add_step(
            "context_length_failover",
            from_tier="L3",
            to_tier="L3",
            reason="compress",
        )
        response = await self._run_model_tier("L3", request)
        response.daari_meta.escalated_from = "L3"
        response.daari_meta.warning = "context_too_long_compressed"
        return response

    def _cloud_block_reason(self, request: InternalRequest) -> str | None:
        """Why :cloud hops are remote egress for this request, or None (#1736)."""
        if request.meta.no_frontier:
            return "no_frontier"
        cap = self._effective_tier_cap(request)
        if cap in self._TIER_ORDER:
            return f"tier_cap:{cap}"
        if getattr(request.meta, "region_pin", None):
            return "region_pin"
        if getattr(request.meta, "inference_geo", None) == "us":
            return "region_pin"
        return None

    def _note_cloud_skip(
        self, tier: str, model: str, reason: str, backend_id: str | None = None
    ) -> None:
        from daari.gateway.request_log import log_gateway_event

        detail = {"tier": tier, "model": model, "reason": reason}
        if backend_id:
            detail["backend_id"] = backend_id
        add_step("cloud_egress_skipped", **detail)
        log_gateway_event("cloud_egress_skipped", detail)

    def _tier_has_non_cloud_host(self, tier: str) -> bool:
        from daari.pricing import is_ollama_cloud_model

        fallback = self._executor_for_tier(tier).default_model
        if self.local_pool is None:
            return not is_ollama_cloud_model(fallback)
        slots = self.local_pool.slots_for(tier)
        if not slots:
            return not is_ollama_cloud_model(fallback)
        return any(not is_ollama_cloud_model(slot.model or fallback) for slot in slots)

    def _alternate_non_cloud_tier(self, request: InternalRequest, *, skip: set[str]) -> str | None:
        if self._cloud_block_reason(request) is None:
            return None
        for tier in self._TIER_ORDER:
            if tier in skip:
                continue
            if self._tier_has_non_cloud_host(tier):
                return tier
        return None

    def _exclude_cloud_hosts(self, tier: str, request: InternalRequest, tried: set[str]) -> None:
        reason = self._cloud_block_reason(request)
        if not reason:
            return
        fallback = self._executor_for_tier(tier).default_model
        slots = {
            slot.id: (slot.model or fallback)
            for slot in (self.local_pool.slots_for(tier) if self.local_pool is not None else [])
        }
        for slot_id in self._cloud_backend_ids(tier):
            if slot_id in tried:
                continue
            self._note_cloud_skip(tier, slots.get(slot_id, fallback), reason, backend_id=slot_id)
            tried.add(slot_id)

    def _maybe_scrub_cloud(self, request: InternalRequest, model: str) -> InternalRequest:
        from daari.pricing import is_ollama_cloud_model

        if is_ollama_cloud_model(model):
            return self._scrub_for_frontier(request)
        return request

    def _cloud_backend_ids(self, tier: str) -> set[str]:
        from daari.pricing import is_ollama_cloud_model

        if self.local_pool is None:
            return set()
        fallback = self._executor_for_tier(tier).default_model
        return {
            slot.id
            for slot in self.local_pool.slots_for(tier)
            if is_ollama_cloud_model(slot.model or fallback)
        }

    async def _run_model_tier(self, tier: str, request: InternalRequest) -> InternalResponse:
        from daari.gateway.anthropic import hoist_system_messages
        from daari.router.deadline import guard_upstream

        guard_upstream(tier)
        add_step("tier_attempt", tier=tier)
        request = await self._compact_context(request)
        request = self._optimize_context(request)
        request = request.model_copy(
            update={"messages": hoist_system_messages(list(request.messages))}
        )
        from daari.pricing import is_ollama_cloud_model

        executor = self._executor_for_tier(tier)
        req = request.model_copy(deep=True)
        req.model = executor.default_model
        reason = self._cloud_block_reason(request)
        if self.local_pool is not None:
            return await self.local_pool.execute(
                tier,
                req,
                template=executor,
                warm_models=self._warm_models,
                skip_cloud_reason=reason,
                on_cloud_skip=(
                    (
                        lambda slot, model, tier=tier, reason=reason: self._note_cloud_skip(
                            tier, model, reason or "", backend_id=slot.id
                        )
                    )
                    if reason
                    else None
                ),
                scrub=self._scrub_for_frontier if self.frontier_scrub_pii else None,
            )
        if reason and is_ollama_cloud_model(req.model):
            self._note_cloud_skip(tier, req.model, reason)
            from daari.router.local_pool import CloudEgressBlocked

            raise CloudEgressBlocked(reason, tier=tier, model=req.model)
        if is_ollama_cloud_model(req.model):
            req = self._scrub_for_frontier(req)
        provider = self.provider_registry.get(f"ollama:{tier.lower()}")
        if provider is not None:
            provider_request = request.model_copy(deep=True)
            if tier == "L3":
                provider_request.model = self.ollama_l3.default_model
            elif tier == "L4":
                provider_request.model = self.ollama_l4.default_model
            elif tier == "L5":
                provider_request.model = self.ollama_l5.default_model
            response = await provider.execute(provider_request)
            response.daari_meta.tier = tier
            return response
        return await executor.execute(req)

    def _executor_for_tier(self, tier: str) -> OllamaExecutor:
        if tier == "L4":
            return self.ollama_l4
        if tier == "L5":
            return self.ollama_l5
        return self.ollama_l3

    def _tier_is_ollama(self, tier: str) -> bool:
        """False when a local tier is served by MLX or an OpenAI-compat backend."""
        from daari.router.openai_executor import OpenAICompatExecutor

        if isinstance(self._executor_for_tier(tier), (MLXExecutor, OpenAICompatExecutor)):
            return False
        slots = self.local_pool.slots_for(tier) if self.local_pool is not None else []
        return not (slots and all(slot.kind == "openai" for slot in slots))

    def _served_by_ollama(self, response: InternalResponse) -> bool:
        executor = response.daari_meta.executor
        if executor == "ollama":
            return True
        if executor in {"mlx", "openai"}:
            return False
        # Cache hits and other non-model tiers follow the configured backend.
        return self._tier_is_ollama(response.daari_meta.tier or "L3")

    _TIER_ORDER = ("L3", "L4", "L5")

    def _effective_tier_cap(self, request: InternalRequest) -> str | None:
        header_cap = (request.meta.tier_cap or "").upper()
        if header_cap in self._TIER_ORDER:
            return header_cap
        config_cap = (self.max_tier_for_chat or "").upper()
        if config_cap in self._TIER_ORDER:
            return config_cap
        return None

    def _cap_tier(self, tier: str, cap: str | None) -> str:
        if cap is None or tier not in self._TIER_ORDER:
            return tier
        if self._TIER_ORDER.index(tier) > self._TIER_ORDER.index(cap):
            return cap
        return tier

    def _classify_user_turn_source(self, request: InternalRequest) -> str | None:
        """Return 'config', 'ua', or None when profile reuse is disabled."""
        if self.classify_user_turn:
            return "config"
        if self.classify_user_turn_agents:
            from daari.gateway.agent_ua import is_classify_user_turn_agent

            if is_classify_user_turn_agent(
                user_agent=request.meta.user_agent,
                client_id=request.meta.client_id,
            ):
                return "ua"
        return None

    def _resolve_prompt_profile(self, request: InternalRequest) -> tuple[PromptProfile, bool]:
        """Build or reuse a profile. Returns (profile, reused).

        When `classify_user_turn` is on (or the agent UA shortcut applies), a
        tool-result continuation reuses the prior user-turn category/complexity
        (#389, #421). prompt_tokens_est still reflects the full message list so
        context-window escalation sees size.
        """
        source = self._classify_user_turn_source(request)
        if source is None:
            return self._build_prompt_profile(request), False
        from daari.gateway.request_log import log_gateway_event
        from daari.router.session_affinity import (
            conversation_prefix_hash,
            is_tool_continuation,
            session_key,
            user_turn_prefix,
        )

        prefix = conversation_prefix_hash(request.messages)
        key = session_key(request.meta, prefix)
        tokens_est = max(1, sum(len(message.content or "") for message in request.messages) // 4)
        if is_tool_continuation(request.messages):
            pin = self.profile_pins.get(key)
            if pin is not None and pin.prefix_hash == prefix:
                profile = PromptProfile(
                    category=pin.category,
                    complexity=pin.complexity,
                    prompt_tokens_est=tokens_est,
                )
                log_gateway_event(
                    "classify_user_turn",
                    {
                        "reused": True,
                        "category": profile.category,
                        "complexity": profile.complexity,
                        "session": key,
                        "source": source,
                    },
                )
                return profile, True
            # No pin yet: classify from the user-turn prefix only.
            prefix_request = request.model_copy(
                update={"messages": user_turn_prefix(request.messages)}
            )
            base = self._build_prompt_profile(prefix_request)
            profile = PromptProfile(
                category=base.category,
                complexity=base.complexity,
                prompt_tokens_est=tokens_est,
            )
            log_gateway_event(
                "classify_user_turn",
                {
                    "reused": True,
                    "category": profile.category,
                    "complexity": profile.complexity,
                    "session": key,
                    "source": source,
                },
            )
            self.profile_pins.put(
                key,
                category=profile.category,
                complexity=profile.complexity,
                prefix_hash=prefix,
            )
            return profile, True
        return self._build_prompt_profile(request), False

    def _build_prompt_profile(self, request: InternalRequest) -> PromptProfile:
        profile = build_prompt_profile(
            request,
            effort_escalation=self.reasoning_effort_escalation,
            harness_aware=self.harness_aware_profile,
        )
        if profile.stripped_chars:
            from daari.gateway.request_log import log_gateway_event

            log_gateway_event(
                "harness_profile",
                {"stripped_chars": profile.stripped_chars},
            )
        return profile

    def _remember_user_turn_profile(self, request: InternalRequest, profile: PromptProfile) -> None:
        if self._classify_user_turn_source(request) is None:
            return
        from daari.router.session_affinity import conversation_prefix_hash, session_key

        prefix = conversation_prefix_hash(request.messages)
        key = session_key(request.meta, prefix)
        self.profile_pins.put(
            key,
            category=profile.category,
            complexity=profile.complexity,
            prefix_hash=prefix,
        )

    def _session_pin_tier(self, request: InternalRequest) -> str | None:
        """Replay a continuation pin, or None so heuristics run.

        Tier cap, an open circuit, a down pinned model, and a cloud-only
        tier under a local-only fence beat the pin. Confidence and
        context-length failover still run after the pin is used.
        """
        if not self.session_affinity:
            return None
        from daari.gateway.request_log import log_gateway_event
        from daari.router.session_affinity import (
            conversation_prefix_hash,
            is_continuation,
            session_key,
        )

        prefix = conversation_prefix_hash(request.messages)
        key = session_key(request.meta, prefix)
        pin = self.session_pins.get(key, prefix_hash=prefix)
        if pin is None or not is_continuation(request.messages, pin):
            from daari.router.session_affinity import is_tool_continuation

            if is_tool_continuation(request.messages):
                other = self.session_pins.mismatched_pin(key, prefix)
                if other is not None:
                    log_gateway_event(
                        "session_pin_prefix_mismatch",
                        {
                            "session": key,
                            "pin_prefix": other.prefix_hash,
                            "request_prefix": prefix,
                            "pin_tier": other.tier,
                        },
                    )
            return None
        available, reason = self._pinned_tier_available(pin.tier)
        if (
            available
            and self._cloud_block_reason(request)
            and not self._tier_has_non_cloud_host(pin.tier)
        ):
            available, reason = False, "cloud_fenced"
        if not available:
            self._log_session_pin_override(request, pin.tier, None, reason or "unavailable")
            return None
        cap = self._effective_tier_cap(request)
        capped = self._cap_tier(pin.tier, cap)
        if capped != pin.tier:
            self._log_session_pin_override(request, pin.tier, capped, "tier_cap")
            request.meta.session_pinned_tier = capped
            return capped
        request.meta.session_pinned_tier = pin.tier
        log_gateway_event(
            "session_pin",
            {
                "tier": pin.tier,
                "model": pin.model,
                "session": key,
            },
        )
        return pin.tier

    def _pinned_tier_available(self, tier: str) -> tuple[bool, str | None]:
        if tier == "L6":
            if self.frontier is None:
                return False, "unavailable"
            return True, None
        pool = self.local_pool
        if pool is None or not pool.slots_for(tier):
            return True, None
        slots = pool.slots_for(tier)
        if slots and all(not slot.breaker.allow() for slot in slots):
            return False, "circuit_open"
        if not pool._eligible(tier, warm_models=self._warm_models):
            return False, "unavailable"
        return True, None

    def _log_session_pin_override(
        self,
        request: InternalRequest,
        pinned: str,
        served: str | None,
        reason: str,
    ) -> None:
        from daari.gateway.request_log import log_gateway_event

        log_gateway_event(
            "session_pin_override",
            {
                "from": pinned,
                "to": served,
                "reason": reason,
                "session": getattr(request.meta, "session_id", None)
                or getattr(request.meta, "user", None),
            },
        )

    def _finish_session_pin(self, request: InternalRequest, response: InternalResponse) -> None:
        if not self.session_affinity:
            return
        served = response.daari_meta.tier
        pinned = request.meta.session_pinned_tier
        if pinned and served != pinned:
            warning = response.daari_meta.warning or ""
            if "context_too_long" in warning:
                reason = "context_length"
            elif response.daari_meta.escalated_from or "confidence" in warning:
                reason = "confidence"
            elif "unavailable" in warning or "fell_back" in warning:
                reason = "unavailable"
            else:
                reason = "escalation"
            self._log_session_pin_override(request, pinned, served, reason)
        if served not in {"L3", "L4", "L5", "L6"}:
            return
        from daari.router.session_affinity import conversation_prefix_hash, session_key

        prefix = conversation_prefix_hash(request.messages)
        key = session_key(request.meta, prefix)
        self.session_pins.put(
            key,
            tier=served,
            model=response.daari_meta.model or response.model,
            prefix_hash=prefix,
        )

    def effective_failover_policy(self) -> list[dict[str, Any]]:
        """Resolved timeout/retry for each local tier and frontier slot (#712)."""
        from daari.router.retry import policy_snapshot

        entries: list[dict[str, Any]] = []
        for tier, executor in (
            ("L3", self.ollama_l3),
            ("L4", self.ollama_l4),
            ("L5", self.ollama_l5),
        ):
            entries.append({"id": tier, **policy_snapshot(executor.timeout, executor.retry)})
        org = self.org_pool
        if org is not None:
            entries.append(
                {
                    "id": getattr(org, "tier", None) or "L5-org",
                    **policy_snapshot(org.timeout, org.retry),
                }
            )
        frontier = self.frontier
        slots = getattr(frontier, "slots", None)
        if slots:
            for slot in slots:
                executor = slot.executor
                entries.append({"id": slot.id, **policy_snapshot(executor.timeout, executor.retry)})
        elif frontier is not None:
            entries.append(
                {
                    "id": getattr(frontier, "provider", None) or "L6",
                    **policy_snapshot(
                        getattr(frontier, "timeout", 90.0),
                        getattr(frontier, "retry", None),
                    ),
                }
            )
        return entries

    def _attach_preview_policy(self, payload: dict[str, Any]) -> dict[str, Any]:
        chain = self.effective_failover_policy()
        payload["chain"] = chain
        chosen = payload.get("tier")
        match = next((entry for entry in chain if entry["id"] == chosen), None)
        if match is not None:
            payload["policy"] = {
                "timeout_s": match["timeout_s"],
                "retry_attempts": match["retry_attempts"],
                "retry_backoff_s": match["retry_backoff_s"],
            }
        return payload

    def preview_initial_tier(self, request: InternalRequest) -> dict[str, Any]:
        """Would-be initial local tier without calling Ollama or frontier."""
        profile = self._build_prompt_profile(request)
        reasons: dict[str, str | None] = {
            "heuristic": None,
            "phase": None,
            "latency_budget": None,
            "ttft_preference": None,
        }
        from daari.router.aliases import local_model_alias

        alias = local_model_alias(request.model)
        if alias == "floor":
            capable = self._filter_capable_tiers(["L3", "L4", "L5"], request)
            chosen = capable[0] if capable else "L3"
            reasons["heuristic"] = chosen
            return self._attach_preview_policy({"tier": chosen, "reasons": reasons})
        if alias == "nitro":
            chosen = self._nitro_tier(request)
            reasons["heuristic"] = chosen
            return self._attach_preview_policy({"tier": chosen, "reasons": reasons})

        override = (request.meta.tier_override or "").upper()
        if override in {"L3", "L4", "L5"}:
            capable = self._filter_capable_tiers([override, "L5", "L4", "L3"], request)
            chosen = capable[0] if capable else override
            reasons["heuristic"] = chosen
            return self._attach_preview_policy({"tier": chosen, "reasons": reasons})
        pinned = self._session_pin_tier(request)
        if pinned is not None:
            capable = self._filter_capable_tiers([pinned, "L5", "L4", "L3"], request)
            chosen = capable[0] if capable else pinned
            chosen = self._apply_context_window_escalation(request, profile, chosen)
            chosen = self._cap_tier(chosen, self._effective_tier_cap(request))
            reasons["heuristic"] = pinned
            return self._attach_preview_policy({"tier": chosen, "reasons": reasons})

        heuristic = self._choose_uncapped_tier(request, profile)
        reasons["heuristic"] = heuristic
        after_phase = self._apply_phase_routing(request, heuristic)
        if after_phase != heuristic:
            reasons["phase"] = after_phase
        after_cap = self._cap_tier(after_phase, self._effective_tier_cap(request))
        after_budget = self._apply_latency_budget(after_cap, request, profile)
        if after_budget != after_cap:
            reasons["latency_budget"] = after_budget
        after_ttft = self._apply_ttft_preference(after_budget, request)
        if after_ttft != after_budget:
            reasons["ttft_preference"] = after_ttft
        capable = self._filter_capable_tiers([after_ttft, "L5", "L4", "L3"], request)
        chosen = capable[0] if capable else after_ttft
        chosen = self._apply_stall_escalation(request, chosen)
        chosen = self._apply_context_window_escalation(request, profile, chosen)
        chosen = self._cap_tier(chosen, self._effective_tier_cap(request))
        return self._attach_preview_policy({"tier": chosen, "reasons": reasons})

    def _choose_initial_tier(
        self, request: InternalRequest, profile: PromptProfile | None = None
    ) -> str:
        from daari.router.aliases import local_model_alias

        alias = local_model_alias(request.model)
        if alias == "floor":
            capable = self._filter_capable_tiers(["L3", "L4", "L5"], request)
            return capable[0] if capable else "L3"
        if alias == "nitro":
            return self._nitro_tier(request)

        override = (request.meta.tier_override or "").upper()
        if override in {"L3", "L4", "L5"}:
            # Still respect capability filter for explicit overrides when possible.
            capable = self._filter_capable_tiers([override, "L5", "L4", "L3"], request)
            return capable[0] if capable else override
        pinned = self._session_pin_tier(request)
        if pinned is not None:
            capable = self._filter_capable_tiers([pinned, "L5", "L4", "L3"], request)
            chosen = capable[0] if capable else pinned
            if chosen != pinned:
                self._log_session_pin_override(request, pinned, chosen, "capability")
            chosen = self._apply_context_window_escalation(request, profile, chosen)
            return self._cap_tier(chosen, self._effective_tier_cap(request))
        tier = self._choose_uncapped_tier(request, profile)
        tier = self._apply_phase_routing(request, tier)
        tier = self._cap_tier(tier, self._effective_tier_cap(request))
        tier = self._apply_latency_budget(tier, request, profile)
        tier = self._apply_ttft_preference(tier, request)
        capable = self._filter_capable_tiers([tier, "L5", "L4", "L3"], request)
        chosen = capable[0] if capable else tier
        chosen = self._apply_stall_escalation(request, chosen)
        chosen = self._apply_context_window_escalation(request, profile, chosen)
        return self._cap_tier(chosen, self._effective_tier_cap(request))

    def _apply_phase_routing(self, request: InternalRequest, tier: str) -> str:
        """Downgrade/upgrade from tool-history phase; stall may undo later."""
        if not self.phase_routing or tier not in self._TIER_ORDER:
            return tier
        # Non-agent requests (no tools, no tool history) are untouched.
        if not request.tools and not request.has_tool_calls_in_history:
            return tier
        from daari.gateway.request_log import log_gateway_event
        from daari.observability.trace import add_step
        from daari.router.phase import adjust_tier, classify_phase

        match = classify_phase(request.messages, window=self.phase_window)
        if match is None:
            return tier
        nxt = adjust_tier(tier, match.phase, self.phase_map)
        if nxt == tier:
            # Still record a zero-delta classification for observability.
            delta = 0
        else:
            delta = self._TIER_ORDER.index(nxt) - self._TIER_ORDER.index(tier)
        detail = {
            "phase": match.phase,
            "signals": list(match.signals),
            "delta": delta,
            "from": tier,
            "to": nxt,
        }
        add_step("phase_route", **detail)
        log_gateway_event("phase_route", detail)
        return nxt

    def _context_window_fits(self, tier: str, estimated: int) -> bool | None:
        """True / False when the window is known; None when unknown (#385)."""
        window = int(self.context_windows.get(tier) or 0)
        if window <= 0:
            return None
        buffer = self.context_window_buffer if self.context_window_buffer > 0 else 1.0
        return estimated <= int(window * buffer)

    def _apply_context_window_escalation(
        self,
        request: InternalRequest,
        profile: PromptProfile | None,
        tier: str,
    ) -> str:
        """Bump to a tier that can hold the prompt before the first local hop (#385)."""
        if not self.context_window_escalation or profile is None:
            return tier
        if tier not in self._TIER_ORDER:
            return tier
        estimated = int(profile.prompt_tokens_est or 0)
        if estimated <= 0:
            return tier
        if self._context_window_fits(tier, estimated) is not False:
            return tier
        start = self._TIER_ORDER.index(tier) + 1
        chosen = tier
        for candidate in self._TIER_ORDER[start:]:
            fits = self._context_window_fits(candidate, estimated)
            if fits is None:
                return tier
            chosen = candidate
            if fits:
                break
        if chosen == tier:
            return tier
        from daari.gateway.request_log import log_gateway_event

        detail = {
            "from": tier,
            "to": chosen,
            "prompt_tokens_est": estimated,
            "window": int(self.context_windows.get(chosen) or 0),
        }
        add_step("context_window_escalation", **detail)
        log_gateway_event("context_window_escalation", detail)
        return chosen

    def _apply_stall_escalation(self, request: InternalRequest, tier: str) -> str:
        if not self.stall_escalation or tier not in {"L3", "L4", "L5"}:
            return tier
        from daari.gateway.request_log import log_gateway_event
        from daari.router.stall import bump_tier, detect_stall

        match = detect_stall(
            request.messages,
            repeats=self.stall_repeats,
            window=self.stall_window,
        )
        if match is None:
            return tier
        nxt = bump_tier(tier, frontier=self._frontier_reachable(request))
        if nxt is None or nxt == tier:
            return tier
        cap = self._effective_tier_cap(request)
        if cap in self._TIER_ORDER and (
            nxt == "L6"
            or nxt in self._TIER_ORDER
            and self._TIER_ORDER.index(nxt) > self._TIER_ORDER.index(cap)
        ):
            return tier
        log_gateway_event(
            "stall_escalation",
            {
                "pattern": match.pattern,
                "count": match.count,
                "from": tier,
                "to": nxt,
            },
        )
        return nxt

    def _nitro_tier(self, request: InternalRequest) -> str:
        """Warmest / lowest-latency capable local backend (`:nitro`)."""
        capable = self._filter_capable_tiers(["L3", "L4", "L5"], request)
        if not capable:
            return "L3"
        warm = self._warm_models
        if self.warm_tracker is not None:
            try:
                warm = warm | self.warm_tracker.get()
            except Exception:
                pass
        for tier in capable:
            try:
                name = self._executor_for_tier(tier).default_model
            except Exception:
                continue
            if name in warm:
                return tier
        return capable[0]

    @staticmethod
    def _policy_attr(policy: Any, name: str) -> Any:
        if policy is None:
            return None
        if isinstance(policy, dict):
            return policy.get(name)
        return getattr(policy, name, None)

    def _effective_latency_budget(
        self, request: InternalRequest, profile: PromptProfile | None = None
    ) -> int:
        """Header > category policy > global setting. 0 disables."""
        header_budget = request.meta.latency_budget_ms
        if isinstance(header_budget, int) and header_budget > 0:
            return header_budget
        policy = self._policy_for(profile or build_prompt_profile(request))
        policy_budget = self._policy_attr(policy, "latency_budget_ms")
        if isinstance(policy_budget, (int, float)) and policy_budget > 0:
            return int(policy_budget)
        return self.latency_budget_ms

    _TIER_SPEED_ORDER = ["L3", "L4", "L5"]  # fastest first

    def _apply_latency_budget(
        self, tier: str, request: InternalRequest, profile: PromptProfile | None = None
    ) -> str:
        """Trust PRD T3b: step down to a faster tier when the profiled model
        would blow the latency budget."""
        if self.model_profile_store is None:
            return tier
        budget = self._effective_latency_budget(request, profile)
        if budget <= 0:
            return tier
        try:
            expected = self.model_profile_store.latency_ms_for(
                self._executor_for_tier(tier).default_model
            )
        except Exception:
            return tier
        if expected is None or expected <= budget:
            return tier
        # Walk faster tiers below the current one; pick the first that fits.
        candidates = self._TIER_SPEED_ORDER[: self._TIER_SPEED_ORDER.index(tier)]
        for faster in reversed(candidates):
            faster_expected = self.model_profile_store.latency_ms_for(
                self._executor_for_tier(faster).default_model
            )
            if faster_expected is None or faster_expected <= budget:
                add_step(
                    "latency_budget",
                    budget_ms=budget,
                    expected_ms=expected,
                    downgraded_from=tier,
                    tier=faster,
                )
                return faster
        return tier

    def _apply_ttft_preference(self, tier: str, request: InternalRequest) -> str:
        """Prefer a faster local tier with better recent stream TTFT (#529)."""
        if not self.ttft_aware or tier not in self._TIER_SPEED_ORDER:
            return tier
        metrics = getattr(self, "metrics", None)
        if metrics is None or not hasattr(metrics, "snapshot"):
            return tier
        try:
            snap = metrics.snapshot(include_histograms=True)
        except Exception:
            return tier
        ttft = snap.get("ttft") or {}
        if not ttft:
            return tier

        from daari.observability.metrics import histogram_percentile_ms

        # Only step down (never escalate) among L3..heuristic.
        candidates = self._TIER_SPEED_ORDER[: self._TIER_SPEED_ORDER.index(tier) + 1]
        scored: list[tuple[float, str]] = []
        for candidate in candidates:
            stats = ttft.get(candidate) or {}
            count = int(stats.get("count") or 0)
            if count < self.ttft_min_samples:
                continue
            value = histogram_percentile_ms(
                stats.get("buckets") or {},
                count=count,
                percentile=self.ttft_percentile,
            )
            if value is None:
                continue
            scored.append((float(value), candidate))
        if not scored:
            return tier
        best_ms, best_tier = min(scored, key=lambda item: (item[0], item[1]))
        if best_tier == tier:
            return tier
        from daari.gateway.request_log import log_gateway_event

        detail = {
            "from": tier,
            "to": best_tier,
            "percentile": self.ttft_percentile,
            "ttft_ms": best_ms,
            "min_samples": self.ttft_min_samples,
        }
        add_step("ttft_preference", **detail)
        log_gateway_event("ttft_preference", detail)
        if hasattr(metrics, "record_ttft_preference"):
            metrics.record_ttft_preference(from_tier=tier, to_tier=best_tier)
        return best_tier

    def _choose_uncapped_tier(
        self, request: InternalRequest, profile: PromptProfile | None = None
    ) -> str:
        profile = profile or build_prompt_profile(
            request, effort_escalation=self.reasoning_effort_escalation
        )
        policy = self._policy_for(profile)
        policy_tier = getattr(policy, "tier", None) if policy is not None else None
        if policy_tier in {"L3", "L4", "L5"}:
            return policy_tier
        decision_tier = (request.meta.decision_tier or "").upper()
        if decision_tier in {"L3", "L4", "L5"}:
            return decision_tier
        text = self._last_user_text(request.messages)
        if self.harness_aware_profile:
            text, _ = strip_harness_text(text)
        words = len(re.findall(r"\S+", text))
        if words > 900 and self.model_preference == "accuracy":
            return "L5"
        if words > 250:
            return "L4"
        if words <= 12:
            chosen = "L3"
        else:
            l3_name = self.ollama_l3.default_model
            l4_name = self.ollama_l4.default_model
            l5_name = self.ollama_l5.default_model
            l3_weight = self.model_weights.get(l3_name, {"latency": 0.8, "accuracy": 0.6})
            l4_weight = self.model_weights.get(l4_name, {"latency": 0.5, "accuracy": 0.8})
            l5_weight = self.model_weights.get(l5_name, {"latency": 0.2, "accuracy": 0.95})

            if self.model_preference == "latency":
                scores = {
                    "L3": l3_weight.get("latency", 0.0),
                    "L4": l4_weight.get("latency", 0.0),
                    "L5": l5_weight.get("latency", 0.0),
                }
            elif self.model_preference == "accuracy":
                scores = {
                    "L3": l3_weight.get("accuracy", 0.0),
                    "L4": l4_weight.get("accuracy", 0.0),
                    "L5": l5_weight.get("accuracy", 0.0),
                }
            else:
                # Balanced: blend both dimensions and pick the stronger score.
                scores = {
                    "L3": 0.5 * l3_weight.get("latency", 0.0)
                    + 0.5 * l3_weight.get("accuracy", 0.0),
                    "L4": 0.5 * l4_weight.get("latency", 0.0)
                    + 0.5 * l4_weight.get("accuracy", 0.0),
                    "L5": 0.5 * l5_weight.get("latency", 0.0)
                    + 0.5 * l5_weight.get("accuracy", 0.0),
                }
            chosen = self._pick_with_warm_preference(scores)

        # Optional: high reasoning_effort biases tier selection upward (#297).
        if (
            self.reasoning_effort_escalation
            and (request.sampling.reasoning_effort or "").lower() == "high"
            and chosen == "L3"
        ):
            return "L4"
        return chosen

    # Small enough to only decide otherwise-tied choices (Trust PRD T3c).
    _WARM_BONUS = 0.001

    def _pick_with_warm_preference(self, scores: dict[str, float]) -> str:
        warm = self._warm_models
        if self.warm_tracker is not None:
            warm = warm | self.warm_tracker.get()
        if warm:
            names = {
                "L3": self.ollama_l3.default_model,
                "L4": self.ollama_l4.default_model,
                "L5": self.ollama_l5.default_model,
            }
            boosted = {
                tier: score + (self._WARM_BONUS if names[tier] in warm else 0.0)
                for tier, score in scores.items()
            }
            choice = max(boosted, key=boosted.get)
            if names[choice] in warm and choice != max(scores, key=scores.get):
                add_step("warm_preference", tier=choice, model=names[choice])
            return choice
        return max(scores, key=scores.get)

    @staticmethod
    def _last_user_text(messages: list[Message]) -> str:
        if not messages:
            return ""
        for message in reversed(messages):
            if message.role == "user":
                return message.content or ""
        return messages[-1].content or ""

    def _confidence_threshold_for(
        self, request: InternalRequest, profile: PromptProfile | None
    ) -> float:
        """Tuned per-category threshold (D1c); base for overrides or no tuner."""
        base = self.confidence_threshold
        if self.tuner is None or profile is None or request.meta.tier_override:
            return base
        try:
            tuned = self.tuner.threshold_for(profile.category)
        except Exception:
            return base
        if tuned != base:
            add_step("tuner", category=profile.category, base=base, tuned=tuned)
        return tuned

    async def _maybe_escalate(
        self,
        request: InternalRequest,
        response: InternalResponse,
        started: float,
        profile: PromptProfile | None = None,
        local_ladder: bool = True,
    ) -> InternalResponse:
        """Escalate a low-confidence answer up the tier ladder.

        Streaming callers pass local_ladder=False: `_stream_tier_chain` already
        picked and fell back through the local tiers, so re-running them
        non-streamed would only duplicate work. Org pool and L6 still apply,
        which is what streaming used to miss entirely (#155).
        """
        from daari.router.deadline import RequestDeadlineExceeded, guard_upstream

        threshold = self._confidence_threshold_for(request, profile)
        confidence = score_l3_confidence(response.content)
        response.daari_meta.confidence = confidence

        # A refusal is a deliberate answer; escalating it would shop around (#2816).
        if confidence >= threshold or getattr(response, "refusal", None):
            return response

        tier_chain = ["L3", "L4", "L5"] if local_ladder else []
        cap = self._effective_tier_cap(request)
        if cap in tier_chain:
            tier_chain = tier_chain[: tier_chain.index(cap) + 1]
        current_tier = response.daari_meta.tier
        if current_tier in tier_chain:
            current_idx = tier_chain.index(current_tier)
            for next_tier in tier_chain[current_idx + 1 :]:
                try:
                    next_request = request.model_copy(deep=True)
                    next_request.model = self._executor_for_tier(next_tier).default_model
                    next_response = await self._run_model_tier(next_tier, next_request)
                    next_confidence = score_l3_confidence(next_response.content)
                    next_response.daari_meta.confidence = next_confidence
                    if next_confidence >= threshold or getattr(next_response, "refusal", None):
                        return next_response
                    response = next_response
                    confidence = next_confidence
                except RequestDeadlineExceeded:
                    response.daari_meta.warning = "request_deadline_exceeded"
                    return response
                except Exception:
                    response.daari_meta.warning = "below_confidence_threshold"
                    return response

        # L5.5 — org inference pool before paying frontier (issue #118).
        if self.org_pool is not None:
            try:
                add_step("escalate", to="L5-org", local_confidence=confidence)
                guard_upstream("L5-org")
                pool_request = request.model_copy(deep=True)
                pool_request.model = self.org_pool.default_model
                pool_response = await self.org_pool.execute(pool_request)
                pool_confidence = score_l3_confidence(pool_response.content)
                pool_response.daari_meta.confidence = pool_confidence
                pool_response.daari_meta.tier = getattr(self.org_pool, "tier", None) or "L5-org"
                pool_response.daari_meta.escalated_from = response.daari_meta.tier
                if pool_confidence >= threshold or getattr(pool_response, "refusal", None):
                    return pool_response
                response = pool_response
                confidence = pool_confidence
            except RequestDeadlineExceeded:
                response.daari_meta.warning = "request_deadline_exceeded"
                return response
            except Exception:
                add_step("org_pool_failed")

        if not self._frontier_reachable(request):
            response.daari_meta.warning = "below_confidence_threshold"
            return response

        budget_state = self._frontier_budget_state()
        if budget_state == "exceeded":
            add_step("budget_check", exceeded=True)
            response.daari_meta.warning = "frontier_budget_exceeded"
            return response
        if budget_state == "soft":
            add_step("budget_check", exceeded=False, soft=True)

        add_step("escalate", to="L6", local_confidence=confidence)
        try:
            guard_upstream("L6")
            l6_request = await self._frontier_request(request)
            l6_response = await self.frontier.execute(
                l6_request,
                escalated_from=response.daari_meta.tier,
                local_confidence=confidence,
            )
            l6_response.daari_meta.prompt_chars = sum(
                len(message.content or "") for message in l6_request.messages
            )
            if budget_state == "soft":
                l6_response.daari_meta.warning = "frontier_budget_warning"
            self.metrics.record_escalation()
            return l6_response
        except RequestDeadlineExceeded:
            response.daari_meta.warning = "request_deadline_exceeded"
            return response
        except ZdrUnavailable:
            raise
        except TeeUnavailable:
            raise
        except ZdrRetentionConflict:
            raise
        except ProvisionalProvidersUnavailable:
            raise
        except Exception as exc:
            from daari.router.anthropic_messages import (
                AdvisorModelRejected,
                LegacyComputerToolRejected,
            )
            from daari.security.egress_url import EgressUrlBlocked

            if isinstance(exc, EgressUrlBlocked):
                raise
            if isinstance(exc, (AdvisorModelRejected, LegacyComputerToolRejected)):
                raise
            if isinstance(exc, RegionUnavailable):
                # Soft-local: keep the best on-box answer rather than leaving the region (#466).
                response.daari_meta.warning = "region_pin_unavailable"
                return response
            response.daari_meta.warning = "below_confidence_threshold"
            return response

    async def _try_virtual_model(
        self,
        gen_request: InternalRequest,
        request: InternalRequest,
        started: float,
        profile: PromptProfile | None,
    ) -> InternalResponse | None:
        """Serve ``routing.virtual_models`` candidates (#2023, #2052).

        Returns None when the request model is not a configured virtual name
        so the normal tier path runs. Selection mode ``ordered`` (default) keeps
        config order; ``performance`` reorders by in-process EWMA health;
        ``cost`` orders by blended in-tree pricing (#2164).
        Breaker-open candidates are skipped. On typed BackendUnavailable,
        continues to the next and increments ``virtual_model_failover``.
        Exhaustion re-raises the last BackendUnavailable (or raises one).
        """
        import time as _time

        from daari.gateway.request_log import log_gateway_event
        from daari.router.local_pool import BackendUnavailable
        from daari.router.virtual_models import (
            candidate_breaker_open,
            classify_candidate,
            order_virtual_candidates,
            resolve_virtual_candidates,
        )

        virtual_name = (request.model or "").strip()
        configured = resolve_virtual_candidates(virtual_name, self.virtual_models)
        if not configured:
            return None

        settings = self.virtual_classify_settings
        mode = getattr(self, "virtual_model_selection", "ordered") or "ordered"
        tracker = getattr(self, "virtual_model_perf", None)
        slo_map = getattr(self, "virtual_model_latency_slo_ms", None) or {}
        slo_raw = slo_map.get(virtual_name)
        latency_slo_ms = float(slo_raw) if slo_raw is not None else None
        slo_outcome: list[str] = []
        candidates = order_virtual_candidates(
            configured,
            mode=mode,
            virtual_model=virtual_name,
            tracker=tracker,
            breaker_open=lambda c: candidate_breaker_open(self, c, settings),
            latency_slo_ms=latency_slo_ms,
            slo_outcome=slo_outcome,
            pricing=getattr(self, "pricing", None),
            classify_settings=settings,
            fallback_per_1k=float(getattr(self, "frontier_price_per_1k_tokens", 0.002) or 0.002),
        )
        if hasattr(self.metrics, "record_virtual_model_selection"):
            self.metrics.record_virtual_model_selection(mode)
        if slo_outcome and hasattr(self.metrics, "record_virtual_model_slo_demotion"):
            self.metrics.record_virtual_model_slo_demotion(slo_outcome[0])
        log_gateway_event(
            "virtual_model_selection",
            {
                "virtual_model": virtual_name,
                "mode": mode,
                "configured": list(configured),
                "ordered": list(candidates),
                "slo_outcome": slo_outcome[0] if slo_outcome else None,
            },
        )
        if not candidates:
            raise BackendUnavailable(
                "virtual",
                f"virtual model {virtual_name!r} has no candidates with closed breakers",
            )

        last_exc: BaseException | None = None
        hops = 0
        prior_refusal_cost = 0.0
        rate_limiter = getattr(self, "rate_limiter", None)
        # meta.key_id is stamped from auth or rate_limit_key_id (#2240).
        key_id = (getattr(request.meta, "key_id", None) or "").strip() or "anonymous"
        prompt_tokens = max(
            1,
            sum(len(message.content or "") for message in (request.messages or [])) // 4,
        )
        for index, candidate in enumerate(candidates):
            kind, target = classify_candidate(candidate, settings)
            hop_started = _time.monotonic()
            try:
                # Skip candidates whose model-scope daily quota is already spent (#2240).
                if rate_limiter is not None and hasattr(rate_limiter, "model_daily_exhausted"):
                    rate_model = self._virtual_candidate_rate_model(candidate, kind, settings)
                    if rate_model and rate_limiter.model_daily_exhausted(
                        key_id=key_id,
                        model=rate_model,
                        tokens=prompt_tokens,
                    ):
                        if hasattr(self.metrics, "record_virtual_model_daily_quota_skip"):
                            self.metrics.record_virtual_model_daily_quota_skip()
                        raise BackendUnavailable(
                            target if kind == "local" else "L6",
                            f"model daily quota exhausted for {rate_model!r}",
                        )
                if kind == "local":
                    response = await self._run_model_tier(target, gen_request)
                else:
                    if not self._frontier_reachable(request):
                        raise BackendUnavailable(
                            "L6",
                            "virtual model frontier candidate blocked by no_frontier / "
                            "allowlist / budget / frontier disabled",
                        )
                    budget_state = self._frontier_budget_state()
                    if budget_state == "exceeded":
                        raise BackendUnavailable("L6", "frontier daily/monthly budget exceeded")
                    from daari.router.deadline import guard_upstream

                    guard_upstream("L6")
                    l6_request = await self._frontier_request(gen_request)
                    if candidate.strip().upper() not in {"L6", "FRONTIER"}:
                        l6_request.model = candidate
                    elif self.frontier is not None and getattr(
                        self.frontier, "default_model", None
                    ):
                        l6_request.model = self.frontier.default_model
                    response = await self.frontier.execute(
                        l6_request,
                        escalated_from=target if target != "L6" else "virtual",
                        local_confidence=0.0,
                    )
                    response.daari_meta.prompt_chars = sum(
                        len(message.content or "") for message in l6_request.messages
                    )
                    if budget_state == "soft" and not response.daari_meta.warning:
                        response.daari_meta.warning = "frontier_budget_warning"
                    self.metrics.record_escalation()
            except BackendUnavailable as exc:
                last_exc = exc
                if tracker is not None:
                    tracker.observe_error(
                        virtual_name,
                        candidate,
                        latency_ms=(_time.monotonic() - hop_started) * 1000.0,
                    )
                if index + 1 < len(candidates):
                    hops += 1
                    next_candidate = candidates[index + 1]
                    # Remember 5.2 origin so the next Anthropic hop can strip (#2205).
                    from daari.router.anthropic_messages import is_fable_mythos_52_model

                    if is_fable_mythos_52_model(candidate):
                        gen_request.meta.anthropic_prior_model = candidate
                    if hasattr(self.metrics, "record_virtual_model_failover"):
                        self.metrics.record_virtual_model_failover()
                    add_step(
                        "virtual_model_failover",
                        virtual_model=virtual_name,
                        failed_candidate=candidate,
                        next_candidate=next_candidate,
                    )
                    log_gateway_event(
                        "virtual_model_failover",
                        {
                            "virtual_model": virtual_name,
                            "failed_candidate": candidate,
                            "next_candidate": next_candidate,
                            "detail": str(exc)[:200],
                        },
                    )
                    continue
                raise

            from daari.router.refused_leg import (
                attempt_cost_usd,
                is_safeguard_refusal,
                merge_prior_attempt_cost,
            )

            # Completed safeguard refusal: walk to the next candidate and bill
            # the discarded leg when a later peer serves (#2272).
            if is_safeguard_refusal(response) and index + 1 < len(candidates):
                prior_refusal_cost += attempt_cost_usd(response)
                if tracker is not None:
                    tracker.observe_error(
                        virtual_name,
                        candidate,
                        latency_ms=(_time.monotonic() - hop_started) * 1000.0,
                    )
                hops += 1
                next_candidate = candidates[index + 1]
                from daari.router.anthropic_messages import is_fable_mythos_52_model

                if is_fable_mythos_52_model(candidate):
                    gen_request.meta.anthropic_prior_model = candidate
                if hasattr(self.metrics, "record_virtual_model_failover"):
                    self.metrics.record_virtual_model_failover()
                add_step(
                    "virtual_model_failover",
                    virtual_model=virtual_name,
                    failed_candidate=candidate,
                    next_candidate=next_candidate,
                    reason="safeguard_refusal",
                )
                log_gateway_event(
                    "virtual_model_failover",
                    {
                        "virtual_model": virtual_name,
                        "failed_candidate": candidate,
                        "next_candidate": next_candidate,
                        "detail": f"safeguard_refusal:{response.finish_reason}",
                    },
                )
                continue

            latency_ms = (_time.monotonic() - hop_started) * 1000.0
            if tracker is not None:
                tracker.observe_success(virtual_name, candidate, latency_ms=latency_ms)
            response.daari_meta.virtual_model = virtual_name
            response.daari_meta.virtual_candidate = candidate
            if prior_refusal_cost > 0:
                merge_prior_attempt_cost(response, prior_refusal_cost)
            add_step(
                "virtual_model",
                virtual_model=virtual_name,
                candidate=candidate,
                hops=hops,
                selection_mode=mode,
            )
            return response

        if last_exc is not None:
            raise last_exc
        raise BackendUnavailable("virtual", f"virtual model {virtual_name!r} exhausted candidates")

    def _virtual_candidate_rate_model(self, candidate: str, kind: str, settings: Any) -> str:
        """Model id used for per-model daily quota checks on a virtual candidate (#2240)."""
        raw = (candidate or "").strip()
        if not raw:
            return ""
        upper = raw.upper()
        if kind == "local":
            models = getattr(settings, "models", None) if settings is not None else None
            if upper in {"L3", "L4", "L5"} and models is not None:
                attr = upper.lower()
                configured = getattr(models, attr, None)
                if configured:
                    return str(configured)
            return raw
        if upper in {"L6", "FRONTIER"}:
            frontier = getattr(self, "frontier", None)
            default = getattr(frontier, "default_model", None) if frontier is not None else None
            if default:
                return str(default)
            settings_frontier = (
                getattr(settings, "frontier", None) if settings is not None else None
            )
            fallback = (
                getattr(settings_frontier, "default_model", None)
                if settings_frontier is not None
                else None
            )
            return str(fallback or raw)
        return raw

    async def _try_local_pool_frontier_fallback(
        self,
        request: InternalRequest,
        *,
        from_tier: str,
        exc: BaseException,
    ) -> InternalResponse | None:
        """Opt-in L6 when the local pool is exhausted (#846).

        Returns None when the setting is off, the error is not pool exhaustion,
        or frontier fences (no_frontier / budgets / allowlists) block L6 — the
        caller re-raises so the gateway keeps the typed 503.
        """
        from daari.router.local_pool import BackendUnavailable

        if not isinstance(exc, BackendUnavailable):
            return None
        if not self.local_pool_frontier_fallback:
            return None
        if not self._frontier_reachable(request):
            return None
        budget_state = self._frontier_budget_state()
        if budget_state == "exceeded":
            return None

        from daari.gateway.request_log import log_gateway_event
        from daari.router.deadline import RequestDeadlineExceeded, guard_upstream

        add_step(
            "local_pool_frontier_fallback",
            from_tier=from_tier,
            reason="backend_unavailable",
            detail=str(exc)[:120],
        )
        log_gateway_event(
            "local_pool_frontier_fallback",
            {
                "from_tier": from_tier,
                "reason": "backend_unavailable",
                "detail": str(exc)[:200],
            },
        )
        try:
            guard_upstream("L6")
            l6_request = await self._frontier_request(request)
            l6_response = await self.frontier.execute(
                l6_request,
                escalated_from=from_tier,
                local_confidence=0.0,
            )
            l6_response.daari_meta.prompt_chars = sum(
                len(message.content or "") for message in l6_request.messages
            )
            l6_response.daari_meta.warning = (
                "frontier_budget_warning"
                if budget_state == "soft"
                else "local_pool_frontier_fallback"
            )
            self.metrics.record_escalation()
            return l6_response
        except RequestDeadlineExceeded:
            raise
        except TeeUnavailable:
            raise
        except Exception:
            return None

    def _frontier_reachable(self, request: InternalRequest) -> bool:
        """Whether L6 is configured and permitted for this request."""
        if request.meta.no_frontier or not self.frontier_enabled:
            return False
        # A local tier_cap (L3–L5) forbids frontier — same rule as stall bump.
        cap = self._effective_tier_cap(request)
        if cap in self._TIER_ORDER:
            return False
        if self.frontier is None or not bool(self.frontier.api_key):
            return False
        from daari.auth.model_access import frontier_models_permitted

        return frontier_models_permitted(
            self.frontier,
            key_patterns=getattr(request.meta, "key_model_patterns", None),
            team_patterns=getattr(request.meta, "team_model_patterns", None),
        )

    def _frontier_satisfies_capabilities(
        self, required: set[str], request: InternalRequest
    ) -> bool:
        """True when L6 is reachable and its model declares every required cap (#2037)."""
        if not required or not self._frontier_reachable(request):
            return False
        from daari.router.capabilities import known_model_capabilities

        model = ""
        if self.frontier is not None:
            model = str(getattr(self.frontier, "default_model", "") or "")
        if not model:
            return False
        declared = known_model_capabilities(model)
        if self.capability_catalog is not None:
            declared = declared | self.capability_catalog.for_model(model)
        return all(cap in declared for cap in required)

    def _local_tiers_cover_capabilities(self, request: InternalRequest) -> bool:
        """True when at least one local tier model declares required caps."""
        if self.capability_catalog is None:
            return True
        from daari.router.capabilities import filter_tiers_by_capability, required_capabilities

        required = required_capabilities(request)
        if not required:
            return True
        extra_models: dict[str, list[str]] = {}
        if self.local_pool is not None:
            for slot in self.local_pool.slots:
                if slot.kind == "openai" and slot.model:
                    for slot_tier in slot.tiers:
                        extra_models.setdefault(slot_tier, []).append(slot.model)
        kept = filter_tiers_by_capability(
            ["L3", "L4", "L5"],
            tier_models=self._tier_models(),
            catalog=self.capability_catalog,
            required=required,
            extra_models=extra_models,
        )
        return bool(kept)

    async def _frontier_request(self, request: InternalRequest) -> InternalRequest:
        """Apply the outbound slim/compress/scrub pipeline before leaving the device."""
        if _tee_requested(request) and not hasattr(self.frontier, "slots"):
            from daari.gateway.provider_prefs import is_openrouter_base

            provider = str(getattr(self.frontier, "provider", "") or "").lower()
            base_url = str(getattr(self.frontier, "base_url", "") or "")
            if provider != "openrouter" and not is_openrouter_base(base_url):
                raise TeeUnavailable()
        if getattr(request.meta, "inference_geo", None) == "us" and not hasattr(
            self.frontier, "slots"
        ):
            from daari.gateway.provider_prefs import filter_slots_for_inference_geo

            filter_slots_for_inference_geo("us", [self.frontier])
        l6_request = self._compact_to_fit_for_frontier(request)
        l6_request = self._slim_for_frontier(l6_request)
        l6_request = await self._compress_for_frontier(l6_request)
        return self._scrub_for_frontier(l6_request)

    def _apply_compaction_trigger(self, request: InternalRequest) -> InternalRequest:
        """Honor Codex ``compaction_trigger`` on-box when compact_to_fit is enabled (#2514)."""
        trigger = getattr(request.sampling, "compaction_trigger", None)
        if trigger is None or not self.compact_to_fit_enabled:
            return request
        from daari.gateway.sampling import compaction_trigger_threshold

        trigger_tokens = compaction_trigger_threshold(trigger)
        if trigger_tokens is not None and self.compact_to_fit_max_tokens > 0:
            max_tokens = min(self.compact_to_fit_max_tokens, trigger_tokens)
        elif trigger_tokens is not None:
            max_tokens = trigger_tokens
        else:
            max_tokens = self.compact_to_fit_max_tokens
        return self._run_compact_to_fit(
            request,
            max_messages=self.compact_to_fit_max_messages,
            max_tokens=max_tokens,
        )

    def _compact_to_fit_for_frontier(self, request: InternalRequest) -> InternalRequest:
        from daari.gateway.sampling import compaction_trigger_threshold

        trigger = getattr(request.sampling, "compaction_trigger", None)
        trigger_tokens = compaction_trigger_threshold(trigger)
        max_tokens = self.compact_to_fit_max_tokens
        if trigger_tokens is not None:
            max_tokens = (
                min(max_tokens, trigger_tokens) if max_tokens > 0 else trigger_tokens
            )
        return self._run_compact_to_fit(
            request,
            max_messages=self.compact_to_fit_max_messages,
            max_tokens=max_tokens,
        )

    def _run_compact_to_fit(
        self,
        request: InternalRequest,
        *,
        max_messages: int,
        max_tokens: int,
    ) -> InternalRequest:
        from daari.router.compact_to_fit import compact_messages, estimate_tokens

        compacted, before, after = compact_messages(
            request.messages,
            enabled=self.compact_to_fit_enabled,
            max_messages=max_messages,
            max_tokens=max_tokens,
        )
        if after == before:
            return request
        result = request.model_copy(deep=True)
        result.messages = compacted
        tokens_before = estimate_tokens(request.messages)
        tokens_after = estimate_tokens(compacted)
        detail = {
            "messages_before": before,
            "messages_after": after,
            "tokens_before": tokens_before,
            "tokens_after": tokens_after,
        }
        result.meta.compact_to_fit = detail
        if hasattr(self.metrics, "record_compact_to_fit_applied"):
            self.metrics.record_compact_to_fit_applied(
                tokens_dropped=max(0, tokens_before - tokens_after)
            )
        add_step(
            "compact_to_fit",
            messages_before=before,
            messages_after=after,
            tokens_before=tokens_before,
            tokens_after=tokens_after,
        )
        return result

    def _copy_compact_to_fit_meta(self, request: InternalRequest, response: Any) -> None:
        compact = getattr(request.meta, "compact_to_fit", None)
        if not compact or response.daari_meta.compact_to_fit is not None:
            return
        before = compact.get("messages_before")
        after = compact.get("messages_after")
        if before is None or after is None or after >= before:
            return
        response.daari_meta.compact_to_fit = dict(compact)

    def _record_stream_host_failure(self, stream_slot: Any | None) -> None:
        """Trip the circuit breaker for the local slot that died mid-stream (#973)."""
        if stream_slot is None:
            return
        breaker = getattr(stream_slot, "breaker", None)
        if breaker is not None:
            breaker.record_failure()

    def _record_frontier_stream_failure(self) -> None:
        """Trip the frontier breaker after a truncated L6 relay (#973)."""
        frontier = self.frontier
        if frontier is None:
            return
        breaker = getattr(frontier, "breaker", None)
        if breaker is not None:
            breaker.record_failure()
            return
        for slot in getattr(frontier, "slots", None) or []:
            slot_breaker = getattr(slot, "breaker", None)
            if slot_breaker is not None:
                slot_breaker.record_failure()
                return

    def _can_relay_frontier_stream(
        self, request: InternalRequest, text: str, confidence: float, threshold: float
    ) -> bool:
        """Whether an escalated stream can be relayed chunk-by-chunk.

        Output guardrails and the org pool both need the complete answer before
        anything is emitted, so they force the buffered path instead.
        """
        if not text.strip() or confidence >= threshold:
            return False
        if self.org_pool is not None:
            return False
        guardrails = self._guardrails_for(request)
        if guardrails is not None and getattr(guardrails, "enabled", False):
            if getattr(guardrails, "output_rules", None):
                # Incremental mode scans relay deltas with a holdback (#375).
                if getattr(guardrails, "stream_mode", "buffered") != "incremental":
                    return False
        if not self._frontier_reachable(request):
            return False
        if self._frontier_budget_state() == "exceeded":
            return False
        return callable(getattr(self.frontier, "stream", None))

    def _slim_for_frontier(self, request: InternalRequest) -> InternalRequest:
        """Cut frontier token spend: drop daari-internal hints, collapse
        duplicate system prompts, and trim history (issue #34)."""
        if not self.frontier_slim_prompts or request.tools or request.has_tool_calls_in_history:
            return request
        # Lazy import: gateway.openai imports this module at load time.
        from daari.gateway.openai import NO_TOOLS_HINT

        chars_before = sum(len(message.content or "") for message in request.messages)
        slimmed = request.model_copy(deep=True)
        kept = []
        seen_system: set[str] = set()
        for message in slimmed.messages:
            if message.role == "system" and not message.anthropic_system_extras:
                content = (message.content or "").strip()
                if content == NO_TOOLS_HINT.strip():
                    continue
                if content in seen_system:
                    continue
                seen_system.add(content)
            kept.append(message)
        slimmed.messages, _, chars_after = optimize_messages(
            kept,
            max_history_messages=self.frontier_max_history,
            squeeze_whitespace=True,
        )
        add_step("frontier_slimmed", chars_before=chars_before, chars_after=chars_after)
        return slimmed

    async def _compress_for_frontier(self, request: InternalRequest) -> InternalRequest:
        """Trust PRD T2c: relevance-prune long context before paying L6 rates."""
        if not self.frontier_compress or request.tools or request.has_tool_calls_in_history:
            return request
        try:
            from daari.router.compress import compress_messages

            compressed, chars_before, chars_after = await compress_messages(
                request.messages,
                embedder=self.semantic_cache.embedder,
                target_ratio=self.frontier_compress_ratio,
            )
        except Exception:
            return request
        if chars_after >= chars_before:
            return request
        result = request.model_copy(deep=True)
        result.messages = compressed
        add_step("frontier_compressed", chars_before=chars_before, chars_after=chars_after)
        return result

    def _flush_pii_scrub_steps(self, request: InternalRequest) -> None:
        pending = request.pii_scrub.pending_steps
        for step, detail in pending:
            add_step(step, **detail)
        pending.clear()

    def _scrub_for_frontier(self, request: InternalRequest) -> InternalRequest:
        """Trust PRD T5c: PII never leaves the device unless opted out."""
        if not self.frontier_scrub_pii:
            return request
        try:
            from daari.gateway.pii import scrub_messages

            scrubbed, counts = scrub_messages(request.messages, _seen=request.pii_scrub.seen)
        except Exception:
            return request
        if not counts:
            return request
        result = request.model_copy(deep=True)
        result.messages = scrubbed
        add_step("pii_scrub", **counts)
        return result

    def _frontier_budget_state(self) -> str:
        """'ok' | 'soft' | 'exceeded' across daily and monthly caps (T5a)."""
        if self.usage_ledger is None:
            return "ok"
        state = "ok"
        windows: list[tuple[float, Any]] = []
        if self.frontier_daily_budget_usd > 0:
            windows.append((self.frontier_daily_budget_usd, self.usage_ledger.frontier_spend_usd))
        if self.frontier_monthly_budget_usd > 0:
            windows.append(
                (
                    self.frontier_monthly_budget_usd,
                    getattr(self.usage_ledger, "frontier_spend_usd_month", None),
                )
            )
        for budget, spend_fn in windows:
            if spend_fn is None:
                continue
            try:
                spend = spend_fn(
                    pricing=self.pricing,
                    fallback_per_1k=self.frontier_price_per_1k_tokens,
                )
            except TypeError:
                # Postgres ledger still takes the flat rate only.
                try:
                    spend = spend_fn(price_per_1k_tokens=self.frontier_price_per_1k_tokens)
                except Exception:
                    continue
            except Exception:
                continue
            if spend >= budget:
                return "exceeded"
            if spend >= budget * self.frontier_soft_budget_ratio:
                state = "soft"
        return state

    def _frontier_budget_exceeded(self) -> bool:
        return self._frontier_budget_state() == "exceeded"

    def _settle_abandoned_stream(
        self,
        request: InternalRequest,
        *,
        tier: str,
        prompt_chars: int,
        completion_text: str,
        started: float,
        fallback_model: str | None = None,
        provider_id: str | None = None,
    ) -> None:
        """Bill (or count) a stream the client abandoned mid-relay (#2266 / #2555).

        Chat/messages abandon (#2266) estimates from relayed text when the
        provider has not reported usage. Responses cancel (#2555) settles only
        when provider usage is already present — never invents spend.
        """
        from daari.gateway.request_log import log_gateway_event

        text = completion_text or ""
        latency_ms = max(0, int((time.perf_counter() - started) * 1000))
        provider_usage_only = bool(
            getattr(request.meta, "responses_cancel_provider_usage_only", False)
        )
        if self.metrics is not None:
            try:
                self.metrics.record(tier, cache_hit=False, latency_ms=latency_ms)
            except Exception:  # noqa: BLE001
                pass
        if tier == "L6":
            bill = self._anthropic_stream_bill(text, fallback_model=fallback_model)
            served, tokens = bill
            if tokens is None:
                if provider_usage_only:
                    # Responses cancel before any provider usage: metric only (#2555).
                    log_gateway_event(
                        "stream_abandon_skipped",
                        {
                            "tier": "L6",
                            "reason": "responses_cancel_no_provider_usage",
                            "completion_chars": len(text),
                        },
                    )
                    return
                # No provider usage event — estimate from relayed text (#2266).
                tokens = (max(0, prompt_chars // 4), max(0, len(text) // 4))
                model = (
                    fallback_model
                    or getattr(self.frontier, "default_model", None)
                    or request.model
                    or ""
                )
                provider = provider_id or getattr(self.frontier, "provider", None) or "frontier"
                served = None
                usage_estimated = True
            else:
                assert served is not None
                model = served.daari_meta.model or served.model or fallback_model or ""
                provider = served.daari_meta.provider_id or provider_id or "frontier"
                usage_estimated = False
            if self.usage_ledger is not None:
                try:
                    parts = self._stream_usage_cost_breakdown(
                        "L6",
                        prompt_tokens=tokens[0],
                        completion_tokens=tokens[1],
                        served=served,
                    )
                    self.metrics.record_cost(input_usd=parts.input_usd, output_usd=parts.output_usd)
                    self._settle_stream_inference_geo(request, served, tokens)
                except Exception:  # noqa: BLE001
                    pass
                try:
                    self.usage_ledger.record(
                        tier="L6",
                        cache_hit=False,
                        prompt_chars=prompt_chars,
                        completion_chars=len(text),
                        client_id=request.meta.client_id,
                        user_id=request.meta.user,
                        model=model,
                        provider=provider,
                        input_tokens=tokens[0],
                        output_tokens=tokens[1],
                        usage_estimated=usage_estimated,
                    )
                except Exception:  # noqa: BLE001
                    pass
            log_gateway_event(
                "stream_abandon_settled",
                {
                    "tier": "L6",
                    "usage_estimated": usage_estimated,
                    "input_tokens": tokens[0],
                    "output_tokens": tokens[1],
                    "completion_chars": len(text),
                },
            )
            return

        # Local tiers: count the request, no frontier cost. Responses cancel
        # without provider usage skips invented local rows too (#2555).
        if provider_usage_only:
            log_gateway_event(
                "stream_abandon_skipped",
                {
                    "tier": tier,
                    "reason": "responses_cancel_no_provider_usage",
                    "completion_chars": len(text),
                },
            )
            return
        tokens_in = max(0, prompt_chars // 4)
        tokens_out = max(0, len(text) // 4)
        if self.usage_ledger is not None:
            try:
                self.usage_ledger.record(
                    tier=tier,
                    cache_hit=False,
                    prompt_chars=prompt_chars,
                    completion_chars=len(text),
                    client_id=request.meta.client_id,
                    user_id=request.meta.user,
                    model=fallback_model or request.model,
                    provider=provider_id,
                    input_tokens=tokens_in,
                    output_tokens=tokens_out,
                    usage_estimated=True,
                )
            except Exception:  # noqa: BLE001
                pass
        log_gateway_event(
            "stream_abandon_settled",
            {
                "tier": tier,
                "usage_estimated": True,
                "input_tokens": tokens_in,
                "output_tokens": tokens_out,
                "completion_chars": len(text),
            },
        )

    def _frontier_has_stream_usage(self) -> bool:
        """True when the frontier remembered provider usage for the open stream (#2555)."""
        frontier = self.frontier
        if frontier is None:
            return False
        return (
            getattr(frontier, "last_stream_input_tokens", None) is not None
            or getattr(frontier, "last_stream_output_tokens", None) is not None
            or (
                getattr(frontier, "last_stream_cache_write_tokens", None) is not None
                and int(getattr(frontier, "last_stream_cache_write_tokens") or 0) > 0
            )
        )

    def _anthropic_stream_bill(
        self,
        content: str,
        *,
        fallback_model: str | None,
    ) -> tuple[InternalResponse | None, tuple[int, int] | None]:
        """Served meta for a relayed L6 stream that reported usage (#1737 / #1865)."""
        in_tok = getattr(self.frontier, "last_stream_input_tokens", None)
        out_tok = getattr(self.frontier, "last_stream_output_tokens", None)
        write_tok = getattr(self.frontier, "last_stream_cache_write_tokens", None)
        cached_tok = getattr(self.frontier, "last_stream_cached_tokens", None)
        speed = getattr(self.frontier, "last_stream_usage_speed", None)
        has_speed = isinstance(speed, str) and bool(speed.strip())
        has_tokens = in_tok is not None or out_tok is not None
        has_writes = write_tok is not None and int(write_tok) > 0
        if not has_speed and not has_tokens and not has_writes:
            return None, None
        tokens = (int(in_tok or 0), int(out_tok or 0))
        model = getattr(self.frontier, "default_model", None) or fallback_model
        stream_tier = getattr(self.frontier, "last_stream_service_tier", None)
        slot_id = getattr(self.frontier, "last_frontier_slot_id", None)
        reported_geo = getattr(self.frontier, "last_stream_usage_inference_geo", None)
        forwarded_geo = getattr(self.frontier, "last_stream_forwarded_inference_geo", None)
        reported_geo = reported_geo if isinstance(reported_geo, str) else None
        forwarded_geo = forwarded_geo if isinstance(forwarded_geo, str) else None
        served = InternalResponse(
            content=content,
            model=model or "",
            daari_meta=DaariMeta(
                tier="L6",
                cache_hit=False,
                executor="frontier",
                provider_id=getattr(self.frontier, "provider", None) or "frontier",
                credential_source=getattr(self.frontier, "last_credential_source", None),
                frontier_slot_id=slot_id,
                model=model,
                input_tokens=tokens[0],
                output_tokens=tokens[1],
                cached_tokens=int(cached_tok) if cached_tok is not None else None,
                cache_write_tokens=int(write_tok) if write_tok is not None else None,
                usage_speed=speed.strip().lower() if has_speed else None,
                usage_inference_geo=reported_geo,
                billed_inference_geo=reported_geo or forwarded_geo,
                service_tier=stream_tier,
                service_tier_from_upstream=bool(stream_tier),
            ),
        )
        return served, tokens

    def _note_anthropic_stream_cost(self, outcome: StreamOutcome) -> None:
        served, tokens = self._anthropic_stream_bill("", fallback_model=None)
        if served is None or tokens is None:
            return
        # Cost header before first chunk: fast-mode speed (#1737), cache writes
        # (#1865), or served service_tier (incl. after degrade) (#1885).
        speed = getattr(served.daari_meta, "usage_speed", None)
        writes = int(served.daari_meta.cache_write_tokens or 0)
        tier = getattr(served.daari_meta, "service_tier", None)
        has_speed = isinstance(speed, str) and bool(speed.strip())
        has_tier = isinstance(tier, str) and bool(tier.strip())
        if not has_speed and writes <= 0 and not has_tier:
            return
        parts = self._stream_usage_cost_breakdown(
            "L6",
            prompt_tokens=tokens[0],
            completion_tokens=tokens[1],
            served=served,
        )
        from daari.gateway.cost_headers import usd_string

        outcome.response_cost = usd_string(parts.total)
        outcome.response_cost_input = usd_string(parts.input_usd)
        outcome.response_cost_output = usd_string(parts.output_usd)

    def _stream_usage_cost_breakdown(
        self,
        tier: str | None,
        *,
        prompt_tokens: int = 0,
        completion_tokens: int = 0,
        served: InternalResponse | None = None,
    ):
        reported = None
        reported_in = None
        reported_out = None
        model = None
        cached = 0
        write = 0
        billed = tier
        if served is not None:
            reported = served.daari_meta.cost_usd
            reported_in = getattr(served.daari_meta, "cost_input_usd", None)
            reported_out = getattr(served.daari_meta, "cost_output_usd", None)
            model = served.daari_meta.model or served.model
            cached = int(served.daari_meta.cached_tokens or 0)
            write = int(served.daari_meta.cache_write_tokens or 0)
            billed = served.daari_meta.tier or billed
        region_pin = None
        service_tier = None
        if served is not None:
            region_pin = served.daari_meta.region_pin
            service_tier = served.daari_meta.service_tier
        usage_speed = None
        if served is not None:
            usage_speed = getattr(served.daari_meta, "usage_speed", None)
        cache_ttl = None
        completion_window = None
        from daari.observability.spend import current_spend_context

        bound = current_spend_context()
        if bound is not None:
            cache_ttl = getattr(bound, "cache_ttl", None)
            completion_window = getattr(bound, "completion_window", None)
        return stream_usage_cost_breakdown(
            tier=billed,
            model=model,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            pricing=self.pricing,
            fallback_per_1k=self.frontier_price_per_1k_tokens,
            cached_input_tokens=cached,
            cache_write_tokens=write,
            cache_ttl=cache_ttl,
            reported_cost=reported,
            reported_cost_input=reported_in,
            reported_cost_output=reported_out,
            service_tier=service_tier,
            confirmed_service_tier=(
                service_tier
                if served is not None
                and getattr(served.daari_meta, "service_tier_from_upstream", False)
                else None
            ),
            region_pin=region_pin,
            usage_speed=usage_speed,
            completion_window=completion_window,
            inference_geo=(
                getattr(served.daari_meta, "billed_inference_geo", None)
                if served is not None
                else None
            ),
        )

    def _stream_usage_cost(
        self,
        tier: str | None,
        *,
        prompt_tokens: int = 0,
        completion_tokens: int = 0,
        served: InternalResponse | None = None,
    ) -> float:
        return self._stream_usage_cost_breakdown(
            tier,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            served=served,
        ).total

    def _stream_cached_tokens(
        self,
        tier: str | None,
        *,
        prompt_tokens: int = 0,
        served: InternalResponse | None = None,
    ) -> int:
        meta_cached = None
        billed = tier
        if served is not None:
            meta_cached = served.daari_meta.cached_tokens
            billed = served.daari_meta.tier or billed
        return stream_cached_tokens(
            tier=billed,
            prompt_tokens=prompt_tokens,
            cached_from_meta=meta_cached,
        )

    def _record_session_avoided(
        self,
        session_id: str | None,
        *,
        tier: str | None,
        prompt_tokens: int = 0,
        completion_tokens: int = 0,
        served: InternalResponse | None = None,
    ) -> float | None:
        sid = (session_id or "").strip()
        if not sid:
            return None
        billed = (served.daari_meta.tier if served is not None else None) or tier
        served_model = None
        if served is not None:
            served_model = served.daari_meta.model or served.model
        if (billed or "").upper() == FRONTIER_TIER or is_ollama_cloud_model(served_model):
            hop = 0.0
        else:
            hop = (
                (max(0, prompt_tokens) + max(0, completion_tokens))
                / 1000
                * self.frontier_price_per_1k_tokens
            )
        return self.session_savings.add(sid, hop)

    def _anthropic_stream_usage(
        self,
        tier: str | None,
        *,
        prompt_tokens: int,
        output_tokens: int,
        served: InternalResponse | None = None,
        session_id: str | None = None,
    ) -> dict[str, Any]:
        """message_delta.usage: cost always; cache_read_input_tokens when known (#399)."""
        usage: dict[str, Any] = {
            "output_tokens": output_tokens,
            "cost": self._stream_usage_cost(
                tier,
                prompt_tokens=prompt_tokens,
                completion_tokens=output_tokens,
                served=served,
            ),
        }
        cached = self._stream_cached_tokens(tier, prompt_tokens=prompt_tokens, served=served)
        if cached:
            usage["cache_read_input_tokens"] = cached
        rollup = self._record_session_avoided(
            session_id,
            tier=tier,
            prompt_tokens=prompt_tokens,
            completion_tokens=output_tokens,
            served=served,
        )
        if rollup is not None:
            usage["session_cost_avoided"] = rollup
        speed = None
        if served is not None:
            speed = getattr(served.daari_meta, "usage_speed", None)
        if isinstance(speed, str) and speed.strip():
            usage["speed"] = speed.strip().lower()
        return usage

    def _record(self, response: InternalResponse, started: float) -> None:
        self._emit_org_feedback("", response)
        if response.daari_meta.tier in ("L0", "L1"):
            return
        latency_ms = response.daari_meta.latency_ms or int((time.perf_counter() - started) * 1000)
        self.metrics.record(
            response.daari_meta.tier,
            cache_hit=response.daari_meta.cache_hit,
            latency_ms=latency_ms,
            backend_id=response.daari_meta.backend_id,
            modality="chat",
            input_tokens=int(response.daari_meta.input_tokens or 0),
            output_tokens=int(response.daari_meta.output_tokens or 0),
        )

    def _emit_org_feedback(self, last_user: str, response: InternalResponse) -> None:
        if not self.org_learning_enabled or self.org_learning_client is None:
            return
        task_class = response.daari_meta.task_type or self._classify_task(last_user)
        feedback = OrgLearningFeedback(
            tier=response.daari_meta.tier,
            cache_hit=response.daari_meta.cache_hit,
            latency_ms=max(0, int(response.daari_meta.latency_ms or 0)),
            task_class=task_class,
        )
        try:
            asyncio.create_task(self.org_learning_client.post_feedback(feedback))
        except Exception:
            return

    @staticmethod
    def _classify_task(text: str) -> str:
        return categorize(text)

    @staticmethod
    def _match_live_fetch_url(text: str) -> str | None:
        if not text:
            return None
        if not re.search(r"(?i)\b(fetch|read|summarize|get)\b", text):
            return None
        match = re.search(r"(https?://[^\s)]+)", text)
        if match is None:
            return None
        return match.group(1).rstrip(".,")

    def _live_fetch_trusted_hosts(self) -> tuple[str, ...]:
        """Resolve allowlisted hosts for Lt-fetch egress (#2676)."""
        from daari.security.egress_url import resolve_trusted_custom_hosts

        override = getattr(self, "live_fetch_trusted_custom_hosts", None)
        if override is not None:
            return tuple(override)
        frontier = getattr(self, "frontier", None)
        configured = getattr(frontier, "trusted_custom_hosts", None) if frontier else None
        return resolve_trusted_custom_hosts(configured)

    async def _run_live_fetch(
        self, request: InternalRequest, url: str, started: float
    ) -> InternalResponse:
        from urllib.parse import urljoin

        from daari.gateway.request_log import log_gateway_event
        from daari.security.egress_url import EgressUrlBlocked, validate_egress_url

        trusted = self._live_fetch_trusted_hosts()
        resolver = getattr(self, "live_fetch_egress_resolver", None)
        transport = getattr(self, "live_fetch_transport", None)

        def _egress_refused(exc: BaseException) -> InternalResponse:
            log_gateway_event(
                "live_fetch_egress_blocked",
                {"url": url, "error": str(exc)},
            )
            return InternalResponse(
                content=f"Refused to fetch {url}: {exc}",
                model=request.model,
                daari_meta=DaariMeta(
                    tier="Lt-fetch",
                    executor="fetch",
                    provider_id="httpx",
                    task_type="tool",
                    tool=f"GET {url}",
                    latency_ms=int((time.perf_counter() - started) * 1000),
                    warning="egress_blocked",
                ),
            )

        try:
            client_kwargs: dict[str, Any] = {
                "timeout": 10.0,
                "follow_redirects": False,
            }
            if transport is not None:
                client_kwargs["transport"] = transport
            async with httpx.AsyncClient(**client_kwargs) as client:
                current = url
                response: httpx.Response | None = None
                for _ in range(5):
                    validate_egress_url(
                        current,
                        trusted_custom_hosts=trusted,
                        resolver=resolver,
                    )
                    response = await client.get(current)
                    if response.status_code not in {301, 302, 303, 307, 308}:
                        break
                    location = response.headers.get("location")
                    if not location:
                        raise EgressUrlBlocked("redirect response missing Location")
                    current = urljoin(str(response.url), location)
                else:
                    raise EgressUrlBlocked("too many redirects")
                assert response is not None
                if response.status_code in {301, 302, 303, 307, 308}:
                    raise EgressUrlBlocked("redirect response missing Location")
                response.raise_for_status()
        except EgressUrlBlocked as exc:
            return _egress_refused(exc)
        except Exception as exc:
            return InternalResponse(
                content=f"Unable to fetch {url}: {exc}",
                model=request.model,
                daari_meta=DaariMeta(
                    tier="Lt-fetch",
                    executor="fetch",
                    provider_id="httpx",
                    task_type="tool",
                    tool=f"GET {url}",
                    latency_ms=int((time.perf_counter() - started) * 1000),
                    warning="fetch_failed",
                ),
            )

        page = re.sub(r"\s+", " ", response.text)[:4000]
        summary_request = InternalRequest(
            messages=[
                Message(
                    role="user",
                    content=(
                        f"Summarize this fetched page for the user in <=8 bullets.\n"
                        f"URL: {url}\n"
                        f"Original request: {self._last_user_text(request.messages)}\n"
                        f"Page content snippet:\n{page}"
                    ),
                )
            ],
            model=self.ollama_l3.default_model,
            temperature=0.2,
            stream=False,
            meta=request.meta.model_copy(deep=True),
        )
        try:
            summary = await self._run_model_tier("L3", summary_request)
            content = summary.content
            model = summary.model
        except Exception:
            content = f"Fetched {url} ({len(response.text)} bytes). Could not summarize with L3."
            model = request.model

        return InternalResponse(
            content=content,
            model=model,
            daari_meta=DaariMeta(
                tier="Lt-fetch",
                executor="fetch+summarize",
                provider_id="httpx",
                task_type="tool",
                tool=f"GET {url}",
                latency_ms=int((time.perf_counter() - started) * 1000),
            ),
        )


@dataclass
class AppContext:
    settings: Settings
    cache: ExactCache
    semantic_cache: SemanticCache
    command_context: CommandContextStore
    ollama_l3: OllamaExecutor
    ollama_l4: OllamaExecutor
    ollama_l5: OllamaExecutor
    frontier: FrontierExecutor | Any
    shell_executor: ShellExecutor
    policy: PolicyEngine
    providers: ProviderRegistry
    metrics: Metrics
    router: Router
    org_cache_client: OrgCacheClient | None = None
    org_learning_client: OrgLearningClient | None = None
    virtual_key_store: Any | None = None
    local_pool: Any | None = None
    mcp_task_store: Any | None = None
    mcp_activity: Any | None = None
    batch_store: Any | None = None
    file_store: Any | None = None
    org_learning_sync_task: asyncio.Task[None] | None = field(default=None, init=False, repr=False)
    backend_health_task: asyncio.Task[None] | None = field(default=None, init=False, repr=False)
    retention_task: asyncio.Task[None] | None = field(default=None, init=False, repr=False)

    @property
    def ollama(self) -> OllamaExecutor:
        return self.ollama_l3

    def _resolve_runtime_paths(self) -> tuple[Path, Path, Path]:
        l0_path = self.settings.l0_cache_path
        l1_path = self.settings.l1_cache_path
        context_path = self.settings.context_store_path
        if self.settings.enterprise.enabled and self.settings.enterprise.resolved_org_id:
            l0_path = resolve_org_scoped_path(l0_path, self.settings.enterprise, leaf="l0")
            l1_path = resolve_org_scoped_path(l1_path, self.settings.enterprise, leaf="l1")
            context_path = resolve_org_scoped_path(
                context_path, self.settings.enterprise, leaf="ccs"
            )
        return l0_path, l1_path, context_path

    @staticmethod
    def _build_command_context_store(settings: Settings, context_path: Path) -> CommandContextStore:
        try:
            return CommandContextStore(
                root=context_path,
                enabled=settings.context.enabled,
            )
        except PermissionError:
            try:
                fallback_root = settings.l0_cache_path.parent / "context" / "commands"
                return CommandContextStore(
                    root=fallback_root,
                    enabled=settings.context.enabled,
                )
            except PermissionError:
                return CommandContextStore(
                    root=Path(os.getcwd()) / ".daari" / "context" / "commands",
                    enabled=settings.context.enabled,
                )

    def reload_cache_handles(self) -> dict[str, str | bool]:
        from daari.router.http_pool import pool_limits_from_settings

        l0_path, l1_path, context_path = self._resolve_runtime_paths()
        self.cache = _build_l0_cache(self.settings, l0_path)
        embedder = OllamaEmbedder(
            base_url=self.settings.ollama.base_url.rstrip("/"),
            model=self.settings.cache.l1.embedding_model,
            cache_size=self.settings.cache.l1.embed_cache_size,
            pool_limits=pool_limits_from_settings(self.settings),
            retry=RetryPolicy.from_settings(self.settings.upstream.retry),
            metrics=self.metrics,
        )
        self.semantic_cache = _build_l1_cache(self.settings, l1_path, embedder)
        self.command_context = self._build_command_context_store(self.settings, context_path)

        self.router.cache = self.cache
        self.router.semantic_cache = self.semantic_cache
        self.router.command_context = self.command_context

        return {
            "reloaded": True,
            "l0_path": str(l0_path),
            "l1_path": str(l1_path),
            "ccs_path": str(context_path),
        }

    def _apply_org_learning_profile(self, profile: dict[str, object] | None) -> bool:
        if not isinstance(profile, dict):
            return False
        routing_block = profile.get("routing")
        if not isinstance(routing_block, dict):
            return False
        changed = False
        prefer = routing_block.get("prefer")
        threshold = routing_block.get("confidence_threshold")
        if isinstance(prefer, str) and prefer != self.router.model_preference:
            self.router.model_preference = prefer
            changed = True
        if isinstance(threshold, (int, float)):
            threshold_value = float(threshold)
            if threshold_value != self.router.confidence_threshold:
                self.router.confidence_threshold = threshold_value
                changed = True
        return changed

    def sync_org_learning_profile_startup(self) -> bool:
        if self.org_learning_client is None:
            return False
        profile = self.org_learning_client.get_profile_sync()
        return self._apply_org_learning_profile(profile)

    async def sync_org_learning_profile_once(self) -> bool:
        if self.org_learning_client is None:
            return False
        profile = await self.org_learning_client.get_profile()
        return self._apply_org_learning_profile(profile)

    def start_backend_health(self) -> None:
        pool = self.local_pool
        if pool is None:
            return
        if self.backend_health_task is not None and not self.backend_health_task.done():
            return

        async def _health_loop() -> None:
            try:
                while True:
                    try:
                        await pool.check_health()
                    except Exception:
                        pass
                    await asyncio.sleep(max(1.0, float(pool.health_interval_seconds)))
            except asyncio.CancelledError:
                return

        self.backend_health_task = asyncio.create_task(_health_loop())

    async def stop_backend_health(self) -> None:
        if self.backend_health_task is None:
            return
        self.backend_health_task.cancel()
        try:
            await self.backend_health_task
        except asyncio.CancelledError:
            pass
        self.backend_health_task = None

    def start_org_learning_sync(self) -> None:
        interval = float(self.settings.enterprise.learning_sync_seconds)
        if interval <= 0:
            return
        if self.org_learning_sync_task is not None and not self.org_learning_sync_task.done():
            return
        has_learning = self.org_learning_client is not None
        has_policy = bool(self.settings.enterprise.policy_sync_url)
        if not has_learning and not has_policy:
            return

        async def _sync_loop() -> None:
            from daari.gateway.request_log import log_gateway_event

            try:
                while True:
                    await asyncio.sleep(interval)
                    if has_learning:
                        await self.sync_org_learning_profile_once()
                    if has_policy:
                        try:
                            from daari.enterprise.policy_sync import sync_policy_once

                            # Blocking httpx fetch — keep it off the event loop so
                            # in-flight gateway requests don't stall on the IdP.
                            status = await asyncio.to_thread(
                                sync_policy_once,
                                self.settings,
                                self.router,
                                persist=False,
                            )
                            if not status.get("ok"):
                                log_gateway_event(
                                    "policy_sync_skipped",
                                    {"reason": status.get("reason", "unknown")},
                                )
                        except Exception as exc:
                            log_gateway_event(
                                "policy_sync_failed",
                                {"error": f"{type(exc).__name__}: {exc}"},
                            )
            except asyncio.CancelledError:
                return

        self.org_learning_sync_task = asyncio.create_task(_sync_loop())

    async def stop_org_learning_sync(self) -> None:
        if self.org_learning_sync_task is None:
            return
        self.org_learning_sync_task.cancel()
        try:
            await self.org_learning_sync_task
        except asyncio.CancelledError:
            pass
        self.org_learning_sync_task = None

    def start_retention_sweep(self) -> None:
        if not self.settings.observability.retention.enabled:
            return
        if self.retention_task is not None and not self.retention_task.done():
            return

        async def _sweep_loop() -> None:
            from daari.observability.retention import RETENTION_SWEEP_SECONDS, run_sweep

            try:
                while True:
                    await asyncio.to_thread(run_sweep, self.settings)
                    await asyncio.sleep(RETENTION_SWEEP_SECONDS)
            except asyncio.CancelledError:
                return

        self.retention_task = asyncio.create_task(_sweep_loop())

    async def stop_retention_sweep(self) -> None:
        if self.retention_task is None:
            return
        self.retention_task.cancel()
        try:
            await self.retention_task
        except asyncio.CancelledError:
            pass
        self.retention_task = None

    async def aclose_upstream_clients(self) -> None:
        """Close pooled httpx clients on shutdown (#971)."""
        from daari.gateway import (
            decisions,
            images,
            moderations,
            rerank,
            speech,
            systemone,
            transcriptions,
        )

        await speech.aclose_http()
        await transcriptions.aclose_http()
        await moderations.aclose_http()
        await rerank.aclose_http()
        await images.aclose_http()
        await systemone.aclose_http()
        await decisions.aclose_http()
        from daari.gateway import extractions as extractions_mod

        await extractions_mod.aclose_http()
        router = self.router
        for name in ("ollama_l3", "ollama_l4", "ollama_l5", "org_pool_executor"):
            executor = getattr(router, name, None)
            aclose = getattr(executor, "aclose", None)
            if aclose is not None:
                await aclose()
        frontier = getattr(router, "frontier", None)
        if frontier is not None:
            aclose = getattr(frontier, "aclose", None)
            if aclose is not None:
                await aclose()
            for slot in getattr(frontier, "slots", None) or []:
                executor = getattr(slot, "executor", None)
                aclose = getattr(executor, "aclose", None)
                if aclose is not None:
                    await aclose()
        embedder = getattr(getattr(self, "semantic_cache", None), "embedder", None)
        aclose = getattr(embedder, "aclose", None)
        if aclose is not None:
            await aclose()

    @classmethod
    def from_settings(cls, settings: Settings) -> AppContext:
        from daari.router.http_pool import pool_limits_from_settings

        l0_path = settings.l0_cache_path
        l1_path = settings.l1_cache_path
        context_path = settings.context_store_path
        if settings.enterprise.enabled and settings.enterprise.resolved_org_id:
            l0_path = resolve_org_scoped_path(l0_path, settings.enterprise, leaf="l0")
            l1_path = resolve_org_scoped_path(l1_path, settings.enterprise, leaf="l1")
            context_path = resolve_org_scoped_path(context_path, settings.enterprise, leaf="ccs")
        org_cache_client: OrgCacheClient | None = None
        org_learning_client: OrgLearningClient | None = None
        pool_limits = pool_limits_from_settings(settings)
        if settings.enterprise.shared_cache_url:
            org_cache_client = OrgCacheClient(
                base_url=settings.enterprise.shared_cache_url,
                token=settings.enterprise.shared_cache_token,
                timeout_seconds=settings.enterprise.shared_cache_timeout_seconds,
                enabled=True,
                embedder=OllamaEmbedder(
                    settings.ollama.base_url,
                    settings.cache.l1.embedding_model,
                    cache_size=settings.cache.l1.embed_cache_size,
                    pool_limits=pool_limits,
                    retry=RetryPolicy.from_settings(settings.upstream.retry),
                ),
                similarity_threshold=settings.cache.l1.similarity_threshold,
            )
        learning_enabled = (
            settings.enterprise.learning_enabled or settings.enterprise.learning.enabled
        )
        if learning_enabled and settings.enterprise.learning_url:
            org_learning_client = OrgLearningClient(
                base_url=settings.enterprise.learning_url,
                token=settings.enterprise.learning_token or settings.enterprise.org_token,
                timeout_seconds=settings.enterprise.learning_timeout_seconds,
                enabled=True,
            )
        cache = _build_l0_cache(settings, l0_path)
        embedder = OllamaEmbedder(
            base_url=settings.ollama.base_url.rstrip("/"),
            model=settings.cache.l1.embedding_model,
            cache_size=settings.cache.l1.embed_cache_size,
            pool_limits=pool_limits,
            retry=RetryPolicy.from_settings(settings.upstream.retry),
        )
        semantic_cache = _build_l1_cache(settings, l1_path, embedder)
        command_context = cls._build_command_context_store(settings, context_path)
        upstream = settings.upstream
        local_retry = RetryPolicy.from_settings(upstream.retry)
        local_timeout = upstream.local_timeout_seconds

        def tier_executor(tier: str, ollama_model: str) -> OllamaExecutor | MLXExecutor:
            # MLX backend (issue #97): tiers mapped in mlx.models are served by
            # mlx_lm.server; the rest stay on Ollama.
            timeout = settings.models.timeout_for(tier, local_timeout)
            mlx_model = settings.mlx.models.get(tier) if settings.mlx.enabled else None
            if mlx_model:
                return MLXExecutor(
                    base_url=settings.mlx.base_url.rstrip("/"),
                    default_model=mlx_model,
                    tier=tier,
                    timeout=timeout,
                    retry=local_retry,
                    pool_limits=pool_limits,
                )
            return OllamaExecutor(
                base_url=settings.ollama.base_url.rstrip("/"),
                default_model=ollama_model,
                tier=tier,
                timeout=timeout,
                retry=local_retry,
                pool_limits=pool_limits,
            )

        ollama_l3 = tier_executor("L3", settings.models.l3)
        ollama_l4 = tier_executor("L4", settings.models.l4)
        ollama_l5 = tier_executor("L5", settings.models.l5)
        org_pool_executor: OllamaExecutor | MLXExecutor | None = None
        org_pool_cfg = settings.routing.org_pool
        if org_pool_cfg.enabled and org_pool_cfg.base_url.strip():
            org_tier = org_pool_cfg.tier or "L5-org"
            org_pool_executor = OllamaExecutor(
                base_url=org_pool_cfg.base_url.rstrip("/"),
                default_model=org_pool_cfg.model or settings.models.l5,
                tier=org_tier,
                timeout=settings.models.timeout_for(org_tier, local_timeout),
                retry=local_retry,
                pool_limits=pool_limits,
            )
        from daari.router.frontier_pool import build_frontier_pool
        from daari.router.local_pool import build_local_pool

        local_pool = build_local_pool(settings)

        # Issue #109: FrontierPool duck-types FrontierExecutor.execute and
        # adds ordered failover + weighted key rotation + circuit breakers.
        # Scalar frontier.* fields remain the single-provider shorthand.
        frontier = build_frontier_pool(settings)
        shell_executor = ShellExecutor(timeout_seconds=settings.tools.timeout_seconds)
        policy = PolicyEngine(
            allow_patterns=settings.tools.allow,
            block_patterns=settings.tools.block,
            unknown=settings.tools.unknown,
        )
        providers = ProviderRegistry()
        providers.register(
            CallableProvider(
                id="ollama:l3",
                tier="L3",
                execute_fn=lambda request, executor=ollama_l3: executor.execute(request),
            )
        )
        providers.register(
            CallableProvider(
                id="ollama:l4",
                tier="L4",
                execute_fn=lambda request, executor=ollama_l4: executor.execute(request),
            )
        )
        providers.register(
            CallableProvider(
                id="ollama:l5",
                tier="L5",
                execute_fn=lambda request, executor=ollama_l5: executor.execute(request),
            )
        )
        providers.register(SourcegraphProvider(base_url=settings.integrations.sourcegraph.url))
        providers.register(GitHubEnterpriseProvider(base_url=settings.integrations.ghe.url))
        providers.register(GitLabProvider(base_url=settings.integrations.gitlab.url))
        # F5 live sources (issue #120): Open-Meteo / wttr.in / generic REST.
        from daari.providers.live_sources import (
            build_live_providers,
            live_triggers,
            load_sources_config,
        )

        sources_cfg = load_sources_config()
        for live_provider in build_live_providers(sources_cfg):
            providers.register(live_provider)
        from daari.enterprise.postgres_audit import audit_log_from_settings
        from daari.gateway.mcp_guardrails import McpGuardrails
        from daari.gateway.mcp_policy import (
            McpServerPolicy,
            McpServerToolSubset,
            McpToolPolicy,
            _server_tools_block,
        )
        from daari.providers.mcp_egress import build_mcp_providers

        egress_guardrails = McpGuardrails.from_settings(
            settings, audit=audit_log_from_settings(settings), transport="egress"
        )
        mcp_egress = getattr(settings.integrations, "mcp_egress", None)
        metrics = Metrics()
        if egress_guardrails.engine is not None:
            egress_guardrails.engine.metrics = metrics
        if bool(getattr(settings.observability, "team_metrics", False)):
            metrics.configure_team_metrics(enabled=True, allowed=frozenset())
        if bool(getattr(settings.observability, "key_metrics", False)):
            metrics.configure_key_metrics(
                enabled=True,
                max_keys=int(getattr(settings.observability, "key_metrics_max_keys", 100) or 100),
            )
        mcp_providers = build_mcp_providers(
            settings.integrations.mcp_servers,
            egress_guardrails,
            tool_search=settings.integrations.mcp_tool_search,
            embedder=embedder,
            tool_policy=McpToolPolicy.from_mapping(settings.integrations.mcp_policy),
            server_policy=McpServerPolicy.from_mapping(
                getattr(settings.integrations.mcp_policy, "servers", None)
            ),
            server_tools=McpServerToolSubset.from_mapping(
                _server_tools_block(settings.integrations.mcp_policy)
            ),
            allow_private_networks=bool(getattr(mcp_egress, "allow_private_networks", False)),
            retry=RetryPolicy.from_settings(settings.upstream.retry),
            failure_threshold=int(getattr(mcp_egress, "failure_threshold", 3) or 3),
            cooldown_seconds=float(getattr(mcp_egress, "cooldown_seconds", 30.0) or 30.0),
            metrics=metrics,
            settings=settings,
        )
        mcp_triggers: dict[str, list[str]] = {}
        for mcp_provider in mcp_providers:
            providers.register(mcp_provider)
            mcp_triggers[mcp_provider.id] = list(mcp_provider.server.triggers)
        # The cache is built before metrics exist; it only needs them to count
        # verification vetoes (#168).
        semantic_cache.metrics = metrics
        # Same for the executors, which only need metrics to count retries (#159).
        for executor in (ollama_l3, ollama_l4, ollama_l5, org_pool_executor):
            if executor is not None:
                executor.metrics = metrics
        for slot in getattr(frontier, "slots", []) or []:
            slot.executor.metrics = metrics
        if (
            settings.observability.backend == "postgres"
            and settings.observability.postgres_url.strip()
        ):
            from daari.observability.postgres_trace import PostgresTraceStore
            from daari.observability.postgres_usage import PostgresUsageLedger

            usage_ledger = PostgresUsageLedger(
                settings.observability.postgres_url,
                enabled=settings.usage.enabled,
            )
            trace_store = PostgresTraceStore(
                settings.observability.postgres_url,
                enabled=settings.trace.enabled,
                max_entries=settings.trace.max_entries,
            )
        else:
            usage_ledger = UsageLedger(
                path=settings.usage_ledger_path,
                enabled=settings.usage.enabled,
            )
            trace_store = TraceStore(
                path=settings.trace_store_path,
                enabled=settings.trace.enabled,
                max_entries=settings.trace.max_entries,
            )
        from daari.learning.feedback import FeedbackStore

        feedback_store = FeedbackStore(
            settings.feedback_store_path,
            enabled=settings.learning.enabled,
            max_rows=settings.learning.max_rows,
        )
        example_store = None
        if settings.learning.capture_examples:
            from daari.learning.examples import ExampleStore

            example_store = ExampleStore(
                settings.example_store_path,
                max_rows=settings.learning.examples_max_rows,
            )
        from daari.router.model_profile import ModelProfileStore, WarmModelTracker

        model_profile_store = ModelProfileStore()
        warm_tracker = (
            WarmModelTracker(settings.ollama.base_url.rstrip("/"))
            if settings.routing.warm_model_preference
            else None
        )
        learned_router = None
        if settings.routing.learned_router:
            from daari.learning.router_model import LearnedRouter

            learned_router = LearnedRouter(
                settings.learning.router_model_path,
                min_samples=settings.learning.router_min_samples,
            )
        tuner = None
        if settings.learning.auto_tune and settings.learning.enabled:
            from daari.learning.tuner import RoutingTuner

            tuner = RoutingTuner(
                feedback_store,
                base_threshold=settings.routing.confidence_threshold,
                min_samples=settings.learning.tuner_min_samples,
            )
        router = Router(
            cache=cache,
            semantic_cache=semantic_cache,
            command_context=command_context,
            ollama_l3=ollama_l3,
            ollama_l4=ollama_l4,
            ollama_l5=ollama_l5,
            metrics=metrics,
            frontier=frontier,
            shell_executor=shell_executor,
            policy=policy,
            provider_registry=providers,
            model_preference=settings.routing.prefer,
            model_weights=settings.models.weights,
            integration_triggers={
                "integration:sourcegraph": settings.integrations.sourcegraph.triggers,
                "integration:ghe": settings.integrations.ghe.triggers,
                "integration:gitlab": settings.integrations.gitlab.triggers,
                **live_triggers(sources_cfg),
                **mcp_triggers,
            },
            skills_system_prefix=settings.skills_system_prefix,
            org_cache_client=org_cache_client,
            org_learning_client=org_learning_client,
            org_learning_enabled=learning_enabled,
            usage_ledger=usage_ledger,
            category_policies=dict(settings.routing.category_policies),
            signal_overrides=list(settings.routing.signal_overrides or []),
            trace_store=trace_store,
            feedback_store=feedback_store,
            tuner=tuner,
            example_store=example_store,
            l1_shadow_sample_rate=settings.cache.l1.shadow_sample_rate,
            tier_shadow_sample_rate=settings.routing.shadow_sample_rate,
            tier_shadow_compare_tier=settings.routing.shadow_compare_tier,
            tier_shadow_daily_usd=settings.routing.shadow_daily_usd,
            shadow_rules=list(settings.routing.shadow_rules or []),
            model_profile_store=model_profile_store,
            warm_tracker=warm_tracker,
            learned_router=learned_router,
            latency_budget_ms=settings.routing.latency_budget_ms,
            request_deadline_seconds=settings.upstream.request_deadline_seconds,
            ttft_aware=settings.routing.ttft_aware,
            ttft_percentile=settings.routing.ttft_percentile,
            ttft_min_samples=settings.routing.ttft_min_samples,
            frontier_daily_budget_usd=settings.frontier.daily_budget_usd,
            frontier_monthly_budget_usd=settings.frontier.monthly_budget_usd,
            frontier_soft_budget_ratio=settings.frontier.soft_budget_ratio,
            frontier_price_per_1k_tokens=settings.frontier.price_per_1k_tokens,
            pricing=settings.pricing,
            frontier_scrub_pii=settings.frontier.scrub_pii,
            frontier_slim_prompts=settings.frontier.slim_prompts,
            frontier_max_history=settings.frontier.max_history_messages,
            frontier_enabled=settings.frontier.enabled,
            confidence_threshold=settings.routing.confidence_threshold,
            l1_draft_threshold=settings.cache.l1.draft_threshold,
            context_optimizer_enabled=settings.context_optimizer.enabled,
            context_max_history=settings.context_optimizer.max_history_messages,
            context_squeeze_whitespace=settings.context_optimizer.squeeze_whitespace,
            context_compact=settings.context_optimizer.compact,
            stream_fallback_continue=bool(
                getattr(settings.routing, "stream_fallback_continue", False)
            ),
            compact_to_fit_enabled=settings.routing.compact_to_fit.enabled,
            compact_to_fit_max_messages=settings.routing.compact_to_fit.max_messages,
            compact_to_fit_max_tokens=settings.routing.compact_to_fit.max_tokens,
            frontier_compress=settings.frontier.compress_context,
            frontier_compress_ratio=settings.frontier.compress_target_ratio,
            max_tier_for_chat=settings.routing.max_tier_for_chat,
            guardrails=_guardrails_from_settings(settings),
            guardrail_profiles=_guardrail_profiles_from_settings(settings),
            audit=audit_log_from_settings(settings),
            boundaries=_boundaries_from_settings(settings, embedder=embedder),
            capability_catalog=_catalog_from_settings(settings),
            otel_enabled=bool(settings.observability.otel),
            otel_include_request_tags=bool(
                getattr(settings.observability, "otel_include_request_tags", False)
            ),
            otel_include_user_agent=bool(
                getattr(settings.observability, "otel_include_user_agent", False)
            ),
            org_pool=org_pool_executor,
            local_pool=local_pool,
            local_pool_frontier_fallback=bool(
                getattr(getattr(settings.routing, "local_pool", None), "frontier_fallback", False)
            ),
            virtual_models=dict(getattr(settings.routing, "virtual_models", None) or {}),
            virtual_model_selection=str(
                getattr(settings.routing, "virtual_model_selection", "ordered") or "ordered"
            ),
            virtual_model_latency_slo_ms=dict(
                getattr(settings.routing, "virtual_model_latency_slo_ms", None) or {}
            ),
            virtual_classify_settings=settings,
            reasoning_effort_escalation=settings.routing.reasoning_effort_escalation,
            stall_escalation=settings.routing.stall_escalation.enabled,
            stall_repeats=settings.routing.stall_escalation.repeats,
            stall_window=settings.routing.stall_escalation.window,
            phase_routing=settings.routing.phase_routing.enabled,
            phase_window=settings.routing.phase_routing.window,
            phase_map={
                "explore": settings.routing.phase_routing.explore,
                "implement": settings.routing.phase_routing.implement,
                "verify": settings.routing.phase_routing.verify,
            },
            session_affinity=settings.routing.session_affinity,
            session_affinity_ttl_seconds=settings.routing.session_affinity_ttl_seconds,
            session_affinity_redis_url=(
                settings.cache.redis_url if settings.cache.backend == "redis" else None
            ),
            session_affinity_redis_timeout_seconds=float(
                getattr(settings.cache, "redis_timeout_seconds", 2.0) or 2.0
            ),
            classify_user_turn=settings.routing.classify_user_turn,
            classify_user_turn_agents=settings.routing.classify_user_turn_agents,
            harness_aware_profile=settings.routing.harness_aware_profile,
            context_window_escalation=settings.routing.context_window_escalation,
            context_window_buffer=settings.routing.context_window_escalation_buffer,
            context_windows=dict(settings.routing.context_windows or {}),
            decision_classifier_enabled=settings.routing.decision_classifier.enabled,
            systemone_base_url=str(getattr(settings.systemone, "base_url", "") or ""),
            systemone_api_key=str(getattr(settings.systemone, "api_key", "") or ""),
            decision_classifier_model=settings.routing.decision_classifier.model,
            decision_classifier_timeout_seconds=settings.routing.decision_classifier.timeout_seconds,
            decision_classifier_agent_turns=settings.routing.decision_classifier.agent_turns,
            models_lifecycle=dict(settings.models.lifecycle or {}),
        )
        from daari.security.egress_url import resolve_trusted_custom_hosts

        # Lt-fetch shares frontier trusted-host allowlist for SSRF exceptions (#2676).
        router.live_fetch_trusted_custom_hosts = resolve_trusted_custom_hosts(
            getattr(settings.frontier, "trusted_custom_hosts", None)
        )
        from daari.observability.spend import install_spend_hook, spend_ledger_from_settings

        spend_ledger = spend_ledger_from_settings(settings)
        router.spend_ledger = spend_ledger
        install_spend_hook(usage_ledger, spend_ledger)
        from daari.observability.performance_alerts import performance_ledger_from_settings

        router.performance_ledger = performance_ledger_from_settings(settings)

        def _note_server_error(_status: object) -> None:
            try:
                router.performance_ledger.record(error=True)
            except Exception:
                return

        router.metrics.performance_observer = _note_server_error
        if settings.observability.otel or settings.observability.otlp_logs:
            from daari.observability.otel import configure_providers

            configure_providers(
                otlp_logs=bool(settings.observability.otlp_logs),
                traces=bool(settings.observability.otel),
            )
        from daari.gateway.batches import BatchStore
        from daari.gateway.files import FileStore
        from daari.gateway.mcp_activity import McpActivityRegistry
        from daari.gateway.mcp_tasks import McpTaskStore

        mcp_task_store = None
        if settings.integrations.mcp_tasks.enabled:
            mcp_task_store = McpTaskStore(
                settings.integrations.mcp_tasks.path,
                metrics=getattr(router, "metrics", None),
            )
        mcp_activity = McpActivityRegistry()
        pg_url = (settings.observability.postgres_url or "").strip()
        file_store = None
        if settings.files.enabled:
            if getattr(settings.files, "backend", "sqlite") == "postgres" and pg_url:
                from daari.gateway.postgres_files import PostgresFileStore

                file_store = PostgresFileStore(
                    pg_url,
                    max_bytes=settings.files.max_bytes,
                    retention_days=settings.files.retention_days,
                    max_total_bytes=settings.files.max_total_bytes,
                )
            else:
                file_store = FileStore(
                    settings.files_store_path,
                    max_bytes=settings.files.max_bytes,
                    retention_days=settings.files.retention_days,
                    max_total_bytes=settings.files.max_total_bytes,
                )
        if settings.batches.enabled:
            if getattr(settings.batches, "backend", "sqlite") == "postgres" and pg_url:
                from daari.gateway.postgres_batches import PostgresBatchStore

                batch_store = PostgresBatchStore(
                    pg_url,
                    file_store=file_store,
                    yield_to_interactive=settings.batches.yield_to_interactive,
                    idle_poll_seconds=settings.batches.idle_poll_seconds,
                    claim_ttl_seconds=int(getattr(settings.batches, "claim_ttl_seconds", 90) or 90),
                )
            else:
                batch_store = BatchStore(
                    file_store=file_store,
                    path=settings.batches_store_path,
                    yield_to_interactive=settings.batches.yield_to_interactive,
                    idle_poll_seconds=settings.batches.idle_poll_seconds,
                )
        else:
            batch_store = BatchStore(
                file_store=file_store,
                path=None,
                yield_to_interactive=settings.batches.yield_to_interactive,
                idle_poll_seconds=settings.batches.idle_poll_seconds,
            )
        from daari.observability.batch_webhooks import apply_batch_webhook_settings

        apply_batch_webhook_settings(batch_store, settings, metrics=metrics)
        context = cls(
            settings=settings,
            cache=cache,
            semantic_cache=semantic_cache,
            command_context=command_context,
            ollama_l3=ollama_l3,
            ollama_l4=ollama_l4,
            ollama_l5=ollama_l5,
            frontier=frontier,
            shell_executor=shell_executor,
            policy=policy,
            providers=providers,
            metrics=metrics,
            router=router,
            org_cache_client=org_cache_client,
            org_learning_client=org_learning_client,
            local_pool=local_pool,
            mcp_task_store=mcp_task_store,
            mcp_activity=mcp_activity,
            batch_store=batch_store,
            file_store=file_store,
        )
        from daari.router.breaker_inventory import inventory_from_ctx

        metrics.breaker_inventory_fn = lambda ctx=context: inventory_from_ctx(ctx)
        context.sync_org_learning_profile_startup()
        return context
