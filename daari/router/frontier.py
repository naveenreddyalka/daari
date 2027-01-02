from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from typing import Any, AsyncIterator

import httpx

from daari.gateway.internal import DaariMeta, InternalRequest, InternalResponse
from daari.gateway.provider_prefs import (
    TEE_SUFFIX,
    as_openrouter_payload,
    has_tee_suffix,
    is_openrouter_base,
    server_tool_fees,
    usage_cost_and_cache,
)
from daari.observability.tokens import nested_agent_usages, openai_token_usage
from daari.router.anthropic_messages import (
    anthropic_headers_for_request,
    anthropic_messages_path,
    anthropic_tool_event_from_sse_data,
    apply_anthropic_version_content_compat,
    apply_anthropic_version_sampling_compat,
    apply_fable_mythos_52_thinking_strip,
    apply_thinking_binding_drop_block,
    enforce_advisor_model_for_52,
    enforce_computer_toolset_for_52,
    forwarded_inference_geo,
    infer_frontier_kind,
    is_claude_api_compatible,
    request_has_thinking_blocks,
    text_delta_from_sse_data,
    text_from_anthropic_content,
    to_anthropic_payload,
)
from daari.gateway.content import signed_anthropic_content_blocks
from daari.router.openai_encrypted_reasoning import (
    messages_to_responses_input,
    output_items_from_responses_output,
    reasoning_encrypted_from_responses_output,
    text_from_responses_output,
    tool_calls_from_responses_output,
    wants_gpt_62_developer_cache_placement,
    wants_openai_encrypted_reasoning,
)
from daari.router.param_compat import (
    FrontierParamCompat,
    FrontierParamCompatResult,
    apply_frontier_param_compat,
)
from daari.router.retry import RetryPolicy, provider_request_id, run_upstream


# Stream events: plain str for text, or a dict tagged for tool-call relay (#934).
FrontierStreamEvent = str | dict[str, Any]

# OpenAI Codex PAT (`at-…`) inference host (openai/codex CHATGPT_CODEX_BASE_URL).
DEFAULT_CODEX_BASE_URL = "https://chatgpt.com/backend-api/codex"
CODEX_PAT_PREFIX = "at-"


def is_codex_pat(api_key: str | None) -> bool:
    """True when the credential is a Codex personal access token (`at-…`)."""
    return bool(api_key) and str(api_key).startswith(CODEX_PAT_PREFIX)


def resolve_frontier_base_url(
    api_key: str | None,
    *,
    base_url: str,
    codex_base_url: str | None = None,
) -> str:
    """Pick L6 host: Codex PATs use ``codex_base_url``, others keep ``base_url``.

    Empty ``codex_base_url`` opts out of the rewrite (Portkey-parity routing
    disabled). ``None`` uses :data:`DEFAULT_CODEX_BASE_URL`.
    """
    configured = (base_url or "").rstrip("/")
    if not is_codex_pat(api_key):
        return configured
    if codex_base_url is None:
        return DEFAULT_CODEX_BASE_URL.rstrip("/")
    override = str(codex_base_url).strip().rstrip("/")
    if not override:
        return configured
    return override


# Dedicated fast-mode bucket headers (Anthropic, 2026-10-15). Nothing else is copied.
ANTHROPIC_FAST_RATE_HEADERS = (
    "anthropic-fast-input-tokens-limit",
    "anthropic-fast-input-tokens-remaining",
    "anthropic-fast-input-tokens-reset",
    "anthropic-fast-output-tokens-limit",
    "anthropic-fast-output-tokens-remaining",
    "anthropic-fast-output-tokens-reset",
)


def _keeps_existing_warning(warning: str | None) -> bool:
    """Budget, quota, and rate-limit warnings outrank speed_ignored."""
    if not warning:
        return False
    text = warning.lower()
    return "budget" in text or "quota" in text or "rate_limit" in text or "rate-limit" in text


def note_frontier_http_failure(response: Any) -> None:
    """Record a non-2xx frontier response, including a provider request id when sent."""
    status = getattr(response, "status_code", None)
    if not isinstance(status, int) or 200 <= status < 300:
        return
    from daari.gateway.request_log import log_gateway_event

    payload: dict[str, Any] = {"status": status}
    request_id = provider_request_id(getattr(response, "headers", None))
    if request_id:
        payload["provider_request_id"] = request_id
    log_gateway_event("frontier_http_error", payload)


def is_openai_service_tier_restriction(response: Any) -> bool:
    """True for org/project service_tier policy 400s (OpenAI Oct 2026).

    Scoped to ``error.param == service_tier`` (or message/code mentioning
    service_tier). Other 400s must not trigger a degrade retry (#1867).
    """
    if getattr(response, "status_code", None) != 400:
        return False
    body: Any = None
    json_fn = getattr(response, "json", None)
    if callable(json_fn):
        try:
            body = json_fn()
        except Exception:
            body = None
    if not isinstance(body, dict):
        return False
    error = body.get("error")
    if not isinstance(error, dict):
        return False
    param = error.get("param")
    if isinstance(param, str) and param.strip().lower() == "service_tier":
        return True
    code = str(error.get("code") or "").lower()
    message = str(error.get("message") or "").lower()
    return "service_tier" in code or "service_tier" in message


def _openai_response_service_tier(data: dict[str, Any]) -> str | None:
    """Actual tier from an OpenAI chat/completions body, if present."""
    raw = data.get("service_tier")
    if isinstance(raw, str) and raw.strip():
        return raw.strip().lower()
    return None


def anthropic_fast_rate_headers(headers: httpx.Headers) -> dict[str, str]:
    """Allowlist of fast-mode rate-limit headers present on an upstream response."""
    found: dict[str, str] = {}
    for name in ANTHROPIC_FAST_RATE_HEADERS:
        value = headers.get(name)
        if value is None or not str(value).strip():
            continue
        found[name] = str(value)
    return found


