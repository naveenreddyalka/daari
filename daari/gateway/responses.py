"""OpenAI Responses API adapter (issues #108, #165).

Function-call items round-trip, previous_response_id chains stored turns,
background mode is pollable via GET, and include/metadata are never dropped
silently.
"""

from __future__ import annotations

import asyncio
import json
import os
import time
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Header, HTTPException, Query, Request
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict

from daari.config.project import apply_profile_to_meta, load_project_profile
from daari.gateway.client_errors import (
    backend_unavailable_message,
    overload_json_response,
    request_deadline_response,
    routing_failure_detail,
    safe_detail,
)
from daari.gateway.base import GatewayAdapter
from daari.gateway.provider_prefs import ProviderPreferences, TeeUnavailable
from daari.gateway.cost_tier import apply_cost_tier
from daari.gateway.content import extract_audio, extract_images
from daari.gateway.internal import InternalRequest, InternalResponse, Message, RequestMeta
from daari.gateway.request_log import log_gateway_event
from daari.gateway.response_store import ResponseStore
from daari.gateway.responses_job_cancel import (
    ensure_cancel_watcher,
    is_cancel_requested,
    register_local_job,
    signal_cancel,
)
from daari.gateway.sampling import SamplingParams
from daari.gateway.disconnect import (
    ClientDisconnected,
    await_unless_disconnected,
    note_request_cancelled,
)
from daari.gateway.streaming import SSE_KEEPALIVE_FRAME, stream_with_keepalive
from daari.observability.responses_webhooks import schedule_responses_completion_webhook
from daari.observability.tokens import estimate_tokens
from daari.router.capabilities import UnsupportedCapability
from daari.router.local_pool import BackendUnavailable, CloudEgressBlocked
from daari.router.router import AppContext

SSE_HEADERS = {"Cache-Control": "no-cache", "Connection": "keep-alive"}
# Clients feature-detect via the 400 detail allowlist (#1133).
_SUPPORTED_INCLUDES: frozenset[str] = frozenset({"reasoning.encrypted_content"})
# Hosted OpenAI tool types are rejected at ingress (#1135).
_SUPPORTED_TOOL_TYPES: frozenset[str] = frozenset({"function"})


def unsupported_responses_tools(tools: list[dict[str, Any]] | None) -> list[str]:
    """Return unsupported tool type names (stable order, unique)."""
    from daari.gateway.deferred_tools import SEARCH_TOOL_TYPES

    if not tools:
        return []
    seen: set[str] = set()
    bad: list[str] = []
    for tool in tools:
        kind = str(tool.get("type") or "") or "(missing)"
        if kind in _SUPPORTED_TOOL_TYPES or kind in SEARCH_TOOL_TYPES:
            continue
        if kind in seen:
            continue
        seen.add(kind)
        bad.append(kind)
    return bad


def multi_agent_enabled(multi_agent: dict[str, Any] | None) -> bool:
    """True when the Responses multi-agent beta asks for delegation (#1478)."""
    if not isinstance(multi_agent, dict):
        return False
    return bool(multi_agent.get("enabled"))


def _reasoning_summary_text(item: dict[str, Any]) -> str:
    summary = item.get("summary")
    if isinstance(summary, list):
        parts: list[str] = []
        for part in summary:
            if isinstance(part, dict) and isinstance(part.get("text"), str):
                parts.append(part["text"])
        if parts:
            return "".join(parts)
    content = item.get("content")
    if isinstance(content, list):
        parts = []
        for part in content:
            if isinstance(part, dict) and isinstance(part.get("text"), str):
                parts.append(part["text"])
        if parts:
            return "".join(parts)
    if isinstance(item.get("text"), str):
        return item["text"]
    return ""


def _reasoning_block_from_item(item: dict[str, Any]) -> dict[str, Any]:
    block: dict[str, Any] = {
        "type": "reasoning",
        "id": str(item.get("id") or f"rs_{uuid.uuid4().hex[:12]}"),
        "summary": item.get("summary")
        or [{"type": "summary_text", "text": _reasoning_summary_text(item)}],
    }
    if item.get("encrypted_content"):
        block["encrypted_content"] = item["encrypted_content"]
    return block


class ResponsesRequest(BaseModel):
    model_config = ConfigDict(extra="allow")

    model: str = ""
    input: str | list[dict[str, Any]] = ""
    instructions: str | None = None
    temperature: float | None = None
    stream: bool = False
    tools: list[dict[str, Any]] | None = None
    max_output_tokens: int | None = None
    previous_response_id: str | None = None
    store: bool = True
    background: bool = False
    # Background job SLA window: ``2h`` (−30%) or ``8h`` (−40%) vs Standard (#2377).
    completion_window: str | None = None
    include: list[str] | None = None
    metadata: dict[str, str] | None = None
    # Responses-native sampling knobs (#1012). Declared for clarity; extra=allow
    # already kept them on model_dump for from_responses_body.
    reasoning: dict[str, Any] | None = None
    text: dict[str, Any] | None = None
    tool_choice: Any | None = None
    parallel_tool_calls: bool | None = None
    truncation: str | None = None
    service_tier: str | None = None
    # OpenAI prompt-caching routing / retention (#1137). Forwarded on L6;
    # declared via dropped_params on local tiers.
    prompt_cache_key: str | None = None
    prompt_cache_retention: str | None = None
    prompt_cache_options: dict[str, Any] | None = None
    # Responses-only tool-round cap (#2256). Declared; never bridged to chat.
    # Listed in dropped_params until server-side enforcement ships.
    max_tool_calls: int | None = None
    # Anthropic top-level cache_control when Responses bridge to Claude (#2221).
    cache_control: dict[str, Any] | None = None
    # Stable end-user id for spend attribution / chargeback (#1172).
    user: str | None = None
    # gpt-6.1-sol / GPT-5.6 Responses multi-agent beta (#1478).
    multi_agent: dict[str, Any] | None = None
    # OpenRouter deferred tool protocol control (#2392).
    deferred_tools: dict[str, Any] | None = None
    # OpenRouter ResponsesContextManagement (#2464). Compaction engages
    # on-box compact-to-fit locally; forwarded verbatim on L6.
    context_management: list[dict[str, Any]] | None = None
    # Codex compaction_trigger (#2514).
    compaction_trigger: Any | None = None


def _responses_tee_prefs(body: ResponsesRequest) -> ProviderPreferences | None:
    """Honor `provider.tee` on Responses so the constraint is never dropped (#2773)."""
    raw = (body.model_extra or {}).get("provider")
    if not isinstance(raw, dict) or raw.get("tee") in (None, False):
        return None
    from pydantic import ValidationError

    try:
        prefs = ProviderPreferences(tee=raw["tee"])
    except ValidationError as exc:
        raise HTTPException(status_code=400, detail="provider.tee must be a boolean") from exc
    return prefs if prefs.tee else None


class CompactRequest(BaseModel):
    """Body for POST /v1/responses/compact (#1153)."""

    model_config = ConfigDict(extra="allow")

    model: str = ""
    input: str | list[dict[str, Any]] | None = None
    previous_response_id: str | None = None
    store: bool = True
    instructions: str | None = None
    # End-user id for spend attribution on compact (#1172).
    user: str | None = None


_COMPACT_KEEP_RECENT = 4
_COMPACT_PROMPT = (
    "Summarize the following conversation for later turns. Keep facts, "
    "decisions, and open questions. Be concise.\n\n{history}"
)


# Media parts handled by extract_images / extract_audio — not text drops.
_HANDLED_MEDIA_PART_TYPES = frozenset({"input_image", "image_url", "image", "input_audio"})
# Readable Responses content types we still cannot map into Message.content.
_READABLE_DROPPED_PART_TYPES = frozenset({"input_file"})
# GPT-6.2 append-only prefix items forwarded as-is on L6 Responses (#2455).
_RESPONSES_PASSTHROUGH_ITEM_TYPES = frozenset({"configuration_update", "additional_tools"})


def _part_readable_text(part: dict[str, Any]) -> str | None:
    """Text a content part contributes to the mapped chat message (#2105)."""
    if isinstance(part.get("text"), str):
        return part["text"]
    # Prior assistant refusals use `refusal`, not `text` (Ollama 0.40.14 parity).
    if part.get("type") == "refusal" and isinstance(part.get("refusal"), str):
        return part["refusal"]
    return None


def _content_to_text(content: Any, *, dropped: list[str] | None = None) -> str:
    """Responses items carry content as a string or typed part list.

    Refusal parts are inlined so multi-turn replays keep the refusal wording.
    Readable schema parts that are still dropped (e.g. ``input_file``) are
    recorded on ``dropped`` for a ``daari_meta.warning`` instead of silence.
    """
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for part in content:
            if not isinstance(part, dict):
                continue
            text = _part_readable_text(part)
            if text is not None:
                parts.append(text)
                continue
            ptype = part.get("type")
            if not isinstance(ptype, str):
                continue
            if ptype in _HANDLED_MEDIA_PART_TYPES:
                continue
            if dropped is not None and ptype in _READABLE_DROPPED_PART_TYPES:
                if ptype not in dropped:
                    dropped.append(ptype)
        return "".join(parts)
    return ""


