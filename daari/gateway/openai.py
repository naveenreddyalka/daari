from __future__ import annotations

import asyncio
import json
import time
import uuid
from collections.abc import AsyncIterator
from typing import Any

import httpx
from fastapi import APIRouter, File, Form, Header, HTTPException, Request, UploadFile
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field

from daari.config.project import apply_profile_to_meta, load_project_profile
from daari.gateway.client_errors import (
    backend_unavailable_message,
    linked_billing_refusal_response,
    previous_response_id_rejected,
    request_deadline_response,
    overload_json_response,
    overload_stream_frame,
    routing_failure_detail,
    safe_detail,
)
from daari.gateway.anthropic import fast_rate_headers_for_client
from daari.gateway.base import GatewayAdapter
from daari.gateway.cost_tier import apply_cost_tier
from daari.gateway.content import (
    content_to_text,
    extract_audio,
    extract_images,
    sanitize_messages_for_ollama,
)
from daari.gateway.internal import (
    InternalRequest,
    InternalResponse,
    Message,
    RequestMeta,
)
from daari.gateway.provider_prefs import (
    as_openrouter_payload,
    configured_frontier_slots,
    require_zdr_slot,
    ProvisionalProvidersUnavailable,
    RegionUnavailable,
    ZdrRetentionConflict,
    ZdrSafetyRetentionUnavailable,
    ZdrUnavailable,
    TeeUnavailable,
    note_zdr_retention_conflict,
    require_zdr_retention_ok,
    require_zdr_safety_retention_ok,
)
from daari.gateway.sampling import SamplingParams
from daari.gateway.cost_headers import (
    DeferredHeadersStreamingResponse,
    StreamOutcome,
    response_cost_headers,
    stream_cached_tokens,
)
from daari.gateway.embeddings_api import (
    compute_embeddings,
    embedding_texts,
    openai_embeddings_payload,
    resolve_embedding_model,
)
from daari.gateway.disconnect import (
    ClientDisconnected,
    await_unless_disconnected,
    note_request_cancelled,
)
from daari.gateway.streaming import stream_with_keepalive
from daari.gateway.request_log import log_gateway_event
from daari.router.deadline import RequestDeadlineExceeded
from daari.observability.tokens import estimate_tokens, response_token_usage
from daari.router.router import AppContext
from daari.security.egress_url import EgressUrlBlocked
from daari.router.capabilities import UnsupportedCapability
from daari.gateway.sampling import WebSearchUnavailable
from daari.router.local_pool import BackendUnavailable, CloudEgressBlocked
from daari.router.anthropic_messages import (
    AdvisorModelRejected,
    LegacyComputerToolRejected,
)

OPENAI_SSE_HEADERS = {
    "Cache-Control": "no-cache",
    "Connection": "keep-alive",
    "X-Accel-Buffering": "no",
}


def _web_search_unavailable_response(exc: WebSearchUnavailable) -> JSONResponse:
    """Map web_search fail-closed reasons to gateway status codes (#1295)."""
    reason = exc.reason or "web_search_required"
    if (
        reason == "no_frontier"
        or reason.startswith("tier_cap:")
        or reason == "frontier_not_allowed"
    ):
        status = 403
    elif reason == "frontier_budget_exceeded":
        status = 402
    elif reason == "frontier_disabled":
        status = 501
    else:
        status = 422
    return JSONResponse(
        status_code=status,
        content={
            "error": {
                "type": "web_search_unavailable",
                "code": reason,
                "message": str(exc),
            }
        },
    )


# Leads the message list when tools are stripped (issue #1). Must be the first
# system instruction so small local models don't mimic tool use described later
# in the client's own system prompt.
NO_TOOLS_HINT = (
    "IMPORTANT: You have NO tools available. Any tool, function, or capability "
    "descriptions elsewhere in this conversation are inactive and must be ignored. "
    "Respond in plain natural language only. Do not call tools, do not return JSON "
    "tool calls, and do not narrate or pretend to use tools."
)

# Backward-compat alias (pre-issue-#1 name).
PLAIN_TEXT_HINT = NO_TOOLS_HINT


def normalize_chat_annotations(raw: Any) -> list[Any]:
    """Preserve OpenRouter/OpenAI chat annotations for batch round-trip (#2542).

    Known ``type`` values (``file``, ``url_citation``, ``web_search_citation``)
    and unknown future types are kept opaquely. ``None`` becomes ``[]`` so the
    wire shape never emits ``null`` where clients expect a list.
    """
    if raw is None:
        return []
    if not isinstance(raw, list):
        return []
    out: list[Any] = []
    for item in raw:
        if isinstance(item, dict):
            out.append(dict(item))
        else:
            out.append(item)
    return out


class ChatMessage(BaseModel):
    model_config = ConfigDict(extra="ignore")

    role: str
    content: str | list[dict[str, Any]] | dict[str, Any] | None = None
    tool_calls: list[Any] | None = None
    # OpenRouter chat dialect: assistant reasoning text (#2283).
    reasoning: str | None = None
    # OpenAI / DeepSeek / llama.cpp assistant reasoning channel (#2299).
    reasoning_content: str | None = None
    # OpenRouter ChatAnnotation variants on assistant messages (#2542).
    annotations: list[Any] | None = None


class EmbeddingsRequest(BaseModel):
    model: str = ""
    input: str | list[str]
    # Stable end-user id for spend attribution / chargeback (#1172).
    user: str | None = None


class ChatCompletionRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    model: str
    messages: list[ChatMessage]
    temperature: float | None = None
    tools: list[Any] | None = None
    stream: bool = False
    stream_options: dict[str, Any] | None = None
    # Declared so they reach SamplingParams instead of being dropped by
    # extra="ignore" (#161). Kept permissive: a client sending an odd shape used
    # to be ignored, and turning that into a 422 would trade silence for a hard
    # failure. SamplingParams validates and discards what it cannot use.
    max_tokens: Any | None = None
    max_completion_tokens: Any | None = None
    top_p: Any | None = None
    stop: Any | None = None
    seed: Any | None = None
    frequency_penalty: Any | None = None
    presence_penalty: Any | None = None
    response_format: Any | None = None
    tool_choice: Any | None = None
    n: Any | None = None
    logprobs: Any | None = None
    # Agent SDK sampling knobs (#940). Same #161 pattern — declare so they
    # reach SamplingParams instead of vanishing under extra="ignore".
    parallel_tool_calls: Any | None = None
    logit_bias: Any | None = None
    top_logprobs: Any | None = None
    # Remaining OpenAI chat knobs (#1007). Same #161 pattern.
    store: Any | None = None
    metadata: Any | None = None
    prediction: Any | None = None
    modalities: Any | None = None
    audio: Any | None = None
    verbosity: Any | None = None
    web_search_options: Any | None = None
    # OpenRouter `provider` object (G2 / #224). extra="ignore" would drop it.
    provider: Any | None = None
    # OpenAI reasoning_effort (o-series / gpt-5 clients). Same #161 pattern (#297).
    reasoning_effort: Any | None = None
    # OpenRouter reasoning object (effort / max_tokens / exclude / enabled) (#2283).
    reasoning: Any | None = None
    # Stable end-user id. Used as a session key when routing.session_affinity is on.
    user: str | None = None
    # OpenRouter Auto `cost_tier` / `plugins: [{id: auto-router}]` (#388).
    cost_tier: str | None = None
    plugins: list[Any] | None = None
    # OpenAI/OpenRouter service_tier (flex|standard|priority|fast). Same #161
    # pattern — declare so it reaches SamplingParams (#1005).
    service_tier: str | None = None
    # Anthropic top-level cache_control when L6 bridges OpenAI→Claude (#2221).
    cache_control: Any | None = None
    # OpenRouter deferred tool protocol — honesty via dropped_params on chat (#2392).
    deferred_tools: Any | None = None
    # Responses-only chain id. Declared so extra="ignore" cannot drop it (#2420).
    previous_response_id: str | None = None
    # Codex compaction_trigger on chat-completions bridge (#2514).
    compaction_trigger: Any | None = None
    # Anthropic linked billing when chat escalates to Claude L6 (#2403).
    billing_policy: Any | None = None


def _to_internal_messages(messages: list[ChatMessage]) -> list[Message]:
    internal: list[Message] = []
    for message in messages:
        text = content_to_text(message.content)
        images = extract_images(message.content)
        audio = extract_audio(message.content)
        role = message.role
        if role == "developer":
            role = "system"
        if role == "assistant" and not text and not message.tool_calls:
            continue
        if role in {"user", "system"} and not text and not images and not audio:
            continue
        internal.append(
            Message(
                role=role,
                content=text,
                tool_calls=message.tool_calls,
                images=images,
                audio=audio,
            )
        )
    return internal


def _prepare_internal_request(
    body: ChatCompletionRequest,
    *,
    default_model: str,
    meta: RequestMeta,
    tools_mode: str | None = None,
) -> InternalRequest:
    """Normalize Cursor/BYOK payloads for local text chat.

    Ask vs Agent split (issue #2 / ADR-0004): a request with tool_calls or tool
    role messages in history is an active agent loop — tools pass through
    untouched. Fresh tool-bearing requests (Cursor Ask) keep the strip + hint
    behavior. `X-Daari-Tools: passthrough|strip` overrides the detection.
    """
    sampling = SamplingParams.from_openai_body(body.model_dump())
    messages = _to_internal_messages(body.messages)
    user_messages = sum(1 for message in messages if message.role == "user")
    if user_messages == 0:
        raw_types = [
            {
                "role": message.role,
                "content_type": type(message.content).__name__,
                "block_types": [
                    block.get("type")
                    for block in (message.content if isinstance(message.content, list) else [])
                    if isinstance(block, dict)
                ],
            }
            for message in body.messages
        ]
        log_gateway_event(
            "no_user_messages_after_normalize", {"raw": raw_types, "model": body.model}
        )
    tools = body.tools
    mode = (tools_mode or "").strip().lower()
    has_tool_history = any(
        message.tool_calls or message.role == "tool" for message in body.messages
    )
    passthrough = mode == "passthrough" or (mode != "strip" and has_tool_history)
    if tools and passthrough:
        log_gateway_event(
            "tools_passthrough",
            {
                "count": len(tools),
                "model": body.model,
                "reason": mode if mode == "passthrough" else "tool_history",
            },
        )
    elif tools or (has_tool_history and mode == "strip"):
        if tools:
            log_gateway_event("tools_stripped", {"count": len(tools), "model": body.model})
        tools = None
        already_hinted = any(
            message.role == "system" and NO_TOOLS_HINT in (message.content or "")
            for message in messages
        )
        if not already_hinted:
            messages.insert(0, Message(role="system", content=NO_TOOLS_HINT))
        messages = sanitize_messages_for_ollama(messages)
    if sampling.tool_choice == "none" and tools:
        # The client explicitly opted out of tools for this turn.
        log_gateway_event("tools_disabled_by_tool_choice", {"count": len(tools)})
        tools = None
    from daari.gateway.provider_prefs import VerifiedZdrConflict, parse_provider

    try:
        provider = parse_provider(body.provider)
    except VerifiedZdrConflict as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return InternalRequest(
        messages=messages,
        model=body.model or default_model,
        temperature=body.temperature,
        tools=tools,
        stream=body.stream,
        sampling=sampling,
        meta=meta,
        provider=provider,
    )


class ChatCompletionChoice(BaseModel):
    index: int = 0
    message: ChatMessage
    finish_reason: str = "stop"