def _tool_calls_from_anthropic_content(content: Any) -> list[dict[str, Any]] | None:
    """Convert Anthropic tool_use blocks to OpenAI-shaped tool_calls."""
    if not isinstance(content, list):
        return None
    calls: list[dict[str, Any]] = []
    for block in content:
        if not isinstance(block, dict) or block.get("type") != "tool_use":
            continue
        arguments = block.get("input")
        if not isinstance(arguments, str):
            arguments = json.dumps(arguments or {})
        calls.append(
            {
                "id": block.get("id") or f"call_{len(calls)}",
                "type": "function",
                "function": {
                    "name": block.get("name") or "",
                    "arguments": arguments,
                },
            }
        )
    return calls or None


def _anthropic_usage_speed(data: dict[str, Any]) -> str | None:
    usage = data.get("usage") if isinstance(data, dict) else None
    if not isinstance(usage, dict):
        return None
    speed = usage.get("speed")
    if not isinstance(speed, str):
        return None
    key = speed.strip().lower()
    if key in {"fast", "standard"}:
        return key
    return None


def _anthropic_usage_inference_geo(data: dict[str, Any]) -> str | None:
    usage = data.get("usage") if isinstance(data, dict) else None
    if not isinstance(usage, dict):
        return None
    geo = usage.get("inference_geo")
    if not isinstance(geo, str) or not geo.strip():
        return None
    return geo.strip().lower()


def _remember_anthropic_stream_usage(executor: FrontierExecutor, event: dict[str, Any]) -> None:
    """Keep message_start usage.speed, else the message_delta fallback (#1737)."""
    event_type = event.get("type")
    if event_type == "message_start":
        message = event.get("message")
        if not isinstance(message, dict):
            return
        usage = message.get("usage") if isinstance(message.get("usage"), dict) else {}
        speed = _anthropic_usage_speed(message)
        if speed:
            executor.last_stream_usage_speed = speed
        geo = _anthropic_usage_inference_geo(message)
        if geo:
            executor.last_stream_usage_inference_geo = geo
        _remember_stream_token_counts(executor, usage, prefer_output=False)
        return
    if event_type == "message_delta":
        usage = event.get("usage") if isinstance(event.get("usage"), dict) else {}
        if not executor.last_stream_usage_speed:
            speed = _anthropic_usage_speed(event)
            if speed:
                executor.last_stream_usage_speed = speed
        if not getattr(executor, "last_stream_usage_inference_geo", None):
            geo = _anthropic_usage_inference_geo(event)
            if geo:
                executor.last_stream_usage_inference_geo = geo
        _remember_stream_token_counts(executor, usage, prefer_output=True)


def _remember_stream_token_counts(
    executor: FrontierExecutor,
    usage: dict[str, Any],
    *,
    prefer_output: bool,
) -> None:
    raw_in = usage.get("input_tokens")
    if raw_in is None:
        raw_in = usage.get("prompt_tokens")
    raw_out = usage.get("output_tokens")
    if raw_out is None:
        raw_out = usage.get("completion_tokens")
    if isinstance(raw_in, int) and not isinstance(raw_in, bool):
        if executor.last_stream_input_tokens is None or prefer_output:
            executor.last_stream_input_tokens = raw_in
    if isinstance(raw_out, int) and not isinstance(raw_out, bool):
        if executor.last_stream_output_tokens is None or prefer_output:
            executor.last_stream_output_tokens = raw_out
    if isinstance(usage.get("iterations"), list):
        from daari.observability.tokens import openai_token_usage

        merged = dict(usage)
        if "input_tokens" not in merged and "prompt_tokens" not in merged:
            if getattr(executor, "last_stream_input_tokens", None) is not None:
                merged["input_tokens"] = executor.last_stream_input_tokens
        if "output_tokens" not in merged and "completion_tokens" not in merged:
            if getattr(executor, "last_stream_output_tokens", None) is not None:
                merged["output_tokens"] = executor.last_stream_output_tokens
        billed_in, billed_out, estimated = openai_token_usage({"usage": merged}, 0, "")
        if not estimated:
            executor.last_stream_input_tokens = billed_in
            executor.last_stream_output_tokens = billed_out
    # Cache dims from Anthropic (cache_creation_*) or OpenAI (cache_write_tokens) (#1865).
    _, cached, write = usage_cost_and_cache({"usage": usage})
    if cached is not None:
        if executor.last_stream_cached_tokens is None or prefer_output:
            executor.last_stream_cached_tokens = cached
    if write:
        if executor.last_stream_cache_write_tokens is None or prefer_output:
            executor.last_stream_cache_write_tokens = write


def _remember_openai_stream_usage(executor: FrontierExecutor, chunk: dict[str, Any]) -> None:
    """Keep final-chunk usage (stream_options.include_usage) for L6 stream billing (#1865)."""
    tier = _openai_response_service_tier(chunk)
    if tier is not None:
        executor.last_stream_service_tier = tier
    usage = chunk.get("usage") if isinstance(chunk.get("usage"), dict) else None
    if usage is None:
        return
    _remember_stream_token_counts(executor, usage, prefer_output=True)


def _responses_incomplete_finish_reason(response_obj: Any) -> str | None:
    """OpenAI Responses ``incomplete_details.reason`` → chat finish_reason (#2331)."""
    if not isinstance(response_obj, dict):
        return None
    details = response_obj.get("incomplete_details")
    reason = details.get("reason") if isinstance(details, dict) else None
    if not isinstance(reason, str) or not reason.strip():
        return "stop" if response_obj.get("status") == "completed" else None
    token = reason.strip().lower()
    return {"max_output_tokens": "length", "content_filter": "content_filter"}.get(token, token)