def responses_input_to_messages(
    body: ResponsesRequest,
    *,
    dropped_parts: list[str] | None = None,
    include_instructions: bool = True,
) -> list[Message]:
    messages: list[Message] = []
    if include_instructions and body.instructions:
        messages.append(Message(role="system", content=body.instructions))
    if isinstance(body.input, str):
        messages.append(Message(role="user", content=body.input))
        return messages
    for item in body.input:
        item_type = item.get("type", "message")
        if item_type == "function_call":
            call_id = str(item.get("call_id") or item.get("id") or f"call_{uuid.uuid4().hex[:8]}")
            arguments = item.get("arguments") or "{}"
            if not isinstance(arguments, str):
                arguments = json.dumps(arguments)
            messages.append(
                Message(
                    role="assistant",
                    content="",
                    tool_calls=[
                        {
                            "id": call_id,
                            "type": "function",
                            "function": {
                                "name": item.get("name") or "",
                                "arguments": arguments,
                            },
                        }
                    ],
                )
            )
            continue
        if item_type == "function_call_output":
            messages.append(
                Message(
                    role="tool",
                    content=str(item.get("output") or ""),
                    tool_call_id=item.get("call_id"),
                )
            )
            continue
        if item_type == "reasoning":
            messages.append(
                Message(
                    role="assistant",
                    content="",
                    thinking_blocks=[_reasoning_block_from_item(item)],
                )
            )
            continue
        if item_type in _RESPONSES_PASSTHROUGH_ITEM_TYPES:
            # Keep wire order: marker message becomes the raw item on L6 (#2455).
            messages.append(
                Message(
                    role="user",
                    content="",
                    responses_passthrough_item=dict(item),
                )
            )
            continue
        if item_type != "message":
            log_gateway_event(
                "responses_input_item_dropped",
                {"type": item_type if isinstance(item_type, str) else type(item_type).__name__},
            )
            continue
        role = item.get("role", "user")
        content = item.get("content")
        messages.append(
            Message(
                role=role,
                content=_content_to_text(content, dropped=dropped_parts),
                images=extract_images(content),
                audio=extract_audio(content),
            )
        )
    return messages


def _dropped_content_parts_warning(dropped_parts: list[str]) -> str | None:
    if not dropped_parts:
        return None
    return f"dropped_content_parts:{','.join(dropped_parts)}"


def _apply_dropped_content_warning(result: InternalResponse, dropped_parts: list[str]) -> None:
    note = _dropped_content_parts_warning(dropped_parts)
    if not note:
        return
    existing = result.daari_meta.warning
    result.daari_meta.warning = f"{existing}; {note}" if existing else note


def _passthrough_item_types(messages: list[Message]) -> list[str]:
    seen: list[str] = []
    for message in messages:
        item = message.responses_passthrough_item
        if not isinstance(item, dict):
            continue
        raw = item.get("type")
        if not isinstance(raw, str) or not raw or raw in seen:
            continue
        seen.append(raw)
    return seen


def _apply_context_management_warning(
    result: InternalResponse, warning: str | None
) -> None:
    """Surface unsupported context_management shapes on local/cached legs (#2464)."""
    if not warning:
        return
    if (result.daari_meta.tier or "").upper() == "L6":
        return
    existing = result.daari_meta.warning
    result.daari_meta.warning = f"{existing}; {warning}" if existing else warning


def _apply_passthrough_ignored_warning(
    result: InternalResponse, messages: list[Message]
) -> None:
    """Local tiers cannot honor GPT-6.2 prefix items — warn instead of silent drop."""
    if (result.daari_meta.tier or "").upper() == "L6":
        return
    types = _passthrough_item_types(messages)
    if not types:
        return
    note = f"responses_prefix_items_ignored:{','.join(types)}"
    existing = result.daari_meta.warning
    result.daari_meta.warning = f"{existing}; {note}" if existing else note