class ChatCompletionResponse(BaseModel):
    id: str
    object: str = "chat.completion"
    created: int
    model: str
    choices: list[ChatCompletionChoice]
    usage: dict[str, Any] = Field(
        default_factory=lambda: {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
    )
    daari_meta: dict[str, Any] | None = None


class FeedbackBody(BaseModel):
    trace_id: str
    signal: str


class BatchCreateRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    endpoint: str = "/v1/chat/completions"
    completion_window: str = "24h"
    input_file_id: str | None = None
    # Inline chat-completion bodies or OpenAI JSONL-line objects (tests / local).
    requests: list[dict[str, Any]] | None = None
    metadata: dict[str, Any] | None = None
    # OpenRouter BatchSubmitBody.model — merged into items that omit model (#2564).
    model: str | None = None
    # Optional per-job override of alerts.batches_completion_webhook_url (#2069/#2077).
    callback_url: str | None = None
    # Creating-request linked-billing snapshot; user_profile refused on drain (#2410).
    billing_policy: Any | None = None


def _merge_batch_submit_model(
    requests: list[dict[str, Any]] | None, model: str | None
) -> list[dict[str, Any]] | None:
    wanted = (model or "").strip()
    if not wanted or not requests:
        return requests
    merged: list[dict[str, Any]] = []
    for entry in requests:
        if not isinstance(entry, dict):
            merged.append(entry)
            continue
        row = dict(entry)
        inner = row.get("body")
        if isinstance(inner, dict):
            body = dict(inner)
            if not str(body.get("model") or "").strip():
                body["model"] = wanted
            row["body"] = body
        elif not str(row.get("model") or "").strip():
            row["model"] = wanted
        merged.append(row)
    return merged


async def _execute_batch_item(
    ctx: AppContext,
    body_dict: dict[str, Any],
    *,
    endpoint: str | None = None,
    governance: Any | None = None,
    rate_limiter: Any | None = None,
) -> dict[str, Any]:
    from daari.gateway.batches import batch_item_is_image_generation
    from daari.gateway.images import execute_batch_image_generation

    if batch_item_is_image_generation(endpoint, body_dict):
        return await execute_batch_image_generation(
            ctx,
            body_dict,
            governance=governance,
            rate_limiter=rate_limiter,
        )
    return await _execute_batch_chat_body(
        ctx,
        body_dict,
        governance=governance,
        rate_limiter=rate_limiter,
    )


async def _execute_batch_chat_body(
    ctx: AppContext,
    body_dict: dict[str, Any],
    *,
    governance: Any | None = None,
    rate_limiter: Any | None = None,
) -> dict[str, Any]:
    """Run one batch item through the same router path as /v1/chat/completions."""
    from daari.gateway.batches import BatchGovernance, BatchItemRejected
    from daari.gateway.client_errors import previous_response_id_error_body
    from daari.router.anthropic_messages import (
        batch_user_profile_billing_error,
        normalize_billing_policy,
    )

    body = ChatCompletionRequest.model_validate(body_dict)
    chain_error = previous_response_id_error_body(
        body.previous_response_id, anthropic=False
    )
    if chain_error is not None:
        raise BatchItemRejected(chain_error["error"])
    gov = governance if isinstance(governance, BatchGovernance) else None

    # Linked billing is Messages/chat only — batches stay platform-paid (#2410).
    item_policy: dict[str, Any] | None = None
    raw_item_policy = getattr(body, "billing_policy", None)
    if raw_item_policy is not None:
        try:
            item_policy = normalize_billing_policy(raw_item_policy)
        except ValueError as exc:
            raise BatchItemRejected(
                {
                    "type": "invalid_request_error",
                    "code": "invalid_request_error",
                    "param": "billing_policy",
                    "message": str(exc),
                }
            ) from exc
    gov_policy = getattr(gov, "billing_policy", None) if gov else None
    for policy in (item_policy, gov_policy if isinstance(gov_policy, dict) else None):
        linked_deny = batch_user_profile_billing_error(policy)
        if linked_deny is not None:
            from daari.gateway.request_log import log_gateway_event

            log_gateway_event(
                "batch.linked_billing_user_profile_refused",
                {"bill_to": "user_profile"},
            )
            raise BatchItemRejected(linked_deny)

    body_user = (body.user or "").strip() or None
    meta = RequestMeta(
        tier_cap=gov.tier_cap if gov else None,
        latency_budget_ms=gov.latency_budget_ms if gov else None,
        deadline_ms=gov.deadline_ms if gov else None,
        client_id=gov.client_id if gov else None,
        user_agent=gov.user_agent if gov else None,
        user=body_user or (gov.user if gov else None),
        session_id=gov.session_id if gov else None,
        no_frontier=bool(gov.no_frontier) if gov else False,
        boundary_profile=gov.boundary_profile if gov else None,
        key_id=gov.key_id if gov else None,
        team_id=gov.team_id if gov else None,
        cache_scope=(gov.cache_scope if gov and gov.cache_scope else "global"),
        batch_pricing=True,
    )
    from daari.router.anthropic_messages import apply_inference_geo

    try:
        apply_inference_geo(
            meta,
            body_dict.get("inference_geo"),
            getattr(getattr(ctx.settings, "anthropic", None), "inference_geo", None),
        )
    except ValueError as exc:
        raise BatchItemRejected(
            {
                "type": "invalid_request_error",
                "code": "invalid_request_error",
                "param": "inference_geo",
                "message": str(exc),
            }
        ) from exc
    apply_cost_tier(body, meta)
    # Lifecycle denial before admission so a retired id does not take a slot (#1701).
    _enforce_batch_item_model_access(ctx, body, meta, governance=gov)

    acquired = False
    if rate_limiter is not None and int(getattr(rate_limiter, "max_in_flight", 0) or 0) > 0:
        slot = await rate_limiter.acquire(priority="low")
        if not slot.allowed:
            raise BatchItemRejected(
                {
                    "type": "rate_limit_error",
                    "message": "In-flight concurrency limit exceeded.",
                }
            )
        acquired = True
    try:
        _enforce_batch_item_rate_limits(ctx, body_dict, governance=gov)
        _enforce_batch_item_budgets(ctx, meta, governance=gov)
        internal = _prepare_internal_request(
            body,
            default_model=ctx.settings.models.l3,
            meta=meta,
        )
        from daari.gateway.transcriptions import inject_inline_audio_transcripts

        internal = await inject_inline_audio_transcripts(internal, ctx.settings)
        result = await ctx.router.route(internal)
        prompt_chars = sum(len(message.content or "") for message in internal.messages)
        return build_chat_completion_payload(
            result,
            prompt_chars=prompt_chars,
            include_daari_meta=False,
            client_model=body.model or None,
            reasoning_exclude=bool(internal.sampling.reasoning_exclude),
        )
    finally:
        if acquired:
            await rate_limiter.release()


def _batch_retired_request(ctx: AppContext, governance: Any | None) -> Any:
    """Minimal request so retired denial can audit and count without a live ASGI call."""
    captured = ctx

    class _URL:
        path = "/v1/batches"

    class _Claims:
        key_id = getattr(governance, "key_id", None)
        client_id = getattr(governance, "client_id", None)
        selected_team_id = getattr(governance, "team_id", None)
        virtual_key = None

    class _State:
        auth_claims = _Claims()

    class _AppState:
        pass

    app_state = _AppState()
    app_state.ctx = captured

    class _App:
        state = app_state

    class _Req:
        state = _State()
        url = _URL()
        app = _App()

    return _Req()


def _batch_lookup_virtual_key(ctx: AppContext, governance: Any) -> Any | None:
    store = getattr(ctx, "virtual_key_store", None)
    if store is None or not getattr(governance, "key_id", None):
        return None
    for candidate in store.list() or []:
        if candidate.key_id == governance.key_id:
            return candidate
    return None


def _enforce_batch_item_model_access(
    ctx: AppContext,
    body: ChatCompletionRequest,
    meta: RequestMeta,
    *,
    governance: Any | None,
) -> None:
    """Reject items whose model is retired or outside the creating key's allowlist."""
    from daari.auth.model_access import (
        denial_body,
        effective_patterns,
        model_permitted,
        record_model_denial,
    )
    from daari.gateway.batches import BatchGovernance, BatchItemRejected
    from daari.gateway.model_access import deny_retired_model

    model_name = (body.model or ctx.settings.models.l3 or "").strip()
    retired = deny_retired_model(_batch_retired_request(ctx, governance), model_name, ctx.settings)
    if retired is not None:
        raise BatchItemRejected(retired)

    if not isinstance(governance, BatchGovernance) or governance.kind != "virtual":
        return
    key = _batch_lookup_virtual_key(ctx, governance)
    if key is None:
        return
    store = getattr(ctx, "virtual_key_store", None)
    team = store.get_team(key.team_id) if store is not None and key.team_id else None
    catalog = getattr(ctx.settings, "model_groups", None) or {}
    key_patterns = effective_patterns(key.allowed_models, key.model_groups, catalog)
    team_patterns = (
        effective_patterns(team.allowed_models, team.model_groups, catalog)
        if team is not None
        else None
    )
    meta.key_model_patterns = key_patterns
    meta.team_model_patterns = team_patterns
    model = (body.model or ctx.settings.models.l3 or "").strip()
    if model_permitted(model, key_patterns=key_patterns, team_patterns=team_patterns):
        return
    record_model_denial(
        ctx.settings,
        model=model,
        key_id=governance.key_id,
        client_id=governance.client_id,
        path="/v1/batches",
    )
    raise BatchItemRejected(denial_body(model)["error"])


def _enforce_batch_item_rate_limits(
    ctx: AppContext,
    body_dict: dict[str, Any],
    *,
    governance: Any | None,
) -> None:
    """Charge RPM/TPM/RPD (and team caps) for virtual-key batch items (#840)."""
    from daari.auth.rate_limit import estimate_request_tokens, request_model
    from daari.gateway.batches import BatchGovernance, BatchItemRejected

    if not isinstance(governance, BatchGovernance) or governance.kind != "virtual":
        return
    limiter = getattr(ctx, "rate_limiter", None)
    if limiter is None:
        return
    key = _batch_lookup_virtual_key(ctx, governance)
    if key is None:
        return
    store = getattr(ctx, "virtual_key_store", None)
    team = store.get_team(key.team_id) if store is not None and key.team_id else None
    rpm = int(getattr(key, "rpm", 0) or 0) or None
    tpm = int(getattr(key, "tpm", 0) or 0) or None
    rpd = int(getattr(key, "rpd", 0) or 0) or None
    tpd = int(getattr(key, "tpd", 0) or 0) or None
    user_tpd = int(getattr(key, "user_tpd", 0) or 0) or None
    team_rpm = int(getattr(team, "rpm", 0) or 0) or None if team is not None else None
    team_tpm = int(getattr(team, "tpm", 0) or 0) or None if team is not None else None
    team_rpd = int(getattr(team, "rpd", 0) or 0) or None if team is not None else None
    team_tpd = int(getattr(team, "tpd", 0) or 0) or None if team is not None else None
    decision = limiter.check(
        key_id=governance.key_id or key.key_id,
        model=request_model(body_dict),
        tokens=estimate_request_tokens(body_dict),
        rpm=rpm,
        tpm=tpm,
        team_id=getattr(key, "team_id", None) or governance.team_id,
        team_rpm=team_rpm,
        team_tpm=team_tpm,
        rpd=rpd,
        team_rpd=team_rpd,
        tpd=tpd,
        team_tpd=team_tpd,
        user_tpd=user_tpd,
    )
    if decision.allowed:
        return
    raise BatchItemRejected(
        {
            "type": "rate_limit_error",
            "message": f"{decision.scope or 'rate'} limit exceeded.",
        }
    )


def _batch_frontier_allowed(ctx: AppContext, meta: RequestMeta) -> bool:
    """Whether this item's meta could escalate to L6 (mirrors router gate)."""
    router = ctx.router
    if meta.no_frontier or not getattr(router, "frontier_enabled", False):
        return False
    cap = (meta.tier_cap or "").upper()
    if cap in {"L3", "L4", "L5"}:
        return False
    frontier = getattr(router, "frontier", None)
    return frontier is not None and bool(getattr(frontier, "api_key", None))


def _enforce_batch_item_budgets(
    ctx: AppContext,
    meta: RequestMeta,
    *,
    governance: Any | None,
) -> None:
    """Fail frontier-capable items when the creating key is over budget (#441)."""
    from daari.gateway.batches import BatchGovernance, BatchItemRejected

    store = getattr(ctx, "virtual_key_store", None)
    if meta.user and store is not None and hasattr(store, "get_end_user"):
        # Admin block applies to every batch item naming the user (#1547).
        from daari.auth.end_users import end_user_blocked_error

        try:
            override = store.get_end_user(meta.user)
        except Exception:
            override = None
        if override is not None and override.blocked:
            raise BatchItemRejected(end_user_blocked_error(meta.user, reason=override.reason))
    if not isinstance(governance, BatchGovernance) or governance.kind != "virtual":
        return
    if not _batch_frontier_allowed(ctx, meta):
        return
    if store is None:
        return
    key = None
    if governance.key_id:
        for candidate in store.list() or []:
            if candidate.key_id == governance.key_id:
                key = candidate
                break
    if key is None:
        return
    ledger = getattr(ctx.router, "usage_ledger", None)
    if ledger is None or not getattr(ledger, "enabled", False):
        return
    from daari.auth.budgets import budget_error, budget_status

    client = meta.client_id or governance.client_id or governance.key_id or ""
    pricing = getattr(ctx.settings, "pricing", None)
    fallback = float(ctx.settings.usage.frontier_price_per_1k_tokens or 0.002)
    team = store.get_team(key.team_id) if getattr(key, "team_id", None) else None
    team_ids = store.team_client_ids(team.team_id) if team is not None else []
    app_groups = (
        store.app_groups_for_member(
            key_id=getattr(key, "key_id", None),
            team_id=team.team_id if team is not None else None,
        )
        if hasattr(store, "app_groups_for_member")
        else []
    )
    app_group_cids = (
        {
            g.app_group_id: store.app_group_client_ids(g.app_group_id)
            for g in app_groups
        }
        if app_groups and hasattr(store, "app_group_client_ids")
        else {}
    )
    statuses = budget_status(
        key,
        team,
        ledger,
        client_id=client,
        team_client_ids=team_ids,
        pricing=pricing,
        fallback_per_1k=fallback,
        app_groups=app_groups,
        app_group_client_ids=app_group_cids,
    )
    exceeded = next((status for status in statuses if status.exceeded), None)
    if exceeded is not None:
        raise BatchItemRejected(
            budget_error(
                client_id=client,
                window=exceeded.window,
                spend=exceeded.spend,
                scope=exceeded.scope,
                app_group_id=exceeded.app_group_id,
            )
        )
    if meta.user:
        from daari.auth.end_users import end_user_denial

        user_denial = end_user_denial(
            store,
            ledger,
            key=key,
            client_id=client,
            user_id=meta.user,
            pricing=pricing,
            fallback_per_1k=fallback,
        )
        if user_denial is not None:
            raise BatchItemRejected(user_denial[1])


def _governance_from_batch_request(request: Request, body: BatchCreateRequest) -> Any:
    """Snapshot authenticated identity + headers for every batch item (#441)."""
    from daari.gateway.agent_ua import sniff_agent_client_id
    from daari.gateway.batches import BatchGovernance
    from daari.server.auth import apply_auth_claims_to_meta

    headers = request.headers
    user_agent = headers.get("user-agent", "")
    client_id = headers.get("x-daari-client-id") or sniff_agent_client_id(user_agent)
    try:
        latency_raw = headers.get("x-daari-latency-budget")
        latency_budget_ms = int(latency_raw) if latency_raw else None
    except ValueError:
        latency_budget_ms = None
    from daari.router.deadline import parse_deadline_ms

    deadline_ms = parse_deadline_ms(headers.get("x-daari-deadline-ms"))
    meta = RequestMeta(
        tier_cap=headers.get("x-daari-tier-cap"),
        latency_budget_ms=latency_budget_ms,
        deadline_ms=deadline_ms,
        client_id=client_id,
        user_agent=user_agent[:200] or None,
        user=None,
        session_id=(headers.get("x-daari-session") or "").strip() or None,
        no_frontier=(headers.get("x-daari-no-frontier") or "").lower() == "true",
        boundary_profile=(headers.get("x-daari-boundary-profile") or "").strip() or None,
    )
    claims = getattr(request.state, "auth_claims", None)
    apply_auth_claims_to_meta(meta, claims)
    apply_profile_to_meta(meta, load_project_profile(headers.get("x-daari-project")))
    kind = getattr(claims, "kind", None) or "master"
    if kind not in {"master", "virtual"}:
        kind = "master"
    create_policy = None
    if getattr(body, "billing_policy", None) is not None:
        from daari.router.anthropic_messages import normalize_billing_policy

        try:
            create_policy = normalize_billing_policy(body.billing_policy)
        except ValueError as exc:
            from fastapi import HTTPException

            raise HTTPException(status_code=400, detail=str(exc)) from exc
    return BatchGovernance(
        key_id=getattr(claims, "key_id", None) if claims else None,
        client_id=meta.client_id,
        tier_cap=meta.tier_cap,
        no_frontier=bool(meta.no_frontier),
        user=meta.user,
        boundary_profile=meta.boundary_profile,
        kind=kind,
        latency_budget_ms=meta.latency_budget_ms,
        deadline_ms=meta.deadline_ms,
        session_id=meta.session_id,
        user_agent=meta.user_agent,
        team_id=getattr(meta, "team_id", None),
        cache_scope=getattr(meta, "cache_scope", None) or "global",
        billing_policy=create_policy,
    )


def _ensure_file_store(ctx: AppContext) -> Any:
    """Return (and lazily attach) the Files API store (#442 / #465)."""
    store = getattr(ctx, "file_store", None)
    if store is not None:
        return store
    settings = ctx.settings
    pg_url = (settings.observability.postgres_url or "").strip()
    if getattr(settings.files, "backend", "sqlite") == "postgres" and pg_url:
        from daari.gateway.postgres_files import PostgresFileStore

        store = PostgresFileStore(
            pg_url,
            max_bytes=settings.files.max_bytes,
            retention_days=settings.files.retention_days,
            max_total_bytes=settings.files.max_total_bytes,
        )
    else:
        from daari.gateway.files import FileStore

        store = FileStore(
            settings.files_store_path,
            max_bytes=settings.files.max_bytes,
            retention_days=settings.files.retention_days,
            max_total_bytes=settings.files.max_total_bytes,
        )
    ctx.file_store = store
    return store


def build_chat_completion_payload(
    response: InternalResponse,
    *,
    prompt_chars: int,
    include_daari_meta: bool,
    client_model: str | None = None,
    reasoning_exclude: bool = False,
) -> dict[str, Any]:
    """Serialize an InternalResponse as an OpenAI chat completion.

    Token counts come from the provider when it reported them; `usage_estimated`
    in daari_meta says whether they had to be derived from chars (#156).

    When ``reasoning_exclude`` is true, assistant ``reasoning`` is omitted but
    usage still reflects provider token counts (billing truth) (#2283).
    """
    input_tokens, output_tokens, estimated = response_token_usage(response, prompt_chars)
    meta = response.daari_meta.model_dump(exclude_none=True)
    meta["usage_estimated"] = estimated
    reasoning_text = (response.reasoning_content or "").strip() or None
    if reasoning_exclude:
        reasoning_text = None
    tool_calls = list(response.tool_calls) if response.tool_calls else None
    finish = response.finish_reason or ("tool_calls" if tool_calls else "stop")
    # Always emit a list (never null) so batch /results JSONL stays wire-shaped (#2542).
    annotations = normalize_chat_annotations(getattr(response, "annotations", None))
    payload = ChatCompletionResponse(
        id=f"chatcmpl-{uuid.uuid4().hex[:12]}",
        created=int(time.time()),
        model=client_model or response.model,
        choices=[
            ChatCompletionChoice(
                message=ChatMessage(
                    role="assistant",
                    content=response.content,
                    tool_calls=tool_calls,
                    reasoning=reasoning_text,
                    reasoning_content=reasoning_text,
                    annotations=annotations,
                ),
                finish_reason=finish,
            )
        ],
        usage={
            "prompt_tokens": input_tokens,
            "completion_tokens": output_tokens,
            "total_tokens": input_tokens + output_tokens,
            "prompt_tokens_details": {
                "cached_tokens": stream_cached_tokens(
                    tier=response.daari_meta.tier,
                    prompt_tokens=input_tokens,
                    cached_from_meta=response.daari_meta.cached_tokens,
                )
            },
        },
        daari_meta=meta if include_daari_meta else None,
    )
    dumped = payload.model_dump(exclude_none=True)
    # model_dump(exclude_none=True) would drop annotations=[] — force the field.
    try:
        dumped["choices"][0]["message"]["annotations"] = annotations
        if getattr(response, "refusal", None):
            dumped["choices"][0]["message"]["refusal"] = response.refusal
    except (KeyError, IndexError, TypeError):
        pass
    return dumped


def _openai_completion_body(
    *,
    body: ChatCompletionRequest,
    result_content: str,
    result_model: str,
    daari_meta: dict[str, Any] | None,
    include_daari_meta: bool,
    usage: tuple[int, int, bool] | None = None,
    finish_reason: str | None = None,
    reasoning_content: str | None = None,
    reasoning_exclude: bool = False,
    tool_calls: list[Any] | None = None,
    refusal: str | None = None,
) -> dict[str, Any]:
    prompt_chars = sum(len(message.content or "") for message in body.messages)
    if usage is not None:
        input_tokens, output_tokens, estimated = usage
    else:
        input_tokens = estimate_tokens(prompt_chars)
        output_tokens = estimate_tokens(len(result_content))
        estimated = True
    meta = dict(daari_meta) if daari_meta else None
    if meta is not None:
        meta["usage_estimated"] = estimated
    reasoning_text = (reasoning_content or "").strip() or None
    if reasoning_exclude:
        reasoning_text = None
    calls = list(tool_calls) if tool_calls else None
    finish = finish_reason or ("tool_calls" if calls else "stop")
    payload = ChatCompletionResponse(
        id=f"chatcmpl-{uuid.uuid4().hex[:12]}",
        created=int(time.time()),
        model=body.model or result_model,
        choices=[
            ChatCompletionChoice(
                message=ChatMessage(
                    role="assistant",
                    content=result_content,
                    tool_calls=calls,
                    reasoning=reasoning_text,
                    reasoning_content=reasoning_text,
                ),
                finish_reason=finish,
            )
        ],
        usage={
            "prompt_tokens": max(1, input_tokens),
            "completion_tokens": max(0, output_tokens),
            "total_tokens": max(1, input_tokens + output_tokens),
        },
        daari_meta=meta if include_daari_meta else None,
    )
    dumped = payload.model_dump(exclude_none=True)
    if refusal:
        dumped["choices"][0]["message"]["refusal"] = refusal
    return dumped


def _caller_team_id(request: Request) -> str | None:
    """Team bound to the bearer (VK pin / selected team / SSO claim) (#1677)."""
    claims = getattr(request.state, "auth_claims", None)
    if claims is not None:
        selected = getattr(claims, "selected_team_id", None)
        if selected:
            text = str(selected).strip()
            if text:
                return text
        vk = getattr(claims, "virtual_key", None)
        pinned = getattr(vk, "team_id", None) if vk is not None else None
        if pinned:
            text = str(pinned).strip()
            if text:
                return text
    from daari.enterprise.rbac import team_id_from_claims

    sso = getattr(request.state, "sso_claims", None)
    return team_id_from_claims(sso if isinstance(sso, dict) else None)


def _parse_event_cursor(cursor: str | None) -> int | None:
    """Exclusive newest-first cursor: return rows with id < cursor (#1683)."""
    if cursor is None or not str(cursor).strip():
        return None
    try:
        value = int(str(cursor).strip())
    except (TypeError, ValueError) as exc:
        raise HTTPException(
            status_code=400, detail="cursor must be an integer event id"
        ) from exc
    if value < 1:
        raise HTTPException(status_code=400, detail="cursor must be an integer event id")
    return value


def _admin_team_scope(request: Request, role: str, team_id: str | None) -> str | None:
    """Resolve ``?team_id=`` for analyst read surfaces; 403 cross-team (#1677)."""
    from daari.enterprise.rbac import resolve_team_read_filter

    try:
        return resolve_team_read_filter(
            role=role,
            caller_team_id=_caller_team_id(request),
            requested=team_id,
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail="team scope denied") from exc


def _parse_bool_claim(value: Any) -> bool | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        text = value.strip().lower()
        if text in {"1", "true", "yes"}:
            return True
        if text in {"0", "false", "no"}:
            return False
    return bool(value)


def _caller_can_view_creators(request: Request, role: str) -> bool:
    """Whether the caller may view/filter key creator attribution (#2531).

    Org-wide admins (master key or unscoped SSO admin) may view creators by
    default unless explicitly denied via ``can_view_creators=False``. Workspace-
    scoped operators (pinned to a ``team_id``) and non-admin roles require an
    explicit ``can_view_creators=True`` grant.
    """
    from daari.enterprise.rbac import role_at_least

    sso = getattr(request.state, "sso_claims", None)
    if isinstance(sso, dict):
        for key in ("can_view_creators", "daari_can_view_creators"):
            if key in sso and sso[key] is not None:
                parsed = _parse_bool_claim(sso[key])
                if parsed is not None:
                    return parsed
        return role_at_least(role, "admin") and _caller_team_id(request) is None

    auth_claims = getattr(request.state, "auth", None)
    vk = getattr(auth_claims, "virtual_key", None) if auth_claims is not None else None
    if vk is not None:
        meta = getattr(vk, "metadata", None) or {}
        if "can_view_creators" in meta and meta["can_view_creators"] is not None:
            parsed = _parse_bool_claim(meta["can_view_creators"])
            if parsed is not None:
                return parsed
        return role_at_least(role, "admin") and _caller_team_id(request) is None

    return role_at_least(role, "admin")


def _inventory_team_scope(request: Request, role: str, team_id: str | None) -> str | None:
    """Team filter for keys, teams, and audit (#1711).

    Unscoped admins may omit ``team_id`` (full inventory) or pass any team.
    A caller already pinned to team A who requests team B is denied.
    """
    from daari.enterprise.rbac import role_at_least

    own = _caller_team_id(request)
    wanted = (team_id or "").strip() or None
    if own and wanted and own != wanted:
        raise HTTPException(status_code=403, detail="team scope denied")
    if role_at_least(role, "admin"):
        return wanted
    return _admin_team_scope(request, role, team_id)


def _invalidate_team_scope(request: Request, team_id: str | None) -> str | None:
    """Force team-pinned admins onto their team for cache invalidate (#1845).

    Unpinned admins keep today's behavior (any ``team_id`` or fleet-wide wipe).
    A pinned admin's empty body is rewritten to their team; a mismatching
    explicit ``team_id`` is 403.
    """
    own = (_caller_team_id(request) or "").strip() or None
    wanted = (team_id or "").strip() or None
    if not own:
        return wanted
    if wanted and wanted != own:
        raise HTTPException(status_code=403, detail="team scope denied")
    return own


def _stats_team_rate_limits(
    request: Request, *, team_id: str | None = None
) -> list[dict[str, Any]]:
    """Team rpm/tpm/rpd remaining for the dashboard. Empty when none are configured."""
    limiter = getattr(request.app.state, "rate_limiter", None)
    if limiter is None or not hasattr(limiter, "team_rate_gauges"):
        return []
    ctx = getattr(request.app.state, "ctx", None)
    store = getattr(request.app.state, "virtual_key_store", None) or getattr(
        ctx, "virtual_key_store", None
    )
    list_teams = getattr(store, "list_teams", None)
    if not callable(list_teams):
        return []
    try:
        teams = list(list_teams() or [])
        wanted = (team_id or "").strip()
        if wanted:
            teams = [
                t for t in teams if str(getattr(t, "team_id", None) or "").strip() == wanted
            ]
        return list(limiter.team_rate_gauges(teams) or [])
    except Exception:
        return []


def _stats_key_rate_limits(
    request: Request, *, team_id: str | None = None
) -> list[dict[str, Any]]:
    """Per-key rpd remaining. Empty when no key opted into a day cap."""
    limiter = getattr(request.app.state, "rate_limiter", None)
    if limiter is None or not hasattr(limiter, "key_rate_gauges"):
        return []
    ctx = getattr(request.app.state, "ctx", None)
    store = getattr(request.app.state, "virtual_key_store", None) or getattr(
        ctx, "virtual_key_store", None
    )
    list_keys = getattr(store, "list", None)
    if not callable(list_keys):
        return []
    try:
        keys = list(list_keys() or [])
        wanted = (team_id or "").strip()
        if wanted:
            keys = [k for k in keys if str(getattr(k, "team_id", None) or "").strip() == wanted]
        return list(limiter.key_rate_gauges(keys) or [])
    except Exception:
        return []


def _stats_virtual_keys(request: Request, *, team_id: str | None = None) -> dict[str, int]:
    """Lifecycle counts matching ``daari_virtual_keys{status}`` (#1573)."""
    from daari.auth.virtual_keys import KEY_EXPIRY_BUCKETS, count_key_expiry_buckets

    empty = {name: 0 for name in KEY_EXPIRY_BUCKETS}
    ctx = getattr(request.app.state, "ctx", None)
    store = getattr(request.app.state, "virtual_key_store", None) or getattr(
        ctx, "virtual_key_store", None
    )
    list_keys = getattr(store, "list", None)
    if not callable(list_keys):
        return empty
    try:
        settings = getattr(ctx, "settings", None)
        warn_days = int(getattr(getattr(settings, "alerts", None), "key_expiry_warn_days", 14) or 0)
        keys = list(list_keys() or [])
        wanted = (team_id or "").strip()
        if wanted:
            keys = [k for k in keys if str(getattr(k, "team_id", None) or "").strip() == wanted]
        return count_key_expiry_buckets(keys, warn_days=warn_days)
    except Exception:
        return empty


def _stats_app_groups(request: Request, *, team_id: str | None = None) -> list[dict[str, Any]]:
    """App-group budget and spend summary for ``/v1/daari/stats`` (#2530)."""
    ctx = getattr(request.app.state, "ctx", None)
    store = getattr(request.app.state, "virtual_key_store", None) or getattr(
        ctx, "virtual_key_store", None
    )
    list_groups = getattr(store, "list_app_groups", None)
    if not callable(list_groups):
        return []
    try:
        groups = list(list_groups() or [])
    except Exception:
        return []
    if not groups:
        return []
    wanted = (team_id or "").strip()
    if wanted:
        groups = [g for g in groups if wanted in (getattr(g, "team_ids", ()) or ())]
    ledger = getattr(getattr(ctx, "router", None), "usage_ledger", None)
    settings = getattr(ctx, "settings", None)
    pricing = getattr(settings, "pricing", None)
    fallback = float(
        getattr(getattr(settings, "usage", None), "frontier_price_per_1k_tokens", 0.002) or 0.002
    )
    from daari.auth.budgets import requests_for_window, spend_for_window

    rows: list[dict[str, Any]] = []
    for group in groups:
        cids = store.app_group_client_ids(group.app_group_id) if hasattr(store, "app_group_client_ids") else []
        spend_usd = 0.0
        reqs = 0
        if ledger is not None and getattr(ledger, "enabled", False) and cids:
            try:
                spend_usd = float(
                    spend_for_window(
                        ledger,
                        cids,
                        group.budget_window,
                        pricing=pricing,
                        fallback_per_1k=fallback,
                    )
                    or 0.0
                )
                reqs = int(requests_for_window(ledger, cids, group.budget_window) or 0)
            except Exception:
                pass
        rows.append(
            {
                "app_group_id": group.app_group_id,
                "name": group.name,
                "max_budget": float(group.max_budget or 0.0),
                "max_requests": int(group.max_requests or 0),
                "budget_window": group.budget_window,
                "spend_usd": round(spend_usd, 6),
                "requests": reqs,
                "key_ids": list(group.key_ids),
                "team_ids": list(group.team_ids),
            }
        )
    return rows


class OpenAIGatewayAdapter(GatewayAdapter):
    id = "openai"

    def router(self) -> APIRouter:
        router = APIRouter()

        @router.post("/introspect")
        async def introspect(request: Request) -> dict[str, Any]:
            """RFC 7662 token introspection for master/virtual keys (#618, #2386)."""
            import hmac

            from daari.enterprise.postgres_audit import audit_log_from_settings
            from daari.server.auth import extract_api_key, introspect_token, resolve_auth

            ctx: AppContext = request.app.state.ctx
            master = ctx.settings.server.api_key
            store = getattr(request.app.state, "virtual_key_store", None) or getattr(
                ctx, "virtual_key_store", None
            )
            caller_token = (extract_api_key(request.headers) or "").strip()
            caller = resolve_auth(
                caller_token,
                master_key=master,
                store=store,
            )
            if caller is None or caller.kind not in ("master", "virtual"):
                raise HTTPException(status_code=401, detail="authentication required")

            token = ""
            content_type = (request.headers.get("content-type") or "").lower()
            if "application/json" in content_type:
                try:
                    body = await request.json()
                except Exception:
                    body = {}
                if isinstance(body, dict):
                    token = str(body.get("token") or "")
            else:
                form = await request.form()
                token = str(form.get("token") or "")

            # Virtual keys may only self-introspect; cross-tenant / master probes
            # return RFC 7662 inactive (no 403 oracle) and an audit row (#2386).
            if caller.kind == "virtual":
                subject = (token or "").strip()
                subject_b = subject.encode("utf-8")
                caller_b = caller_token.encode("utf-8")
                if len(subject_b) != len(caller_b) or not hmac.compare_digest(
                    subject_b, caller_b
                ):
                    audit_log_from_settings(ctx.settings).record(
                        actor=caller.client_id or caller.key_id or "virtual",
                        role="key",
                        action="auth.introspect_denied",
                        detail={"key_id": caller.key_id},
                    )
                    return {"active": False}

            payload = introspect_token(token, master_key=master, store=store)
            if payload.get("active"):
                from daari.gateway.provider_prefs import effective_data_policy

                payload["data_policy"] = effective_data_policy(ctx.settings)
            return payload

        @router.post("/v1/chat/completions", response_model=None)
        async def chat_completions(
            body: ChatCompletionRequest,
            request: Request,
            x_daari_no_cache: str | None = Header(default=None, alias="X-Daari-No-Cache"),
            cache_control: str | None = Header(default=None, alias="Cache-Control"),
            x_daari_tier_override: str | None = Header(default=None, alias="X-Daari-Tier-Override"),
            x_daari_tier_cap: str | None = Header(default=None, alias="X-Daari-Tier-Cap"),
            x_daari_no_frontier: str | None = Header(default=None, alias="X-Daari-No-Frontier"),
            x_daari_latency_budget: str | None = Header(
                default=None, alias="X-Daari-Latency-Budget"
            ),
            x_daari_deadline_ms: str | None = Header(default=None, alias="X-Daari-Deadline-Ms"),
            x_daari_client_id: str | None = Header(default=None, alias="X-Daari-Client-Id"),
            x_daari_session: str | None = Header(default=None, alias="X-Daari-Session"),
            x_daari_confirm_tool: str | None = Header(default=None, alias="X-Daari-Confirm-Tool"),
            x_daari_confirm: str | None = Header(default=None, alias="X-Daari-Confirm"),
            x_daari_rerun_command: str | None = Header(default=None, alias="X-Daari-ReRun-Command"),
            x_daari_meta: str | None = Header(default=None, alias="X-Daari-Meta"),
            x_daari_tools: str | None = Header(default=None, alias="X-Daari-Tools"),
            x_daari_project: str | None = Header(default=None, alias="X-Daari-Project"),
            x_daari_boundary_profile: str | None = Header(
                default=None, alias="X-Daari-Boundary-Profile"
            ),
            x_daari_tags: str | None = Header(default=None, alias="X-Daari-Tags"),
            baggage: str | None = Header(default=None, alias="baggage"),
        ) -> Any:
            rejected = previous_response_id_rejected(
                body.previous_response_id, anthropic=False
            )
            if rejected is not None:
                return rejected
            confirm_value = (x_daari_confirm or x_daari_confirm_tool or "").strip().lower()
            confirm_tool = confirm_value in {"1", "true", "yes"}
            try:
                latency_budget_ms = int(x_daari_latency_budget) if x_daari_latency_budget else None
            except ValueError:
                latency_budget_ms = None
            from daari.router.deadline import parse_deadline_ms

            deadline_ms = parse_deadline_ms(x_daari_deadline_ms)
            include_daari_meta = (x_daari_meta or "").strip().lower() in {"1", "true", "yes"}
            include_usage = bool(body.stream_options and body.stream_options.get("include_usage"))
            if body.deferred_tools is not None:
                from daari.gateway.deferred_tools import (
                    DeferredToolsError,
                    validate_deferred_tools_control,
                )

                try:
                    if not isinstance(body.deferred_tools, dict):
                        raise DeferredToolsError("deferred_tools must be an object")
                    validate_deferred_tools_control(body.deferred_tools)
                except DeferredToolsError as exc:
                    raise HTTPException(status_code=400, detail=str(exc)) from exc
            client_host = request.client.host if request.client else "unknown"
            user_agent = request.headers.get("user-agent", "")
            from daari.gateway.request_id import resolve_request_id

            request_id = getattr(request.state, "request_id", None) or resolve_request_id(
                request.headers
            )
            # T5b / #421: explicit header wins; otherwise attribute agent
            # traffic by user-agent so per-client reports and classify_user_turn
            # shortcuts work with zero config.
            from daari.gateway.agent_ua import sniff_agent_client_id

            client_id = x_daari_client_id or sniff_agent_client_id(user_agent)
            boundary_profile = (x_daari_boundary_profile or "").strip() or None
            log_gateway_event(
                "chat_completions_request",
                {
                    "client": client_host,
                    "user_agent": user_agent[:200],
                    "model": body.model,
                    "stream": body.stream,
                    "stream_options": body.stream_options,
                    "message_count": len(body.messages),
                    "roles": [message.role for message in body.messages],
                    "tools": len(body.tools or []),
                    "request_id": request_id,
                },
            )

            ctx: AppContext = request.app.state.ctx
            from daari.router.signals import parse_request_tags

            baggage_to_tags = bool(getattr(ctx.settings.routing, "baggage_to_tags", False))
            from daari.gateway.cache_control import apply_cache_control_headers

            meta = RequestMeta(
                tier_override=x_daari_tier_override,
                tier_cap=x_daari_tier_cap,
                latency_budget_ms=latency_budget_ms,
                deadline_ms=deadline_ms,
                client_id=client_id,
                user_agent=user_agent[:200] or None,
                user=(body.user or "").strip() or None,
                session_id=(x_daari_session or "").strip() or None,
                no_frontier=x_daari_no_frontier == "true",
                confirm_tool=confirm_tool,
                rerun_command=x_daari_rerun_command == "true",
                stream_include_usage=include_usage,
                boundary_profile=boundary_profile,
                request_id=request_id,
                tags=parse_request_tags(
                    header=x_daari_tags,
                    metadata=getattr(body, "metadata", None),
                    baggage=baggage,
                    baggage_to_tags=baggage_to_tags,
                ),
            )
            apply_cache_control_headers(
                meta, cache_control=cache_control, x_daari_no_cache=x_daari_no_cache
            )
            # Linked billing on Anthropic L6 chat escalations (#2403).
            if getattr(body, "billing_policy", None) is not None:
                from daari.router.anthropic_messages import (
                    normalize_billing_policy,
                    reject_customer_paid_code_execution,
                )

                try:
                    meta.billing_policy = normalize_billing_policy(body.billing_policy)
                except ValueError as exc:
                    raise HTTPException(status_code=400, detail=str(exc)) from exc
                code_exec_deny = reject_customer_paid_code_execution(
                    billing_policy=meta.billing_policy,
                    tools=list(body.tools or []) if body.tools else None,
                )
                if code_exec_deny is not None:
                    log_gateway_event(
                        "linked_billing_code_execution_refused",
                        {"request_id": request_id, "detail": code_exec_deny},
                    )
                    raise HTTPException(status_code=400, detail=code_exec_deny)
            apply_cost_tier(body, meta)
            # Virtual-key defaults (issue #111); headers keep precedence.
            from daari.providers.mcp_token_exchange import bearer_from_authorization
            from daari.router.anthropic_messages import apply_anthropic_user_profile
            from daari.server.auth import apply_auth_claims_to_meta

            apply_auth_claims_to_meta(
                meta,
                getattr(request.state, "auth_claims", None),
                model_groups=getattr(ctx.settings, "model_groups", None),
            )
            from daari.gateway.mcp_policy import apply_server_tool_subset_to_meta

            apply_server_tool_subset_to_meta(
                meta, getattr(request.state, "auth_claims", None), ctx.settings
            )
            # Align virtual-model daily quota with enforce_rate_limits key_id (#2240).
            if not getattr(meta, "key_id", None):
                rl_key = getattr(request.state, "rate_limit_key_id", None)
                if rl_key:
                    meta.key_id = str(rl_key)
            meta.authorization_bearer = bearer_from_authorization(
                request.headers.get("authorization")
            )
            apply_anthropic_user_profile(
                meta,
                client_header=request.headers.get("anthropic-user-profile-id"),
                user_profiles=getattr(
                    getattr(ctx.settings, "anthropic", None), "user_profiles", None
                ),
            )
            if meta.anthropic_user_profile_id:
                log_gateway_event(
                    "anthropic_user_profile",
                    {
                        "anthropic_user_profile_id": meta.anthropic_user_profile_id,
                        "request_id": request_id,
                    },
                )
            from daari.gateway.model_access import (
                apply_service_tier_allowlist_degrade,
                reject_disallowed_model,
                reject_disallowed_service_tier,
                reject_end_user,
                reject_model_group_budget,
                reject_model_max_budget,
                reject_retired_model,
            )

            denied = reject_disallowed_model(request, body.model, ctx.settings, meta)
            if denied is not None:
                return denied
            retired = reject_retired_model(request, body.model, ctx.settings)
            if retired is not None:
                return retired
            group_denied = reject_model_group_budget(request, body.model, ctx.settings)
            if group_denied is not None:
                return group_denied
            model_denied = reject_model_max_budget(request, body.model, ctx.settings)
            if model_denied is not None:
                return model_denied
            tier_denied = reject_disallowed_service_tier(
                request, service_tier=getattr(body, "service_tier", None)
            )
            if tier_denied is not None:
                return tier_denied
            apply_service_tier_allowlist_degrade(body, request)
            # Per-project profile defaults (issue #91); headers keep precedence.
            apply_profile_to_meta(meta, load_project_profile(x_daari_project))
            # Per-end-user block / daily cap on shared virtual keys (#410, #1547).
            # Checked here (not middleware) because the OpenAI `user` field
            # lives in the body.
            user_denied = reject_end_user(request, ctx.settings, meta.user)
            if user_denied is not None:
                return user_denied
            internal = _prepare_internal_request(
                body,
                default_model=ctx.settings.models.l3,
                tools_mode=x_daari_tools,
                meta=meta,
            )
            apply_service_tier_allowlist_degrade(body, request, internal)
            from daari.gateway.transcriptions import inject_inline_audio_transcripts

            internal = await inject_inline_audio_transcripts(internal, ctx.settings)
            if internal.provider and internal.provider.zdr and ctx.settings.frontier.enabled:
                try:
                    slots = configured_frontier_slots(ctx.settings)
                    require_zdr_slot(internal.provider, slots)
                    require_zdr_retention_ok(
                        internal.provider,
                        internal.model,
                        authorized=ctx.settings.models.retention_authorized,
                    )
                    require_zdr_safety_retention_ok(
                        internal.provider,
                        slots,
                        model=internal.model,
                        pool_allow_safety_retention_openai=getattr(
                            ctx.settings.frontier, "allow_safety_retention_openai", None
                        ),
                        meta_allow_safety_retention_openai=getattr(
                            internal.meta, "allow_safety_retention_openai", None
                        ),
                        pool_allow_safety_retention_google=getattr(
                            ctx.settings.frontier, "allow_safety_retention_google", None
                        ),
                        meta_allow_safety_retention_google=getattr(
                            internal.meta, "allow_safety_retention_google", None
                        ),
                        pool_allow_safety_retention_other=getattr(
                            ctx.settings.frontier, "allow_safety_retention_other", None
                        ),
                        meta_allow_safety_retention_other=getattr(
                            internal.meta, "allow_safety_retention_other", None
                        ),
                    )
                except (
                    ZdrUnavailable,
                    ZdrRetentionConflict,
                    ZdrSafetyRetentionUnavailable,
                ) as exc:
                    note_zdr_retention_conflict(ctx.metrics, exc)
                    raise HTTPException(status_code=400, detail=safe_detail(exc)) from exc

            from daari.gateway.idempotency import resolve_idempotency

            idem_kind, idem_response, idem_slot = await resolve_idempotency(request, ctx, body)
            if idem_kind in {"replay", "conflict"} and idem_response is not None:
                return idem_response

            if body.stream:
                try:
                    ctx.router.ensure_capable(internal)
                except UnsupportedCapability as exc:
                    if idem_slot is not None:
                        idem_slot.abandon()
                    raise HTTPException(status_code=422, detail=safe_detail(exc)) from exc
                except WebSearchUnavailable as exc:
                    if idem_slot is not None:
                        idem_slot.abandon()
                    return _web_search_unavailable_response(exc)

                outcome = StreamOutcome()

                async def event_stream() -> AsyncIterator[str]:
                    content_chars = 0
                    collected: list[str] = []
                    try:
                        async for chunk in stream_with_keepalive(
                            ctx.router.stream_openai_chunks(internal, outcome=outcome),
                            interval_seconds=ctx.settings.server.sse_keepalive_seconds,
                            idle_timeout_seconds=ctx.settings.server.stream_idle_timeout_seconds,
                            on_cancel=lambda: note_request_cancelled(
                                ctx.metrics, "stream", model=body.model
                            ),
                        ):
                            if '"delta": {"content":' in chunk or '"delta":{"content":' in chunk:
                                content_chars += 1
                            collected.append(chunk)
                            yield chunk
                    except Exception as exc:
                        overload = overload_stream_frame(exc)
                        err = overload or (
                            f"data: {json.dumps({'error': f'stream failed: {safe_detail(exc)}'})}\n\n"
                        )
                        collected.append(err)
                        collected.append("data: [DONE]\n\n")
                        yield err
                        yield "data: [DONE]\n\n"
                    finally:
                        if idem_slot is not None:
                            from daari.gateway.idempotency import (
                                assemble_assistant_text_from_sse,
                            )

                            sse_text = "".join(collected)
                            idem_slot.complete(
                                status_code=200,
                                response_body=sse_text,
                                media_type="text/event-stream",
                                stream=True,
                                assistant_text=assemble_assistant_text_from_sse(sse_text),
                            )
                        log_gateway_event(
                            "chat_completions_stream_done",
                            {
                                "client": client_host,
                                "model": body.model,
                                "content_chunks": content_chars,
                            },
                        )

                def _stream_headers() -> dict[str, str]:
                    headers = outcome.headers()
                    headers.update(
                        fast_rate_headers_for_client(ctx, tier=outcome.tier)
                    )
                    return headers

                return DeferredHeadersStreamingResponse(
                    event_stream(),
                    media_type="text/event-stream",
                    headers={**OPENAI_SSE_HEADERS, "X-Request-ID": request_id},
                    late_headers=_stream_headers,
                )

            try:
                result = await await_unless_disconnected(
                    request,
                    ctx.router.route(internal),
                    metrics=ctx.metrics,
                    phase="chat",
                    model=body.model,
                )
            except ClientDisconnected:
                if idem_slot is not None:
                    idem_slot.abandon()
                return JSONResponse(
                    status_code=499,
                    content={
                        "error": {
                            "type": "client_disconnected",
                            "message": "client disconnected.",
                        }
                    },
                )
            except (
                ZdrUnavailable,
                TeeUnavailable,
                ZdrRetentionConflict,
                ZdrSafetyRetentionUnavailable,
                ProvisionalProvidersUnavailable,
            ) as exc:
                if idem_slot is not None:
                    idem_slot.abandon()
                note_zdr_retention_conflict(ctx.metrics, exc)
                raise HTTPException(status_code=400, detail=safe_detail(exc)) from exc
            except RegionUnavailable as exc:
                if idem_slot is not None:
                    idem_slot.abandon()
                raise HTTPException(status_code=400, detail=safe_detail(exc)) from exc
            except EgressUrlBlocked as exc:
                if idem_slot is not None:
                    idem_slot.abandon()
                raise HTTPException(status_code=403, detail=safe_detail(exc)) from exc
            except (LegacyComputerToolRejected, AdvisorModelRejected) as exc:
                if idem_slot is not None:
                    idem_slot.abandon()
                raise HTTPException(status_code=400, detail=safe_detail(exc)) from exc
            except UnsupportedCapability as exc:
                if idem_slot is not None:
                    idem_slot.abandon()
                raise HTTPException(status_code=422, detail=safe_detail(exc)) from exc
            except WebSearchUnavailable as exc:
                if idem_slot is not None:
                    idem_slot.abandon()
                return _web_search_unavailable_response(exc)
            except CloudEgressBlocked as exc:
                if idem_slot is not None:
                    idem_slot.abandon()
                from daari.gateway.model_access import cloud_egress_blocked_response

                return cloud_egress_blocked_response(exc)
            except BackendUnavailable as exc:
                if idem_slot is not None:
                    idem_slot.abandon()
                ctx.metrics.record_error(status=503)
                return JSONResponse(
                    status_code=503,
                    content={
                        "error": {
                            "type": "backend_unavailable",
                            "message": backend_unavailable_message(exc),
                        }
                    },
                )
            except RequestDeadlineExceeded as exc:
                if idem_slot is not None:
                    idem_slot.abandon()
                return request_deadline_response(exc)
            except Exception as exc:
                if idem_slot is not None:
                    idem_slot.abandon()
                linked = linked_billing_refusal_response(exc)
                if linked is not None:
                    ctx.metrics.record_error(status=linked.status_code)
                    return linked
                ctx.metrics.record_error(status=503)
                overloaded = overload_json_response(exc)
                if overloaded is not None:
                    return overloaded
                raise HTTPException(status_code=503, detail=routing_failure_detail(exc)) from exc

            if internal.provider and result.daari_meta.provider_prefs is None:
                result.daari_meta.provider_prefs = as_openrouter_payload(internal.provider)
            if getattr(request.state, "request_quota_soft", False):
                # Soft request quota beats other soft warnings so agents back off (#498).
                result.daari_meta.warning = "request_quota_warning"
            elif getattr(request.state, "budget_soft", False):
                result.daari_meta.warning = "budget_warning"
            elif getattr(request.state, "rate_limit_soft", False):
                result.daari_meta.warning = "rate_limit_warning"
            from daari.gateway.deferred_tools import chat_deferred_dropped_params

            chat_dropped = chat_deferred_dropped_params(
                tools=body.tools, deferred_tools=body.deferred_tools
            )
            if chat_dropped:
                merged = list(result.daari_meta.dropped_params or [])
                for name in chat_dropped:
                    if name not in merged:
                        merged.append(name)
                result.daari_meta.dropped_params = merged
            prompt_chars = sum(len(message.content or "") for message in body.messages)
            payload = _openai_completion_body(
                body=body,
                result_content=result.content,
                result_model=result.model,
                daari_meta=result.daari_meta.model_dump(exclude_none=True),
                include_daari_meta=include_daari_meta,
                usage=response_token_usage(result, prompt_chars),
                finish_reason=result.finish_reason,
                reasoning_content=result.reasoning_content,
                reasoning_exclude=bool(internal.sampling.reasoning_exclude),
                tool_calls=result.tool_calls,
                refusal=getattr(result, "refusal", None),
            )
            if idem_slot is not None:
                idem_slot.complete(
                    status_code=200,
                    response_body=json.dumps(payload, separators=(",", ":")),
                    media_type="application/json",
                    stream=False,
                    assistant_text=result.content,
                )
            return JSONResponse(
                payload,
                headers={
                    **response_cost_headers(
                        result.daari_meta,
                        ctx.settings,
                        prompt_chars=prompt_chars,
                        completion_chars=len(result.content or ""),
                        session_id=internal.meta.session_id,
                        savings=ctx.router.session_savings,
                    ),
                    **fast_rate_headers_for_client(ctx, tier=result.daari_meta.tier),
                    "X-Request-ID": request_id,
                },
            )

        @router.post("/v1/audio/transcriptions", response_model=None)
        async def audio_transcriptions(
            request: Request,
            file: UploadFile = File(...),
            model: str = Form(default=""),
            language: str | None = Form(default=None),
            prompt: str | None = Form(default=None),
            response_format: str = Form(default="json"),
            user: str | None = Form(default=None),
        ) -> Any:
            from daari.gateway.transcriptions import handle_transcription

            return await handle_transcription(
                request,
                file=file,
                model=model,
                language=language,
                prompt=prompt,
                response_format=response_format,
                user=user,
            )

        @router.post("/v1/audio/translations", response_model=None)
        async def audio_translations(
            request: Request,
            file: UploadFile = File(...),
            model: str = Form(default=""),
            prompt: str | None = Form(default=None),
            response_format: str = Form(default="json"),
            user: str | None = Form(default=None),
        ) -> Any:
            from daari.gateway.transcriptions import handle_translation

            return await handle_translation(
                request,
                file=file,
                model=model,
                prompt=prompt,
                response_format=response_format,
                user=user,
            )

        @router.get("/v1/audio/voices", response_model=None)
        async def audio_voices(request: Request) -> Any:
            """List local / Phonon TTS voices (#1909)."""
            from daari.gateway.speech import handle_list_voices

            return await handle_list_voices(request)

        @router.post("/v1/audio/speech", response_model=None)
        async def audio_speech(request: Request) -> Any:
            """OpenAI-compatible local TTS proxy (#847)."""
            from daari.gateway.idempotency import (
                abandon_slot,
                resolve_idempotency,
            )
            from daari.gateway.speech import handle_speech

            try:
                body = await request.json()
            except Exception:
                return JSONResponse(
                    status_code=400,
                    content={
                        "error": {
                            "type": "invalid_request_error",
                            "message": "request body must be JSON",
                        }
                    },
                )
            if not isinstance(body, dict):
                return JSONResponse(
                    status_code=400,
                    content={
                        "error": {
                            "type": "invalid_request_error",
                            "message": "request body must be a JSON object",
                        }
                    },
                )
            ctx: AppContext = request.app.state.ctx
            idem_kind, idem_response, idem_slot = await resolve_idempotency(request, ctx, body)
            if idem_kind in {"replay", "conflict"} and idem_response is not None:
                return idem_response
            try:
                raw_user = body.get("user")
                raw_delivery = body.get("output_delivery")
                return await handle_speech(
                    request,
                    model=str(body.get("model") or ""),
                    input_text=str(body.get("input") or ""),
                    voice=(str(body["voice"]) if body.get("voice") is not None else None),
                    response_format=str(body.get("response_format") or "mp3"),
                    user=(str(raw_user).strip() if raw_user is not None else None) or None,
                    idem_slot=idem_slot,
                    input_references=body.get("input_references"),
                    output_delivery=(
                        str(raw_delivery).strip() if raw_delivery is not None else None
                    ),
                )
            except Exception:
                abandon_slot(idem_slot)
                raise

        @router.post("/v1/rerank", response_model=None)
        async def rerank(body: dict[str, Any], request: Request) -> Any:
            """Cohere/LiteLLM-shaped rerank via configured L6 (#1051)."""
            from daari.gateway.rerank import RerankRequest, handle_rerank

            parsed = RerankRequest.model_validate(body)
            return await handle_rerank(request, parsed)

        @router.post("/v1/images/generations", response_model=None)
        async def images_generations(body: dict[str, Any], request: Request) -> Any:
            """OpenAI-shaped image generations via configured L6 (#1064)."""
            from daari.gateway.images import ImagesGenerationsRequest, handle_images_generations

            parsed = ImagesGenerationsRequest.model_validate(body)
            return await handle_images_generations(request, parsed)

        @router.post("/v1/images/edits", response_model=None)
        async def images_edits(
            request: Request,
            image: UploadFile = File(...),
            prompt: str = Form(...),
            mask: UploadFile | None = File(default=None),
            model: str = Form(default=""),
            n: int | None = Form(default=None),
            size: str | None = Form(default=None),
            response_format: str | None = Form(default=None),
            user: str | None = Form(default=None),
            provider: str | None = Form(default=None),
        ) -> Any:
            """OpenAI-shaped image edits via configured L6 (#1097)."""
            from daari.gateway.images import handle_images_edits

            return await handle_images_edits(
                request,
                image=image,
                prompt=prompt,
                mask=mask,
                model=model,
                n=n,
                size=size,
                response_format=response_format,
                user=user,
                provider=provider,
            )

        @router.post("/v1/images/variations", response_model=None)
        async def images_variations(
            request: Request,
            image: UploadFile = File(...),
            model: str = Form(default=""),
            n: int | None = Form(default=None),
            size: str | None = Form(default=None),
            response_format: str | None = Form(default=None),
            user: str | None = Form(default=None),
        ) -> Any:
            """OpenAI-shaped image variations via configured L6 (#1098)."""
            from daari.gateway.images import handle_images_variations

            return await handle_images_variations(
                request,
                image=image,
                model=model,
                n=n,
                size=size,
                response_format=response_format,
                user=user,
            )

        @router.post("/v1/moderations", response_model=None)
        async def moderations(body: dict[str, Any], request: Request) -> Any:
            """OpenAI-shaped moderations via configured L6 (#1050)."""
            from daari.gateway.moderations import ModerationsRequest, handle_moderations

            parsed = ModerationsRequest.model_validate(body)
            return await handle_moderations(request, parsed)

        @router.post("/v1/systemone", response_model=None)
        async def systemone(body: dict[str, Any], request: Request) -> Any:
            """Ollama decision-model facade (TypeSafe/Jev-shaped) (#1291)."""
            from daari.gateway.systemone import handle_systemone, parse_systemone_body
            from fastapi.responses import JSONResponse

            parsed = parse_systemone_body(body)
            if isinstance(parsed, JSONResponse):
                return parsed
            return await handle_systemone(request, parsed)

        @router.post("/v1/decisions", response_model=None)
        async def decisions(body: dict[str, Any], request: Request) -> Any:
            """OpenAI Decisions beta via local models or gpt-6-luna (#1474).

            Streaming is unsupported: ``stream: true`` returns 400 (#1529).
            """
            from daari.gateway.decisions import handle_decisions, parse_decisions_body
            from fastapi.responses import JSONResponse

            parsed = parse_decisions_body(body)
            if isinstance(parsed, JSONResponse):
                return parsed
            return await handle_decisions(request, parsed)

        @router.post("/v1/extractions", response_model=None)
        async def extractions(body: dict[str, Any], request: Request) -> Any:
            """OpenRouter Extractions twin via local models or frontier (#2271)."""
            from daari.gateway.extractions import handle_extractions, parse_extractions_body
            from fastapi.responses import JSONResponse

            parsed = parse_extractions_body(body)
            if isinstance(parsed, JSONResponse):
                return parsed
            return await handle_extractions(request, parsed)

        @router.post("/v1/ocr", response_model=None)
        async def ocr(body: dict[str, Any], request: Request) -> Any:
            """LiteLLM/Mistral-shaped OCR via local multimodal or L6 (#1263)."""
            from daari.gateway.ocr import OcrRequest, handle_ocr

            parsed = OcrRequest.model_validate(body)
            return await handle_ocr(request, parsed)

        @router.post("/v1/embeddings")
        async def embeddings(
            body: EmbeddingsRequest,
            request: Request,
            x_daari_deadline_ms: str | None = Header(default=None, alias="X-Daari-Deadline-Ms"),
        ) -> Any:
            ctx: AppContext = request.app.state.ctx
            from daari.gateway.model_access import (
                reject_disallowed_model,
                reject_retired_model,
            )
            from daari.router.deadline import (
                RequestDeadlineExceeded,
                bind_request_deadline,
                deadline_active,
                guard_upstream,
                parse_deadline_ms,
                resolve_deadline_seconds,
            )

            denied = reject_disallowed_model(request, body.model or "daari", ctx.settings)
            if denied is not None:
                return denied
            retired = reject_retired_model(request, body.model or "daari", ctx.settings)
            if retired is not None:
                return retired
            model = resolve_embedding_model(ctx, body.model)
            texts = embedding_texts(body.input)
            deadline_ms = parse_deadline_ms(x_daari_deadline_ms)
            seconds = resolve_deadline_seconds(
                deadline_ms,
                getattr(ctx.settings.upstream, "request_deadline_seconds", None),
            )

            from daari.gateway.idempotency import (
                abandon_slot,
                complete_json_slot,
                resolve_idempotency,
            )

            idem_kind, idem_response, idem_slot = await resolve_idempotency(request, ctx, body)
            if idem_kind in {"replay", "conflict"} and idem_response is not None:
                return idem_response

            async def _run() -> Any:
                if deadline_active():
                    guard_upstream("embed")
                try:
                    vectors = await await_unless_disconnected(
                        request,
                        compute_embeddings(
                            ctx,
                            texts,
                            model=model,
                            request=request,
                            user_id=(body.user or "").strip() or None,
                        ),
                        metrics=ctx.metrics,
                        phase="embed",
                        model=model,
                    )
                except ClientDisconnected:
                    abandon_slot(idem_slot)
                    return JSONResponse(
                        status_code=499,
                        content={
                            "error": {
                                "type": "client_disconnected",
                                "message": "client disconnected.",
                            }
                        },
                    )
                from daari.gateway.cost_headers import (
                    modality_response_headers,
                    session_id_from_request,
                )

                payload = openai_embeddings_payload(model, vectors, texts)
                prompt_chars = int(getattr(request.state, "daari_embed_prompt_chars", 0) or 0)
                if not prompt_chars:
                    prompt_chars = sum(len(text) for text in texts)
                cache_hit = bool(getattr(request.state, "daari_embed_cache_hit", False))
                headers = modality_response_headers(
                    ctx.settings,
                    tier="embed",
                    model=model,
                    prompt_chars=prompt_chars,
                    cache_hit=cache_hit,
                    session_id=session_id_from_request(request),
                    savings=getattr(ctx.router, "session_savings", None),
                )
                request_id = str(getattr(request.state, "request_id", None) or "")
                if request_id:
                    headers = {**headers, "X-Request-ID": request_id}
                complete_json_slot(idem_slot, status_code=200, payload=payload)
                return JSONResponse(payload, headers=headers)

            try:
                if seconds is not None and not deadline_active():
                    with bind_request_deadline(seconds, metrics=ctx.metrics):
                        return await _run()
                return await _run()
            except RequestDeadlineExceeded as exc:
                abandon_slot(idem_slot)
                return request_deadline_response(exc)
            except Exception:
                abandon_slot(idem_slot)
                raise

        @router.get("/v1/models")
        async def list_models(request: Request) -> dict[str, Any]:
            from daari.auth.model_access import patterns_from_claims
            from daari.gateway.anthropic import wants_anthropic_models
            from daari.router.capabilities import (
                anthropic_models_payload,
                openai_models_payload,
            )

            ctx: AppContext = request.app.state.ctx
            # Lifecycle filter (repeatable / comma) on both facades (#1507 / #1521).
            lifecycle_vals = list(request.query_params.getlist("lifecycle"))
            modality_vals = list(request.query_params.getlist("modality"))
            claims = getattr(request.state, "auth_claims", None)
            catalog = getattr(ctx.settings, "model_groups", None) or {}
            key_patterns, team_patterns = patterns_from_claims(claims, catalog)
            # Claude Code / Desktop send anthropic-version and/or x-api-key (#454).
            if wants_anthropic_models(request):
                return anthropic_models_payload(
                    ctx.settings,
                    lifecycle=lifecycle_vals or None,
                    modality=modality_vals or None,
                    key_patterns=key_patterns,
                    team_patterns=team_patterns,
                )
            return openai_models_payload(
                ctx.settings,
                lifecycle=lifecycle_vals or None,
                modality=modality_vals or None,
                key_patterns=key_patterns,
                team_patterns=team_patterns,
            )

        def _modality_models(request: Request, modality: str) -> dict[str, Any]:
            from daari.auth.model_access import patterns_from_claims
            from daari.router.capabilities import modality_models_payload

            ctx: AppContext = request.app.state.ctx
            claims = getattr(request.state, "auth_claims", None)
            catalog = getattr(ctx.settings, "model_groups", None) or {}
            key_patterns, team_patterns = patterns_from_claims(claims, catalog)
            return modality_models_payload(
                ctx.settings,
                modality,
                lifecycle=list(request.query_params.getlist("lifecycle")) or None,
                key_patterns=key_patterns,
                team_patterns=team_patterns,
            )

        @router.get("/v1/audio/transcriptions/models")
        async def list_transcription_models(request: Request) -> dict[str, Any]:
            return _modality_models(request, "transcriptions")

        @router.get("/v1/rerank/models")
        async def list_rerank_models(request: Request) -> dict[str, Any]:
            return _modality_models(request, "rerank")

        @router.get("/v1/budget")
        async def get_budget(request: Request) -> dict[str, Any]:
            from daari.gateway.budget_status import budget_status_payload

            state = request.state
            statuses = getattr(state, "budget_statuses", None)
            if statuses is None:
                return {"windows": []}
            ctx: AppContext = request.app.state.ctx
            return budget_status_payload(
                statuses,
                soft_ratio=getattr(state, "budget_soft_ratio", 0.8),
                ledger=getattr(ctx.router, "usage_ledger", None),
            )

        @router.get("/v1/models/{model_id}")
        async def retrieve_model(model_id: str, request: Request) -> dict[str, Any]:
            from daari.auth.model_access import model_permitted, patterns_from_claims
            from daari.gateway.anthropic import wants_anthropic_models
            from daari.router.capabilities import (
                anthropic_capabilities,
                anthropic_lifecycle_fields,
                anthropic_model_cards,
                anthropic_model_line,
                anthropic_server_tools,
                anthropic_speed_capability,
                openai_flex_capability,
                openai_lifecycle_fields,
                openai_model_cards,
                openai_ultrafast_capability,
            )

            ctx: AppContext = request.app.state.ctx
            claims = getattr(request.state, "auth_claims", None)
            catalog = getattr(ctx.settings, "model_groups", None) or {}
            key_patterns, team_patterns = patterns_from_claims(claims, catalog)
            if not model_permitted(
                model_id, key_patterns=key_patterns, team_patterns=team_patterns
            ):
                raise HTTPException(status_code=404, detail="model not found")
            if wants_anthropic_models(request):
                for card in anthropic_model_cards(ctx.settings):
                    if card["id"] == model_id:
                        return card
                from datetime import datetime, timezone

                return {
                    "id": model_id,
                    "type": "model",
                    "display_name": model_id,
                    "created_at": datetime.fromtimestamp(
                        int(time.time()), tz=timezone.utc
                    ).strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "line": anthropic_model_line(model_id),
                    "capabilities": anthropic_capabilities(model_id, ctx.settings),
                    **anthropic_lifecycle_fields(model_id, ctx.settings),
                }
            for card in openai_model_cards(ctx.settings):
                if card["id"] == model_id:
                    return card
            stub = {
                "id": model_id,
                "object": "model",
                "created": int(time.time()),
                "owned_by": "daari" if model_id == "daari" else "ollama",
                "capabilities": [],
                **openai_lifecycle_fields(model_id, ctx.settings),
                "server_tools": anthropic_server_tools(model_id),
            }
            speed = anthropic_speed_capability(
                model_id, pricing=getattr(ctx.settings, "pricing", None)
            )
            if speed is not None:
                stub["speed"] = speed
            ultra = openai_ultrafast_capability(model_id, settings=ctx.settings)
            flex = openai_flex_capability(
                model_id, pricing=getattr(ctx.settings, "pricing", None), settings=ctx.settings
            )
            service_tier = {}
            if ultra is not None:
                service_tier.update(ultra)
            if flex is not None:
                service_tier.update(flex)
            if service_tier:
                stub["service_tier"] = service_tier
            return stub

        @router.get("/health")
        async def health() -> dict[str, str]:
            from daari import __version__

            return {"status": "ok", "version": __version__}

        @router.get("/metrics")
        async def prometheus_metrics(request: Request):
            """Prometheus exposition (issue #107). Disabled via
            observability.prometheus=false. Open when server.api_key is unset.
            When a master key is set, only the master key or
            observability.metrics_token may scrape (#2805); virtual keys get
            403. Optional observability.metrics_port serves the same body
            without auth (#594)."""
            from fastapi.responses import PlainTextResponse

            from daari.observability.metrics_listen import prometheus_text_for_app

            body = prometheus_text_for_app(request.app)
            if body is None:
                raise HTTPException(status_code=404, detail="prometheus metrics disabled")
            return PlainTextResponse(
                content=body,
                media_type="text/plain; version=0.0.4; charset=utf-8",
            )

        @router.get("/ready")
        async def ready(request: Request) -> JSONResponse:
            """Readiness probe (issue #105 / #170): cache handles plus local
            pool health. Degraded (some hosts down) is 200; no serving host
            is 503. When ``cache.backend=redis``, also probe Redis — down with
            rate-limit fallback active is degraded-but-200 (#463). During
            coordinated shutdown, returns 503 ``shutting_down`` immediately
            so load balancers stop sending traffic (#1104). ``schema_ok`` is
            false and the probe is 503 ``not_ready`` when a local SQLite file
            lags ``STORE_SCHEMA_VERSIONS`` (#1727) or a configured Postgres
            store is missing required tables/columns (#1895). Connect failures
            stay on ``checks.postgres`` (degraded), distinct from skew."""
            if getattr(request.app.state, "shutting_down", False):
                return JSONResponse(status_code=503, content={"status": "shutting_down"})
            ctx: AppContext = request.app.state.ctx
            cache_ok = ctx.cache is not None
            pool = getattr(ctx, "local_pool", None) or getattr(ctx.router, "local_pool", None)
            backends: list[dict[str, Any]] = []
            if pool is not None:
                if not pool.checked:
                    await pool.check_health()
                snap = pool.readiness()
                model_backend = snap["model_backend"]
                backends = snap["backends"]
                status = snap["status"] if cache_ok else "not_ready"
                http_status = snap["http_status"] if cache_ok else 503
            else:
                base_url = ctx.ollama_l3.base_url.rstrip("/")
                probe = (
                    f"{base_url}/v1/models"
                    if type(ctx.ollama_l3).__name__ == "MLXExecutor"
                    else f"{base_url}/api/version"
                )
                model_backend = await check_model_backend(probe)
                ready_now = cache_ok and model_backend == "ok"
                status = "ready" if ready_now else "not_ready"
                http_status = 200 if ready_now else 503
            checks = {
                "cache": "ok" if cache_ok else "missing",
                "model_backend": model_backend,
            }
            if getattr(ctx.settings.cache, "backend", "disk") == "redis":
                limiter = getattr(request.app.state, "rate_limiter", None)
                if limiter is not None and hasattr(limiter, "probe_redis"):
                    redis_check = await asyncio.to_thread(limiter.probe_redis)
                else:
                    redis_check = await asyncio.to_thread(
                        _probe_redis_url,
                        getattr(ctx.settings.cache, "redis_url", ""),
                        float(getattr(ctx.settings.cache, "redis_timeout_seconds", 2.0) or 2.0),
                    )
                checks["redis"] = redis_check
                if redis_check != "ok" and http_status == 200 and status == "ready":
                    status = "degraded"
            if _postgres_stores_configured(ctx.settings):
                pg_check = await asyncio.to_thread(
                    _probe_postgres_url,
                    getattr(ctx.settings.observability, "postgres_url", "") or "",
                )
                checks["postgres"] = pg_check
                if pg_check != "ok" and http_status == 200 and status in ("ready", "degraded"):
                    status = "degraded"
            from daari.setup.migrate import store_schema_status

            schema = store_schema_status(ctx.settings)
            if not schema.schema_ok and http_status == 200:
                status = "not_ready"
                http_status = 503
            if bool(getattr(getattr(ctx.settings, "systemone", None), "enabled", True)):
                from daari.gateway.systemone import breaker_snapshot

                open_rows = [
                    row
                    for row in breaker_snapshot()
                    if str(row.get("state") or "") == "open"
                ]
                if open_rows:
                    checks["systemone_breaker"] = "open"
                    fails_ready = bool(
                        getattr(ctx.settings.systemone, "breaker_fails_ready", False)
                    )
                    if fails_ready:
                        status = "not_ready"
                        http_status = 503
                    elif http_status == 200 and status in ("ready", "degraded"):
                        status = "degraded"
                else:
                    checks["systemone_breaker"] = "ok"
            content: dict[str, Any] = {
                "status": status,
                "checks": checks,
                "schema_ok": schema.schema_ok,
            }
            if backends:
                content["backends"] = backends
            return JSONResponse(status_code=http_status, content=content)

        @router.get("/v1/daari/route/preview")
        async def daari_route_preview_get(
            request: Request,
            prompt: str = "",
            model: str | None = None,
        ) -> dict[str, Any]:
            ctx: AppContext = request.app.state.ctx
            _require_role(request, ctx, "analyst")
            text = (prompt or "").strip() or "hi"
            internal = InternalRequest(
                messages=[Message(role="user", content=text)],
                model=model or ctx.settings.models.l3,
            )
            return ctx.router.preview_initial_tier(internal)

        @router.post("/v1/daari/route/preview")
        async def daari_route_preview_post(request: Request) -> dict[str, Any]:
            ctx: AppContext = request.app.state.ctx
            _require_role(request, ctx, "analyst")
            payload = {}
            try:
                payload = await request.json()
            except Exception:
                payload = {}
            if not isinstance(payload, dict):
                payload = {}
            if payload.get("messages"):
                body = ChatCompletionRequest.model_validate(
                    {
                        "model": payload.get("model") or ctx.settings.models.l3,
                        "messages": payload["messages"],
                    }
                )
                internal = _prepare_internal_request(
                    body,
                    default_model=ctx.settings.models.l3,
                    meta=RequestMeta(),
                )
            else:
                text = str(payload.get("prompt") or "hi").strip() or "hi"
                internal = InternalRequest(
                    messages=[Message(role="user", content=text)],
                    model=str(payload.get("model") or ctx.settings.models.l3),
                )
            return ctx.router.preview_initial_tier(internal)

        @router.get("/v1/daari/stats")
        async def daari_stats(
            request: Request, team_id: str | None = None
        ) -> dict[str, Any]:
            ctx: AppContext = request.app.state.ctx
            role = _require_role(request, ctx, "analyst")
            scope = _admin_team_scope(request, role, team_id)
            from daari.observability.metrics import histogram_percentile_ms

            full = ctx.metrics.snapshot(include_histograms=True)
            tiers = {}
            for tier, stats in full["tiers"].items():
                count = int(stats["count"])
                buckets = stats.get("latency_buckets") or {}
                entry: dict[str, Any] = {
                    "count": count,
                    "cache_hits": stats["cache_hits"],
                    "avg_latency_ms": stats["avg_latency_ms"],
                }
                p50 = histogram_percentile_ms(buckets, count=count, percentile=0.50)
                p95 = histogram_percentile_ms(buckets, count=count, percentile=0.95)
                if p50 is not None and p50 != float("inf"):
                    entry["p50_ms"] = float(p50)
                if p95 is not None and p95 != float("inf"):
                    entry["p95_ms"] = float(p95)
                tiers[tier] = entry
            total = sum(t["count"] for t in tiers.values())
            pool = getattr(ctx, "local_pool", None) or getattr(ctx.router, "local_pool", None)
            backends = list((pool.snapshot() if pool is not None else {}).get("backends") or [])
            healthy = sum(1 for b in backends if b.get("healthy") is True)
            open_circuit = sum(1 for b in backends if b.get("circuit") == "open")
            backend_summary = {
                "total": len(backends),
                "healthy": healthy,
                "unhealthy": len(backends) - healthy,
                "open_circuit": open_circuit,
            }
            mcp_tasks: dict[str, int] = {}
            store = getattr(ctx, "mcp_task_store", None)
            if store is not None and hasattr(store, "snapshot"):
                try:
                    mcp_tasks = dict(store.snapshot() or {})
                except Exception:
                    mcp_tasks = {}
            if scope:
                # In-process counters are fleet-wide and have no team label (#1703).
                tiers = {}
                total = 0
                full = {
                    **full,
                    "errors": 0,
                    "errors_by_status": {},
                    "mcp_tool_calls": {},
                    "mcp_egress_pii_scrubbed": {},
                    "compact_to_fit_applied": 0,
                    "compact_to_fit_tokens_dropped": 0,
                    "responses_truncation_auto": 0,
                    "responses_truncation_rejected": 0,
                    "responses_truncation_tokens_dropped": 0,
                    "auto_caching_applied": 0,
                    "auto_caching_client_preserved": 0,
                    "mcp_grant_denied": 0,
                    "agent_access_denied": 0,
                    "cost_input_usd": 0.0,
                    "cost_output_usd": 0.0,
                    "regional_processing_applied": {},
                    "regional_processing_uplift_usd": {},
                    "batch_discount_applied": {},
                    "batch_discount_usd": {},
                    "frontier_binding": {},
                    "http_5xx_failover": {},
                    "finish_reason": {},
                    "performance_alerts": {},
                }
            from daari.gateway.systemone import breaker_snapshot
            from daari.router.breaker_inventory import inventory_from_ctx

            systemone_breaker = list(
                full.get("systemone_breaker_state") or breaker_snapshot()
            )
            breakers = list(full.get("breaker_state") or inventory_from_ctx(ctx))
            payload: dict[str, Any] = {
                "total_requests": total,
                "errors": full["errors"],
                "errors_by_status": full.get("errors_by_status") or {},
                "tiers": tiers,
                "backends": backends,
                "backend_summary": backend_summary,
                "systemone_breaker": systemone_breaker,
                "breakers": breakers,
                "soft_warnings": full.get("soft_warnings") or {},
                "rejects": full.get("rejects") or {},
                "team_rate_limits": _stats_team_rate_limits(request, team_id=scope),
                "key_rate_limits": _stats_key_rate_limits(request, team_id=scope),
                "virtual_keys": _stats_virtual_keys(request, team_id=scope),
                "app_groups": _stats_app_groups(request, team_id=scope),
                "mcp_tool_calls": full.get("mcp_tool_calls") or {},
                "mcp_egress_pii_scrubbed": full.get("mcp_egress_pii_scrubbed") or {},
                "mcp_tasks": mcp_tasks,
                "compact_to_fit_applied": int(full.get("compact_to_fit_applied") or 0),
                "compact_to_fit_tokens_dropped": int(
                    full.get("compact_to_fit_tokens_dropped") or 0
                ),
                "responses_truncation_auto": int(full.get("responses_truncation_auto") or 0),
                "responses_truncation_rejected": int(
                    full.get("responses_truncation_rejected") or 0
                ),
                "responses_truncation_tokens_dropped": int(
                    full.get("responses_truncation_tokens_dropped") or 0
                ),
                "auto_caching_applied": int(full.get("auto_caching_applied") or 0),
                "auto_caching_client_preserved": int(
                    full.get("auto_caching_client_preserved") or 0
                ),
                "mcp_grant_denied": int(full.get("mcp_grant_denied") or 0),
                "agent_access_denied": int(full.get("agent_access_denied") or 0),
                "virtual_model_failover": int(full.get("virtual_model_failover") or 0),
                "virtual_model_selection": dict(full.get("virtual_model_selection") or {}),
                "virtual_model_slo_demotion": dict(
                    full.get("virtual_model_slo_demotion") or {}
                ),
                # Configured latency SLO dial next to selection counters (#2135).
                "virtual_model_latency_slo_ms": {
                    str(name): float(ms)
                    for name, ms in dict(
                        getattr(
                            getattr(ctx, "router", None),
                            "virtual_model_latency_slo_ms",
                            None,
                        )
                        or getattr(
                            getattr(getattr(ctx, "settings", None), "routing", None),
                            "virtual_model_latency_slo_ms",
                            None,
                        )
                        or {}
                    ).items()
                },
                "anthropic_message_thread": dict(
                    full.get("anthropic_message_thread") or {}
                ),
                "cost_input_usd": float(full.get("cost_input_usd") or 0.0),
                "cost_output_usd": float(full.get("cost_output_usd") or 0.0),
                "server_tool_cost_usd": {
                    str(tool): float(amount)
                    for tool, amount in dict(
                        full.get("server_tool_cost_usd") or {}
                    ).items()
                },
                "regional_processing_applied": {
                    str(region): int(count)
                    for region, count in dict(
                        full.get("regional_processing_applied") or {}
                    ).items()
                },
                "regional_processing_uplift_usd": {
                    str(region): float(amount)
                    for region, amount in dict(
                        full.get("regional_processing_uplift_usd") or {}
                    ).items()
                },
                "batch_discount_applied": {
                    str(provider): int(count)
                    for provider, count in dict(
                        full.get("batch_discount_applied") or {}
                    ).items()
                },
                "batch_discount_usd": {
                    str(provider): float(amount)
                    for provider, amount in dict(full.get("batch_discount_usd") or {}).items()
                },
                "frontier_binding": dict(full.get("frontier_binding") or {}),
                "http_5xx_failover": {
                    str(status): int(count)
                    for status, count in dict(full.get("http_5xx_failover") or {}).items()
                },
                "finish_reason": {
                    str(reason): int(count)
                    for reason, count in dict(full.get("finish_reason") or {}).items()
                },
                "performance_alerts": {
                    str(kind): int(count)
                    for kind, count in dict(full.get("performance_alerts") or {}).items()
                },
                "shadow_rules": {
                    str(rule_id): {
                        str(key): int(value)
                        for key, value in dict(row or {}).items()
                    }
                    for rule_id, row in dict(full.get("shadow_rules") or {}).items()
                },
            }
            perf = getattr(getattr(ctx, "router", None), "virtual_model_perf", None)
            if perf is not None and hasattr(perf, "snapshot"):
                payload["virtual_model_performance"] = perf.snapshot()
            if scope:
                payload["team_id"] = scope
            return payload

        @router.get("/v1/daari/traces")
        async def daari_traces(
            request: Request,
            limit: int = 20,
            team_id: str | None = None,
            zdr_enforced: bool | None = None,
        ) -> dict[str, Any]:
            ctx: AppContext = request.app.state.ctx
            role = _require_role(request, ctx, "analyst")
            scope = _admin_team_scope(request, role, team_id)
            store = ctx.router.trace_store
            if store is None:
                raise HTTPException(status_code=404, detail="trace store is not configured")
            payload: dict[str, Any] = {
                "traces": store.list(
                    limit=max(1, min(limit, 200)), team_id=scope, zdr_enforced=zdr_enforced
                )
            }
            if scope:
                payload["team_id"] = scope
            if zdr_enforced is not None:
                payload["zdr_enforced"] = zdr_enforced
            return payload

        @router.get("/v1/daari/traces/{trace_id}")
        async def daari_trace_detail(trace_id: str, request: Request) -> dict[str, Any]:
            ctx: AppContext = request.app.state.ctx
            role = _require_role(request, ctx, "analyst")
            scope = _admin_team_scope(request, role, None)
            store = ctx.router.trace_store
            if store is None:
                raise HTTPException(status_code=404, detail="trace store is not configured")
            trace = store.get(trace_id)
            if trace is None:
                raise HTTPException(status_code=404, detail=f"trace {trace_id} not found")
            if scope and (trace.get("team_id") or "") != scope:
                raise HTTPException(status_code=404, detail=f"trace {trace_id} not found")
            return trace

        @router.get("/v1/daari/report")
        async def daari_report(
            request: Request,
            days: int = 7,
            team_id: str | None = None,
            clients_limit: int | None = None,
            clients_offset: int | None = None,
            users_limit: int | None = None,
            users_offset: int | None = None,
        ) -> dict[str, Any]:
            """Usage report; `clients` / `users` rollups page like keys/teams (#1552)."""
            from daari.observability.usage import page_rollup

            ctx: AppContext = request.app.state.ctx
            role = _require_role(request, ctx, "analyst")
            scope = _admin_team_scope(request, role, team_id)
            ledger = ctx.router.usage_ledger
            if ledger is None:
                raise HTTPException(status_code=404, detail="usage ledger is not configured")
            payload = ledger.report(
                days=max(1, days),
                frontier_price_per_1k_tokens=ctx.settings.usage.frontier_price_per_1k_tokens,
            )
            payload["frontier"] = {
                "today_spend_usd": round(
                    ledger.frontier_spend_usd(
                        pricing=ctx.settings.pricing,
                        price_per_1k_tokens=ctx.settings.frontier.price_per_1k_tokens,
                    ),
                    4,
                ),
                "daily_budget_usd": ctx.settings.frontier.daily_budget_usd,
                "month_spend_usd": round(
                    ledger.frontier_spend_usd_month(
                        pricing=ctx.settings.pricing,
                        price_per_1k_tokens=ctx.settings.frontier.price_per_1k_tokens,
                    ),
                    4,
                ),
                "monthly_budget_usd": ctx.settings.frontier.monthly_budget_usd,
                "soft_budget_ratio": ctx.settings.frontier.soft_budget_ratio,
                "budget_state": ctx.router._frontier_budget_state(),
            }
            # Full rollups stay in-process for team totals and scope filtering;
            # only the paged slice ships in the body.
            payload["clients"] = ledger.by_client(
                days=max(1, days),
                frontier_price_per_1k_tokens=ctx.settings.usage.frontier_price_per_1k_tokens,
                limit=None,
            )
            by_user = getattr(ledger, "by_user", None)
            payload["users"] = (
                by_user(
                    days=max(1, days),
                    frontier_price_per_1k_tokens=ctx.settings.usage.frontier_price_per_1k_tokens,
                    limit=None,
                )
                if callable(by_user)
                else []
            )
            store = getattr(request.app.state, "virtual_key_store", None)
            if store is not None and getattr(store, "report_by_team", None):
                payload["teams"] = store.report_by_team(payload["clients"])
            else:
                payload["teams"] = []
            if store is not None and getattr(store, "report_by_app_group", None):
                payload["app_groups"] = store.report_by_app_group(payload["clients"])
                try:
                    cid_to_group: dict[str, str] = {}
                    for grp in store.list_app_groups() or []:
                        for cid in store.app_group_client_ids(grp.app_group_id) or []:
                            cid_to_group.setdefault(str(cid), grp.app_group_id)
                    for crow in payload["clients"]:
                        gid = cid_to_group.get(str(crow.get("client_id") or ""))
                        if gid:
                            crow["app_group_id"] = gid
                except Exception:
                    pass
            else:
                payload["app_groups"] = []
            if scope:
                payload["team_id"] = scope
                team_clients: set[str] = set()
                if store is not None and hasattr(store, "team_client_ids"):
                    try:
                        team_clients = {
                            str(c) for c in (store.team_client_ids(scope) or []) if c
                        }
                    except Exception:
                        team_clients = set()
                if team_clients:
                    payload["clients"] = [
                        row
                        for row in payload["clients"]
                        if str(row.get("client_id") or "") in team_clients
                    ]
                    payload["users"] = [
                        row
                        for row in payload["users"]
                        if str(row.get("client_id") or "") in team_clients
                    ]
                else:
                    payload["clients"] = []
                    payload["users"] = []
                if store is not None and getattr(store, "report_by_team", None):
                    payload["teams"] = store.report_by_team(payload["clients"])
                else:
                    payload["teams"] = []
                reporter = getattr(ledger, "report_for_clients", None)
                if callable(reporter):
                    scoped_body = reporter(
                        sorted(team_clients),
                        days=max(1, days),
                        frontier_price_per_1k_tokens=ctx.settings.usage.frontier_price_per_1k_tokens,
                    )
                    payload["days"] = scoped_body.get("days") or []
                    payload["totals"] = scoped_body.get("totals") or payload["totals"]
                else:
                    from daari.observability.usage import _empty_totals

                    payload["days"] = []
                    payload["totals"] = _empty_totals()
                today_spend = 0.0
                month_spend = 0.0
                for client_id in sorted(team_clients):
                    today_spend += float(
                        ledger.frontier_spend_usd_for_client(
                            client_id,
                            window="day",
                            pricing=ctx.settings.pricing,
                            fallback_per_1k=float(
                                ctx.settings.frontier.price_per_1k_tokens or 0.002
                            ),
                        )
                    )
                    month_spend += float(
                        ledger.frontier_spend_usd_for_client(
                            client_id,
                            window="month",
                            pricing=ctx.settings.pricing,
                            fallback_per_1k=float(
                                ctx.settings.frontier.price_per_1k_tokens or 0.002
                            ),
                        )
                    )
                daily_cap = float(ctx.settings.frontier.daily_budget_usd or 0.0)
                monthly_cap = float(ctx.settings.frontier.monthly_budget_usd or 0.0)
                ratio = float(ctx.settings.frontier.soft_budget_ratio or 0.0)
                budget_state = "ok"
                for spent, cap in ((today_spend, daily_cap), (month_spend, monthly_cap)):
                    if cap and spent >= cap:
                        budget_state = "exceeded"
                        break
                    if cap and ratio and spent >= cap * ratio:
                        budget_state = "soft"
                payload["frontier"] = {
                    **payload.get("frontier", {}),
                    "today_spend_usd": round(today_spend, 4),
                    "month_spend_usd": round(month_spend, 4),
                    "budget_state": budget_state,
                }
            from daari.auth.budgets import request_quota_report_rows

            payload["request_quotas"] = request_quota_report_rows(
                store,
                ledger,
                soft_ratio=float(ctx.settings.frontier.soft_budget_ratio or 0.0),
                pricing=getattr(ctx.settings, "pricing", None),
                fallback_per_1k=float(
                    getattr(ctx.settings.usage, "frontier_price_per_1k_tokens", 0.002) or 0.002
                ),
                team_id=scope,
            )
            from daari.auth.budgets import (
                model_group_spend_report_rows,
                team_model_spend_report_rows,
            )

            payload["model_group_spend"] = model_group_spend_report_rows(
                store,
                ledger,
                catalog=getattr(ctx.settings, "model_groups", None) or {},
                soft_ratio=float(ctx.settings.frontier.soft_budget_ratio or 0.0),
                pricing=getattr(ctx.settings, "pricing", None),
                fallback_per_1k=float(
                    getattr(ctx.settings.usage, "frontier_price_per_1k_tokens", 0.002) or 0.002
                ),
                team_id=scope,
            )
            payload["team_model_spend"] = team_model_spend_report_rows(
                store,
                ledger,
                soft_ratio=float(ctx.settings.frontier.soft_budget_ratio or 0.0),
                pricing=getattr(ctx.settings, "pricing", None),
                fallback_per_1k=float(
                    getattr(ctx.settings.usage, "frontier_price_per_1k_tokens", 0.002) or 0.002
                ),
                team_id=scope,
            )
            # Frontier spend split by signing credential × slot (team BYOK invoices, #2314).
            payload["frontier_credential_spend"] = []
            spend_ledger = getattr(ctx.router, "spend_ledger", None)
            by_credential = getattr(spend_ledger, "by_credential", None)
            if getattr(spend_ledger, "enabled", False) and callable(by_credential):
                from datetime import datetime, timedelta, timezone

                since = (
                    datetime.now(timezone.utc) - timedelta(days=max(1, days))
                ).isoformat()
                try:
                    payload["frontier_credential_spend"] = by_credential(
                        since=since, team_id=scope
                    )
                except Exception:
                    payload["frontier_credential_spend"] = []
            # Trust PRD T1d: false-hit rates + answer diversity per category.
            trust: dict[str, Any] = {}
            feedback = ctx.router.feedback_store
            payload["tier_divergence"] = {}
            if feedback is not None:
                try:
                    trust["false_hit_rates"] = feedback.shadow_stats(days=max(1, days))
                except Exception:
                    trust["false_hit_rates"] = {}
                # #318: per-category tier divergence from shadow replays.
                try:
                    payload["tier_divergence"] = feedback.tier_shadow_stats(days=max(1, days))
                except Exception:
                    pass
            try:
                trust["diversity"] = ctx.router.semantic_cache.diversity_stats()
            except Exception:
                trust["diversity"] = {}
            payload["cache_trust"] = trust
            for rollup, lim, off in (
                ("clients", clients_limit, clients_offset),
                ("users", users_limit, users_offset),
            ):
                rows, page = page_rollup(payload[rollup], limit=lim, offset=off)
                payload[rollup] = rows
                for field_name, value in page.items():
                    payload[f"{rollup}_{field_name}"] = value
            from datetime import datetime, timedelta, timezone

            from daari.config.settings import merged_model_lifecycle
            from daari.observability.usage import build_deprecation_exposure

            cutoff = (
                datetime.now(timezone.utc) - timedelta(days=max(0, days - 1))
            ).strftime("%Y-%m-%d")
            spend = getattr(ctx.router, "spend_ledger", None)
            exposure_rows: list[dict[str, Any]] = []
            if (
                spend is not None
                and getattr(spend, "enabled", False)
                and hasattr(spend, "model_key_team_counts")
            ):
                try:
                    exposure_rows = list(
                        spend.model_key_team_counts(since_iso=f"{cutoff}T00:00:00+00:00")
                        or []
                    )
                except Exception:
                    exposure_rows = []
            if not exposure_rows and hasattr(ledger, "model_client_counts"):
                try:
                    exposure_rows = list(ledger.model_client_counts(days=max(1, days)) or [])
                except Exception:
                    exposure_rows = []
            payload["deprecations"] = build_deprecation_exposure(
                exposure_rows, merged_model_lifecycle(ctx.settings)
            )
            from daari.observability.performance_alerts import open_alerts_for_settings

            perf = getattr(ctx.router, "performance_ledger", None)
            if perf is not None:
                try:
                    payload["performance_alerts"] = open_alerts_for_settings(
                        perf, ctx.settings
                    )
                except Exception:
                    payload["performance_alerts"] = []
            else:
                payload["performance_alerts"] = []
            return payload

        @router.get("/v1/daari/spend/export")
        async def daari_spend_export(
            request: Request,
            since: str,
            until: str | None = None,
            key: str | None = None,
            team: str | None = None,
            user: str | None = None,
            tier: str | None = None,
            model: str | None = None,
            usage_speed: str | None = None,
            format: str = "json",
            limit: int | None = None,
            offset: int | None = None,
        ) -> Any:
            """Per-request spend rows with CLI-parity filters (#1821)."""
            import csv
            import io

            from fastapi.responses import PlainTextResponse

            from daari.enterprise.audit import parse_since
            from daari.enterprise.postgres_audit import audit_log_from_settings
            from daari.gateway.admin_read import _clamp_page, _page_meta
            from daari.observability.spend import (
                EXPORT_FIELDS,
                annotate_model_group,
                export_dict,
            )

            ctx: AppContext = request.app.state.ctx
            role = _require_role(request, ctx, "analyst")
            team_filter = (team or "").strip() or None
            scope = _admin_team_scope(request, role, team_filter)
            if scope:
                team_filter = scope

            fmt = (format or "json").strip().lower()
            if fmt not in {"json", "csv"}:
                raise HTTPException(status_code=400, detail="format must be json or csv")
            speed_raw = (usage_speed or "").strip().lower() or None
            if speed_raw is not None and speed_raw not in {"fast", "standard"}:
                raise HTTPException(
                    status_code=400, detail="usage_speed must be fast or standard"
                )
            try:
                cutoff = parse_since(since)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            until_cut: str | None = None
            if until is not None and str(until).strip():
                try:
                    until_cut = parse_since(str(until).strip())
                except ValueError as exc:
                    raise HTTPException(status_code=400, detail=str(exc)) from exc

            ledger = getattr(ctx.router, "spend_ledger", None)
            if ledger is None or not getattr(ledger, "enabled", False):
                raise HTTPException(status_code=404, detail="spend log is not enabled")

            lim, off = _clamp_page(limit=limit, offset=offset)
            key_filter = (key or "").strip() or None
            user_filter = (user or "").strip() or None
            tier_filter = (tier or "").strip() or None
            model_filter = (model or "").strip() or None
            filter_kwargs = {
                "since": cutoff,
                "until": until_cut,
                "key_id": key_filter,
                "team_id": team_filter,
                "user_id": user_filter,
                "tier": tier_filter,
                "model": model_filter,
                "usage_speed": speed_raw,
            }
            total = int(ledger.count_rows(**filter_kwargs))
            catalog = getattr(ctx.settings, "model_groups", None) or {}
            rows = [
                export_dict(annotate_model_group(row, catalog))
                for row in ledger.iter_rows(**filter_kwargs, limit=lim, offset=off)
            ]
            page = _page_meta(total, limit=lim, offset=off, returned=len(rows))
            audit_log_from_settings(ctx.settings).record(
                actor=request.headers.get("x-daari-actor", "api"),
                role=role,
                action="admin.spend.export",
                detail={
                    "limit": page.get("limit"),
                    "team_id": team_filter,
                    "returned": len(rows),
                    "format": fmt,
                },
            )
            if fmt == "csv":
                buffer = io.StringIO()
                writer = csv.DictWriter(
                    buffer, fieldnames=EXPORT_FIELDS, lineterminator="\n"
                )
                writer.writeheader()
                for row in rows:
                    writer.writerow(row)
                return PlainTextResponse(
                    buffer.getvalue(),
                    media_type="text/csv",
                    headers={
                        "X-Daari-Total": str(page["total"]),
                        "X-Daari-Limit": str(page["limit"]),
                        "X-Daari-Offset": str(page["offset"]),
                        "X-Daari-Has-More": "true" if page["has_more"] else "false",
                    },
                )
            result: dict[str, Any] = {"rows": rows, **page}
            if team_filter:
                result["team_id"] = team_filter
            return result

        @router.get("/v1/daari/spend/report")
        async def daari_spend_report(
            request: Request,
            since: str,
            group_by: str,
            until: str | None = None,
            bucket: str | None = None,
            key: str | None = None,
            team: str | None = None,
            user: str | None = None,
            tier: str | None = None,
            model: str | None = None,
            usage_speed: str | None = None,
        ) -> dict[str, Any]:
            """Dimension-grouped spend rollup (analyst-gated, #1931)."""
            from daari.enterprise.audit import parse_since
            from daari.enterprise.postgres_audit import audit_log_from_settings
            from daari.observability.spend import parse_group_by

            ctx: AppContext = request.app.state.ctx
            role = _require_role(request, ctx, "analyst")
            team_filter = (team or "").strip() or None
            scope = _admin_team_scope(request, role, team_filter)
            if scope:
                team_filter = scope

            try:
                dims = parse_group_by(group_by)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            if not dims:
                raise HTTPException(status_code=400, detail="group_by is required")
            bucket_raw = (bucket or "").strip().lower() or None
            if bucket_raw is not None and bucket_raw not in {"day", "month", "hour"}:
                raise HTTPException(
                    status_code=400, detail="bucket must be day, month, or hour"
                )
            speed_raw = (usage_speed or "").strip().lower() or None
            if speed_raw is not None and speed_raw not in {"fast", "standard"}:
                raise HTTPException(
                    status_code=400, detail="usage_speed must be fast or standard"
                )
            try:
                cutoff = parse_since(since)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            until_cut: str | None = None
            if until is not None and str(until).strip():
                try:
                    until_cut = parse_since(str(until).strip())
                except ValueError as exc:
                    raise HTTPException(status_code=400, detail=str(exc)) from exc

            ledger = getattr(ctx.router, "spend_ledger", None)
            if ledger is None or not getattr(ledger, "enabled", False):
                raise HTTPException(status_code=404, detail="spend log is not enabled")

            try:
                rows = ledger.grouped_report(
                    since=cutoff,
                    until=until_cut,
                    group_by=dims,
                    bucket=bucket_raw,
                    key_id=(key or "").strip() or None,
                    team_id=team_filter,
                    user_id=(user or "").strip() or None,
                    tier=(tier or "").strip() or None,
                    model=(model or "").strip() or None,
                    usage_speed=speed_raw,
                )
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc

            audit_log_from_settings(ctx.settings).record(
                actor=request.headers.get("x-daari-actor", "api"),
                role=role,
                action="admin.spend.report",
                detail={
                    "team_id": team_filter,
                    "group_by": dims,
                    "bucket": bucket_raw,
                    "returned": len(rows),
                },
            )
            result: dict[str, Any] = {
                "rows": rows,
                "group_by": dims,
                "bucket": bucket_raw,
            }
            if team_filter:
                result["team_id"] = team_filter
            return result

        @router.get("/v1/daari/cache/diversity")
        async def daari_cache_diversity(request: Request) -> dict[str, Any]:
            ctx: AppContext = request.app.state.ctx
            _require_role(request, ctx, "analyst")
            try:
                categories = ctx.router.semantic_cache.diversity_stats()
            except Exception:
                categories = {}
            return {"categories": categories}

        @router.get("/v1/daari/learn/stats")
        async def daari_learn_stats(request: Request, days: int = 7) -> dict[str, Any]:
            ctx: AppContext = request.app.state.ctx
            _require_role(request, ctx, "analyst")
            store = ctx.router.feedback_store
            if store is None:
                raise HTTPException(status_code=404, detail="feedback store is not configured")
            try:
                shadow = store.shadow_stats(days=max(1, days))
            except Exception:
                shadow = {}
            try:
                tier_shadow = store.tier_shadow_stats(days=max(1, days))
            except Exception:
                tier_shadow = {}
            return {
                "days": max(1, days),
                "categories": store.stats(days=max(1, days)),
                "shadow": shadow,
                "tier_shadow": tier_shadow,
            }

        @router.post("/v1/daari/feedback")
        async def daari_feedback(request: Request, body: FeedbackBody) -> dict[str, Any]:
            ctx: AppContext = request.app.state.ctx
            _require_role(request, ctx, "analyst")
            store = ctx.router.feedback_store
            if store is None:
                raise HTTPException(status_code=404, detail="feedback store is not configured")
            try:
                recorded = store.record_signal(body.trace_id, body.signal)
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=safe_detail(exc)) from exc
            if not recorded:
                raise HTTPException(
                    status_code=404, detail=f"no outcome recorded for trace {body.trace_id}"
                )
            # D2a: accepted examples become training data; rejected ones are
            # deleted so they can never be trained on.
            example_store = getattr(ctx.router, "example_store", None)
            if example_store is not None:
                try:
                    if body.signal == "accept":
                        example_store.mark_accepted(body.trace_id)
                    else:
                        example_store.delete(body.trace_id)
                except Exception:
                    pass
            return {"trace_id": body.trace_id, "signal": body.signal, "recorded": True}

        @router.post("/v1/daari/reload-caches")
        async def daari_reload_caches(request: Request) -> dict[str, Any]:
            ctx: AppContext = request.app.state.ctx
            _require_admin_role(request, ctx)
            payload = ctx.reload_cache_handles()
            return {"status": "ok", **payload}

        @router.post("/v1/daari/reload-config")
        async def daari_reload_config(request: Request) -> dict[str, Any]:
            """Re-read config.yaml and live-apply the safe subset (#1234)."""
            ctx: AppContext = request.app.state.ctx
            role = _require_admin_role(request, ctx)
            from daari.server.config_reload import ConfigReloadError, reload_config

            try:
                return await reload_config(
                    request.app,
                    trigger="api",
                    actor=request.headers.get("x-daari-actor", "api"),
                    role=role,
                )
            except ConfigReloadError as exc:
                raise HTTPException(status_code=400, detail=safe_detail(exc)) from exc

        @router.post("/v1/daari/systemone/breaker/reset")
        async def daari_systemone_breaker_reset(request: Request) -> dict[str, Any]:
            """Close open systemone upstream circuits (#1842)."""
            ctx: AppContext = request.app.state.ctx
            role = _require_admin_role(request, ctx)
            from daari.enterprise.postgres_audit import audit_log_from_settings
            from daari.gateway.systemone import (
                breaker_snapshot,
                close_systemone_breakers,
                systemone_breaker_backend,
            )

            before = list(breaker_snapshot())
            backend = systemone_breaker_backend()
            after = close_systemone_breakers()
            audit_log_from_settings(ctx.settings).record(
                actor=request.headers.get("x-daari-actor", "api"),
                role=role,
                action="systemone.breaker.reset",
                detail={"before": before, "after": after, "backend": backend},
            )
            return {"status": "ok", "systemone_breaker": after, "backend": backend}

        @router.post("/v1/daari/breakers/reset")
        async def daari_breakers_reset(request: Request) -> dict[str, Any]:
            """Close open circuits across breaker families (#1932)."""
            ctx: AppContext = request.app.state.ctx
            role = _require_admin_role(request, ctx)
            from daari.enterprise.postgres_audit import audit_log_from_settings
            from daari.router.breaker_inventory import inventory_from_ctx, reset_breakers

            body: dict[str, Any] = {}
            try:
                raw = await request.json()
                if isinstance(raw, dict):
                    body = raw
            except Exception:
                body = {}
            family = body.get("family") or request.query_params.get("family")
            target = body.get("target") or request.query_params.get("target")
            before = inventory_from_ctx(ctx)
            after = reset_breakers(
                ctx,
                family=str(family) if family else None,
                target=str(target) if target else None,
            )
            audit_log_from_settings(ctx.settings).record(
                actor=request.headers.get("x-daari-actor", "api"),
                role=role,
                action="breakers.reset",
                detail={
                    "before": before,
                    "after": after,
                    "family": family,
                    "target": target,
                },
            )
            return {"status": "ok", "breakers": after}

        @router.get("/v1/daari/mcp/activity")
        async def daari_mcp_activity_list(request: Request) -> dict[str, Any]:
            """List in-flight MCP tools/call (and task) activity (#1231)."""
            ctx: AppContext = request.app.state.ctx
            _require_admin_role(request, ctx)
            registry = getattr(ctx, "mcp_activity", None)
            activity = list(registry.list()) if registry is not None else []
            return {"activity": activity}

        @router.post("/v1/daari/mcp/activity/{request_id}/abort")
        async def daari_mcp_activity_abort(request: Request, request_id: str) -> dict[str, Any]:
            """Force-abort an in-flight MCP call; idempotent when already finished (#1231)."""
            ctx: AppContext = request.app.state.ctx
            role = _require_admin_role(request, ctx)
            registry = getattr(ctx, "mcp_activity", None)
            if registry is None:
                raise HTTPException(status_code=404, detail="mcp activity unavailable")
            rid = (request_id or "").strip()
            was_live = registry.get(rid) is not None
            result = registry.abort(rid)
            if result is None:
                raise HTTPException(status_code=404, detail="unknown request_id")
            from daari.enterprise.postgres_audit import audit_log_from_settings
            from daari.gateway.mcp_activity import AUDIT_ABORT_ACTION

            status = "aborted" if was_live else "already_finished"
            audit_log_from_settings(ctx.settings).record(
                actor=request.headers.get("x-daari-actor", "api"),
                role=role,
                action=AUDIT_ABORT_ACTION,
                detail={"request_id": rid, "status": status},
            )
            return {"status": status, "request_id": rid}

        @router.post("/v1/daari/cache/invalidate")
        async def daari_cache_invalidate(request: Request) -> dict[str, Any]:
            ctx: AppContext = request.app.state.ctx
            role = _require_admin_role(request, ctx)
            raw = await request.body()
            payload: dict[str, Any] = {}
            if raw:
                try:
                    parsed = json.loads(raw)
                except json.JSONDecodeError as exc:
                    raise HTTPException(status_code=400, detail="invalid json") from exc
                if not isinstance(parsed, dict):
                    raise HTTPException(status_code=422, detail="JSON object required")
                payload = parsed
            model = payload.get("model")
            entry_hash = payload.get("hash")
            team_id = payload.get("team_id")
            key_id = payload.get("key_id")
            speed = payload.get("speed")
            if model is not None and not isinstance(model, str):
                raise HTTPException(status_code=422, detail="model must be a string")
            if entry_hash is not None and not isinstance(entry_hash, str):
                raise HTTPException(status_code=422, detail="hash must be a string")
            if team_id is not None and not isinstance(team_id, str):
                raise HTTPException(status_code=422, detail="team_id must be a string")
            if key_id is not None and not isinstance(key_id, str):
                raise HTTPException(status_code=422, detail="key_id must be a string")
            if speed is not None and not isinstance(speed, str):
                raise HTTPException(status_code=422, detail="speed must be a string")
            model_s = model.strip() if isinstance(model, str) and model.strip() else None
            hash_s = (
                entry_hash.strip() if isinstance(entry_hash, str) and entry_hash.strip() else None
            )
            team_s = team_id.strip() if isinstance(team_id, str) and team_id.strip() else None
            key_s = key_id.strip() if isinstance(key_id, str) and key_id.strip() else None
            speed_s = speed.strip().lower() if isinstance(speed, str) and speed.strip() else None
            if speed_s is not None and speed_s not in {"fast", "standard"}:
                raise HTTPException(status_code=422, detail="speed must be fast or standard")
            team_s = _invalidate_team_scope(request, team_s)
            l0 = getattr(ctx.router, "cache", None)
            l1 = getattr(ctx.router, "semantic_cache", None)
            from daari.observability.metrics import cache_invalidate_scope

            scope = cache_invalidate_scope(
                model=model_s,
                entry_hash=hash_s,
                team_id=team_s,
                key_id=key_s,
                speed=speed_s,
            )
            try:
                l0_removed = (
                    int(
                        l0.invalidate(
                            model=model_s,
                            entry_hash=hash_s,
                            team_id=team_s,
                            key_id=key_s,
                            speed=speed_s,
                        )
                    )
                    if l0 is not None and hasattr(l0, "invalidate")
                    else 0
                )
                l1_removed = (
                    int(
                        l1.invalidate(
                            model=model_s,
                            entry_hash=hash_s,
                            team_id=team_s,
                            key_id=key_s,
                            speed=speed_s,
                        )
                    )
                    if l1 is not None and hasattr(l1, "invalidate")
                    else 0
                )
            except Exception:
                ctx.metrics.record_cache_invalidate(scope=scope, result="error")
                raise
            ctx.metrics.record_cache_invalidate(
                scope=scope,
                result="ok",
                l0_removed=l0_removed,
                l1_removed=l1_removed,
            )
            log_gateway_event(
                "cache_invalidate",
                {
                    "model": model_s or "",
                    "hash": hash_s or "",
                    "team_id": team_s or "",
                    "key_id": key_s or "",
                    "speed": speed_s or "",
                    "l0_removed": l0_removed,
                    "l1_removed": l1_removed,
                },
            )
            from daari.enterprise.postgres_audit import audit_log_from_settings

            audit_log_from_settings(ctx.settings).record(
                actor=request.headers.get("x-daari-actor", "api"),
                role=role,
                action="cache.invalidate",
                detail={
                    "scope": scope,
                    "l0_removed": l0_removed,
                    "l1_removed": l1_removed,
                    "model": model_s or "",
                    "hash": hash_s or "",
                    "team_id": team_s or "",
                    "key_id": key_s or "",
                    "speed": speed_s or "",
                },
            )
            return {
                "l0_removed": l0_removed,
                "l1_removed": l1_removed,
                "removed": l0_removed + l1_removed,
            }

        def _require_config_editor(ctx: AppContext) -> None:
            if not ctx.settings.observability.config_editor:
                raise HTTPException(status_code=404, detail="config editor disabled")

        def _require_role(request: Request, ctx: AppContext, minimum: str) -> str:
            """Role gate for admin/ops surfaces.

            When SSO is on, enforce IdP roles (master key still counts as admin).
            When SSO is off and a master key is set, admin-level gates require the
            master key; analyst/read surfaces stay viewer-style for virtual keys.
            With no master key (sandbox hatch), gates stay open.
            """
            from daari.enterprise.rbac import role_at_least, role_from_claims
            from daari.server.auth import master_key_matches

            sso = ctx.settings.enterprise.sso
            oidc_ready = bool(
                sso.jwks_url.strip()
                or any(str(u or "").strip() for u in (sso.jwks_urls or []))
                or sso.discovery_url.strip()
            )
            auth = request.headers.get("authorization", "")
            token = ""
            if auth.lower().startswith("bearer "):
                token = auth[len("bearer ") :].strip()
            master_keys = ctx.settings.server.master_keys()

            if not sso.enabled or (not sso.secret and not oidc_ready):
                if master_keys:
                    if master_key_matches(token, master_keys):
                        return "admin"
                    # Viewer-style: virtual keys may satisfy analyst/read minimums.
                    if role_at_least("analyst", minimum):
                        return "analyst"
                    raise HTTPException(status_code=403, detail="master key required")
                return "admin"

            from daari.enterprise.sso import verify_access_token

            if not token:
                raise HTTPException(status_code=401, detail="SSO token required")
            # Master API key still counts as admin when it matches.
            if master_key_matches(token, master_keys):
                return "admin"
            try:
                claims = verify_access_token(token, sso)
            except Exception as exc:  # noqa: BLE001 — surface auth failures as 401
                raise HTTPException(status_code=401, detail=safe_detail(exc)) from exc
            role = role_from_claims(claims, role_claim=sso.role_claim)
            if not role_at_least(role, minimum):
                raise HTTPException(status_code=403, detail="insufficient role")
            request.state.sso_claims = claims
            return role

        def _require_admin_role(request: Request, ctx: AppContext) -> str:
            """Require enterprise.sso.admin_min_role (default admin) when SSO is on."""
            return _require_role(request, ctx, ctx.settings.enterprise.sso.admin_min_role)

        @router.post("/v1/daari/sso/session")
        async def daari_sso_session(request: Request) -> dict[str, Any]:
            """Validate SSO token; optionally mint a virtual key for the subject (#136)."""
            ctx: AppContext = request.app.state.ctx
            sso = ctx.settings.enterprise.sso
            if not sso.enabled:
                raise HTTPException(status_code=404, detail="SSO disabled")
            from daari.enterprise.rbac import role_from_claims
            from daari.enterprise.sso import verify_access_token

            auth = request.headers.get("authorization", "")
            token = auth[len("bearer ") :].strip() if auth.lower().startswith("bearer ") else ""
            if not token:
                raise HTTPException(status_code=401, detail="Bearer token required")
            try:
                claims = verify_access_token(token, sso)
            except Exception as exc:  # noqa: BLE001
                raise HTTPException(status_code=401, detail=safe_detail(exc)) from exc
            subject = str(claims.get("sub") or "")
            role = role_from_claims(claims, role_claim=sso.role_claim)
            result: dict[str, Any] = {
                "sub": subject,
                "role": role,
                "issuer": claims.get("iss"),
            }
            if sso.mint_virtual_key_on_login and subject:
                from daari.auth.postgres_virtual_keys import virtual_key_store_from_settings
                from daari.enterprise.postgres_audit import audit_log_from_settings
                from daari.enterprise.sso_keys import UnmappedSsoPolicy, sync_sso_virtual_key

                store = getattr(request.app.state, "virtual_key_store", None) or getattr(
                    ctx, "virtual_key_store", None
                )
                if store is None:
                    store = virtual_key_store_from_settings(ctx.settings)
                try:
                    minted = sync_sso_virtual_key(
                        store,
                        subject=subject,
                        claims=claims,
                        sso=sso,
                        audit=audit_log_from_settings(ctx.settings),
                        role=role,
                    )
                except UnmappedSsoPolicy as exc:
                    raise HTTPException(status_code=403, detail=safe_detail(exc)) from exc
                result.update(minted)
            return result

        @router.get("/v1/daari/config")
        async def daari_config_get(request: Request) -> dict[str, Any]:
            """Safe config subset for the web UI editor (issue #115, #1111)."""
            ctx: AppContext = request.app.state.ctx
            _require_config_editor(ctx)
            _require_role(request, ctx, "analyst")
            from daari.config.ownership import (
                config_file_path,
                live_config_payload,
                load_file_document,
                ownership_fields,
            )

            payload = live_config_payload(ctx.settings)
            overrides = getattr(request.app.state, "config_runtime_overrides", None) or set()
            path = config_file_path(ctx.settings)
            payload["ownership"] = ownership_fields(
                payload,
                file_doc=load_file_document(path),
                runtime_overrides=overrides,
            )
            return payload

        @router.patch("/v1/daari/config")
        async def daari_config_patch(request: Request) -> dict[str, Any]:
            """Apply a safe config subset; optional `persist: true` writes config.yaml."""
            ctx: AppContext = request.app.state.ctx
            _require_config_editor(ctx)
            role = _require_admin_role(request, ctx)
            body = await request.json()
            persist = bool(body.pop("persist", False)) if isinstance(body, dict) else False
            ephemeral = bool(body.pop("ephemeral", False)) if isinstance(body, dict) else False
            from daari.config.validate import (
                ConfigValidationError,
                merged_boundaries,
                validated_cache,
                validated_decisions,
                validated_frontier,
                validated_guardrails,
                validated_integrations,
                validated_observability,
                validated_routing,
                validated_security,
                validated_systemone,
            )

            # Validate the whole patch before touching live settings, so a bad
            # field is a 400 instead of a half-applied config.
            try:
                routing = validated_routing(
                    body.get("routing") or {},
                    known_virtual_models=dict(
                        getattr(ctx.settings.routing, "virtual_models", None) or {}
                    ),
                )
                frontier = validated_frontier(body.get("frontier") or {})
                cache = validated_cache(body.get("cache") or {})
                integrations = validated_integrations(body.get("integrations") or {})
                observability = validated_observability(body.get("observability") or {})
                guardrails = validated_guardrails(body.get("guardrails") or {})
                decisions = validated_decisions(body.get("decisions") or {})
                systemone = validated_systemone(body.get("systemone") or {})
                security = validated_security(body.get("security") or {})
                raw_boundaries = body.get("boundaries") or {}
                new_boundaries = (
                    merged_boundaries(ctx.settings.boundaries, raw_boundaries)
                    if raw_boundaries
                    else None
                )
            except ConfigValidationError as exc:
                raise HTTPException(status_code=400, detail=safe_detail(exc)) from exc
            boundaries = raw_boundaries
            from daari.gateway.config_live import apply_live_config

            try:
                apply_live_config(
                    ctx,
                    app_state=request.app.state,
                    routing=routing,
                    frontier=frontier,
                    cache=cache,
                    integrations=integrations,
                    observability=observability,
                    guardrails=guardrails,
                    decisions=decisions,
                    systemone=systemone,
                    security=security,
                    new_boundaries=new_boundaries,
                )
            except ConfigValidationError as exc:
                raise HTTPException(status_code=400, detail=safe_detail(exc)) from exc
            from daari.config.ownership import (
                EPHEMERAL_WARNING,
                patch_field_keys,
            )

            touched = patch_field_keys(
                {
                    "routing": routing,
                    "frontier": frontier,
                    "cache": cache,
                    "boundaries": boundaries,
                    "integrations": integrations,
                    "observability": observability,
                    "guardrails": guardrails,
                    "decisions": decisions,
                    "systemone": systemone,
                    "security": security,
                }
            )
            overrides = getattr(request.app.state, "config_runtime_overrides", None)
            if overrides is None:
                overrides = set()
                request.app.state.config_runtime_overrides = overrides
            persisted_path = None
            if persist:
                from daari.config.persist import persist_safe_config

                persisted_path = str(
                    persist_safe_config(
                        {
                            "routing": routing,
                            "frontier": frontier,
                            "cache": cache,
                            "boundaries": boundaries,
                            "integrations": integrations,
                            "observability": observability,
                            "guardrails": guardrails,
                            "decisions": decisions,
                            "systemone": systemone,
                            "security": security,
                        }
                    )
                )
                overrides.difference_update(touched)
            else:
                overrides.update(touched)
            from daari.enterprise.postgres_audit import audit_log_from_settings

            audit_detail: dict[str, Any] = {
                "keys": sorted(body.keys()),
                "persist": persist,
                "ephemeral": (not persist) or ephemeral,
            }
            if not persist:
                audit_detail["runtime_only"] = sorted(touched)
            audit_log_from_settings(ctx.settings).record(
                actor=request.headers.get("x-daari-actor", "api"),
                role=role,
                action="config.patch",
                detail=audit_detail,
            )
            result = await daari_config_get(request)
            if persisted_path:
                result["persisted_to"] = persisted_path
            elif not persist:
                result["warning"] = EPHEMERAL_WARNING
            return result

        @router.get("/v1/daari/audit")
        async def daari_audit_list(
            request: Request,
            limit: int | None = None,
            offset: int | None = None,
            team_id: str | None = None,
        ) -> dict[str, Any]:
            """Hash-chained audit feed with keys/teams pagination (#1530)."""
            ctx: AppContext = request.app.state.ctx
            role = _require_role(request, ctx, "analyst")
            scope = _inventory_team_scope(request, role, team_id)
            from daari.enterprise.postgres_audit import audit_log_from_settings
            from daari.gateway.admin_read import _clamp_page, _page_meta

            lim, off = _clamp_page(limit=limit, offset=offset)
            log = audit_log_from_settings(ctx.settings)
            total = log.count(team_id=scope)
            entries = log.list(limit=lim, offset=off, team_id=scope)
            return {
                "entries": entries,
                **_page_meta(total, limit=lim, offset=off, returned=len(entries)),
            }

        @router.get("/v1/daari/anthropic/enforcement")
        async def daari_anthropic_enforcement(request: Request) -> dict[str, Any]:
            """Locally synced Anthropic user-profile enforcement state (#1866)."""
            ctx: AppContext = request.app.state.ctx
            _require_role(request, ctx, "analyst")
            from daari.enterprise.enforcement_sync import store_from_settings

            store = store_from_settings(ctx.settings)
            profiles = store.load()
            return {
                "profiles": profiles,
                "enforced_count": store.enforced_count(),
            }

        @router.post("/v1/daari/webhooks/anthropic/org")
        async def daari_anthropic_org_webhook(request: Request) -> dict[str, Any]:
            """Ingest Anthropic organization enforcement webhooks (#1875, #1914)."""
            import asyncio

            ctx: AppContext = request.app.state.ctx
            from daari.enterprise.anthropic_org_webhooks import (
                OrgWebhookDisabled,
                OrgWebhookUnauthorized,
                ingest_org_webhook,
            )
            from daari.enterprise.enforcement_sync import (
                DEFAULT_BASE_URL,
                store_from_settings,
            )
            from daari.enterprise.postgres_audit import audit_log_from_settings

            anthropic = ctx.settings.anthropic
            secret = (anthropic.org_webhook_signing_secret or "").strip()
            if not secret:
                raise HTTPException(status_code=404, detail="Not Found")
            body = await request.body()
            headers = {k: v for k, v in request.headers.items()}
            base_url = DEFAULT_BASE_URL
            for entry in getattr(ctx.settings.frontier, "providers", None) or []:
                provider = str(getattr(entry, "provider", "") or "").lower()
                url = str(getattr(entry, "base_url", "") or "").strip()
                if provider in {"anthropic", "claude"} or "anthropic.com" in url.lower():
                    if url:
                        base_url = url
                    break
            else:
                if (ctx.settings.frontier.provider or "").lower() in {
                    "anthropic",
                    "claude",
                }:
                    base_url = ctx.settings.frontier.base_url or DEFAULT_BASE_URL
            store = store_from_settings(ctx.settings)
            redis_client = getattr(store, "redis", None)
            try:
                return await asyncio.to_thread(
                    ingest_org_webhook,
                    body=body,
                    headers=headers,
                    signing_secret=secret,
                    signing_secret_previous=(
                        anthropic.org_webhook_signing_secret_previous or ""
                    ),
                    user_profiles=dict(anthropic.user_profiles or {}),
                    store=store,
                    api_key=ctx.settings.resolve_frontier_api_key() or "",
                    base_url=base_url,
                    redis=redis_client,
                    audit=audit_log_from_settings(ctx.settings),
                    metrics=getattr(ctx, "metrics", None),
                )
            except OrgWebhookDisabled:
                raise HTTPException(status_code=404, detail="Not Found") from None
            except OrgWebhookUnauthorized as exc:
                raise HTTPException(status_code=401, detail=str(exc)) from None

        @router.get("/v1/daari/events")
        async def daari_events_list(
            request: Request,
            limit: int | None = None,
            offset: int | None = None,
            cursor: str | None = None,
            team_id: str | None = None,
            key_id: str | None = None,
            kind: str | None = None,
            since: str | None = None,
            until: str | None = None,
        ) -> dict[str, Any]:
            """Newest-first gateway request/event log (#1683)."""
            ctx: AppContext = request.app.state.ctx
            role = _require_role(request, ctx, "analyst")
            scope = _admin_team_scope(request, role, team_id)
            from daari.enterprise.audit import parse_since
            from daari.gateway.admin_read import MAX_EVENTS_LIMIT, _clamp_page, _page_meta
            from daari.gateway.postgres_request_log import request_log_store_from_settings

            store = request_log_store_from_settings(ctx.settings)
            if store is None:
                raise HTTPException(
                    status_code=501,
                    detail=(
                        "request-log listing requires "
                        "observability.request_log.backend=postgres"
                    ),
                )
            lim, off = _clamp_page(limit=limit, offset=offset, maximum=MAX_EVENTS_LIMIT)
            before_id = _parse_event_cursor(cursor)
            key = (key_id or "").strip() or None
            kind_norm = (kind or "").strip().lower() or None
            since_cut: str | None = None
            until_cut: str | None = None
            if since is not None and str(since).strip():
                try:
                    since_cut = parse_since(str(since).strip())
                except ValueError as exc:
                    raise HTTPException(status_code=400, detail=str(exc)) from exc
            if until is not None and str(until).strip():
                try:
                    until_cut = parse_since(str(until).strip())
                except ValueError as exc:
                    raise HTTPException(status_code=400, detail=str(exc)) from exc
            events, total = store.query_events(
                limit=lim,
                offset=off,
                before_id=before_id,
                team_id=scope,
                key_id=key,
                kind=kind_norm,
                since=since_cut,
                until=until_cut,
            )
            page = _page_meta(total, limit=lim, offset=off, returned=len(events))
            result: dict[str, Any] = {"events": events, **page}
            if events and page["has_more"]:
                result["next_cursor"] = str(events[-1]["id"])
            else:
                result["next_cursor"] = None
            if scope:
                result["team_id"] = scope
            if key:
                result["key_id"] = key
            if since_cut:
                result["since"] = since_cut
            if until_cut:
                result["until"] = until_cut
            from daari.enterprise.postgres_audit import audit_log_from_settings

            audit_log_from_settings(ctx.settings).record(
                actor=request.headers.get("x-daari-actor", "api"),
                role=role,
                action="admin.events.list",
                detail={
                    "limit": page.get("limit"),
                    "team_id": scope,
                    "returned": len(events),
                },
            )
            return result

        @router.get("/v1/daari/keys")
        async def daari_keys_list(
            request: Request,
            limit: int | None = None,
            offset: int | None = None,
            status: str | None = None,
            idle_days: int | None = None,
            team_id: str | None = None,
            creator_user_id: str | None = None,
        ) -> dict[str, Any]:
            """Redacted virtual-key inventory for the local admin plane (#1477/#1499/#1545/#2531)."""
            ctx: AppContext = request.app.state.ctx
            role = _require_admin_role(request, ctx)
            scope = _inventory_team_scope(request, role, team_id)
            can_view_creators = _caller_can_view_creators(request, role)
            wanted_creator = (creator_user_id or "").strip() or None
            if wanted_creator is not None and not can_view_creators:
                raise HTTPException(
                    status_code=403, detail="creator view permission required"
                )
            from daari.enterprise.postgres_audit import audit_log_from_settings
            from daari.gateway.admin_read import keys_inventory

            store = getattr(request.app.state, "virtual_key_store", None) or getattr(
                ctx, "virtual_key_store", None
            )
            ledger = getattr(ctx.router, "usage_ledger", None)
            try:
                result = keys_inventory(
                    store,
                    ledger=ledger,
                    pricing=getattr(ctx.settings, "pricing", None),
                    fallback_per_1k=float(
                        getattr(ctx.settings.usage, "frontier_price_per_1k_tokens", 0.002) or 0.002
                    ),
                    limit=limit,
                    offset=offset,
                    status=status,
                    idle_days=idle_days,
                    team_id=scope,
                    creator_user_id=wanted_creator,
                    include_creator=can_view_creators,
                )
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            audit_detail: dict[str, Any] = {
                "limit": result.get("limit"),
                "offset": result.get("offset"),
                "total": result.get("total"),
                "returned": len(result.get("keys") or []),
                "team_id": scope,
            }
            if wanted_creator is not None:
                audit_detail["creator_user_id"] = wanted_creator
            audit_log_from_settings(ctx.settings).record(
                actor=request.headers.get("x-daari-actor", "api"),
                role=role,
                action="admin.keys.list",
                detail=audit_detail,
            )
            return result

        @router.get("/v1/daari/lockouts")
        async def daari_lockouts_list(request: Request) -> dict[str, Any]:
            """Currently locked key prefixes and seconds until expiry."""
            ctx: AppContext = request.app.state.ctx
            role = _require_role(request, ctx, "analyst")
            lockout = getattr(request.app.state, "key_lockout", None)
            if lockout is None:
                raise HTTPException(status_code=503, detail="key lockout is not configured")
            rows = lockout.locked_inventory()
            from daari.enterprise.postgres_audit import audit_log_from_settings

            audit_log_from_settings(ctx.settings).record(
                actor=request.headers.get("x-daari-actor", "api"),
                role=role,
                action="admin.lockouts.list",
                detail={
                    "returned": len(rows),
                    "prefixes": [str(row.get("prefix") or "") for row in rows],
                },
            )
            return {"lockouts": rows}

        @router.post("/v1/daari/keys/unlock")
        async def daari_keys_unlock(request: Request) -> dict[str, Any]:
            """Clear an active key-prefix lockout (#1704). Admin / master key."""
            ctx: AppContext = request.app.state.ctx
            role = _require_admin_role(request, ctx)
            try:
                body = await request.json()
            except Exception as exc:
                raise HTTPException(status_code=400, detail="prefix is required") from exc
            raw = ""
            if isinstance(body, dict):
                raw = str(body.get("prefix") or "").strip()
            if not raw:
                raise HTTPException(status_code=400, detail="prefix is required")
            lockout = getattr(request.app.state, "key_lockout", None)
            if lockout is None:
                raise HTTPException(status_code=503, detail="key lockout is not configured")
            prefix = lockout.subject(raw)
            cleared = bool(lockout.unlock(raw))
            from daari.auth.key_lockout_alerts import clear_key_locked_alert
            from daari.enterprise.audit import record_auth_key_unlocked
            from daari.enterprise.postgres_audit import audit_log_from_settings

            clear_key_locked_alert(prefix, redis=getattr(lockout, "redis", None))
            record_auth_key_unlocked(
                audit_log_from_settings(ctx.settings),
                prefix=prefix,
                actor=request.headers.get("x-daari-actor", "api"),
                role=role,
            )
            return {"status": "ok", "prefix": prefix, "cleared": cleared}

        @router.post("/v1/daari/keys/revoke-subject")
        async def daari_keys_revoke_subject(request: Request) -> dict[str, Any]:
            """Revoke every live key for an IdP subject (#2145). Admin / master key."""
            ctx: AppContext = request.app.state.ctx
            role = _require_admin_role(request, ctx)
            try:
                body = await request.json()
            except Exception as exc:
                raise HTTPException(status_code=400, detail="subject is required") from exc
            subject = ""
            if isinstance(body, dict):
                subject = str(body.get("subject") or "").strip()
            if not subject:
                raise HTTPException(status_code=400, detail="subject is required")
            store = getattr(request.app.state, "virtual_key_store", None) or getattr(
                ctx, "virtual_key_store", None
            )
            if store is None:
                raise HTTPException(status_code=503, detail="virtual key store is not configured")
            from daari.enterprise.postgres_audit import audit_log_from_settings
            from daari.enterprise.sso_keys import revoke_subject_keys

            result = revoke_subject_keys(
                store,
                subject=subject,
                audit=audit_log_from_settings(ctx.settings),
                actor=request.headers.get("x-daari-actor", "api"),
                role=role,
            )
            return {"revoked": int(result.get("revoked") or 0)}

        @router.patch("/v1/daari/keys/{key_id}")
        async def daari_keys_patch(request: Request, key_id: str) -> dict[str, Any]:
            """Update redacted key fields (``allowed_ips``, frontier BYOK) (#2154/#2216)."""
            ctx: AppContext = request.app.state.ctx
            role = _require_admin_role(request, ctx)
            try:
                body = await request.json()
            except Exception as exc:
                raise HTTPException(status_code=400, detail="JSON body required") from exc
            patchable = {
                "allowed_ips",
                "frontier_api_key",
                "frontier_pool",
                "frontier_is_exclusive",
                "frontier_is_byok_only",
                "frontier_is_required",
                "frontier_allowed_models",
            }
            if not isinstance(body, dict) or not patchable.intersection(body):
                raise HTTPException(
                    status_code=400,
                    detail=(
                        "allowed_ips, frontier_api_key, frontier_pool, "
                        "frontier_is_exclusive, frontier_is_byok_only, frontier_is_required, "
                        "or frontier_allowed_models is required"
                    ),
                )
            store = getattr(request.app.state, "virtual_key_store", None) or getattr(
                ctx, "virtual_key_store", None
            )
            if store is None:
                raise HTTPException(status_code=503, detail="virtual key store is not configured")
            updated = False
            actions: list[str] = []
            try:
                if "allowed_ips" in body:
                    raw_ips = body.get("allowed_ips")
                    if raw_ips is None or raw_ips == []:
                        ips: list[str] | None = None
                    elif isinstance(raw_ips, list):
                        ips = [str(item) for item in raw_ips]
                    else:
                        raise HTTPException(
                            status_code=400,
                            detail="allowed_ips must be a list of IP or CIDR strings",
                        )
                    if not store.update_ip_access(key_id, allowed_ips=ips):
                        raise HTTPException(status_code=404, detail=f"key {key_id} not found")
                    updated = True
                    actions.append("admin.keys.patch_ips")
                if (
                    "frontier_api_key" in body
                    or "frontier_pool" in body
                    or "frontier_is_exclusive" in body
                    or "frontier_is_byok_only" in body
                    or "frontier_is_required" in body
                    or "frontier_allowed_models" in body
                ):
                    bind_kwargs: dict[str, Any] = {}
                    if "frontier_api_key" in body:
                        bind_kwargs["frontier_api_key"] = body.get("frontier_api_key")
                    if "frontier_pool" in body:
                        bind_kwargs["frontier_pool"] = body.get("frontier_pool")
                    if "frontier_is_exclusive" in body:
                        bind_kwargs["frontier_is_exclusive"] = body.get("frontier_is_exclusive")
                    if "frontier_is_byok_only" in body:
                        bind_kwargs["frontier_is_byok_only"] = body.get("frontier_is_byok_only")
                    if "frontier_is_required" in body:
                        bind_kwargs["frontier_is_required"] = body.get("frontier_is_required")
                    if "frontier_allowed_models" in body:
                        bind_kwargs["frontier_allowed_models"] = body.get("frontier_allowed_models")
                    if not store.update_frontier_binding(key_id, **bind_kwargs):
                        raise HTTPException(status_code=404, detail=f"key {key_id} not found")
                    updated = True
                    actions.append("admin.keys.patch_frontier")
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            if not updated:
                raise HTTPException(status_code=404, detail=f"key {key_id} not found")
            from daari.enterprise.postgres_audit import audit_log_from_settings
            from daari.gateway.admin_read import redact_key

            key = next((item for item in (store.list() or []) if item.key_id == key_id), None)
            if key is None:
                raise HTTPException(status_code=404, detail=f"key {key_id} not found")
            row = redact_key(key, include_creator=_caller_can_view_creators(request, role))
            audit = audit_log_from_settings(ctx.settings)
            actor = request.headers.get("x-daari-actor", "api")
            if "admin.keys.patch_ips" in actions:
                audit.record(
                    actor=actor,
                    role=role,
                    action="admin.keys.patch_ips",
                    detail={"key_id": key_id, "allowed_ips": row.get("allowed_ips")},
                )
            if "admin.keys.patch_frontier" in actions:
                audit.record(
                    actor=actor,
                    role=role,
                    action="admin.keys.patch_frontier",
                    detail={
                        "key_id": key_id,
                        "frontier_api_key": row.get("frontier_api_key"),
                        "frontier_pool": row.get("frontier_pool"),
                        "frontier_is_exclusive": row.get("frontier_is_exclusive"),
                        "frontier_is_byok_only": row.get("frontier_is_byok_only"),
                        "frontier_is_required": row.get("frontier_is_required"),
                        "frontier_allowed_models": row.get("frontier_allowed_models"),
                    },
                )
            return row

        @router.get("/v1/daari/teams")
        async def daari_teams_list(
            request: Request,
            limit: int | None = None,
            offset: int | None = None,
            team_id: str | None = None,
        ) -> dict[str, Any]:
            """Redacted team inventory for the local admin plane (#1477/#1499)."""
            ctx: AppContext = request.app.state.ctx
            role = _require_admin_role(request, ctx)
            scope = _inventory_team_scope(request, role, team_id)
            from daari.enterprise.postgres_audit import audit_log_from_settings
            from daari.gateway.admin_read import teams_inventory

            store = getattr(request.app.state, "virtual_key_store", None) or getattr(
                ctx, "virtual_key_store", None
            )
            ledger = getattr(ctx.router, "usage_ledger", None)
            result = teams_inventory(
                store,
                ledger=ledger,
                pricing=getattr(ctx.settings, "pricing", None),
                fallback_per_1k=float(
                    getattr(ctx.settings.usage, "frontier_price_per_1k_tokens", 0.002) or 0.002
                ),
                limit=limit,
                offset=offset,
                team_id=scope,
            )
            audit_log_from_settings(ctx.settings).record(
                actor=request.headers.get("x-daari-actor", "api"),
                role=role,
                action="admin.teams.list",
                detail={
                    "limit": result.get("limit"),
                    "offset": result.get("offset"),
                    "total": result.get("total"),
                    "returned": len(result.get("teams") or []),
                },
            )
            return result

        @router.patch("/v1/daari/teams/{team_id}")
        async def daari_teams_patch(request: Request, team_id: str) -> dict[str, Any]:
            """Update redacted team fields (``allowed_ips``, frontier BYOK) (#2154/#2216)."""
            ctx: AppContext = request.app.state.ctx
            role = _require_admin_role(request, ctx)
            try:
                body = await request.json()
            except Exception as exc:
                raise HTTPException(status_code=400, detail="JSON body required") from exc
            patchable = {
                "allowed_ips",
                "frontier_api_key",
                "frontier_pool",
                "frontier_is_exclusive",
                "frontier_is_byok_only",
                "frontier_is_required",
                "frontier_allowed_models",
            }
            if not isinstance(body, dict) or not patchable.intersection(body):
                raise HTTPException(
                    status_code=400,
                    detail=(
                        "allowed_ips, frontier_api_key, frontier_pool, "
                        "frontier_is_exclusive, frontier_is_byok_only, frontier_is_required, "
                        "or frontier_allowed_models is required"
                    ),
                )
            store = getattr(request.app.state, "virtual_key_store", None) or getattr(
                ctx, "virtual_key_store", None
            )
            if store is None:
                raise HTTPException(status_code=503, detail="virtual key store is not configured")
            updated = False
            actions: list[str] = []
            try:
                if "allowed_ips" in body:
                    raw_ips = body.get("allowed_ips")
                    if raw_ips is None or raw_ips == []:
                        ips: list[str] | None = None
                    elif isinstance(raw_ips, list):
                        ips = [str(item) for item in raw_ips]
                    else:
                        raise HTTPException(
                            status_code=400,
                            detail="allowed_ips must be a list of IP or CIDR strings",
                        )
                    if not store.update_team_ip_access(team_id, allowed_ips=ips):
                        raise HTTPException(status_code=404, detail=f"team {team_id} not found")
                    updated = True
                    actions.append("admin.teams.patch_ips")
                if (
                    "frontier_api_key" in body
                    or "frontier_pool" in body
                    or "frontier_is_exclusive" in body
                    or "frontier_is_byok_only" in body
                    or "frontier_is_required" in body
                    or "frontier_allowed_models" in body
                ):
                    bind_kwargs: dict[str, Any] = {}
                    if "frontier_api_key" in body:
                        bind_kwargs["frontier_api_key"] = body.get("frontier_api_key")
                    if "frontier_pool" in body:
                        bind_kwargs["frontier_pool"] = body.get("frontier_pool")
                    if "frontier_is_exclusive" in body:
                        bind_kwargs["frontier_is_exclusive"] = body.get("frontier_is_exclusive")
                    if "frontier_is_byok_only" in body:
                        bind_kwargs["frontier_is_byok_only"] = body.get("frontier_is_byok_only")
                    if "frontier_is_required" in body:
                        bind_kwargs["frontier_is_required"] = body.get("frontier_is_required")
                    if "frontier_allowed_models" in body:
                        bind_kwargs["frontier_allowed_models"] = body.get("frontier_allowed_models")
                    if not store.update_team_frontier_binding(team_id, **bind_kwargs):
                        raise HTTPException(status_code=404, detail=f"team {team_id} not found")
                    updated = True
                    actions.append("admin.teams.patch_frontier")
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            if not updated:
                raise HTTPException(status_code=404, detail=f"team {team_id} not found")
            from daari.enterprise.postgres_audit import audit_log_from_settings
            from daari.gateway.admin_read import redact_team

            team = store.get_team(team_id)
            if team is None:
                raise HTTPException(status_code=404, detail=f"team {team_id} not found")
            row = redact_team(team)
            audit = audit_log_from_settings(ctx.settings)
            actor = request.headers.get("x-daari-actor", "api")
            if "admin.teams.patch_ips" in actions:
                audit.record(
                    actor=actor,
                    role=role,
                    action="admin.teams.patch_ips",
                    detail={"team_id": team_id, "allowed_ips": row.get("allowed_ips")},
                )
            if "admin.teams.patch_frontier" in actions:
                audit.record(
                    actor=actor,
                    role=role,
                    action="admin.teams.patch_frontier",
                    detail={
                        "team_id": team_id,
                        "frontier_api_key": row.get("frontier_api_key"),
                        "frontier_pool": row.get("frontier_pool"),
                        "frontier_is_exclusive": row.get("frontier_is_exclusive"),
                        "frontier_is_byok_only": row.get("frontier_is_byok_only"),
                        "frontier_is_required": row.get("frontier_is_required"),
                        "frontier_allowed_models": row.get("frontier_allowed_models"),
                    },
                )
            return row

        @router.get("/v1/daari/users")
        async def daari_users_list(
            request: Request,
            limit: int | None = None,
            offset: int | None = None,
            blocked: bool | None = None,
            user_id: str | None = None,
        ) -> dict[str, Any]:
            """Ledger-derived end-user inventory with block / cap overrides (#1547)."""
            ctx: AppContext = request.app.state.ctx
            role = _require_admin_role(request, ctx)
            from daari.enterprise.postgres_audit import audit_log_from_settings
            from daari.gateway.admin_read import end_users_inventory

            store = getattr(request.app.state, "virtual_key_store", None) or getattr(
                ctx, "virtual_key_store", None
            )
            ledger = getattr(ctx.router, "usage_ledger", None)
            result = end_users_inventory(
                store,
                ledger=ledger,
                pricing=getattr(ctx.settings, "pricing", None),
                fallback_per_1k=float(
                    getattr(ctx.settings.usage, "frontier_price_per_1k_tokens", 0.002) or 0.002
                ),
                limit=limit,
                offset=offset,
                blocked=blocked,
                user_id=user_id,
            )
            audit_log_from_settings(ctx.settings).record(
                actor=request.headers.get("x-daari-actor", "api"),
                role=role,
                action="admin.users.list",
                detail={
                    "limit": result.get("limit"),
                    "offset": result.get("offset"),
                    "total": result.get("total"),
                    "returned": len(result.get("users") or []),
                    "blocked": blocked,
                },
            )
            return result

        @router.patch("/v1/daari/users/{user_id}")
        async def daari_users_patch(request: Request, user_id: str) -> dict[str, Any]:
            """Block / unblock an end-user or set their daily USD cap override (#1547)."""
            ctx: AppContext = request.app.state.ctx
            role = _require_admin_role(request, ctx)
            try:
                body = await request.json()
            except Exception as exc:
                raise HTTPException(status_code=400, detail="JSON body required") from exc
            if not isinstance(body, dict) or not {"blocked", "user_usd_cap"}.intersection(body):
                raise HTTPException(status_code=400, detail="blocked or user_usd_cap is required")
            store = getattr(request.app.state, "virtual_key_store", None) or getattr(
                ctx, "virtual_key_store", None
            )
            if store is None or not hasattr(store, "set_end_user_blocked"):
                raise HTTPException(status_code=503, detail="virtual key store is not configured")
            from daari.auth.end_users import coerce_user_usd_cap, normalize_end_user_id
            from daari.enterprise.postgres_audit import audit_log_from_settings
            from daari.gateway.admin_read import end_user_row

            try:
                named = normalize_end_user_id(user_id)
                actions: list[tuple[str, dict[str, Any]]] = []
                if "blocked" in body:
                    flag = body.get("blocked")
                    if not isinstance(flag, bool):
                        raise ValueError("blocked must be true or false")
                    reason = body.get("reason")
                    if reason is not None and not isinstance(reason, str):
                        raise ValueError("reason must be a string")
                    store.set_end_user_blocked(named, flag, reason=reason)
                    actions.append(
                        (
                            "admin.users.block" if flag else "admin.users.unblock",
                            {"user_id": named, "reason": (reason or "").strip() or None},
                        )
                    )
                if "user_usd_cap" in body:
                    cap = coerce_user_usd_cap(body.get("user_usd_cap"))
                    store.set_end_user_cap(named, cap)
                    actions.append(("admin.users.cap", {"user_id": named, "user_usd_cap": cap}))
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            override = store.get_end_user(named)
            usage = None
            ledger = getattr(ctx.router, "usage_ledger", None)
            if ledger is not None and getattr(ledger, "enabled", False):
                try:
                    usage = next(
                        (
                            row
                            for row in ledger.end_users(
                                pricing=getattr(ctx.settings, "pricing", None),
                                fallback_per_1k=float(
                                    getattr(
                                        ctx.settings.usage, "frontier_price_per_1k_tokens", 0.002
                                    )
                                    or 0.002
                                ),
                            )
                            if row.get("user_id") == named
                        ),
                        None,
                    )
                except Exception:
                    usage = None
            audit = audit_log_from_settings(ctx.settings)
            actor = request.headers.get("x-daari-actor", "api")
            for action, detail in actions:
                audit.record(actor=actor, role=role, action=action, detail=detail)
                log_gateway_event(action.replace(".", "_"), {**detail, "actor": actor})
            return end_user_row(named, usage=usage, override=override)

        @router.get("/v1/daari/app-groups")
        async def daari_app_groups_list(request: Request) -> dict[str, Any]:
            """List configured app groups and their current window spend (#2530)."""
            ctx: AppContext = request.app.state.ctx
            _require_role(request, ctx, "analyst")
            return {"app_groups": _stats_app_groups(request)}

        @router.post("/v1/daari/app-groups", status_code=201)
        async def daari_app_groups_create(request: Request) -> dict[str, Any]:
            """Create a named app group with shared budget and key/team members (#2530)."""
            ctx: AppContext = request.app.state.ctx
            role = _require_admin_role(request, ctx)
            try:
                body = await request.json()
            except Exception as exc:
                raise HTTPException(status_code=400, detail="JSON body required") from exc
            if not isinstance(body, dict):
                raise HTTPException(status_code=400, detail="JSON object body required")
            store = getattr(request.app.state, "virtual_key_store", None) or getattr(
                ctx, "virtual_key_store", None
            )
            if store is None or not getattr(store, "enabled", False):
                raise HTTPException(status_code=503, detail="virtual key store is not configured")
            gid = body.get("app_group_id") or body.get("name")
            try:
                group = store.create_app_group(
                    str(gid or ""),
                    name=body.get("name"),
                    max_budget=body.get("max_budget", 0.0),
                    max_requests=body.get("max_requests", 0),
                    budget_window=body.get("budget_window", "day"),
                    key_ids=body.get("key_ids"),
                    team_ids=body.get("team_ids"),
                    metadata=body.get("metadata"),
                )
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            from daari.enterprise.postgres_audit import audit_log_from_settings

            audit_log_from_settings(ctx.settings).record(
                actor=request.headers.get("x-daari-actor", "api"),
                role=role,
                action="admin.app_groups.create",
                detail={"app_group_id": group.app_group_id, "max_budget": group.max_budget},
            )
            log_gateway_event(
                "admin_app_group_created",
                {"app_group_id": group.app_group_id, "max_budget": group.max_budget},
            )
            return group.as_dict()

        @router.get("/v1/daari/app-groups/{app_group_id}")
        async def daari_app_groups_get(request: Request, app_group_id: str) -> dict[str, Any]:
            ctx: AppContext = request.app.state.ctx
            _require_role(request, ctx, "analyst")
            store = getattr(request.app.state, "virtual_key_store", None) or getattr(
                ctx, "virtual_key_store", None
            )
            if store is None or not getattr(store, "enabled", False):
                raise HTTPException(status_code=503, detail="virtual key store is not configured")
            group = store.get_app_group(app_group_id)
            if group is None:
                raise HTTPException(status_code=404, detail=f"app_group {app_group_id} not found")
            return group.as_dict()

        @router.patch("/v1/daari/app-groups/{app_group_id}")
        async def daari_app_groups_patch(request: Request, app_group_id: str) -> dict[str, Any]:
            ctx: AppContext = request.app.state.ctx
            role = _require_admin_role(request, ctx)
            try:
                body = await request.json()
            except Exception as exc:
                raise HTTPException(status_code=400, detail="JSON body required") from exc
            if not isinstance(body, dict):
                raise HTTPException(status_code=400, detail="JSON object body required")
            store = getattr(request.app.state, "virtual_key_store", None) or getattr(
                ctx, "virtual_key_store", None
            )
            if store is None or not getattr(store, "enabled", False):
                raise HTTPException(status_code=503, detail="virtual key store is not configured")
            try:
                updated = store.update_app_group(
                    app_group_id,
                    name=body.get("name"),
                    max_budget=body["max_budget"] if "max_budget" in body else None,
                    max_requests=body["max_requests"] if "max_requests" in body else None,
                    budget_window=body.get("budget_window"),
                    key_ids=body.get("key_ids"),
                    team_ids=body.get("team_ids"),
                    add_key_ids=body.get("add_key_ids"),
                    remove_key_ids=body.get("remove_key_ids"),
                    add_team_ids=body.get("add_team_ids"),
                    remove_team_ids=body.get("remove_team_ids"),
                    metadata=body.get("metadata"),
                )
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            if updated is None:
                raise HTTPException(status_code=404, detail=f"app_group {app_group_id} not found")
            from daari.enterprise.postgres_audit import audit_log_from_settings

            audit_log_from_settings(ctx.settings).record(
                actor=request.headers.get("x-daari-actor", "api"),
                role=role,
                action="admin.app_groups.update",
                detail={"app_group_id": updated.app_group_id, "max_budget": updated.max_budget},
            )
            return updated.as_dict()

        @router.delete("/v1/daari/app-groups/{app_group_id}")
        async def daari_app_groups_delete(request: Request, app_group_id: str) -> dict[str, Any]:
            ctx: AppContext = request.app.state.ctx
            role = _require_admin_role(request, ctx)
            store = getattr(request.app.state, "virtual_key_store", None) or getattr(
                ctx, "virtual_key_store", None
            )
            if store is None or not getattr(store, "enabled", False):
                raise HTTPException(status_code=503, detail="virtual key store is not configured")
            if not store.delete_app_group(app_group_id):
                raise HTTPException(status_code=404, detail=f"app_group {app_group_id} not found")
            from daari.enterprise.postgres_audit import audit_log_from_settings

            audit_log_from_settings(ctx.settings).record(
                actor=request.headers.get("x-daari-actor", "api"),
                role=role,
                action="admin.app_groups.delete",
                detail={"app_group_id": app_group_id},
            )
            return {"deleted": True, "app_group_id": app_group_id}

        @router.post("/v1/org-learning/sync")
        async def org_learning_sync(request: Request) -> dict[str, Any]:
            ctx: AppContext = request.app.state.ctx
            _require_admin_role(request, ctx)
            if ctx.org_learning_client is None:
                raise HTTPException(status_code=404, detail="org learning is not configured")
            changed = await ctx.sync_org_learning_profile_once()
            return {
                "status": "ok",
                "changed": changed,
                "routing": {
                    "prefer": ctx.router.model_preference,
                    "confidence_threshold": ctx.router.confidence_threshold,
                },
            }

        @router.post("/v1/files")
        async def upload_file(
            request: Request,
            file: UploadFile = File(...),
            purpose: str = Form(default="batch"),
            expires_after: str | None = Form(default=None),
        ) -> dict[str, Any]:
            from daari.gateway.files import FileStoreFull

            ctx: AppContext = request.app.state.ctx
            store = _ensure_file_store(ctx)
            raw = await file.read()
            claims = getattr(request.state, "auth_claims", None)
            owner_key_id = (
                getattr(claims, "key_id", None)
                if getattr(claims, "kind", None) == "virtual"
                else None
            )
            try:
                stored = store.create(
                    content=raw,
                    filename=file.filename or "upload",
                    purpose=purpose or "batch",
                    owner_key_id=owner_key_id,
                    expires_after=expires_after,
                )
            except FileStoreFull as exc:
                raise HTTPException(
                    status_code=413,
                    detail={
                        "error": {
                            "message": str(exc),
                            "type": "invalid_request_error",
                            "code": "files_store_full",
                            "max_total_bytes": exc.max_total_bytes,
                            "current_bytes": exc.current_bytes,
                            "upload_bytes": exc.incoming_bytes,
                        }
                    },
                ) from exc
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            log_gateway_event(
                "file.uploaded",
                {"file_id": stored.id, "bytes": stored.bytes, "purpose": stored.purpose},
            )
            return stored.as_public()

        @router.get("/v1/files")
        async def list_files(
            request: Request,
            purpose: str | None = None,
            limit: int = 10000,
        ) -> dict[str, Any]:
            ctx: AppContext = request.app.state.ctx
            store = ctx.file_store
            if store is None:
                return {"object": "list", "data": [], "has_more": False}
            claims = getattr(request.state, "auth_claims", None)
            owner_filter = (
                getattr(claims, "key_id", None)
                if getattr(claims, "kind", None) == "virtual"
                else None
            )
            # Virtual keys pass owner_key_id so limit applies within their scope.
            # Master / no-auth leave owner_filter None and see every file.
            data = [
                item.as_public()
                for item in store.list_files(
                    purpose=purpose,
                    limit=limit,
                    owner_key_id=owner_filter,
                )
            ]
            return {"object": "list", "data": data, "has_more": False}

        @router.get("/v1/files/{file_id}")
        async def retrieve_file(file_id: str, request: Request) -> dict[str, Any]:
            from daari.enterprise.audit import maybe_audit_tenancy_denied
            from daari.gateway.files import file_visible_to_caller

            ctx: AppContext = request.app.state.ctx
            store = ctx.file_store
            stored = store.get(file_id) if store is not None else None
            claims = getattr(request.state, "auth_claims", None)
            visible = stored is not None and file_visible_to_caller(stored, claims)
            maybe_audit_tenancy_denied(
                ctx.settings,
                claims=claims,
                kind="file",
                artifact_id=file_id,
                stored=stored,
                visible=visible,
            )
            if stored is None or not visible:
                raise HTTPException(status_code=404, detail="file not found")
            return stored.as_public()

        @router.get("/v1/files/{file_id}/content")
        async def download_file_content(file_id: str, request: Request) -> Response:
            from daari.enterprise.audit import maybe_audit_tenancy_denied
            from daari.gateway.files import file_visible_to_caller

            ctx: AppContext = request.app.state.ctx
            store = ctx.file_store
            stored = store.get(file_id) if store is not None else None
            claims = getattr(request.state, "auth_claims", None)
            visible = stored is not None and file_visible_to_caller(stored, claims)
            maybe_audit_tenancy_denied(
                ctx.settings,
                claims=claims,
                kind="file",
                artifact_id=file_id,
                stored=stored,
                visible=visible,
            )
            if stored is None or not visible:
                raise HTTPException(status_code=404, detail="file not found")
            raw = store.read_bytes(file_id) if store is not None else None
            if raw is None:
                raise HTTPException(status_code=404, detail="file not found")
            filename = stored.filename if stored is not None else file_id
            return Response(
                content=raw,
                media_type="application/jsonl",
                headers={
                    "Content-Disposition": f'attachment; filename="{filename}"',
                },
            )

        @router.delete("/v1/files/{file_id}")
        async def delete_file(file_id: str, request: Request) -> dict[str, Any]:
            from daari.enterprise.audit import maybe_audit_tenancy_denied
            from daari.gateway.files import file_visible_to_caller

            ctx: AppContext = request.app.state.ctx
            store = ctx.file_store
            stored = store.get(file_id) if store is not None else None
            claims = getattr(request.state, "auth_claims", None)
            visible = (
                store is not None and stored is not None and file_visible_to_caller(stored, claims)
            )
            maybe_audit_tenancy_denied(
                ctx.settings,
                claims=claims,
                kind="file",
                artifact_id=file_id,
                stored=stored,
                visible=visible,
            )
            if store is None or stored is None or not visible:
                raise HTTPException(status_code=404, detail="file not found")
            if not store.delete(file_id):
                raise HTTPException(status_code=404, detail="file not found")
            return {"id": file_id, "object": "file", "deleted": True}

        @router.post("/v1/batches")
        async def create_batch(body: BatchCreateRequest, request: Request) -> dict[str, Any]:
            ctx: AppContext = request.app.state.ctx
            store = ctx.batch_store
            if store is None:
                settings = ctx.settings
                pg_url = (settings.observability.postgres_url or "").strip()
                file_store = _ensure_file_store(ctx) if settings.files.enabled else None
                if (
                    settings.batches.enabled
                    and getattr(settings.batches, "backend", "sqlite") == "postgres"
                    and pg_url
                ):
                    from daari.gateway.postgres_batches import PostgresBatchStore

                    store = PostgresBatchStore(
                        pg_url,
                        file_store=file_store,
                        yield_to_interactive=settings.batches.yield_to_interactive,
                        idle_poll_seconds=settings.batches.idle_poll_seconds,
                        claim_ttl_seconds=int(
                            getattr(settings.batches, "claim_ttl_seconds", 90) or 90
                        ),
                    )
                else:
                    from daari.gateway.batches import BatchStore

                    batch_path = settings.batches_store_path if settings.batches.enabled else None
                    store = BatchStore(
                        file_store=file_store,
                        path=batch_path,
                        yield_to_interactive=settings.batches.yield_to_interactive,
                        idle_poll_seconds=settings.batches.idle_poll_seconds,
                    )
                ctx.batch_store = store
            elif store.file_store is None and ctx.file_store is not None:
                store.file_store = ctx.file_store
            from daari.observability.batch_webhooks import apply_batch_webhook_settings

            apply_batch_webhook_settings(
                store, ctx.settings, metrics=getattr(ctx, "metrics", None)
            )
            requests = _merge_batch_submit_model(body.requests, body.model)
            try:
                job = store.create(
                    endpoint=body.endpoint,
                    completion_window=body.completion_window,
                    input_file_id=body.input_file_id,
                    requests=requests,
                    metadata=body.metadata,
                    callback_url=body.callback_url,
                    governance=_governance_from_batch_request(request, body),
                )
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc

            governance = job.governance
            endpoint = job.endpoint

            async def execute_one(item_body: dict[str, Any]) -> dict[str, Any]:
                return await _execute_batch_item(
                    ctx,
                    item_body,
                    endpoint=endpoint,
                    governance=governance,
                    rate_limiter=getattr(request.app.state, "rate_limiter", None),
                )

            store.schedule(job.id, execute_one)
            return store.as_public(job)

        @router.get("/v1/batches")
        async def list_batches(request: Request, limit: int = 100) -> dict[str, Any]:
            ctx: AppContext = request.app.state.ctx
            store = ctx.batch_store
            if store is None:
                return {
                    "object": "list",
                    "data": [],
                    "first_id": None,
                    "last_id": None,
                    "has_more": False,
                }
            claims = getattr(request.state, "auth_claims", None)
            owner_filter = (
                getattr(claims, "key_id", None)
                if getattr(claims, "kind", None) == "virtual"
                else None
            )
            jobs = store.list_batches(limit=limit, owner_key_id=owner_filter)
            data = [store.as_public(job) for job in jobs]
            return {
                "object": "list",
                "data": data,
                "first_id": data[0]["id"] if data else None,
                "last_id": data[-1]["id"] if data else None,
                "has_more": False,
            }

        @router.get("/v1/batches/{batch_id}")
        async def retrieve_batch(batch_id: str, request: Request) -> dict[str, Any]:
            from daari.enterprise.audit import maybe_audit_tenancy_denied
            from daari.gateway.batches import batch_visible_to_caller

            ctx: AppContext = request.app.state.ctx
            store = ctx.batch_store
            job = store.get(batch_id) if store is not None else None
            claims = getattr(request.state, "auth_claims", None)
            visible = job is not None and batch_visible_to_caller(job, claims)
            maybe_audit_tenancy_denied(
                ctx.settings,
                claims=claims,
                kind="batch",
                artifact_id=batch_id,
                stored=job,
                visible=visible,
            )
            if job is None or not visible:
                raise HTTPException(status_code=404, detail="batch not found")
            return store.as_public(job)

        @router.get("/v1/batches/{batch_id}/results", response_model=None)
        async def batch_results(batch_id: str, request: Request) -> Response:
            """OpenRouter-shaped completed-batch JSONL without a Files hop (#2471)."""
            from daari.enterprise.audit import maybe_audit_tenancy_denied
            from daari.gateway.batches import (
                batch_visible_to_caller,
                resolve_batch_results_bytes,
            )

            ctx: AppContext = request.app.state.ctx
            store = ctx.batch_store
            job = store.get(batch_id) if store is not None else None
            claims = getattr(request.state, "auth_claims", None)
            visible = job is not None and batch_visible_to_caller(job, claims)
            maybe_audit_tenancy_denied(
                ctx.settings,
                claims=claims,
                kind="batch",
                artifact_id=batch_id,
                stored=job,
                visible=visible,
            )
            if job is None or not visible:
                raise HTTPException(status_code=404, detail="batch not found")
            body, reason = resolve_batch_results_bytes(job, getattr(ctx, "file_store", None))
            if reason == "incomplete":
                raise HTTPException(
                    status_code=404,
                    detail="batch output not ready (incomplete or missing output_file_id)",
                )
            if reason == "gone" or body is None:
                raise HTTPException(
                    status_code=503,
                    detail="batch output file is gone or not available",
                )
            filename = f"{batch_id}-results.jsonl"
            return Response(
                content=body,
                media_type="application/jsonl",
                headers={"Content-Disposition": f'attachment; filename="{filename}"'},
            )

        @router.post("/v1/batches/{batch_id}/cancel")
        async def cancel_batch(batch_id: str, request: Request) -> dict[str, Any]:
            from daari.enterprise.audit import maybe_audit_tenancy_denied
            from daari.gateway.batches import batch_visible_to_caller

            ctx: AppContext = request.app.state.ctx
            store = ctx.batch_store
            if store is None:
                raise HTTPException(status_code=404, detail="batch not found")
            job = store.get(batch_id)
            claims = getattr(request.state, "auth_claims", None)
            visible = job is not None and batch_visible_to_caller(job, claims)
            maybe_audit_tenancy_denied(
                ctx.settings,
                claims=claims,
                kind="batch",
                artifact_id=batch_id,
                stored=job,
                visible=visible,
            )
            if job is None or not visible:
                raise HTTPException(status_code=404, detail="batch not found")
            cancelled = store.cancel(batch_id)
            if cancelled is None:
                raise HTTPException(status_code=404, detail="batch not found")
            return store.as_public(cancelled)

        return router