@dataclass
class FrontierExecutor:
    base_url: str
    default_model: str
    api_key: str | None = None
    provider: str = "openai"
    timeout: float = 120.0
    # Trust PRD T2a: mark the stable system prefix for provider-side prompt
    # caching. Anthropic needs explicit cache_control; OpenAI caches stable
    # prefixes automatically, so no payload change is needed there.
    prompt_cache: bool = True
    # Portkey-style Anthropic top-level auto caching (#2221).
    auto_caching: bool = False
    # Preserved-thinking drop_block default (#2196); mirrors frontier setting.
    thinking_binding_drop_block: bool = True
    # Codex PAT (`at-…`) override host; empty string disables rewrite (#2112).
    codex_base_url: str | None = None
    # Exact allowlisted custom hostnames for private/VPC frontier URLs (#2529).
    trusted_custom_hosts: tuple[str, ...] = ()
    egress_resolver: Any | None = None
    transport: httpx.AsyncBaseTransport | None = None
    retry: RetryPolicy | None = None
    metrics: Any = None
    pool_limits: Any = None
    # Effective table (builtin ∪ frontier.param_compat); None → builtin only.
    param_compat_table: dict[str, FrontierParamCompat] | None = None
    _http: httpx.AsyncClient | None = field(default=None, init=False, repr=False)
    _http_base_url: str | None = field(default=None, init=False, repr=False)
    last_param_compat: FrontierParamCompatResult | None = field(
        default=None, init=False, repr=False
    )
    last_fast_rate_headers: dict[str, str] = field(default_factory=dict, init=False, repr=False)
    last_fast_degraded: bool = field(default=False, init=False, repr=False)
    last_service_tier_degraded: bool = field(default=False, init=False, repr=False)
    last_stream_service_tier: str | None = field(default=None, init=False, repr=False)
    last_stream_usage_inference_geo: str | None = field(default=None, init=False, repr=False)
    last_stream_forwarded_inference_geo: str | None = field(
        default=None, init=False, repr=False
    )

    def effective_base_url(self) -> str:
        return resolve_frontier_base_url(
            self.api_key,
            base_url=self.base_url,
            codex_base_url=self.codex_base_url,
        )

    def _remember_fast_rate_headers(self, response: Any) -> None:
        headers = getattr(response, "headers", None)
        if not self._is_anthropic() or headers is None:
            self.last_fast_rate_headers = {}
            return
        self.last_fast_rate_headers = anthropic_fast_rate_headers(headers)

    def _ensure_egress_url_allowed(self, target: str) -> None:
        from daari.gateway.request_log import log_gateway_event
        from daari.security.egress_url import EgressUrlBlocked, validate_egress_url

        try:
            validate_egress_url(
                target,
                trusted_custom_hosts=self.trusted_custom_hosts,
                resolver=self.egress_resolver,
                skip_dns_for_non_ip=(
                    self.transport is not None and self.egress_resolver is None
                ),
            )
        except EgressUrlBlocked as exc:
            log_gateway_event(
                "frontier_egress_url_blocked",
                {
                    "provider": self.provider,
                    "base_url": target,
                    "error": str(exc),
                },
            )
            raise

    def _client(self) -> httpx.AsyncClient:
        target = self.effective_base_url()
        self._ensure_egress_url_allowed(target)
        if (
            self._http is None
            or getattr(self._http, "is_closed", False)
            or self._http_base_url != target
        ):
            from daari.router.http_pool import PoolLimits, build_async_client

            self._http = build_async_client(
                httpx,
                base_url=target,
                limits=self.pool_limits or PoolLimits(),
                transport=self.transport,
            )
            self._http_base_url = target
        return self._http

    async def aclose(self) -> None:
        if self._http is not None and not getattr(self._http, "is_closed", True):
            await self._http.aclose()
        self._http = None
        self._http_base_url = None

    def _system_as_developer(self) -> bool:
        """True when this slot's model needs chat ``system``→``developer`` (#2385)."""
        from daari.router.param_compat import lookup_frontier_param_compat

        entry = lookup_frontier_param_compat(
            self.default_model, table=self.param_compat_table
        )
        if entry is not None:
            return bool(entry.system_as_developer)
        return wants_gpt_62_developer_cache_placement(self.default_model)

    def _build_messages(self, request: InternalRequest) -> list[dict[str, Any]]:
        as_developer = self._system_as_developer()
        messages: list[dict[str, Any]] = []
        for message in request.messages:
            if message.anthropic_system_extras and message.content is None:
                continue
            role = message.role
            if as_developer and role == "system":
                role = "developer"
            entry: dict[str, Any] = {"role": role}
            if message.tool_calls:
                entry["tool_calls"] = message.tool_calls
            if message.images or message.audio:
                parts: list[dict[str, Any]] = []
                if message.content:
                    parts.append({"type": "text", "text": message.content})
                for image in message.images:
                    url = image.as_data_url()
                    if url:
                        parts.append({"type": "image_url", "image_url": {"url": url}})
                for clip in message.audio:
                    parts.append(clip.as_openai_part())
                entry["content"] = parts
            elif message.content is not None:
                entry["content"] = message.content
            messages.append(entry)
        return messages

    def _is_anthropic(self) -> bool:
        return infer_frontier_kind(self.provider, self.base_url) == "anthropic"

    def note_ignored_speed(self, request: InternalRequest, meta: DaariMeta) -> None:
        """Warn when the client set speed and this slot will not forward it."""
        speed = getattr(getattr(request, "sampling", None), "speed", None)
        if not isinstance(speed, str) or not speed.strip() or self._is_anthropic():
            return
        from daari.gateway.request_log import log_gateway_event

        log_gateway_event(
            "speed_ignored",
            {"speed": speed.strip(), "provider": self.provider},
        )
        if _keeps_existing_warning(meta.warning):
            return
        meta.warning = "speed_ignored"

    def _apply_degrade_note(self, target: Any, *, active: bool, note: str) -> None:
        if not active:
            return
        existing = getattr(target, "warning", None)
        if existing and note in str(existing):
            return
        target.warning = f"{existing}; {note}" if existing else note

    def apply_fast_degraded_warning(self, target: Any) -> None:
        """Copy stream degrade notes onto meta or a stream outcome."""
        self._apply_degrade_note(
            target, active=self.last_fast_degraded, note="fast_degraded_to_standard"
        )
        self.apply_service_tier_degraded_warning(target)

    def apply_service_tier_degraded_warning(self, target: Any) -> None:
        """Copy the OpenAI service_tier degrade note onto meta or stream outcome."""
        self._apply_degrade_note(
            target,
            active=self.last_service_tier_degraded,
            note="service_tier_degraded",
        )

    def _openai_payload(self, request: InternalRequest, *, stream: bool) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "model": self.default_model,
            "messages": self._build_messages(request),
            "stream": stream,
            **request.sampling.openai_payload(),
        }
        if request.temperature is not None:
            payload["temperature"] = request.temperature
        # Final-chunk usage (incl. cache_write_tokens) for stream billing (#1865).
        if stream:
            options = payload.get("stream_options")
            if not isinstance(options, dict):
                options = {}
            else:
                options = dict(options)
            options["include_usage"] = True
            payload["stream_options"] = options
        # Stream and non-stream must both forward tools (#1006). tool_choice
        # already arrives via sampling.openai_payload().
        if request.tools:
            payload["tools"] = request.tools
        compaction_trigger = getattr(request.sampling, "compaction_trigger", None)
        if compaction_trigger is not None:
            payload["compaction_trigger"] = compaction_trigger
        if request.provider is not None and (
            self.provider == "openrouter" or is_openrouter_base(self.base_url)
        ):
            payload["provider"] = as_openrouter_payload(request.provider)
        self._run_param_compat(payload, has_tools=bool(request.tools))
        if (
            getattr(request.meta, "tee_slug", False)
            and (self.provider == "openrouter" or is_openrouter_base(self.base_url))
            and not has_tee_suffix(payload.get("model"))
        ):
            payload["model"] = f"{payload['model']}{TEE_SUFFIX}"
        return payload

    def _openai_responses_payload(
        self, request: InternalRequest, *, stream: bool
    ) -> dict[str, Any]:
        """Responses body that requests + replays ``reasoning.encrypted_content`` (#2214)."""
        # store:false is hardcoded; GPT-6.2+ needs leading developer for cache (#2376).
        as_developer = wants_gpt_62_developer_cache_placement(self.default_model)
        payload: dict[str, Any] = {
            "model": self.default_model,
            "input": messages_to_responses_input(
                request.messages, system_as_developer=as_developer
            ),
            "stream": stream,
            "store": False,
            "include": ["reasoning.encrypted_content"],
        }
        # Per-turn guidance stays top-level so it does not pad the cache prefix (#2376).
        per_turn = getattr(request.meta, "responses_instructions", None)
        if isinstance(per_turn, str) and per_turn.strip():
            payload["instructions"] = per_turn
        sampling = request.sampling.openai_payload()
        # Chat-only knobs that Responses rejects or ignores.
        for key in ("stream_options", "n", "logprobs", "top_logprobs"):
            sampling.pop(key, None)
        # reasoning_effort → nested reasoning.effort for Responses.
        effort = sampling.pop("reasoning_effort", None)
        if isinstance(effort, str) and effort.strip():
            payload["reasoning"] = {"effort": effort.strip()}
        payload.update(sampling)
        # Responses-only: forward client truncation unchanged (#2215).
        truncation = getattr(request.sampling, "truncation", None)
        if truncation in {"auto", "disabled"}:
            payload["truncation"] = truncation
        # OpenRouter ResponsesContextManagement — forward verbatim (#2464).
        context_management = getattr(request.sampling, "context_management", None)
        if isinstance(context_management, list) and context_management:
            payload["context_management"] = context_management
        # Codex compaction_trigger — forward verbatim on Responses (#2514).
        compaction_trigger = getattr(request.sampling, "compaction_trigger", None)
        if compaction_trigger is not None:
            payload["compaction_trigger"] = compaction_trigger
        if request.temperature is not None:
            payload["temperature"] = request.temperature
        if request.tools:
            # OpenAI function tools on Responses use a flatter shape when possible;
            # pass through chat tools and let the API coerce common forms.
            payload["tools"] = request.tools
        if request.provider is not None and (
            self.provider == "openrouter" or is_openrouter_base(self.base_url)
        ):
            payload["provider"] = as_openrouter_payload(request.provider)
        self._run_param_compat(payload, has_tools=bool(request.tools))
        if (
            getattr(request.meta, "tee_slug", False)
            and (self.provider == "openrouter" or is_openrouter_base(self.base_url))
            and not has_tee_suffix(payload.get("model"))
        ):
            payload["model"] = f"{payload['model']}{TEE_SUFFIX}"
        return payload

    def _uses_openai_responses_encrypted(self, request: InternalRequest) -> bool:
        return not self._is_anthropic() and wants_openai_encrypted_reasoning(request)

    def _anthropic_payload(self, request: InternalRequest, *, stream: bool) -> dict[str, Any]:
        """Build L6 Anthropic Messages body with version + model param-compat (#1849)."""
        # Mid-conversation leave from Fable/Mythos 5.2: drop their thinking first (#2205).
        apply_fable_mythos_52_thinking_strip(
            request, to_model=self.default_model, metrics=self.metrics
        )
        # Legacy computer_* tools 400 on 5.2 outside Bedrock (#2206).
        enforce_computer_toolset_for_52(
            request.tools,
            model=self.default_model,
            base_url=self.effective_base_url(),
        )
        # Fable/Mythos 5.2 executor accepts only 5.2 advisors (#2223).
        enforce_advisor_model_for_52(request.tools, model=self.default_model)
        payload = to_anthropic_payload(
            request,
            model=self.default_model,
            stream=stream,
            prompt_cache=self.prompt_cache,
            auto_caching=self.auto_caching,
            metrics=self.metrics,
        )
        # Bridge OpenAI reasoning_effort into param_compat for Claude 5.5 none→
        # thinking disabled (#2188). Stripped again after compat (not an Anthropic field).
        effort = getattr(request.sampling, "reasoning_effort", None)
        if isinstance(effort, str) and effort.strip() and "reasoning_effort" not in payload:
            payload["reasoning_effort"] = effort.strip().lower()
        version_drops = apply_anthropic_version_sampling_compat(
            payload, request.meta.anthropic_version
        )
        content_kinds = apply_anthropic_version_content_compat(
            payload, request.meta.anthropic_version
        )
        compat = self._run_param_compat(payload, has_tools=bool(request.tools))
        payload.pop("reasoning_effort", None)
        if getattr(request.meta, "inference_geo", None) is not None:
            forwarded = (
                forwarded_inference_geo(request.meta, self.default_model)
                if is_claude_api_compatible(self.provider, self.effective_base_url())
                else None
            )
            # Residency must survive param_compat stripping.
            if forwarded is None:
                payload.pop("inference_geo", None)
            else:
                payload["inference_geo"] = forwarded
                if "inference_geo" in compat.dropped_params:
                    compat.dropped_params.remove("inference_geo")
        for name in version_drops:
            if name not in compat.dropped_params:
                compat.dropped_params.append(name)
            note = (
                f"{name} is not supported under anthropic-version "
                f"{request.meta.anthropic_version or '2026-10-21'} and was omitted"
            )
            if note not in compat.warnings:
                compat.warnings.append(note)
        if version_drops:
            # Operators need a Prom signal for clients still sending dead knobs (#1869).
            if self.metrics is not None and hasattr(self.metrics, "record_soft_warning"):
                self.metrics.record_soft_warning("anthropic_sampling_stripped")
            from daari.gateway.request_log import log_gateway_event

            log_gateway_event(
                "anthropic_sampling_stripped",
                {
                    "params": list(version_drops),
                    "anthropic_version": request.meta.anthropic_version,
                    "request_id": getattr(request.meta, "request_id", None),
                },
            )
        if content_kinds:
            # Same Prom/soft_warning + client-visible warning path as sampling (#1891/#1917).
            from daari.gateway.request_log import log_gateway_event

            for kind in content_kinds:
                if kind not in compat.warnings:
                    compat.warnings.append(kind)
                if self.metrics is not None and hasattr(self.metrics, "record_soft_warning"):
                    self.metrics.record_soft_warning(kind)
                log_gateway_event(
                    kind,
                    {
                        "anthropic_version": request.meta.anthropic_version,
                        "request_id": getattr(request.meta, "request_id", None),
                    },
                )
        # After param_compat: adaptive strip / Haiku remap would wipe block_binding (#2196).
        apply_thinking_binding_drop_block(
            payload,
            self.default_model,
            enabled=self.thinking_binding_drop_block,
            has_thinking_blocks=request_has_thinking_blocks(request),
        )
        return payload

    def _run_param_compat(
        self, payload: dict[str, Any], *, has_tools: bool
    ) -> FrontierParamCompatResult:
        """Strip/coerce unsupported knobs; stash result for daari_meta (#1129/#1173)."""
        compat = apply_frontier_param_compat(
            payload,
            self.default_model,
            has_tools=has_tools,
            table=self.param_compat_table,
        )
        self.last_param_compat = compat
        if compat.tools_transport_warned:
            from daari.gateway.request_log import log_gateway_event

            log_gateway_event(
                "frontier.tools_transport",
                {
                    "model": self.default_model,
                    "transport": "responses",
                    "path": "/chat/completions",
                },
            )
        return compat

    def _apply_param_compat_meta(self, meta: DaariMeta) -> None:
        """Attach dropped/coerced frontier param notes to daari_meta (#1129)."""
        compat = self.last_param_compat
        if compat is None:
            return
        if compat.dropped_params:
            existing = list(meta.dropped_params or [])
            for name in compat.dropped_params:
                if name not in existing:
                    existing.append(name)
            meta.dropped_params = existing
        if compat.warnings:
            notes = "; ".join(compat.warnings)
            meta.warning = f"{meta.warning}; {notes}" if meta.warning else notes

    def _openai_headers(self) -> dict[str, str]:
        from daari.observability.otel import inject_trace_headers

        if self.provider == "openrouter" or is_openrouter_base(self.base_url):
            from daari.router.openrouter import openrouter_headers

            return inject_trace_headers(openrouter_headers(self.api_key or ""))
        return inject_trace_headers({"Authorization": f"Bearer {self.api_key}"})

    def _openai_headers_for_request(self, request: InternalRequest) -> dict[str, str]:
        """OpenAI headers plus Responses multi-agent beta when requested (#1478)."""
        headers = dict(self._openai_headers())
        multi = getattr(request.sampling, "multi_agent", None)
        if isinstance(multi, dict) and multi.get("enabled"):
            existing = str(headers.get("OpenAI-Beta") or "").strip()
            tag = "responses_multi_agent=v1"
            headers["OpenAI-Beta"] = f"{existing}, {tag}" if existing else tag
        return headers

    async def stream(
        self,
        request: InternalRequest,
        *,
        escalated_from: str | None = None,
        local_confidence: float | None = None,
    ) -> AsyncIterator[FrontierStreamEvent]:
        """Relay upstream SSE as text deltas and tool-call events (#934).

        Text chunks are plain ``str``. Tool-call chunks are dicts:
        ``{"tool_calls": [...]}`` (OpenAI delta shape) or
        ``{"anthropic_event": {...}}`` (native Anthropic tool SSE payload).
        """
        if not self.api_key:
            raise RuntimeError("frontier API key not configured")

        self.last_stream_usage_speed = None
        self.last_stream_input_tokens = None
        self.last_stream_output_tokens = None
        self.last_stream_cached_tokens = None
        self.last_stream_cache_write_tokens = None
        self.last_stream_service_tier = None
        self.last_stream_usage_inference_geo = None
        self.last_stream_forwarded_inference_geo = None
        self.last_fast_rate_headers = {}
        self.last_fast_degraded = False
        self.last_service_tier_degraded = False

        uses_responses = False
        if self._is_anthropic():
            payload = self._anthropic_payload(request, stream=True)
            self.last_stream_forwarded_inference_geo = payload.get("inference_geo")
            from daari.observability.otel import inject_trace_headers

            headers = inject_trace_headers(
                anthropic_headers_for_request(
                    self.api_key,
                    request,
                    model=self.default_model,
                    thinking_binding_drop_block=self.thinking_binding_drop_block,
                )
            )
            path = anthropic_messages_path(self.base_url)
        elif self._uses_openai_responses_encrypted(request):
            uses_responses = True
            payload = self._openai_responses_payload(request, stream=True)
            headers = self._openai_headers_for_request(request)
            path = "/responses"
        else:
            payload = self._openai_payload(request, stream=True)
            headers = self._openai_headers_for_request(request)
            path = "/chat/completions"

        from daari.router.deadline import (
            aiter_with_ttft_deadline,
            deadline_bounded_stream,
            guard_upstream,
        )

        guard_upstream("L6")
        degraded_fast = False
        degraded_service_tier = False
        while True:
            async with deadline_bounded_stream(
                self._client(),
                "POST",
                path,
                json=payload,
                headers=headers,
                timeout=self.timeout,
            ) as response:
                if (
                    self._is_anthropic()
                    and payload.get("speed") == "fast"
                    and not degraded_fast
                    and response.status_code in {429, 529}
                ):
                    note_frontier_http_failure(response)
                    degraded_fast = True
                    payload["speed"] = "standard"
                    self.last_fast_degraded = True
                    if self.metrics is not None and hasattr(self.metrics, "record_soft_warning"):
                        self.metrics.record_soft_warning("fast_degraded_to_standard")
                    continue
                if (
                    not self._is_anthropic()
                    and payload.get("service_tier")
                    and not degraded_service_tier
                    and is_openai_service_tier_restriction(response)
                ):
                    # 400 is not run_upstream-retryable — loop once without tier.
                    note_frontier_http_failure(response)
                    degraded_service_tier = True
                    payload.pop("service_tier", None)
                    self.last_service_tier_degraded = True
                    if self.metrics is not None and hasattr(self.metrics, "record_soft_warning"):
                        self.metrics.record_soft_warning("service_tier_degraded")
                    continue
                note_frontier_http_failure(response)
                response.raise_for_status()
                self._remember_fast_rate_headers(response)
                tool_block_open = False
                had_output = False
                saw_terminal = False
                from daari.router.stream_terminal import (
                    StreamTerminalError,
                    is_abort_finish_reason,
                )

                async for line in aiter_with_ttft_deadline(response.aiter_lines()):
                    if self._is_anthropic():
                        if not line.startswith("data:"):
                            continue
                        data = line[len("data:") :].strip()
                        if not data:
                            continue
                        try:
                            parsed = json.loads(data)
                        except ValueError:
                            parsed = None
                        if isinstance(parsed, dict):
                            _remember_anthropic_stream_usage(self, parsed)
                            event_type = parsed.get("type")
                            if event_type == "message_delta":
                                stop = (parsed.get("delta") or {}).get("stop_reason")
                                if isinstance(stop, str) and stop.strip():
                                    saw_terminal = True
                                    if is_abort_finish_reason(stop):
                                        raise StreamTerminalError(
                                            "abort",
                                            detail="upstream stop_reason=abort",
                                        )
                                    # Typed terminal event so the router can
                                    # mirror the real stop reason (#2331).
                                    terminal: dict[str, Any] = {"finish_reason": stop.strip()}
                                    details = (parsed.get("delta") or {}).get("stop_details")
                                    if isinstance(details, dict):
                                        terminal["stop_details"] = dict(details)
                                    yield terminal
                            elif event_type == "message_stop":
                                saw_terminal = True
                        tool_event = anthropic_tool_event_from_sse_data(data)
                        if tool_event is not None:
                            event_type = tool_event.get("type")
                            if event_type == "content_block_start":
                                tool_block_open = True
                                had_output = True
                                yield {"anthropic_event": tool_event}
                            elif event_type == "content_block_delta":
                                had_output = True
                                yield {"anthropic_event": tool_event}
                            elif event_type == "content_block_stop" and tool_block_open:
                                tool_block_open = False
                                yield {"anthropic_event": tool_event}
                            continue
                        delta = text_delta_from_sse_data(data)
                        if delta:
                            had_output = True
                            yield delta
                        continue
                    if not line.startswith("data:"):
                        continue
                    data = line[len("data:") :].strip()
                    if not data:
                        continue
                    if data == "[DONE]":
                        continue
                    try:
                        chunk = json.loads(data)
                    except ValueError:
                        continue
                    if uses_responses and isinstance(chunk, dict):
                        event_type = chunk.get("type")
                        if event_type == "response.output_item.done":
                            item = chunk.get("item") or {}
                            if (
                                isinstance(item, dict)
                                and item.get("type") == "reasoning"
                                and isinstance(item.get("encrypted_content"), str)
                                and item["encrypted_content"].strip()
                            ):
                                yield {"reasoning_encrypted": item["encrypted_content"].strip()}
                            elif isinstance(item, dict) and item.get("type") == "function_call":
                                had_output = True
                                yield {
                                    "tool_calls": [
                                        {
                                            "id": item.get("call_id")
                                            or item.get("id")
                                            or "call_unknown",
                                            "type": "function",
                                            "function": {
                                                "name": item.get("name") or "",
                                                "arguments": item.get("arguments") or "{}",
                                            },
                                        }
                                    ]
                                }
                            continue
                        if event_type == "response.output_text.delta":
                            delta_text = chunk.get("delta")
                            if isinstance(delta_text, str) and delta_text:
                                had_output = True
                                yield delta_text
                            continue
                        if event_type in {"response.completed", "response.incomplete"}:
                            saw_terminal = True
                            response_obj = chunk.get("response") or {}
                            usage = response_obj.get("usage")
                            if isinstance(usage, dict):
                                _remember_openai_stream_usage(self, {"usage": usage, "choices": []})
                            incomplete = _responses_incomplete_finish_reason(response_obj)
                            if incomplete is not None:
                                yield {"finish_reason": incomplete}
                            continue
                        continue
                    if isinstance(chunk, dict):
                        _remember_openai_stream_usage(self, chunk)
                    for choice in chunk.get("choices", []):
                        raw_finish = choice.get("finish_reason")
                        if isinstance(raw_finish, str) and raw_finish.strip():
                            saw_terminal = True
                            if is_abort_finish_reason(raw_finish):
                                raise StreamTerminalError(
                                    "abort",
                                    detail="upstream finish_reason=abort",
                                )
                        delta_obj = choice.get("delta") or {}
                        tool_calls = delta_obj.get("tool_calls")
                        if tool_calls:
                            had_output = True
                            yield {"tool_calls": tool_calls}
                        text = delta_obj.get("content")
                        if text:
                            had_output = True
                            yield text
                        refusal = delta_obj.get("refusal")
                        if isinstance(refusal, str) and refusal:
                            had_output = True
                            yield {"refusal": refusal}
                        if isinstance(raw_finish, str) and raw_finish.strip():
                            yield {"finish_reason": raw_finish.strip()}
                # Chat/completions (+ Anthropic messages): abort / missing terminal
                # fail visibly so mid-stream failover can run (#2241). Responses
                # WS terminal rules stay out of scope.
                if not uses_responses and had_output and not saw_terminal:
                    raise StreamTerminalError(
                        "missing_finish_reason",
                        detail="stream ended without terminal finish_reason",
                    )
                return

    async def execute(
        self,
        request: InternalRequest,
        *,
        escalated_from: str,
        local_confidence: float,
    ) -> InternalResponse:
        if not self.api_key:
            raise RuntimeError("frontier API key not configured")

        model = self.default_model
        started = time.perf_counter()
        anthropic = self._is_anthropic()
        uses_responses = False
        if anthropic:
            payload = self._anthropic_payload(request, stream=False)
            from daari.observability.otel import inject_trace_headers

            headers = inject_trace_headers(
                anthropic_headers_for_request(
                    self.api_key,
                    request,
                    model=self.default_model,
                    thinking_binding_drop_block=self.thinking_binding_drop_block,
                )
            )
            path = anthropic_messages_path(self.base_url)
        elif self._uses_openai_responses_encrypted(request):
            uses_responses = True
            payload = self._openai_responses_payload(request, stream=False)
            headers = self._openai_headers_for_request(request)
            path = "/responses"
        else:
            payload = self._openai_payload(request, stream=False)
            headers = self._openai_headers_for_request(request)
            path = "/chat/completions"

        from daari.router.deadline import nonstream_timeout

        timeout = nonstream_timeout(self.timeout, "L6")
        degraded_fast = False
        degraded_service_tier = False
        self.last_fast_rate_headers = {}
        self.last_service_tier_degraded = False

        async def attempt() -> dict[str, Any]:
            nonlocal degraded_fast, degraded_service_tier
            response = await self._client().post(
                path, json=payload, headers=headers, timeout=timeout
            )
            if (
                anthropic
                and payload.get("speed") == "fast"
                and not degraded_fast
                and response.status_code in {429, 529}
            ):
                degraded_fast = True
                payload["speed"] = "standard"
            if (
                not anthropic
                and payload.get("service_tier")
                and not degraded_service_tier
                and is_openai_service_tier_restriction(response)
            ):
                # 400 is not run_upstream-retryable — one inline retry without tier.
                note_frontier_http_failure(response)
                degraded_service_tier = True
                self.last_service_tier_degraded = True
                payload.pop("service_tier", None)
                response = await self._client().post(
                    path, json=payload, headers=headers, timeout=timeout
                )
            note_frontier_http_failure(response)
            response.raise_for_status()
            self._remember_fast_rate_headers(response)
            return response.json()

        data = await run_upstream(
            attempt,
            upstream=f"frontier:{self.provider}",
            policy=self.retry,
            timeout=timeout,
            metrics=self.metrics,
        )
        reasoning_encrypted = None
        output_items = None
        chat_annotations = None
        finish_reason = "stop"
        anthropic_content = None
        stop_details = None
        incomplete_content = None
        context_management = None
        usage_iterations = None
        anthropic_message_id = None
        anthropic_diagnostics = None
        anthropic_has_diagnostics = False
        refusal = None
        if anthropic:
            raw_id = data.get("id")
            if isinstance(raw_id, str) and raw_id.strip():
                anthropic_message_id = raw_id.strip()
            if "diagnostics" in data:
                anthropic_has_diagnostics = True
                raw_diagnostics = data.get("diagnostics")
                anthropic_diagnostics = (
                    dict(raw_diagnostics) if isinstance(raw_diagnostics, dict) else raw_diagnostics
                )
            if isinstance(data.get("context_management"), dict):
                context_management = dict(data["context_management"])
            raw_usage = data.get("usage")
            if isinstance(raw_usage, dict) and isinstance(raw_usage.get("iterations"), list):
                usage_iterations = list(raw_usage["iterations"])
            content = text_from_anthropic_content(data.get("content"))
            anthropic_content = signed_anthropic_content_blocks(data.get("content"))
            tool_calls = _tool_calls_from_anthropic_content(data.get("content"))
            from daari.router.anthropic_messages import anthropic_stop_to_finish_reason

            finish_reason = anthropic_stop_to_finish_reason(data.get("stop_reason"))
            if tool_calls and finish_reason == "stop":
                finish_reason = "tool_calls"
            raw_details = data.get("stop_details")
            if isinstance(raw_details, dict):
                stop_details = dict(raw_details)
            raw_incomplete = data.get("incomplete_content")
            if isinstance(raw_incomplete, list):
                incomplete_content = [
                    dict(item) for item in raw_incomplete if isinstance(item, dict)
                ]
        elif uses_responses:
            output = data.get("output")
            content = text_from_responses_output(output)
            tool_calls = tool_calls_from_responses_output(output)
            reasoning_encrypted = reasoning_encrypted_from_responses_output(output)
            output_items = output_items_from_responses_output(output)
            if tool_calls:
                finish_reason = "tool_calls"
            status = data.get("status")
            if status == "incomplete":
                incomplete = data.get("incomplete_details") or {}
                if incomplete.get("reason") == "max_output_tokens":
                    finish_reason = "length"
        else:
            choice = (data.get("choices") or [{}])[0]
            message = choice.get("message", {})
            content = message.get("content", "") or ""
            tool_calls = message.get("tool_calls")
            finish_reason = "tool_calls" if tool_calls else (choice.get("finish_reason") or "stop")
            from daari.gateway.openai import normalize_chat_annotations

            from daari.router.stream_terminal import refusal_text

            chat_annotations = normalize_chat_annotations(message.get("annotations"))
            refusal = refusal_text(message.get("refusal"))
        latency_ms = int((time.perf_counter() - started) * 1000)
        prompt_chars = sum(len(message.content or "") for message in request.messages)
        input_tokens, output_tokens, estimated = openai_token_usage(data, prompt_chars, content)
        cost_usd, cached_tokens, cache_write_tokens = usage_cost_and_cache(data)
        pricing = None
        try:
            from daari.config.settings import get_settings

            pricing = getattr(get_settings(), "pricing", None)
        except Exception:
            pricing = None
        tool_cost, tool_usage = server_tool_fees(data, pricing=pricing)
        agent_usage = nested_agent_usages(data) or None
        provider_prefs = (
            as_openrouter_payload(request.provider) if request.provider is not None else None
        )
        upstream_tier = None if anthropic else _openai_response_service_tier(data)
        if anthropic:
            billed_tier = request.sampling.service_tier
        else:
            billed_tier = upstream_tier
            if billed_tier is None and not degraded_service_tier:
                billed_tier = request.sampling.service_tier
        reported_geo = _anthropic_usage_inference_geo(data) if anthropic else None
        forwarded_geo = payload.get("inference_geo") if anthropic else None
        meta = DaariMeta(
            tier="L6",
            cache_hit=False,
            executor="frontier",
            provider_id=self.provider,
            latency_ms=latency_ms,
            model=model,
            confidence=local_confidence,
            escalated_from=escalated_from,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            usage_estimated=estimated,
            cost_usd=cost_usd,
            tool_cost_usd=tool_cost or None,
            tool_usage=tool_usage or None,
            cached_tokens=cached_tokens,
            cache_write_tokens=cache_write_tokens or None,
            provider_prefs=provider_prefs,
            daari_cost_usd=0.0,
            service_tier=billed_tier,
            service_tier_from_upstream=upstream_tier is not None,
            agent_usage=agent_usage,
            usage_speed=_anthropic_usage_speed(data) if anthropic else None,
            inference_geo=getattr(request.meta, "inference_geo", None),
            usage_inference_geo=reported_geo,
            billed_inference_geo=reported_geo or forwarded_geo,
        )
        gate_warning = getattr(request.sampling, "gate_warning", None)
        if gate_warning:
            existing = meta.warning
            meta.warning = f"{existing}; {gate_warning}" if existing else gate_warning
        if degraded_fast:
            note = "fast_degraded_to_standard"
            existing = meta.warning
            meta.warning = f"{existing}; {note}" if existing else note
            if self.metrics is not None and hasattr(self.metrics, "record_soft_warning"):
                self.metrics.record_soft_warning(note)
        if degraded_service_tier:
            note = "service_tier_degraded"
            existing = meta.warning
            meta.warning = f"{existing}; {note}" if existing else note
            if self.metrics is not None and hasattr(self.metrics, "record_soft_warning"):
                self.metrics.record_soft_warning(note)
        self._apply_param_compat_meta(meta)
        from daari.gateway.sampling import merge_gated_dropped_params

        merge_gated_dropped_params(request.sampling, meta)
        if anthropic and getattr(request.sampling, "compaction_trigger", None) is not None:
            dropped = list(meta.dropped_params or [])
            if "compaction_trigger" not in dropped:
                dropped.append("compaction_trigger")
            meta.dropped_params = dropped
        self.note_ignored_speed(request, meta)
        return InternalResponse(
            content=content or "",
            model=model,
            finish_reason=finish_reason,
            tool_calls=tool_calls if tool_calls else None,
            daari_meta=meta,
            reasoning_encrypted=reasoning_encrypted,
            refusal=refusal,
            output_items=output_items,
            annotations=chat_annotations if chat_annotations else None,
            anthropic_content=anthropic_content,
            stop_details=stop_details,
            incomplete_content=incomplete_content,
            anthropic_context_management=context_management,
            anthropic_usage_iterations=usage_iterations,
            anthropic_message_id=anthropic_message_id,
            anthropic_diagnostics=anthropic_diagnostics,
            anthropic_has_diagnostics=anthropic_has_diagnostics,
        )