def responses_tools_to_openai(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Responses tools are flat; internal/chat tools nest under "function"."""
    converted = []
    for tool in tools:
        if tool.get("type") == "function" and "function" not in tool:
            entry = {
                "type": "function",
                "function": {
                    "name": tool.get("name", ""),
                    "description": tool.get("description", ""),
                    "parameters": tool.get("parameters", {}),
                },
            }
            anthropic_type = tool.get("anthropic_type")
            if isinstance(anthropic_type, str) and anthropic_type.strip():
                entry["anthropic_type"] = anthropic_type.strip()
            advisor_model = tool.get("model")
            if isinstance(advisor_model, str) and advisor_model.strip():
                entry["model"] = advisor_model.strip()
            if isinstance(tool.get("strict"), bool):
                entry["function"]["strict"] = tool["strict"]
            cache_control = tool.get("cache_control")
            if isinstance(cache_control, dict):
                entry["cache_control"] = dict(cache_control)
            converted.append(entry)
        else:
            converted.append(tool)
    return converted


def _estimate_tokens(text: str) -> int:
    return max(1, len(text) // 4)


def _is_tool_search_function_name(name: str | None) -> bool:
    from daari.gateway.deferred_tools import SEARCH_FUNCTION_NAMES

    token = (name or "").strip()
    return token in SEARCH_FUNCTION_NAMES


def _tool_calls_to_output_items(tool_calls: list[Any]) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for call in tool_calls:
        if not isinstance(call, dict):
            continue
        function = call.get("function") or {}
        arguments = function.get("arguments") or "{}"
        if not isinstance(arguments, str):
            arguments = json.dumps(arguments)
        name = function.get("name") or ""
        call_id = call.get("id") or f"call_{uuid.uuid4().hex[:8]}"
        if _is_tool_search_function_name(name):
            # OpenRouter OutputItemToolSearchCall — on-box deferred search is server (#2554).
            items.append(
                {
                    "type": "tool_search_call",
                    "id": f"tsc_{uuid.uuid4().hex[:12]}",
                    "call_id": call_id,
                    "execution": "server",
                    "arguments": arguments,
                    "status": "completed",
                }
            )
            continue
        items.append(
            {
                "type": "function_call",
                "id": f"fc_{uuid.uuid4().hex[:12]}",
                "call_id": call_id,
                "name": name,
                "arguments": arguments,
                "status": "completed",
            }
        )
    return items


def _output_items_from_result(
    result: InternalResponse,
    *,
    include_encrypted: bool = False,
) -> list[dict[str, Any]]:
    ordered = getattr(result, "output_items", None)
    if isinstance(ordered, list) and ordered:
        items: list[dict[str, Any]] = []
        for raw in ordered:
            if not isinstance(raw, dict):
                continue
            item = dict(raw)
            if item.get("type") == "reasoning" and not include_encrypted:
                item.pop("encrypted_content", None)
            if item.get("type") == "reasoning" and not item.get("id"):
                item["id"] = f"rs_{uuid.uuid4().hex[:12]}"
            items.append(item)
        if items:
            return items
    items = []
    reasoning_text = (getattr(result, "reasoning_content", None) or "").strip()
    if reasoning_text:
        item = {
            "type": "reasoning",
            "id": f"rs_{uuid.uuid4().hex[:12]}",
            "summary": [{"type": "summary_text", "text": reasoning_text}],
        }
        encrypted = getattr(result, "reasoning_encrypted", None)
        if include_encrypted and encrypted:
            item["encrypted_content"] = encrypted
        items.append(item)
    if result.tool_calls:
        items.extend(_tool_calls_to_output_items(result.tool_calls))
    if result.content or not items:
        items.append(
            {
                "type": "message",
                "id": f"msg_{uuid.uuid4().hex[:12]}",
                "status": "completed",
                "role": "assistant",
                "content": [
                    {"type": "output_text", "text": result.content or "", "annotations": []}
                ],
            }
        )
    return items


def _conversation_after(
    messages: list[Message], output: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    history = [message.model_dump(exclude_none=True) for message in messages]
    for item in output:
        if item.get("type") == "reasoning":
            history.append(
                Message(
                    role="assistant",
                    content="",
                    thinking_blocks=[_reasoning_block_from_item(item)],
                ).model_dump(exclude_none=True)
            )
        elif item.get("type") == "function_call":
            history.append(
                Message(
                    role="assistant",
                    content="",
                    tool_calls=[
                        {
                            "id": item.get("call_id"),
                            "type": "function",
                            "function": {
                                "name": item.get("name") or "",
                                "arguments": item.get("arguments") or "{}",
                            },
                        }
                    ],
                ).model_dump(exclude_none=True)
            )
        elif item.get("type") == "message":
            history.append(
                Message(role="assistant", content=_content_to_text(item.get("content"))).model_dump(
                    exclude_none=True
                )
            )
    return history


def _incomplete_details_from_finish_reason(finish_reason: str | None) -> dict[str, str] | None:
    """Map InternalResponse.finish_reason → Responses incomplete_details (#2332)."""
    token = (finish_reason or "").strip().lower()
    if token in {"length", "max_tokens"}:
        return {"reason": "max_output_tokens"}
    if token in {"content_filter", "refusal"}:
        return {"reason": "content_filter"}
    return None


def _status_from_result(result: InternalResponse) -> tuple[str, dict[str, str] | None]:
    """``(status, incomplete_details)`` for a routed Responses turn (#2332)."""
    details = _incomplete_details_from_finish_reason(getattr(result, "finish_reason", None))
    if details is not None:
        return "incomplete", details
    return "completed", None


def _response_body(
    response_id: str,
    result: InternalResponse,
    *,
    input_chars: int,
    include_daari_meta: bool,
    metadata: dict[str, str] | None = None,
    status: str = "completed",
    include_encrypted: bool = False,
    incomplete_details: dict[str, str] | None = None,
) -> dict[str, Any]:
    # Incomplete turns still carry partial output (OpenAI wire shape); only
    # queued/failed/cancelled leave output empty.
    include_output = status in {"completed", "incomplete"}
    body: dict[str, Any] = {
        "id": response_id,
        "object": "response",
        "created_at": int(time.time()),
        "status": status,
        "model": result.model,
        "output": (
            _output_items_from_result(result, include_encrypted=include_encrypted)
            if include_output
            else []
        ),
        "usage": {
            "input_tokens": _estimate_tokens("x" * input_chars),
            "output_tokens": _estimate_tokens(result.content),
            "total_tokens": _estimate_tokens("x" * input_chars) + _estimate_tokens(result.content),
        },
    }
    if incomplete_details is not None:
        body["incomplete_details"] = incomplete_details
    if metadata is not None:
        body["metadata"] = metadata
    if include_daari_meta:
        body["daari_meta"] = result.daari_meta.model_dump(exclude_none=True)
    return body


def _public_body(stored: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in stored.items() if not key.startswith("_")}


def _apply_reasoning_exclude_to_response(
    body: dict[str, Any], *, exclude: bool
) -> dict[str, Any]:
    """Omit reasoning output items from a client-facing Responses body (#2434).

    ``include: [\"reasoning.encrypted_content\"]`` does not override exclude —
    both summary and encrypted_content variants are stripped. Usage is left
    untouched (billing truth). Callers store the unstripped body so
    ``previous_response_id`` chains keep reasoning.
    """
    if not exclude:
        return body
    output = body.get("output")
    if not isinstance(output, list):
        return body
    stripped = [
        item
        for item in output
        if not (isinstance(item, dict) and item.get("type") == "reasoning")
    ]
    if len(stripped) == len(output):
        return body
    out = dict(body)
    out["output"] = stripped
    return out


_TERMINAL_STATUSES = frozenset({"completed", "incomplete", "failed", "cancelled"})
_LEASE_ACTIVE_STATUSES = frozenset({"queued", "in_progress"})

# Background job lease TTL / heartbeat (#1957). Monkeypatchable in tests.
LEASE_TTL_SECONDS = 30
LEASE_HEARTBEAT_SECONDS = 10


def _job_owner_id() -> str:
    """Stable-enough pod identity for lease ownership (hostname + pid + nonce)."""
    return f"{os.uname().nodename}:{os.getpid()}:{uuid.uuid4().hex[:8]}"


def _lease_deadline(now: int | None = None) -> int:
    return int(now if now is not None else time.time()) + int(LEASE_TTL_SECONDS)


def _reclaim_expired_job(
    store: Any,
    response_id: str,
    stored: dict[str, Any] | None,
    *,
    notify_ctx: Any | None = None,
    metrics: Any | None = None,
) -> dict[str, Any] | None:
    """Persist ``failed`` when a queued/in_progress row's lease has expired (#1957).

    Returns the reclaimed public body, or None when no reclaim was needed.
    """
    if stored is None:
        return None
    status = str(stored.get("status") or "")
    if status not in _LEASE_ACTIVE_STATUSES:
        return None
    lease = stored.get("_lease_expires_at")
    if lease is None:
        return None
    try:
        lease_at = int(lease)
    except (TypeError, ValueError):
        return None
    if lease_at >= int(time.time()):
        return None
    failed = {
        **_public_body(stored),
        "status": "failed",
        "error": {
            "code": "orphan_reclaimed",
            "message": (
                "background job orphaned: owner lease expired "
                f"(last owner={stored.get('_job_owner') or 'unknown'})"
            ),
        },
        "output": stored.get("output") or [],
    }
    store.put(
        response_id,
        failed,
        conversation=list(stored.get("_conversation") or []),
        stored=True,
        job_owner=stored.get("_job_owner"),
        lease_expires_at=lease_at,
    )
    log_gateway_event(
        "responses.job_lease_reclaimed",
        {
            "response_id": response_id,
            "job_owner": stored.get("_job_owner"),
            "lease_expires_at": lease_at,
        },
    )
    metrics = metrics or (
        getattr(notify_ctx, "metrics", None) if notify_ctx is not None else None
    )
    if metrics is not None and hasattr(metrics, "record_responses_job_reclaimed"):
        metrics.record_responses_job_reclaimed()
    if notify_ctx is not None:
        _notify_responses_completion(notify_ctx, failed)
    return failed


def _notify_responses_completion(ctx: Any, body: dict[str, Any]) -> None:
    """Best-effort signed completion webhook off the event loop (#1892, #1913)."""
    alerts = getattr(getattr(ctx, "settings", None), "alerts", None)
    if alerts is None:
        return
    settings = getattr(ctx, "settings", None)
    cache = getattr(settings, "cache", None) if settings is not None else None
    redis_url = ""
    if cache is not None and str(getattr(cache, "backend", "") or "") == "redis":
        redis_url = str(getattr(cache, "redis_url", "") or "")
    metrics = getattr(ctx, "metrics", None)
    try:
        schedule_responses_completion_webhook(
            url=getattr(alerts, "responses_completion_webhook_url", "") or "",
            secret=getattr(alerts, "responses_completion_webhook_secret", "") or "",
            previous_secret=getattr(alerts, "responses_completion_webhook_secret_previous", "")
            or "",
            body=body,
            redis_url=redis_url,
            metrics=metrics,
        )
    except Exception as exc:  # noqa: BLE001 — finalizer must not crash
        log_gateway_event(
            "responses.completion_webhook_failed",
            {
                "error": f"{type(exc).__name__}: {exc}",
                "id": body.get("id"),
                "status": body.get("status"),
            },
        )


def _visible_stored_response(
    ctx: AppContext, response_id: str, request: Request
) -> tuple[Any, dict[str, Any]]:
    from daari.enterprise.audit import maybe_audit_tenancy_denied
    from daari.gateway.response_store import response_visible_to_caller

    store = _store_for(ctx)
    stored = store.get(response_id)
    claims = getattr(request.state, "auth_claims", None)
    visible = stored is not None and response_visible_to_caller(stored, claims)
    maybe_audit_tenancy_denied(
        ctx.settings,
        claims=claims,
        kind="response",
        artifact_id=response_id,
        stored=stored,
        visible=visible,
    )
    if stored is None or not visible:
        raise HTTPException(status_code=404, detail="response not found")
    return store, stored


_UNCHAINABLE_PRIOR_STATUSES = frozenset({"failed", "cancelled"})


def _reject_unchainable_prior(prior: dict[str, Any], previous_response_id: str) -> None:
    """Refuse previous_response_id chains that would replay failed/cancelled turns (#2255)."""
    status = str(prior.get("status") or "")
    if status not in _UNCHAINABLE_PRIOR_STATUSES:
        return
    log_gateway_event(
        "responses.previous_response_rejected",
        {
            "previous_response_id": previous_response_id,
            "status": status,
            "reason": "terminal_non_completed",
        },
    )
    raise HTTPException(
        status_code=400,
        detail=(
            f"previous_response_id {previous_response_id} has status {status}; "
            "chain only from completed responses"
        ),
    )


def _sse(event: str, payload: dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(payload)}\n\n"


def _sse_with_sequence(sequence: int, event: str, payload: dict[str, Any]) -> str:
    """SSE frame with `sequence_number` and `id:` for EventSource resume."""
    body = {**payload, "sequence_number": sequence}
    return f"id: {sequence}\nevent: {event}\ndata: {json.dumps(body)}\n\n"


def _resolve_starting_after(request: Request, starting_after: int | None) -> int | None:
    """Query `starting_after` wins; else valid non-negative Last-Event-ID; else None."""
    if starting_after is not None:
        return starting_after
    raw = request.headers.get("last-event-id")
    if raw is None:
        return None
    text = str(raw).strip()
    if not text:
        return None
    try:
        value = int(text)
    except ValueError:
        return None
    if value < 0:
        return None
    return value


def _replay_events_from_stored(
    stored: dict[str, Any],
    *,
    starting_after: int | None,
) -> list[str]:
    """Synthesize Responses SSE from a completed stored body (no model call)."""
    public = _public_body(stored)
    response_id = str(public.get("id") or "")
    base = {
        "id": response_id,
        "object": "response",
        "model": public.get("model"),
    }
    frames: list[str] = []
    seq = 0

    def emit(event: str, payload: dict[str, Any]) -> None:
        nonlocal seq
        if starting_after is None or seq > starting_after:
            frames.append(_sse_with_sequence(seq, event, payload))
        seq += 1

    emit(
        "response.created",
        {"type": "response.created", "response": {**base, "status": "in_progress"}},
    )
    output = public.get("output") or []
    if not isinstance(output, list):
        output = []
    for output_index, item in enumerate(output):
        if not isinstance(item, dict):
            continue
        item_type = item.get("type")
        item_id = str(item.get("id") or f"item_{output_index}")
        if item_type == "message":
            text = _content_to_text(item.get("content"))
            added = {
                "type": "message",
                "id": item_id,
                "role": item.get("role") or "assistant",
                "status": "in_progress",
            }
            emit(
                "response.output_item.added",
                {
                    "type": "response.output_item.added",
                    "output_index": output_index,
                    "item": added,
                },
            )
            emit(
                "response.content_part.added",
                {
                    "type": "response.content_part.added",
                    "item_id": item_id,
                    "output_index": output_index,
                    "content_index": 0,
                    "part": {"type": "output_text", "text": "", "annotations": []},
                },
            )
            emit(
                "response.output_text.done",
                {
                    "type": "response.output_text.done",
                    "item_id": item_id,
                    "output_index": output_index,
                    "content_index": 0,
                    "text": text,
                },
            )
            done_item = {
                "type": "message",
                "id": item_id,
                "role": item.get("role") or "assistant",
                "status": "completed",
                "content": item.get("content")
                or [{"type": "output_text", "text": text, "annotations": []}],
            }
            emit(
                "response.output_item.done",
                {
                    "type": "response.output_item.done",
                    "output_index": output_index,
                    "item": done_item,
                },
            )
        elif item_type == "function_call":
            emit(
                "response.output_item.added",
                {
                    "type": "response.output_item.added",
                    "output_index": output_index,
                    "item": {
                        "type": "function_call",
                        "id": item_id,
                        "call_id": item.get("call_id") or "",
                        "name": item.get("name") or "",
                        "arguments": "",
                        "status": "in_progress",
                    },
                },
            )
            emit(
                "response.function_call_arguments.done",
                {
                    "type": "response.function_call_arguments.done",
                    "item_id": item_id,
                    "output_index": output_index,
                    "arguments": item.get("arguments") or "{}",
                },
            )
            emit(
                "response.output_item.done",
                {
                    "type": "response.output_item.done",
                    "output_index": output_index,
                    "item": {**item, "status": item.get("status") or "completed"},
                },
            )
        elif item_type == "tool_search_call":
            emit(
                "response.output_item.added",
                {
                    "type": "response.output_item.added",
                    "output_index": output_index,
                    "item": {
                        "type": "tool_search_call",
                        "id": item_id,
                        "call_id": item.get("call_id") or "",
                        "execution": item.get("execution") or "server",
                        "arguments": "",
                        "status": "in_progress",
                    },
                },
            )
            emit(
                "response.output_item.done",
                {
                    "type": "response.output_item.done",
                    "output_index": output_index,
                    "item": {**item, "status": item.get("status") or "completed"},
                },
            )
        else:
            # Preserve unknown / future output-item types (incl. alignment metadata) (#2554).
            emit(
                "response.output_item.done",
                {
                    "type": "response.output_item.done",
                    "output_index": output_index,
                    "item": item,
                },
            )
    completed = {
        **base,
        "status": public.get("status") or "completed",
        "output": output,
    }
    if "usage" in public:
        completed["usage"] = public["usage"]
    if "metadata" in public:
        completed["metadata"] = public["metadata"]
    if "incomplete_details" in public:
        completed["incomplete_details"] = public["incomplete_details"]
    terminal_event = (
        "response.incomplete" if completed["status"] == "incomplete" else "response.completed"
    )
    emit(terminal_event, {"type": terminal_event, "response": completed})
    return frames


def _parse_chat_delta(raw: str) -> dict[str, Any] | None:
    line = raw.strip()
    if not line.startswith("data:"):
        return None
    data = line[len("data:") :].strip()
    if data == "[DONE]":
        return None
    try:
        parsed = json.loads(data)
    except json.JSONDecodeError:
        return None
    choices = parsed.get("choices") or []
    if not choices:
        return None
    choice = choices[0] if isinstance(choices[0], dict) else {}
    delta = choice.get("delta")
    if not isinstance(delta, dict):
        delta = {}
    # Terminal chunks often carry finish_reason with an empty delta (#2332).
    finish = choice.get("finish_reason")
    if isinstance(finish, str) and finish.strip():
        delta = {**delta, "finish_reason": finish.strip()}
    return delta or None


def _store_for(ctx: AppContext) -> ResponseStore | Any:
    """SQLite by default; postgres when responses.backend=postgres (#481)."""
    settings = ctx.settings
    pg_url = (settings.observability.postgres_url or "").strip()
    if settings.responses.backend == "postgres" and pg_url:
        from daari.gateway.postgres_responses import PostgresResponseStore

        return PostgresResponseStore(pg_url)
    return ResponseStore(Path(settings.trace.path).expanduser().parent / "responses.sqlite3")


def _owner_key_id_from_request(request: Request) -> str | None:
    claims = getattr(request.state, "auth_claims", None)
    if getattr(claims, "kind", None) == "virtual":
        return getattr(claims, "key_id", None)
    return None


def _governed_responses_meta(
    request: Request,
    ctx: AppContext,
    *,
    no_cache: bool = False,
    tier_override: str | None = None,
    tier_cap: str | None = None,
    latency_budget_ms: int | None = None,
    deadline_ms: int | None = None,
    client_id: str | None = None,
    no_frontier: bool = False,
    user: str | None = None,
) -> RequestMeta:
    """Build RequestMeta with virtual-key claims — shared by create and compact (#1169)."""
    from daari.gateway.request_id import request_id_from_request
    from daari.server.auth import apply_auth_claims_to_meta

    from daari.providers.mcp_token_exchange import bearer_from_authorization

    meta = RequestMeta(
        no_cache=no_cache,
        tier_override=tier_override,
        tier_cap=tier_cap,
        latency_budget_ms=latency_budget_ms,
        deadline_ms=deadline_ms,
        client_id=client_id,
        no_frontier=no_frontier,
        user=(user or "").strip() or None,
        request_id=request_id_from_request(request),
    )
    claims = getattr(request.state, "auth_claims", None)
    apply_auth_claims_to_meta(
        meta,
        claims,
        model_groups=getattr(ctx.settings, "model_groups", None),
    )
    from daari.gateway.mcp_policy import apply_server_tool_subset_to_meta

    apply_server_tool_subset_to_meta(meta, claims, ctx.settings)
    headers = getattr(request, "headers", None)
    if headers is not None:
        meta.authorization_bearer = bearer_from_authorization(headers.get("authorization"))
        from daari.router.anthropic_messages import apply_anthropic_user_profile

        apply_anthropic_user_profile(
            meta,
            client_header=headers.get("anthropic-user-profile-id"),
            user_profiles=getattr(getattr(ctx.settings, "anthropic", None), "user_profiles", None),
        )
    return meta


def _reject_responses_model(
    request: Request,
    ctx: AppContext,
    model: str,
    meta: RequestMeta,
    *,
    service_tier: str | None = None,
) -> JSONResponse | None:
    """Allowlist + model_max_budget (same 402 as chat) for Responses surfaces (#1169)."""
    from daari.gateway.model_access import (
        apply_service_tier_allowlist_degrade,
        reject_disallowed_model,
        reject_disallowed_service_tier,
        reject_end_user,
        reject_model_max_budget,
        reject_retired_model,
    )

    denied = reject_disallowed_model(request, model, ctx.settings, meta)
    if denied is not None:
        return denied
    retired = reject_retired_model(request, model, ctx.settings)
    if retired is not None:
        return retired
    budget = reject_model_max_budget(request, model, ctx.settings)
    if budget is not None:
        return budget
    user_denied = reject_end_user(request, ctx.settings, getattr(meta, "user", None))
    if user_denied is not None:
        return user_denied
    tier_denied = reject_disallowed_service_tier(request, service_tier=service_tier)
    if tier_denied is not None:
        return tier_denied
    # Clear body.service_tier when the caller passes the request body via state.
    body = getattr(request.state, "responses_body", None)
    if body is not None:
        apply_service_tier_allowlist_degrade(body, request)
    return None


class ResponsesGatewayAdapter(GatewayAdapter):
    id = "responses"

    def router(self) -> APIRouter:
        router = APIRouter()

        @router.get(
            "/v1/responses/{response_id}",
            responses={
                409: {
                    "description": (
                        "stream=true requested for a non-terminal (in-flight) "
                        "response; resume is completed-only"
                    )
                }
            },
        )
        async def get_response(
            response_id: str,
            request: Request,
            stream: bool = Query(
                False,
                description=(
                    "When true, replay stored terminal output as Responses SSE "
                    "with sequence_number / id for reconnect"
                ),
            ),
            starting_after: int | None = Query(
                None,
                description=(
                    "Skip SSE events with sequence_number ≤ this value "
                    "(past-the-end resume is an empty stream)"
                ),
            ),
        ) -> Any:
            ctx: AppContext = request.app.state.ctx
            store, stored = _visible_stored_response(ctx, response_id, request)
            reclaimed = _reclaim_expired_job(store, response_id, stored, notify_ctx=ctx)
            if reclaimed is not None:
                stored = {**stored, **reclaimed}
            if not stream:
                return _public_body(stored)
            status = str(stored.get("status") or "")
            if status not in _TERMINAL_STATUSES:
                raise HTTPException(
                    status_code=409,
                    detail=(
                        "stream resume is available for completed (terminal) "
                        f"responses only; current status is {status!r}"
                    ),
                )
            cursor = _resolve_starting_after(request, starting_after)
            frames = _replay_events_from_stored(stored, starting_after=cursor)

            async def _resume() -> AsyncIterator[str]:
                for frame in frames:
                    yield frame

            return StreamingResponse(_resume(), media_type="text/event-stream", headers=SSE_HEADERS)

        @router.post("/v1/responses/{response_id}/cancel")
        async def cancel_response(response_id: str, request: Request) -> dict[str, Any]:
            ctx: AppContext = request.app.state.ctx
            store, stored = _visible_stored_response(ctx, response_id, request)
            # Orphan reclaim would mark failed; cancel of an active (incl. expired
            # lease) job still wins as cancelled without a second webhook (#1926).
            if stored.get("status") in _TERMINAL_STATUSES:
                return _public_body(stored)
            cancelled = {
                **_public_body(stored),
                "status": "cancelled",
                "output": stored.get("output") or [],
            }
            store.put(
                response_id,
                cancelled,
                conversation=list(stored.get("_conversation") or []),
                stored=True,
            )
            # Local cancel + fleet flag when cache.backend=redis (#1874).
            signal_cancel(response_id)
            _notify_responses_completion(ctx, cancelled)
            return cancelled

        @router.delete("/v1/responses/{response_id}")
        async def delete_response(response_id: str, request: Request) -> dict[str, Any]:
            ctx: AppContext = request.app.state.ctx
            store, stored = _visible_stored_response(ctx, response_id, request)
            signal_cancel(response_id)
            store.delete(response_id)
            return {"id": stored.get("id") or response_id, "object": "response", "deleted": True}

        @router.post("/v1/responses/input_tokens")
        async def input_tokens(body: ResponsesRequest) -> dict[str, int]:
            """Count prompt tokens locally for Responses clients (#507).

            Ingress helper only — same local `estimate_tokens` path as
            `/v1/messages/count_tokens`, not an L6 round-trip.
            """
            chars = 0
            if body.instructions:
                chars += len(body.instructions)
            for message in responses_input_to_messages(body):
                chars += len(message.content or "")
            if body.tools:
                chars += len(json.dumps(body.tools))
            return {"input_tokens": max(1, estimate_tokens(chars))}

        @router.post("/v1/responses/compact", response_model=None)
        async def compact_response(body: CompactRequest, request: Request) -> Any:
            """Summarize a prior Responses conversation with a local model (#1153)."""
            ctx: AppContext = request.app.state.ctx
            if not body.previous_response_id and body.input is None:
                raise HTTPException(
                    status_code=400,
                    detail="compact requires previous_response_id or input",
                )
            store = _store_for(ctx)
            conversation: list[dict[str, Any]] = []
            if body.previous_response_id:
                _store, prior = _visible_stored_response(ctx, body.previous_response_id, request)
                _reject_unchainable_prior(prior, body.previous_response_id)
                conversation = list(prior.get("_conversation") or [])
            if body.input is not None:
                mapped = ResponsesRequest(
                    model=body.model or "daari",
                    input=body.input,
                    instructions=body.instructions,
                )
                conversation.extend(
                    message.model_dump(exclude_none=True)
                    for message in responses_input_to_messages(mapped)
                )
            if not conversation:
                raise HTTPException(
                    status_code=400,
                    detail="compact found no conversation to summarize",
                )
            model = body.model or "daari"
            meta = _governed_responses_meta(request, ctx, user=body.user)
            if getattr(meta, "zero_retention", False):
                body = body.model_copy(update={"store": False})
            denied = _reject_responses_model(request, ctx, model, meta)
            if denied is not None:
                return denied
            history_text = "\n".join(
                f"{row.get('role', '')}: {row.get('content') or ''}"
                for row in conversation
                if isinstance(row, dict)
            )
            internal = InternalRequest(
                messages=[
                    Message(
                        role="user",
                        content=_COMPACT_PROMPT.format(history=history_text),
                    )
                ],
                model=model,
                temperature=0.0,
                meta=meta,
            )
            try:
                result = await ctx.router.route(internal)
            except Exception as exc:
                raise HTTPException(
                    status_code=502,
                    detail=safe_detail(exc)[:300],
                ) from exc
            summary = (result.content or "").strip() or "(empty summary)"
            recent = conversation[-_COMPACT_KEEP_RECENT:]
            compacted_conv: list[dict[str, Any]] = [
                {
                    "role": "system",
                    "content": f"[Compacted conversation summary] {summary}",
                },
                *recent,
            ]
            response_id = f"resp_{uuid.uuid4().hex[:12]}"
            message_id = f"msg_{uuid.uuid4().hex[:12]}"
            payload: dict[str, Any] = {
                "id": response_id,
                "object": "response",
                "created_at": int(time.time()),
                "status": "completed",
                "model": result.model,
                "output": [
                    {
                        "type": "message",
                        "id": message_id,
                        "role": "assistant",
                        "status": "completed",
                        "content": [{"type": "output_text", "text": summary, "annotations": []}],
                    }
                ],
                "usage": {
                    "input_tokens": _estimate_tokens(history_text),
                    "output_tokens": _estimate_tokens(summary),
                    "total_tokens": _estimate_tokens(history_text) + _estimate_tokens(summary),
                },
            }
            if body.store:
                store.put(
                    response_id,
                    payload,
                    conversation=compacted_conv,
                    stored=True,
                    owner_key_id=_owner_key_id_from_request(request),
                )
            log_gateway_event(
                "responses_compact_done",
                {
                    "previous_response_id": body.previous_response_id,
                    "turns_before": len(conversation),
                    "turns_after": len(compacted_conv),
                },
            )
            return payload

        @router.post("/v1/responses", response_model=None)
        async def responses(
            body: ResponsesRequest,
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
            x_daari_meta: str | None = Header(default=None, alias="X-Daari-Meta"),
            x_daari_project: str | None = Header(default=None, alias="X-Daari-Project"),
            x_daari_tags: str | None = Header(default=None, alias="X-Daari-Tags"),
            baggage: str | None = Header(default=None, alias="baggage"),
        ) -> Any:
            from daari.gateway.response_store import response_visible_to_caller

            ctx: AppContext = request.app.state.ctx
            requested_includes = list(body.include or [])
            unsupported = [item for item in requested_includes if item not in _SUPPORTED_INCLUDES]
            if unsupported:
                allow = sorted(_SUPPORTED_INCLUDES) or ["none"]
                raise HTTPException(
                    status_code=400,
                    detail=(f"include is not supported: {unsupported}. supported: {allow}"),
                )
            include_encrypted = "reasoning.encrypted_content" in requested_includes
            include_daari_meta = (x_daari_meta or "").strip().lower() in {"1", "true", "yes"}
            from daari.gateway.responses_mcp import (
                configured_mcp_server_ids,
                expand_mcp_tools_for_model,
                run_server_side_mcp_rounds,
                server_side_responses_enabled,
                validate_responses_mcp_tools,
            )

            mcp_ss_enabled = server_side_responses_enabled(ctx.settings)
            mcp_configured = configured_mcp_server_ids(ctx.settings)
            # Wire the #1135 helper so hosted types never silently drop (#1478).
            from daari.gateway.deferred_tools import (
                DeferredToolsError,
                SEARCH_TOOL_TYPES,
                resolve_tools_for_model,
            )

            try:
                if body.deferred_tools is not None:
                    from daari.gateway.deferred_tools import validate_deferred_tools_control

                    validate_deferred_tools_control(body.deferred_tools)
            except DeferredToolsError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc

            hosted_bad = unsupported_responses_tools(body.tools)
            if mcp_ss_enabled:
                hosted_bad = [kind for kind in hosted_bad if kind != "mcp"]
            if hosted_bad:
                supported = sorted(
                    _SUPPORTED_TOOL_TYPES
                    | SEARCH_TOOL_TYPES
                    | ({"mcp"} if mcp_ss_enabled else set())
                )
                raise HTTPException(
                    status_code=400,
                    detail=f"tools type not supported: {hosted_bad}. supported: {supported}",
                )
            tool_reject = validate_responses_mcp_tools(
                body.tools,
                enabled=mcp_ss_enabled,
                configured_ids=mcp_configured,
            )
            if tool_reject:
                raise HTTPException(status_code=400, detail=tool_reject)
            if multi_agent_enabled(body.multi_agent):
                from daari.auth.agent_access import virtual_key_lacks_agent_grant

                claims = getattr(request.state, "auth_claims", None)
                store = getattr(request.app.state, "virtual_key_store", None) or getattr(
                    ctx, "virtual_key_store", None
                )
                if virtual_key_lacks_agent_grant(claims, ctx.settings, store=store):
                    metrics = getattr(ctx, "metrics", None) or getattr(
                        getattr(ctx, "router", None), "metrics", None
                    )
                    if (
                        getattr(ctx.settings.observability, "prometheus", True)
                        and metrics is not None
                    ):
                        if hasattr(metrics, "record_agent_access_denied"):
                            metrics.record_agent_access_denied()
                    key_id = getattr(claims, "key_id", None) if claims is not None else None
                    log_gateway_event(
                        "agent_access_denied",
                        {"key_id": key_id, "reason": "no_agent_grant"},
                    )
                    raise HTTPException(
                        status_code=403,
                        detail=(
                            "agent access denied: virtual key has no agent grant "
                            "(set metadata.agents_access or metadata.allowed_agents)"
                        ),
                    )
                if x_daari_no_frontier == "true":
                    raise HTTPException(
                        status_code=400,
                        detail="multi_agent requires frontier (L6); X-Daari-No-Frontier set",
                    )
                router = ctx.router
                frontier_ok = bool(
                    getattr(router, "frontier_enabled", False)
                    and getattr(router, "frontier", None) is not None
                    and bool(getattr(router.frontier, "api_key", None))
                )
                if not frontier_ok:
                    raise HTTPException(
                        status_code=400,
                        detail="multi_agent requires frontier (L6); frontier disabled",
                    )
            try:
                latency_budget_ms = int(x_daari_latency_budget) if x_daari_latency_budget else None
            except ValueError:
                latency_budget_ms = None
            from daari.router.deadline import RequestDeadlineExceeded, parse_deadline_ms

            deadline_ms = parse_deadline_ms(x_daari_deadline_ms)

            store = _store_for(ctx)
            owner_key_id = _owner_key_id_from_request(request)
            claims = getattr(request.state, "auth_claims", None)
            dropped_content_parts: list[str] = []
            from daari.router.openai_encrypted_reasoning import (
                wants_gpt_62_developer_cache_placement,
            )

            model_for_placement = body.model or ctx.settings.models.l3
            keep_instructions_top_level = False
            if (
                wants_gpt_62_developer_cache_placement(model_for_placement)
                and body.instructions
            ):
                # Stable prefix already in input / prior turn → keep per-turn
                # instructions off the cacheable developer message (#2376).
                input_has_prefix = False
                if isinstance(body.input, list):
                    for item in body.input:
                        if not isinstance(item, dict):
                            continue
                        role = str(item.get("role") or "").strip().lower()
                        if role in {"system", "developer"}:
                            input_has_prefix = True
                            break
                keep_instructions_top_level = bool(
                    body.previous_response_id or input_has_prefix
                )
            messages = responses_input_to_messages(
                body,
                dropped_parts=dropped_content_parts,
                include_instructions=not keep_instructions_top_level,
            )
            if body.previous_response_id:
                from daari.enterprise.audit import maybe_audit_tenancy_denied

                prior = store.get(body.previous_response_id)
                prior_visible = prior is not None and response_visible_to_caller(prior, claims)
                maybe_audit_tenancy_denied(
                    ctx.settings,
                    claims=claims,
                    kind="response",
                    artifact_id=body.previous_response_id,
                    stored=prior,
                    visible=prior_visible,
                )
                if prior is None or not prior_visible:
                    raise HTTPException(
                        status_code=400,
                        detail=f"previous_response_id not found: {body.previous_response_id}",
                    )
                _reject_unchainable_prior(prior, body.previous_response_id)
                prior_messages = [
                    Message.model_validate(item) for item in prior.get("_conversation") or []
                ]
                messages = prior_messages + messages
            if not messages:
                raise HTTPException(status_code=400, detail="input produced no messages")
            from daari.gateway.cache_control import apply_cache_control_headers

            meta = _governed_responses_meta(
                request,
                ctx,
                no_cache=False,
                tier_override=x_daari_tier_override,
                tier_cap=x_daari_tier_cap,
                latency_budget_ms=latency_budget_ms,
                deadline_ms=deadline_ms,
                client_id=x_daari_client_id,
                no_frontier=x_daari_no_frontier == "true",
                user=body.user,
            )
            apply_cache_control_headers(
                meta, cache_control=cache_control, x_daari_no_cache=x_daari_no_cache
            )
            if getattr(meta, "zero_retention", False):
                body = body.model_copy(update={"store": False})
            from daari.router.signals import parse_request_tags

            meta.tags = parse_request_tags(
                header=x_daari_tags,
                metadata=getattr(body, "metadata", None),
                baggage=baggage,
                baggage_to_tags=bool(getattr(ctx.settings.routing, "baggage_to_tags", False)),
            )
            apply_cost_tier(body, meta)
            meta.dropped_content_parts = list(dropped_content_parts)
            if keep_instructions_top_level and body.instructions:
                meta.responses_instructions = body.instructions
            if body.background:
                from daari.pricing import normalize_completion_window

                meta.completion_window = normalize_completion_window(
                    body.completion_window
                )
            model = body.model or ctx.settings.models.l3
            request.state.responses_body = body
            denied = _reject_responses_model(
                request,
                ctx,
                model,
                meta,
                service_tier=getattr(body, "service_tier", None),
            )
            if denied is not None:
                return denied
            apply_profile_to_meta(meta, load_project_profile(x_daari_project))
            mcp_server_ids: frozenset[str] = frozenset()
            route_tools = body.tools
            if mcp_ss_enabled and any(
                isinstance(t, dict) and t.get("type") == "mcp" for t in (body.tools or [])
            ):
                # Expand after meta exists so egress spans carry request_id.
                expand_req = InternalRequest(
                    messages=messages,
                    model=body.model or ctx.settings.models.l3,
                    meta=meta,
                )
                try:
                    expanded, mcp_server_ids = await expand_mcp_tools_for_model(
                        ctx, expand_req, body.tools
                    )
                except ValueError as exc:
                    raise HTTPException(status_code=400, detail=str(exc)) from exc
                route_tools = expanded
            deferred_catalog: list[dict[str, Any]] = []
            if route_tools:
                from daari.gateway.mcp_policy import resolve_policy

                claims = getattr(request.state, "auth_claims", None)
                try:
                    policy = resolve_policy(claims, ctx.settings)
                except Exception:
                    policy = None
                try:
                    route_tools, deferred_catalog = resolve_tools_for_model(
                        route_tools,
                        deferred_tools=body.deferred_tools,
                        policy=policy,
                    )
                except DeferredToolsError as exc:
                    raise HTTPException(status_code=400, detail=str(exc)) from exc
            request.state.deferred_tool_catalog = deferred_catalog
            # Stream / background cancel settles provider-reported usage only (#2555).
            meta.responses_cancel_provider_usage_only = True
            internal = InternalRequest(
                messages=messages,
                model=model,
                temperature=body.temperature,
                tools=responses_tools_to_openai(route_tools) if route_tools else None,
                stream=body.stream and not body.background,
                meta=meta,
                sampling=SamplingParams.from_responses_body(body.model_dump()),
                provider=_responses_tee_prefs(body),
            )
            from daari.gateway.model_access import apply_service_tier_allowlist_degrade

            apply_service_tier_allowlist_degrade(body, request, internal)
            from daari.gateway.transcriptions import inject_inline_audio_transcripts

            internal = await inject_inline_audio_transcripts(internal, ctx.settings)
            from daari.gateway.responses_truncation import apply_responses_truncation

            internal, truncation_error = apply_responses_truncation(
                internal,
                context_windows=getattr(ctx.router, "context_windows", None),
                metrics=getattr(ctx, "metrics", None) or getattr(ctx.router, "metrics", None),
            )
            if truncation_error is not None:
                return truncation_error
            from daari.gateway.responses_context_management import (
                apply_responses_context_management,
            )

            internal = apply_responses_context_management(
                internal,
                metrics=getattr(ctx, "metrics", None)
                or getattr(ctx.router, "metrics", None),
            )
            messages = list(internal.messages)
            input_chars = sum(len(message.content or "") for message in internal.messages)
            log_gateway_event(
                "responses_request",
                {
                    "model": internal.model,
                    "stream": internal.stream,
                    "message_count": len(messages),
                    "tools": len(body.tools or []),
                    "input_chars": input_chars,
                    "background": body.background,
                },
            )
            response_id = f"resp_{uuid.uuid4().hex[:16]}"

            from daari.gateway.idempotency import resolve_idempotency

            idem_kind, idem_response, idem_slot = await resolve_idempotency(request, ctx, body)
            if idem_kind in {"replay", "conflict"} and idem_response is not None:
                return idem_response

            if body.stream and not body.background:

                async def _idempotent_event_stream() -> AsyncIterator[str]:
                    collected: list[str] = []
                    try:
                        async for chunk in self._event_stream(
                            ctx,
                            internal,
                            response_id,
                            input_chars,
                            metadata=body.metadata,
                            store=store if body.store else None,
                            history=messages,
                            owner_key_id=owner_key_id,
                        ):
                            collected.append(chunk)
                            yield chunk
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

                return StreamingResponse(
                    _idempotent_event_stream(),
                    media_type="text/event-stream",
                    headers={**SSE_HEADERS, "X-Request-ID": meta.request_id or ""},
                )

            if body.background:
                job_owner = _job_owner_id()
                queued = {
                    "id": response_id,
                    "object": "response",
                    "created_at": int(time.time()),
                    "status": "queued",
                    "model": internal.model,
                    "output": [],
                }
                if body.metadata is not None:
                    queued["metadata"] = body.metadata
                store.put(
                    response_id,
                    queued,
                    conversation=[],
                    stored=True,
                    owner_key_id=owner_key_id,
                    job_owner=job_owner,
                    lease_expires_at=_lease_deadline(),
                )
                task = asyncio.create_task(
                    self._run_background(
                        ctx,
                        internal,
                        response_id,
                        input_chars,
                        include_daari_meta,
                        body.metadata,
                        messages,
                        store,
                        owner_key_id,
                        include_encrypted=include_encrypted,
                        job_owner=job_owner,
                    )
                )
                register_local_job(response_id, task)
                ensure_cancel_watcher()
                if idem_slot is not None:
                    idem_slot.complete(
                        status_code=200,
                        response_body=json.dumps(queued, separators=(",", ":")),
                        media_type="application/json",
                        stream=False,
                    )
                return queued

            try:
                result = await await_unless_disconnected(
                    request,
                    ctx.router.route(internal),
                    metrics=ctx.metrics,
                    phase="responses",
                    model=internal.model,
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
            except UnsupportedCapability as exc:
                if idem_slot is not None:
                    idem_slot.abandon()
                raise HTTPException(status_code=422, detail=safe_detail(exc)) from exc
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
            except TeeUnavailable as exc:
                if idem_slot is not None:
                    idem_slot.abandon()
                raise HTTPException(status_code=400, detail=safe_detail(exc)) from exc
            except Exception as exc:
                if idem_slot is not None:
                    idem_slot.abandon()
                ctx.metrics.record_error(status=503)
                overloaded = overload_json_response(exc)
                if overloaded is not None:
                    return overloaded
                raise HTTPException(status_code=503, detail=routing_failure_detail(exc)) from exc
            if mcp_server_ids:
                try:
                    result = await await_unless_disconnected(
                        request,
                        run_server_side_mcp_rounds(
                            ctx,
                            internal,
                            result,
                            mcp_server_ids=mcp_server_ids,
                            route_fn=ctx.router.route,
                        ),
                        metrics=ctx.metrics,
                        phase="responses_mcp",
                        model=internal.model,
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
                except RequestDeadlineExceeded as exc:
                    if idem_slot is not None:
                        idem_slot.abandon()
                    return request_deadline_response(exc)
                except Exception as exc:
                    if idem_slot is not None:
                        idem_slot.abandon()
                    ctx.metrics.record_error(status=503)
                    overloaded = overload_json_response(exc)
                    if overloaded is not None:
                        return overloaded
                    raise HTTPException(
                        status_code=503, detail=routing_failure_detail(exc)
                    ) from exc
            if getattr(request.state, "request_quota_soft", False):
                result.daari_meta.warning = "request_quota_warning"
            elif getattr(request.state, "budget_soft", False):
                result.daari_meta.warning = "budget_warning"
            elif getattr(request.state, "rate_limit_soft", False):
                result.daari_meta.warning = "rate_limit_warning"
            _apply_dropped_content_warning(result, meta.dropped_content_parts)
            _apply_context_management_warning(
                result, getattr(internal.meta, "context_management_warning", None)
            )
            _apply_passthrough_ignored_warning(result, messages)
            status, incomplete_details = _status_from_result(result)
            payload = _response_body(
                response_id,
                result,
                input_chars=input_chars,
                include_daari_meta=include_daari_meta,
                metadata=body.metadata,
                status=status,
                incomplete_details=incomplete_details,
                include_encrypted=include_encrypted,
            )
            store.put(
                response_id,
                payload,
                conversation=_conversation_after(messages, payload["output"]),
                stored=body.store,
                owner_key_id=owner_key_id,
            )
            client_payload = _apply_reasoning_exclude_to_response(
                payload,
                exclude=bool(getattr(internal.sampling, "reasoning_exclude", False)),
            )
            if idem_slot is not None:
                idem_slot.complete(
                    status_code=200,
                    response_body=json.dumps(client_payload, separators=(",", ":")),
                    media_type="application/json",
                    stream=False,
                    assistant_text=result.content,
                )
            from daari.gateway.cost_headers import response_cost_headers

            return JSONResponse(
                client_payload,
                headers=response_cost_headers(
                    result.daari_meta,
                    ctx.settings,
                    prompt_chars=input_chars,
                    completion_chars=len(result.content or ""),
                    session_id=internal.meta.session_id,
                    savings=ctx.router.session_savings,
                ),
            )

        return router

    @staticmethod
    async def _run_background(
        ctx: AppContext,
        internal: InternalRequest,
        response_id: str,
        input_chars: int,
        include_daari_meta: bool,
        metadata: dict[str, str] | None,
        history: list[Message],
        store: ResponseStore,
        owner_key_id: str | None = None,
        *,
        include_encrypted: bool = False,
        job_owner: str | None = None,
    ) -> None:
        owner = job_owner or _job_owner_id()
        heartbeat: asyncio.Task[None] | None = None

        def _touch_lease(status: str, *, base: dict[str, Any] | None = None) -> None:
            current = base if base is not None else store.get(response_id)
            if current is None:
                return
            body = {**_public_body(current), "status": status}
            store.put(
                response_id,
                body,
                conversation=list(current.get("_conversation") or []),
                stored=True,
                owner_key_id=owner_key_id,
                job_owner=owner,
                lease_expires_at=_lease_deadline(),
            )

        async def _heartbeat_loop() -> None:
            while True:
                await asyncio.sleep(float(LEASE_HEARTBEAT_SECONDS))
                current = store.get(response_id)
                if (
                    current is None
                    or current.get("status") in _TERMINAL_STATUSES
                    or is_cancel_requested(response_id)
                ):
                    return
                _touch_lease("in_progress", base=current)

        try:
            current = store.get(response_id)
            if (
                current is None
                or current.get("status") == "cancelled"
                or is_cancel_requested(response_id)
            ):
                return
            # Claim ownership: queued → in_progress + fresh lease (#1957).
            _touch_lease("in_progress", base=current)
            heartbeat = asyncio.create_task(_heartbeat_loop())
            result = await ctx.router.route(internal)
            current = store.get(response_id)
            if (
                current is None
                or current.get("status") == "cancelled"
                or is_cancel_requested(response_id)
            ):
                return
            _apply_dropped_content_warning(result, internal.meta.dropped_content_parts)
            _apply_context_management_warning(
                result, getattr(internal.meta, "context_management_warning", None)
            )
            _apply_passthrough_ignored_warning(result, internal.messages)
            status, incomplete_details = _status_from_result(result)
            payload = _response_body(
                response_id,
                result,
                input_chars=input_chars,
                include_daari_meta=include_daari_meta,
                metadata=metadata,
                status=status,
                incomplete_details=incomplete_details,
                include_encrypted=include_encrypted,
            )
            store.put(
                response_id,
                payload,
                conversation=_conversation_after(history, payload["output"]),
                stored=True,
                owner_key_id=owner_key_id,
                job_owner=owner,
                lease_expires_at=_lease_deadline(),
            )
            _notify_responses_completion(ctx, payload)
        except asyncio.CancelledError:
            # Fleet or local cancel — do not overwrite cancelled / deleted rows.
            # If the upstream already reported usage before cancel, settle it (#2555).
            note_request_cancelled(ctx.metrics, "responses", model=internal.model)
            frontier = getattr(ctx.router, "frontier", None)
            has_usage = frontier is not None and (
                getattr(frontier, "last_stream_input_tokens", None) is not None
                or getattr(frontier, "last_stream_output_tokens", None) is not None
            )
            if has_usage:
                try:
                    ctx.router._settle_abandoned_stream(
                        internal,
                        tier="L6",
                        prompt_chars=input_chars,
                        completion_text="",
                        started=time.perf_counter(),
                        fallback_model=getattr(frontier, "default_model", None),
                        provider_id=getattr(frontier, "provider", None),
                    )
                except Exception:  # noqa: BLE001 — never mask cancel
                    pass
            raise
        except Exception as exc:  # noqa: BLE001 — persist failure for GET polling
            current = store.get(response_id)
            if (
                current is None
                or current.get("status") == "cancelled"
                or is_cancel_requested(response_id)
            ):
                return
            failed = {
                "id": response_id,
                "object": "response",
                "status": "failed",
                "error": {"code": "server_error", "message": safe_detail(exc)[:300]},
                "output": [],
            }
            store.put(
                response_id,
                failed,
                conversation=[],
                stored=True,
                owner_key_id=owner_key_id,
                job_owner=owner,
                lease_expires_at=_lease_deadline(),
            )
            _notify_responses_completion(ctx, failed)
        finally:
            if heartbeat is not None and not heartbeat.done():
                heartbeat.cancel()
                try:
                    await heartbeat
                except asyncio.CancelledError:
                    pass

    @staticmethod
    async def _event_stream(
        ctx: AppContext,
        internal: InternalRequest,
        response_id: str,
        input_chars: int,
        *,
        metadata: dict[str, str] | None = None,
        store: ResponseStore | None = None,
        history: list[Message] | None = None,
        owner_key_id: str | None = None,
    ) -> AsyncIterator[str]:
        """Re-emit the routed chat-completions stream as Responses events."""
        message_id = f"msg_{uuid.uuid4().hex[:12]}"
        reasoning_id = f"rs_{uuid.uuid4().hex[:12]}"
        base = {"id": response_id, "object": "response", "model": internal.model}
        reasoning_exclude = bool(getattr(internal.sampling, "reasoning_exclude", False))
        seq = 0

        def emit(event: str, payload: dict[str, Any]) -> str:
            nonlocal seq
            frame = _sse_with_sequence(seq, event, payload)
            seq += 1
            return frame

        yield emit(
            "response.created",
            {"type": "response.created", "response": {**base, "status": "in_progress"}},
        )
        item = {"type": "message", "id": message_id, "role": "assistant", "status": "in_progress"}
        yield emit(
            "response.output_item.added",
            {"type": "response.output_item.added", "output_index": 0, "item": item},
        )
        yield emit(
            "response.content_part.added",
            {
                "type": "response.content_part.added",
                "item_id": message_id,
                "output_index": 0,
                "content_index": 0,
                "part": {"type": "output_text", "text": "", "annotations": []},
            },
        )
        collected: list[str] = []
        reasoning_parts: list[str] = []
        reasoning_item_emitted = False
        tool_acc: dict[int, dict[str, str]] = {}
        tool_item_ids: dict[int, str] = {}
        stream_finish: str | None = None
        try:
            async for chunk in stream_with_keepalive(
                ctx.router.stream_openai_chunks(internal),
                interval_seconds=ctx.settings.server.sse_keepalive_seconds,
                idle_timeout_seconds=ctx.settings.server.stream_idle_timeout_seconds,
                frame=SSE_KEEPALIVE_FRAME,
                on_cancel=lambda: note_request_cancelled(
                    ctx.metrics, "stream", model=internal.model
                ),
            ):
                if chunk == SSE_KEEPALIVE_FRAME:
                    yield chunk
                    continue
                delta = _parse_chat_delta(chunk)
                if not delta:
                    continue
                raw_finish = delta.get("finish_reason")
                if isinstance(raw_finish, str) and raw_finish.strip():
                    stream_finish = raw_finish.strip()
                reasoning_piece = delta.get("reasoning") or delta.get("reasoning_content")
                if isinstance(reasoning_piece, str) and reasoning_piece:
                    reasoning_parts.append(reasoning_piece)
                    if not reasoning_exclude and not reasoning_item_emitted:
                        reasoning_item_emitted = True
                        yield emit(
                            "response.output_item.added",
                            {
                                "type": "response.output_item.added",
                                "output_index": 0,
                                "item": {
                                    "type": "reasoning",
                                    "id": reasoning_id,
                                    "summary": [],
                                },
                            },
                        )
                text_delta = delta.get("content")
                if text_delta:
                    collected.append(text_delta)
                    yield emit(
                        "response.output_text.delta",
                        {
                            "type": "response.output_text.delta",
                            "item_id": message_id,
                            "output_index": 0,
                            "content_index": 0,
                            "delta": text_delta,
                        },
                    )
                for call in delta.get("tool_calls") or []:
                    if not isinstance(call, dict):
                        continue
                    index = int(call.get("index") or 0)
                    slot = tool_acc.setdefault(index, {"id": "", "name": "", "arguments": ""})
                    if call.get("id"):
                        slot["id"] = str(call["id"])
                    function = call.get("function") or {}
                    if function.get("name"):
                        slot["name"] = str(function["name"])
                    piece = function.get("arguments")
                    if not piece:
                        continue
                    slot["arguments"] += str(piece)
                    if index not in tool_item_ids:
                        is_search = _is_tool_search_function_name(slot["name"])
                        item_id = (
                            f"tsc_{uuid.uuid4().hex[:12]}"
                            if is_search
                            else f"fc_{uuid.uuid4().hex[:12]}"
                        )
                        tool_item_ids[index] = item_id
                        added_item: dict[str, Any]
                        if is_search:
                            added_item = {
                                "type": "tool_search_call",
                                "id": item_id,
                                "call_id": slot["id"],
                                "execution": "server",
                                "arguments": "",
                                "status": "in_progress",
                            }
                        else:
                            added_item = {
                                "type": "function_call",
                                "id": item_id,
                                "call_id": slot["id"],
                                "name": slot["name"],
                                "arguments": "",
                                "status": "in_progress",
                            }
                        yield emit(
                            "response.output_item.added",
                            {
                                "type": "response.output_item.added",
                                "output_index": index + 1,
                                "item": added_item,
                            },
                        )
                    if _is_tool_search_function_name(slot["name"]):
                        continue
                    yield emit(
                        "response.function_call_arguments.delta",
                        {
                            "type": "response.function_call_arguments.delta",
                            "item_id": tool_item_ids[index],
                            "output_index": index + 1,
                            "delta": str(piece),
                        },
                    )
        except Exception as exc:
            yield emit(
                "response.failed",
                {
                    "type": "response.failed",
                    "response": {
                        **base,
                        "status": "failed",
                        "error": {"code": "server_error", "message": safe_detail(exc)[:300]},
                    },
                },
            )
            return
        text = "".join(collected)
        reasoning_text = "".join(reasoning_parts).strip()
        output: list[dict[str, Any]] = []
        if reasoning_text:
            reasoning_item = {
                "type": "reasoning",
                "id": reasoning_id,
                "summary": [{"type": "summary_text", "text": reasoning_text}],
            }
            output.append(reasoning_item)
            if not reasoning_exclude:
                if not reasoning_item_emitted:
                    yield emit(
                        "response.output_item.added",
                        {
                            "type": "response.output_item.added",
                            "output_index": 0,
                            "item": {
                                "type": "reasoning",
                                "id": reasoning_id,
                                "summary": [],
                            },
                        },
                    )
                yield emit(
                    "response.output_item.done",
                    {
                        "type": "response.output_item.done",
                        "output_index": 0,
                        "item": reasoning_item,
                    },
                )
        yield emit(
            "response.output_text.done",
            {
                "type": "response.output_text.done",
                "item_id": message_id,
                "output_index": 0,
                "content_index": 0,
                "text": text,
            },
        )
        completed_item = {
            "type": "message",
            "id": message_id,
            "role": "assistant",
            "status": "completed",
            "content": [{"type": "output_text", "text": text, "annotations": []}],
        }
        yield emit(
            "response.output_item.done",
            {"type": "response.output_item.done", "output_index": 0, "item": completed_item},
        )
        output.append(completed_item)
        for index, slot in sorted(tool_acc.items()):
            is_search = _is_tool_search_function_name(slot["name"])
            item_id = tool_item_ids.get(
                index,
                f"tsc_{uuid.uuid4().hex[:12]}" if is_search else f"fc_{uuid.uuid4().hex[:12]}",
            )
            if not is_search:
                yield emit(
                    "response.function_call_arguments.done",
                    {
                        "type": "response.function_call_arguments.done",
                        "item_id": item_id,
                        "output_index": index + 1,
                        "arguments": slot["arguments"],
                    },
                )
                done_item = {
                    "type": "function_call",
                    "id": item_id,
                    "call_id": slot["id"],
                    "name": slot["name"],
                    "arguments": slot["arguments"],
                    "status": "completed",
                }
            else:
                done_item = {
                    "type": "tool_search_call",
                    "id": item_id,
                    "call_id": slot["id"],
                    "execution": "server",
                    "arguments": slot["arguments"],
                    "status": "completed",
                }
            yield emit(
                "response.output_item.done",
                {"type": "response.output_item.done", "output_index": index + 1, "item": done_item},
            )
            output.append(done_item)
        incomplete_details = _incomplete_details_from_finish_reason(stream_finish)
        terminal_status = "incomplete" if incomplete_details is not None else "completed"
        completed = {
            **base,
            "status": terminal_status,
            "output": output,
            "usage": {
                "input_tokens": _estimate_tokens("x" * input_chars),
                "output_tokens": _estimate_tokens(text),
                "total_tokens": _estimate_tokens("x" * input_chars) + _estimate_tokens(text),
            },
        }
        if incomplete_details is not None:
            completed["incomplete_details"] = incomplete_details
        if metadata is not None:
            completed["metadata"] = metadata
        client_completed = _apply_reasoning_exclude_to_response(
            completed, exclude=reasoning_exclude
        )
        terminal_event = (
            "response.incomplete" if terminal_status == "incomplete" else "response.completed"
        )
        yield emit(terminal_event, {"type": terminal_event, "response": client_completed})
        if store is not None:
            store.put(
                response_id,
                completed,
                conversation=_conversation_after(history or [], output),
                stored=True,
                owner_key_id=owner_key_id,
            )
        log_gateway_event(
            "responses_stream_done",
            {
                "model": internal.model,
                "completion_chars": len(text),
                "status": terminal_status,
            },
        )