def _probe_redis_url(redis_url: str, timeout_seconds: float = 2.0) -> str:
    """Best-effort Redis PING for /ready when no rate limiter is wired."""
    if not redis_url:
        return "missing_url"
    try:
        from daari.cache.redis_client import connect_redis

        client = connect_redis(redis_url, timeout_seconds=timeout_seconds)
        client.ping()
        return "ok"
    except Exception as exc:
        return type(exc).__name__


def _postgres_stores_configured(settings: Any) -> bool:
    """True when any control-plane store is configured on Postgres (#1652)."""
    pg_url = (getattr(getattr(settings, "observability", None), "postgres_url", "") or "").strip()
    if not pg_url:
        return False
    vk = getattr(getattr(settings, "server", None), "virtual_keys", None)
    if getattr(vk, "backend", "sqlite") == "postgres":
        return True
    obs = getattr(settings, "observability", None)
    if getattr(obs, "backend", "sqlite") == "postgres":
        return True
    rl = getattr(obs, "request_log", None)
    if getattr(rl, "backend", "jsonl") == "postgres":
        return True
    ent = getattr(settings, "enterprise", None)
    if getattr(ent, "audit_backend", "sqlite") == "postgres":
        return True
    for attr in ("batches", "files", "responses"):
        section = getattr(settings, attr, None)
        if getattr(section, "backend", "sqlite") == "postgres":
            return True
    return False


def _probe_postgres_url(postgres_url: str) -> str:
    """Best-effort ``SELECT 1`` for ``/ready`` when any store uses Postgres (#1652)."""
    if not (postgres_url or "").strip():
        return "missing_url"
    if postgres_url.startswith("memory:"):
        return "ok"
    try:
        import psycopg

        with psycopg.connect(postgres_url, connect_timeout=2) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT 1")
        return "ok"
    except Exception as exc:
        return type(exc).__name__


async def check_model_backend(probe_url: str, timeout: float = 2.0) -> str:
    """Readiness dependency check (issue #105). Returns "ok" or a short
    diagnostic; module-level so tests and future backends can override."""
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            response = await client.get(probe_url)
    except Exception as exc:
        return type(exc).__name__
    if response.status_code >= 500:
        return f"http {response.status_code}"
    return "ok"


def create_gateway_router() -> APIRouter:
    return OpenAIGatewayAdapter().router()
