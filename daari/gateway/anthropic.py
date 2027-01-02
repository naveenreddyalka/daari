from __future__ import annotations

import copy
import json
import time
import uuid
from typing import Any

from fastapi import APIRouter, Header, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, field_validator

from daari.config.project import apply_profile_to_meta, load_project_profile
from daari.gateway.client_errors import (
    backend_unavailable_message,
    linked_billing_refusal_response,
    overload_json_response,
    overload_stream_frame,
    previous_response_id_rejected,
    request_deadline_response,
    routing_failure_detail,
    safe_detail,
)
from daari.gateway.base import GatewayAdapter
from daari.gateway.cost_tier import apply_cost_tier
from daari.gateway.content import (
    content_to_text,
    count_media_blocks,
    extract_anthropic_replay_blocks,
    extract_images,
    extract_thinking_blocks,
)
from daari.gateway.internal import InternalRequest, Message, RequestMeta
from daari.gateway.disconnect import (
    ClientDisconnected,
    await_unless_disconnected,
    note_request_cancelled,
)
from daari.gateway.request_log import log_gateway_event
from daari.gateway.cost_headers import (
    DeferredHeadersStreamingResponse,
    StreamOutcome,
    response_cost_headers,
)
from daari.gateway.streaming import stream_with_keepalive
from daari.gateway.provider_prefs import (
    as_openrouter_payload,
    configured_frontier_slots,
    parse_provider,
    require_zdr_slot,
    note_zdr_retention_conflict,
    require_zdr_retention_ok,
    require_zdr_safety_retention_ok,
    ProvisionalProvidersUnavailable,
    ZdrRetentionConflict,
    ZdrSafetyRetentionUnavailable,
    TeeUnavailable,
    ZdrUnavailable,
)
from daari.gateway.sampling import SamplingParams
from daari.observability.tokens import estimate_tokens
from daari.router.anthropic_messages import (
    AdvisorModelRejected,
    LegacyComputerToolRejected,
)
from daari.router.capabilities import UnsupportedCapability
from daari.router.local_pool import BackendUnavailable, CloudEgressBlocked
from daari.router.router import AppContext
from daari.security.egress_url import EgressUrlBlocked


def fast_rate_headers_for_client(ctx: Any, *, tier: str | None) -> dict[str, str]:
    """Anthropic fast-mode rate-limit headers for an L6 Messages response (#1756)."""
    if (tier or "").upper() != "L6":
        return {}
    frontier = getattr(getattr(ctx, "router", None), "frontier", None)
    if frontier is None:
        return {}
    is_anthropic = getattr(frontier, "_is_anthropic", None)
    if not callable(is_anthropic) or not is_anthropic():
        return {}
    stored = getattr(frontier, "last_fast_rate_headers", None) or {}
    return {str(name): str(value) for name, value in stored.items() if str(value).strip()}


def wants_anthropic_models(request: Request) -> bool:
    """True when the client is Anthropic-protocol (Claude Code / Desktop) (#454).

    Portkey-style: ``anthropic-version`` header. Also treat bare ``x-api-key``
    (without Authorization Bearer) as Anthropic so ``daari configure
    claude-desktop`` verify curls work as printed.
    """
    if (request.headers.get("anthropic-version") or "").strip():
        return True
    if (request.headers.get("x-api-key") or "").strip():
        authorization = (request.headers.get("authorization") or "").strip()
        if not authorization.lower().startswith("bearer "):
            return True
    return False


_MANAGED_AGENTS_HEADER_PREFIX = "anthropic-managed-agents-"


def collect_managed_agents_headers(request: Request) -> dict[str, str]:
    """Return ``anthropic-managed-agents-*`` attribution headers (#2257).

    Self-hosted Claude Managed Agents may send these on every model call.
    They are logged and otherwise ignored — never rejected, never forwarded
    upstream unless a future Anthropic hop needs them.
    """
    collected: dict[str, str] = {}
    for name, value in request.headers.items():
        key = str(name).strip().lower()
        if not key.startswith(_MANAGED_AGENTS_HEADER_PREFIX):
            continue
        text = str(value).strip()
        if text:
            collected[key] = text
    return collected


class AnthropicMessageIn(BaseModel):
    role: str
    content: str | list[dict[str, Any]] | None = None
    clear_at: str | None = None


_TOOL_CHANGE_BLOCK_TYPES = frozenset({"tool_addition", "tool_removal"})


def _anthropic_system_to_internal(message: AnthropicMessageIn) -> list[Message]:
    """Keep ``clear_at``, tool changes, and ``cache_control`` for L6 egress (#2789)."""
    text: str | None
    cache_control: dict[str, Any] | None = None
    before: list[dict[str, Any]] = []
    after: list[dict[str, Any]] = []
    if isinstance(message.content, str):
        text = content_to_text(message.content)
    else:
        parts: list[str] = []
        for block in message.content or []:
            if not isinstance(block, dict):
                continue
            if block.get("type") in _TOOL_CHANGE_BLOCK_TYPES:
                (after if parts else before).append(copy.deepcopy(block))
                continue
            piece = content_to_text([block])
            if piece:
                parts.append(piece)
                if isinstance(block.get("cache_control"), dict):
                    cache_control = dict(block["cache_control"])
        text = "\n".join(parts) or None
    if not text and not before:
        return []
    extras: dict[str, Any] = {}
    if message.clear_at:
        extras["clear_at"] = message.clear_at
    if before:
        extras["before"] = before
    if after:
        extras["after"] = after
    if cache_control:
        extras["cache_control"] = cache_control
    return [Message(role="system", content=text, anthropic_system_extras=extras or None)]


def anthropic_tools_to_openai(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Anthropic {name, description, input_schema} -> OpenAI function-tool shape.

    The Ollama executor (and frontier providers) speak the OpenAI tools format.
    Preserves Anthropic ``type`` on ``anthropic_type`` so L6 can gate legacy
    computer_* tools on Fable/Mythos 5.2 (#2206), and advisor ``model`` so
    the 5.2 advisor gate can reject a mismatched advisor (#2223).
    """
    converted: list[dict[str, Any]] = []
    for tool in tools:
        if not isinstance(tool, dict) or not tool.get("name"):
            continue
        entry: dict[str, Any] = {
            "type": "function",
            "function": {
                "name": tool["name"],
                "description": tool.get("description") or "",
                "parameters": tool.get("input_schema") or {"type": "object", "properties": {}},
            },
        }
        anthropic_type = tool.get("type")
        if isinstance(anthropic_type, str) and anthropic_type.strip():
            entry["anthropic_type"] = anthropic_type.strip()
        advisor_model = tool.get("model")
        if isinstance(advisor_model, str) and advisor_model.strip():
            entry["model"] = advisor_model.strip()
        cache_control = tool.get("cache_control")
        if isinstance(cache_control, dict):
            entry["cache_control"] = dict(cache_control)
        if "strict" in tool and isinstance(tool.get("strict"), bool):
            entry["function"]["strict"] = tool["strict"]
        converted.append(entry)
    return converted


def system_blocks_to_messages(system: str | list[dict[str, Any]] | None) -> list[Message]:
    """Expand Anthropic `system` (string or content blocks) into Messages.

    Preserves per-block `cache_control` (including `ttl`) for L6 replay (#434).
    """
    if system is None:
        return []
    if isinstance(system, str):
        text = content_to_text(system)
        return [Message(role="system", content=text)] if text else []
    messages: list[Message] = []
    for block in system:
        if not isinstance(block, dict):
            continue
        if block.get("type") not in {None, "text"}:
            continue
        text = block.get("text")
        if not isinstance(text, str) or not text:
            # Fall back for odd shapes so we do not drop prompt text.
            text = content_to_text([block]) or ""
        if not text:
            continue
        cache_control = block.get("cache_control")
        messages.append(
            Message(
                role="system",
                content=text,
                cache_control=dict(cache_control) if isinstance(cache_control, dict) else None,
            )
        )
    return messages


def _is_blank_user_content(content: str | list[dict[str, Any]] | None) -> bool:
    return content is None or content == "" or content == []


def anthropic_message_to_internal(
    message: AnthropicMessageIn, *, keep_empty: bool = False
) -> list[Message]:
    """Expand one Anthropic message into internal messages.

    Assistant `tool_use` blocks become OpenAI-style tool_calls; user
    `tool_result` blocks become role=tool messages (issue #84). Plain text
    stays a single message. A trailing empty user turn is kept so the
    previous assistant turn is not last on replay (#1768).
    """
    if keep_empty and message.role == "user" and _is_blank_user_content(message.content):
        return [Message(role="user", content="")]
    if message.content is None:
        return []
    if message.role == "system":
        return _anthropic_system_to_internal(message)
    if isinstance(message.content, str):
        text = content_to_text(message.content)
        return [Message(role=message.role, content=text)] if text else []

    text_parts: list[str] = []
    images = extract_images(message.content)
    thinking_blocks = extract_thinking_blocks(message.content)
    replay_blocks = extract_anthropic_replay_blocks(message.content)
    tool_calls: list[dict[str, Any]] = []
    tool_results: list[Message] = []
    for block in message.content:
        if not isinstance(block, dict):
            continue
        block_type = block.get("type")
        if block_type in {"thinking", "redacted_thinking"}:
            continue
        if block_type == "tool_use":
            raw_id = block.get("id")
            if raw_id is not None and not isinstance(raw_id, str):
                raise HTTPException(status_code=400, detail="tool_use.id must be a string")
            arguments = block.get("input")
            tool_calls.append(
                {
                    "id": raw_id or f"toolu_{uuid.uuid4().hex[:24]}",
                    "type": "function",
                    "function": {
                        "name": block.get("name", ""),
                        "arguments": json.dumps(arguments if isinstance(arguments, dict) else {}),
                    },
                }
            )
        elif block_type == "tool_result":
            raw_tool_use_id = block.get("tool_use_id")
            if raw_tool_use_id is not None and not isinstance(raw_tool_use_id, str):
                raise HTTPException(status_code=400, detail="tool_use_id must be a string")
            raw = block.get("content")
            result_text = content_to_text(raw) or ""
            tool_results.append(
                Message(
                    role="tool",
                    content=result_text,
                    tool_call_id=raw_tool_use_id,
                    images=extract_images(raw),
                    anthropic_tool_result=(
                        copy.deepcopy(block) if "status" in block else None
                    ),
                )
            )
        else:
            text = content_to_text([block])
            if text:
                text_parts.append(text)

    expanded: list[Message] = []
    joined = "\n".join(text_parts) or None
    if tool_calls:
        expanded.append(
            Message(
                role=message.role,
                content=joined,
                tool_calls=tool_calls,
                images=images,
                thinking_blocks=thinking_blocks,
                anthropic_replay_blocks=replay_blocks,
            )
        )
    elif joined or images or thinking_blocks:
        expanded.append(
            Message(
                role=message.role,
                content=joined,
                images=images,
                thinking_blocks=thinking_blocks,
                anthropic_replay_blocks=replay_blocks,
            )
        )
    expanded.extend(tool_results)
    return expanded


def hoist_system_messages(messages: list[Message]) -> list[Message]:
    """Move system-role messages ahead of the conversation (issue #94).

    Claude Code appends SessionStart-hook content as a system-role message
    AFTER the user turn; llama chat templates emit zero tokens when a system
    message trails the final user message, so every local tier streams empty.
    Relative order within each group is preserved.
    """
    first_other = next(
        (i for i, m in enumerate(messages) if m.role != "system"), len(messages)
    )
    if not any(m.role == "system" for m in messages[first_other:]):
        return messages
    systems = [m for m in messages if m.role == "system"]
    others = [m for m in messages if m.role != "system"]
    return systems + others


class AnthropicRequest(BaseModel):
    model: str
    messages: list[AnthropicMessageIn]
    # Anthropic clients (e.g. Claude Code) send the system prompt as a
    # top-level field rather than a system-role message.
    system: str | list[dict[str, Any]] | None = None
    tools: list[dict[str, Any]] | None = None
    tool_choice: dict[str, Any] | None = None
    max_tokens: int | None = None
    stream: bool = False
    # Optional: omit rather than inject 0.7 (Anthropic API 2026-10-21 removes
    # sampling knobs; defaulting here 400s new SDK clients) (#1849).
    temperature: float | None = None
    top_p: float | None = None
    top_k: int | None = None
    stop_sequences: list[str] | None = None
    output_format: dict[str, Any] | None = None
    provider: Any | None = None
    cost_tier: str | None = None
    plugins: list[Any] | None = None
    # Anthropic/OpenRouter service_tier (flex|standard|priority|fast) (#1005).
    service_tier: str | None = None
    # Opus fast mode (`speed: "fast"`) (#1702).
    speed: str | None = None
    # Request-level extended thinking + metadata (#1009).
    thinking: Any | None = None
    metadata: Any | None = None
    # Claude Code / Anthropic effort knob (#1230).
    output_config: Any | None = None
    # Anthropic MCP connector (#1261); resolved against configured mcp_servers.
    mcp_servers: list[Any] | None = None
    # Anthropic message-threads public beta create/continue (#2093).
    thread: dict[str, Any] | None = None
    # Linked billing who-pays selector (#2403).
    billing_policy: dict[str, Any] | None = None
    # Top-level Anthropic auto caching marker (#2221). Client value beats
    # frontier.auto_caching when both are present.
    cache_control: Any | None = None
    # OpenRouter deferred tool protocol control (#2392).
    deferred_tools: dict[str, Any] | None = None
    # Responses-only chain id. Declared so unknown-field ignore cannot drop it (#2420).
    previous_response_id: str | None = None
    # Codex compaction_trigger on Messages bridge (#2514).
    compaction_trigger: Any | None = None
    # Anthropic Resumable Messages beta (#2759).
    resumption: dict[str, Any] | None = None
    server_timeout_minutes: int | None = None
    # Anthropic inference geography; validated in the handler for a 400 (#2792).
    inference_geo: Any | None = None
    # Server-side Anthropic features forwarded verbatim on L6 (#2803).
    context_management: Any | None = None
    compaction: Any | None = None
    fallbacks: Any | None = None
    # Cache diagnostics opt-in; fingerprints key off the previous response id (#2834).
    diagnostics: Any | None = None

    @field_validator("thread", mode="before")
    @classmethod
    def _validate_thread(cls, value: Any) -> dict[str, Any] | None:
        from daari.router.anthropic_messages import normalize_anthropic_thread

        try:
            return normalize_anthropic_thread(value)
        except ValueError as exc:
            raise ValueError(str(exc)) from exc

    @field_validator("billing_policy", mode="before")
    @classmethod
    def _validate_billing_policy(cls, value: Any) -> dict[str, Any] | None:
        from daari.router.anthropic_messages import normalize_billing_policy

        try:
            return normalize_billing_policy(value)
        except ValueError as exc:
            raise ValueError(str(exc)) from exc


def _invalid_request(ctx: Any, message: str) -> JSONResponse:
    ctx.metrics.record_error(status=400)
    return JSONResponse(
        status_code=400,
        content={"type": "error", "error": {"type": "invalid_request_error", "message": message}},
    )


class AnthropicTextBlock(BaseModel):
    type: str = "text"
    text: str


class AnthropicMessageResponse(BaseModel):
    id: str
    type: str = "message"
    role: str = "assistant"
    model: str
    # Text plus optional redacted_thinking for OpenAI encrypted reasoning (#2214).
    content: list[Any]
    stop_reason: str = "end_turn"
    stop_sequence: str | None = None
    stop_details: dict[str, Any] | None = None
    incomplete_content: list[Any] | None = None
    context_management: dict[str, Any] | None = None
    diagnostics: Any | None = None
    usage: dict[str, Any] = Field(default_factory=lambda: {"input_tokens": 0, "output_tokens": 0})
    daari_meta: dict[str, Any] = Field(default_factory=dict)


class AnthropicGatewayAdapter(GatewayAdapter):
    id = "anthropic"

    def router(self) -> APIRouter:
        router = APIRouter()

        @router.post("/v1/messages", response_model=None)
        async def messages(
            body: AnthropicRequest,
            request: Request,
            x_daari_no_cache: str | None = Header(default=None, alias="X-Daari-No-Cache"),
            cache_control: str | None = Header(default=None, alias="Cache-Control"),
            x_daari_tier_override: str | None = Header(default=None, alias="X-Daari-Tier-Override"),
            x_daari_tier_cap: str | None = Header(default=None, alias="X-Daari-Tier-Cap"),
            x_daari_no_frontier: str | None = Header(default=None, alias="X-Daari-No-Frontier"),
            x_daari_deadline_ms: str | None = Header(default=None, alias="X-Daari-Deadline-Ms"),
            x_daari_confirm_tool: str | None = Header(default=None, alias="X-Daari-Confirm-Tool"),
            x_daari_confirm: str | None = Header(default=None, alias="X-Daari-Confirm"),
            x_daari_rerun_command: str | None = Header(default=None, alias="X-Daari-ReRun-Command"),
            x_daari_tools: str | None = Header(default=None, alias="X-Daari-Tools"),
            x_daari_client_id: str | None = Header(default=None, alias="X-Daari-Client-Id"),
            x_daari_session: str | None = Header(default=None, alias="X-Daari-Session"),
            x_daari_project: str | None = Header(default=None, alias="X-Daari-Project"),
            x_daari_tags: str | None = Header(default=None, alias="X-Daari-Tags"),
            baggage: str | None = Header(default=None, alias="baggage"),
        ) -> Any:
            rejected = previous_response_id_rejected(
                body.previous_response_id, anthropic=True
            )
            if rejected is not None:
                return rejected
            confirm_value = (x_daari_confirm or x_daari_confirm_tool or "").strip().lower()
            confirm_tool = confirm_value in {"1", "true", "yes"}

            ctx: AppContext = request.app.state.ctx
            from daari.router.anthropic_messages import (
                apply_inference_geo,
                normalize_inference_geo,
            )

            try:
                normalize_inference_geo(body.inference_geo)
            except ValueError as exc:
                return _invalid_request(ctx, str(exc))
            user_agent = request.headers.get("user-agent") or ""
            from daari.gateway.agent_ua import sniff_agent_client_id
            from daari.gateway.messages_mcp import (
                configured_mcp_server_ids,
                expand_mcp_tools_for_model,
                mcp_tools_from_messages,
                native_anthropic_tools,
                run_server_side_mcp_rounds,
                server_side_messages_enabled,
                validate_messages_mcp,
            )
            from daari.gateway.responses import responses_tools_to_openai

            mcp_ss_enabled = server_side_messages_enabled(ctx.settings)
            mcp_configured = configured_mcp_server_ids(ctx.settings)
            mcp_reject = validate_messages_mcp(
                mcp_servers=body.mcp_servers,
                tools=body.tools,
                enabled=mcp_ss_enabled,
                configured_ids=mcp_configured,
            )
            if mcp_reject:
                raise HTTPException(status_code=400, detail=mcp_reject)

            from daari.gateway.deferred_tools import DeferredToolsError, resolve_tools_for_model

            try:
                if body.deferred_tools is not None:
                    from daari.gateway.deferred_tools import validate_deferred_tools_control

                    validate_deferred_tools_control(body.deferred_tools)
            except DeferredToolsError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc

            client_id = x_daari_client_id or sniff_agent_client_id(user_agent)
            managed_agents_headers = collect_managed_agents_headers(request)
            # Request-shape log (issue #88): mirrors chat_completions_request so
            # live failures are diagnosable from cursor-requests.log.
            log_gateway_event(
                "anthropic_messages_request",
                {
                    "client": request.client.host if request.client else None,
                    "user_agent": user_agent or None,
                    "model": body.model,
                    "stream": body.stream,
                    "message_count": len(body.messages),
                    "roles": [message.role for message in body.messages],
                    "tools": len(body.tools or []),
                    "system_chars": len(content_to_text(body.system) or ""),
                    "prompt_chars": sum(
                        len(content_to_text(message.content) or "") for message in body.messages
                    ),
                    "managed_agents_headers": managed_agents_headers or None,
                },
            )
            internal_messages: list[Message] = []
            internal_messages.extend(system_blocks_to_messages(body.system))
            last_index = len(body.messages) - 1
            for index, message in enumerate(body.messages):
                internal_messages.extend(
                    anthropic_message_to_internal(
                        message,
                        keep_empty=index == last_index and message.role == "user",
                    )
                )
            # Trailing system turns are preserved here so Anthropic-native /
            # frontier egress keeps mid-conversation system layout (#1154).
            # Local Ollama tiers hoist in OllamaExecutor._payload instead.

            # Tool passthrough (issue #84): Claude Code agent turns carry tools;
            # X-Daari-Tools: strip forces plain-chat handling for parity with
            # the OpenAI gateway.
            tools_mode = (x_daari_tools or "").strip().lower()
            internal_tools = None
            mcp_server_ids: frozenset[str] = frozenset()
            from daari.router.anthropic_messages import split_async_wait_tools

            async_wait_tools: list[dict[str, Any]] = []
            if body.tools and tools_mode != "strip":
                native, async_wait_tools = split_async_wait_tools(
                    native_anthropic_tools(body.tools)
                )
                internal_tools = anthropic_tools_to_openai(native) or None
            # MCP expand needs meta / request_id; done after meta is built below.

            from daari.router.deadline import RequestDeadlineExceeded, parse_deadline_ms
            from daari.gateway.request_id import request_id_from_request

            request_id = request_id_from_request(request)
            from daari.auth.end_user import end_user_from_metadata

            body_user = end_user_from_metadata(body.metadata) or None
            from daari.router.signals import parse_request_tags

            from daari.router.anthropic_messages import (
                anthropic_thread_create_seen,
                note_anthropic_thread_create,
                normalize_anthropic_thread,
            )

            try:
                thread = normalize_anthropic_thread(body.thread)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            if thread is not None:
                log_gateway_event(
                    "anthropic_message_thread",
                    {
                        "type": thread.get("type"),
                        "previous_message_id": thread.get("previous_message_id"),
                        "request_id": request_id,
                    },
                )

            from daari.gateway.cache_control import apply_cache_control_headers
            from daari.router.anthropic_messages import anthropic_passthrough_fields

            meta = RequestMeta(
                tier_override=x_daari_tier_override,
                tier_cap=x_daari_tier_cap,
                deadline_ms=parse_deadline_ms(x_daari_deadline_ms),
                no_frontier=x_daari_no_frontier == "true",
                confirm_tool=confirm_tool,
                rerun_command=x_daari_rerun_command == "true",
                client_id=client_id,
                user_agent=user_agent[:200] or None,
                user=body_user,
                session_id=(x_daari_session or "").strip() or None,
                anthropic_beta=(request.headers.get("anthropic-beta") or "").strip() or None,
                anthropic_version=(request.headers.get("anthropic-version") or "").strip()
                or None,
                anthropic_thread=thread,
                billing_policy=body.billing_policy,
                anthropic_resumption=body.resumption,
                anthropic_server_timeout_minutes=body.server_timeout_minutes,
                anthropic_passthrough=anthropic_passthrough_fields(body),
                request_id=request_id,
                tags=parse_request_tags(
                    header=x_daari_tags,
                    metadata=getattr(body, "metadata", None),
                    baggage=baggage,
                    baggage_to_tags=bool(
                        getattr(ctx.settings.routing, "baggage_to_tags", False)
                    ),
                ),
            )
            apply_cache_control_headers(
                meta, cache_control=cache_control, x_daari_no_cache=x_daari_no_cache
            )
            from daari.router.anthropic_messages import has_running_tool_results

            # A still-running async tool result is not a completed turn (#2767).
            if has_running_tool_results(internal_messages):
                meta.cache_control_no_store = True
                log_gateway_event(
                    "anthropic_async_tool_running",
                    {"request_id": request_id, "cache": "bypass"},
                )
            if async_wait_tools:
                wait_localish = meta.no_frontier or not bool(
                    getattr(ctx.settings.frontier, "enabled", False)
                )
                wait_kind = "openai"
                if not wait_localish:
                    from daari.router.anthropic_messages import infer_frontier_kind

                    wait_kind = infer_frontier_kind(
                        getattr(ctx.settings.frontier, "provider", "") or "",
                        getattr(ctx.settings.frontier, "base_url", "") or "",
                    )
                if wait_localish or wait_kind != "anthropic":
                    raise HTTPException(
                        status_code=400,
                        detail=(
                            "the async-tools wait server tool requires Anthropic L6; "
                            "local/non-Anthropic tiers cannot pause for pending "
                            "tool results"
                        ),
                    )
                meta.anthropic_async_wait_tools = async_wait_tools
            # Customer-paid + billable code_execution is refused on-box (#2409).
            from daari.router.anthropic_messages import reject_customer_paid_code_execution

            code_exec_deny = reject_customer_paid_code_execution(
                billing_policy=body.billing_policy,
                tools=list(body.tools or []) if body.tools else None,
            )
            if code_exec_deny is not None:
                log_gateway_event(
                    "linked_billing_code_execution_refused",
                    {"request_id": request_id, "detail": code_exec_deny},
                )
                ctx.metrics.record_error(status=400)
                return JSONResponse(
                    status_code=400,
                    content={
                        "type": "error",
                        "error": {
                            "type": "invalid_request_error",
                            "message": code_exec_deny,
                        },
                    },
                )
            # Local / non-Anthropic: continue fail-closed unless soft-ignore (#2093).
            if thread and thread.get("type") == "continue":
                localish = meta.no_frontier or not bool(
                    getattr(ctx.settings.frontier, "enabled", False)
                )
                frontier_kind = "openai"
                if not localish:
                    from daari.router.anthropic_messages import infer_frontier_kind

                    frontier_kind = infer_frontier_kind(
                        getattr(ctx.settings.frontier, "provider", "") or "",
                        getattr(ctx.settings.frontier, "base_url", "") or "",
                    )
                if localish or frontier_kind != "anthropic":
                    soft = bool(
                        getattr(ctx.settings.anthropic, "thread_continue_soft", False)
                    )
                    seen = anthropic_thread_create_seen(
                        thread.get("previous_message_id")
                        if isinstance(thread.get("previous_message_id"), str)
                        else None
                    )
                    if not seen:
                        if soft:
                            meta.anthropic_thread = None
                            meta.anthropic_thread_soft_ignored = True
                            ctx.metrics.record_anthropic_message_thread(
                                "continue_soft_ignored"
                            )
                        else:
                            ctx.metrics.record_anthropic_message_thread(
                                "continue_rejected"
                            )
                            raise HTTPException(
                                status_code=400,
                                detail=(
                                    "thread.type=continue requires a prior "
                                    "message-threads create on this gateway "
                                    "(Anthropic L6); local/non-Anthropic tiers "
                                    "cannot continue server-side threads"
                                ),
                            )
            apply_cost_tier(body, meta)
            from daari.providers.mcp_token_exchange import bearer_from_authorization
            from daari.router.anthropic_messages import apply_anthropic_user_profile
            from daari.server.auth import apply_auth_claims_to_meta

            apply_auth_claims_to_meta(
                meta,
                getattr(request.state, "auth_claims", None),
                model_groups=getattr(ctx.settings, "model_groups", None),
            )
            try:
                apply_inference_geo(
                    meta,
                    body.inference_geo,
                    getattr(getattr(ctx.settings, "anthropic", None), "inference_geo", None),
                )
            except ValueError as exc:
                return _invalid_request(ctx, str(exc))
            from daari.gateway.mcp_policy import apply_server_tool_subset_to_meta

            apply_server_tool_subset_to_meta(
                meta, getattr(request.state, "auth_claims", None), ctx.settings
            )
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
                reject_deprecated_anthropic_speed,
                reject_disallowed_model,
                reject_disallowed_service_tier,
                reject_retired_model,
            )

            denied = reject_disallowed_model(request, body.model, ctx.settings, meta)
            if denied is not None:
                return denied
            retired = reject_retired_model(request, body.model, ctx.settings)
            if retired is not None:
                return retired
            speed_gone = reject_deprecated_anthropic_speed(
                body.model, body.speed, ctx.settings
            )
            if speed_gone is not None:
                return speed_gone
            tier_denied = reject_disallowed_service_tier(
                request,
                service_tier=getattr(body, "service_tier", None),
                speed=getattr(body, "speed", None),
            )
            if tier_denied is not None:
                return tier_denied
            apply_service_tier_allowlist_degrade(body, request)
            # Per-project profile defaults (issue #91); headers keep precedence.
            apply_profile_to_meta(meta, load_project_profile(x_daari_project))
            # Per-end-user block / daily cap on shared virtual keys (#1933, #1547).
            # metadata.user_id is the Anthropic convention (OpenAI uses top-level user).
            from daari.gateway.model_access import reject_end_user

            user_denied = reject_end_user(request, ctx.settings, meta.user)
            if user_denied is not None:
                return user_denied
            if (
                mcp_ss_enabled
                and tools_mode != "strip"
                and (
                    body.mcp_servers
                    or any(
                        isinstance(t, dict) and t.get("type") == "mcp_toolset"
                        for t in (body.tools or [])
                    )
                )
            ):
                expand_req = InternalRequest(
                    messages=internal_messages,
                    model=body.model or ctx.settings.models.l3,
                    meta=meta,
                )
                try:
                    expanded, mcp_server_ids = await expand_mcp_tools_for_model(
                        ctx,
                        expand_req,
                        mcp_tools_from_messages(
                            mcp_servers=body.mcp_servers,
                            tools=body.tools,
                        ),
                    )
                except ValueError as exc:
                    raise HTTPException(status_code=400, detail=str(exc)) from exc
                mcp_as_openai = responses_tools_to_openai(expanded)
                merged = list(internal_tools or [])
                existing = {
                    (t.get("function") or {}).get("name")
                    for t in merged
                    if isinstance(t, dict)
                }
                for tool in mcp_as_openai:
                    name = (tool.get("function") or {}).get("name")
                    if name and name not in existing:
                        merged.append(tool)
                internal_tools = merged or None
            if tools_mode != "strip" and (
                internal_tools or body.deferred_tools is not None or body.tools
            ):
                from daari.gateway.mcp_policy import resolve_policy

                # Re-hydrate flat Anthropic / OpenAI-shaped tools for deferral.
                flat_for_defer: list[dict[str, Any]] = []
                for tool in internal_tools or []:
                    if not isinstance(tool, dict):
                        continue
                    if tool.get("type") == "function" and isinstance(tool.get("function"), dict):
                        fn = tool["function"]
                        flat = {
                            "type": "function",
                            "name": fn.get("name") or "",
                            "description": fn.get("description") or "",
                            "parameters": fn.get("parameters") or {},
                        }
                        if fn.get("defer_loading") is True or tool.get("defer_loading") is True:
                            flat["defer_loading"] = True
                        if tool.get("namespace"):
                            flat["namespace"] = tool["namespace"]
                        anthropic_type = tool.get("anthropic_type")
                        if isinstance(anthropic_type, str) and anthropic_type.strip():
                            flat["anthropic_type"] = anthropic_type.strip()
                        advisor_model = tool.get("model")
                        if isinstance(advisor_model, str) and advisor_model.strip():
                            flat["model"] = advisor_model.strip()
                        if isinstance(fn.get("strict"), bool):
                            flat["strict"] = fn["strict"]
                        elif isinstance(tool.get("strict"), bool):
                            flat["strict"] = tool["strict"]
                        cache_control = tool.get("cache_control") or fn.get("cache_control")
                        if isinstance(cache_control, dict):
                            flat["cache_control"] = dict(cache_control)
                        flat_for_defer.append(flat)
                    else:
                        flat_for_defer.append(dict(tool))
                # Preserve defer_loading + search types from original Anthropic tools.
                for tool in native_anthropic_tools(body.tools):
                    if not isinstance(tool, dict):
                        continue
                    name = str(tool.get("name") or "")
                    if name:
                        for flat in flat_for_defer:
                            if flat.get("name") != name:
                                continue
                            if tool.get("defer_loading") is True:
                                flat["defer_loading"] = True
                            orig_type = tool.get("type")
                            if (
                                isinstance(orig_type, str)
                                and orig_type.strip()
                                and orig_type.strip() != "custom"
                            ):
                                flat["anthropic_type"] = orig_type.strip()
                            advisor_model = tool.get("model")
                            if isinstance(advisor_model, str) and advisor_model.strip():
                                flat["model"] = advisor_model.strip()
                            if isinstance(tool.get("strict"), bool):
                                flat["strict"] = tool["strict"]
                            cache_control = tool.get("cache_control")
                            if isinstance(cache_control, dict):
                                flat["cache_control"] = dict(cache_control)
                    elif tool.get("type"):
                        # type-only search tools (tool_search_tool_regex, …)
                        flat_for_defer.append(dict(tool))
                try:
                    policy = resolve_policy(
                        getattr(request.state, "auth_claims", None), ctx.settings
                    )
                except Exception:
                    policy = None
                try:
                    resolved, deferred_catalog = resolve_tools_for_model(
                        flat_for_defer,
                        deferred_tools=body.deferred_tools,
                        policy=policy,
                    )
                except DeferredToolsError as exc:
                    raise HTTPException(status_code=400, detail=str(exc)) from exc
                request.state.deferred_tool_catalog = deferred_catalog
                internal_tools = responses_tools_to_openai(resolved) or None
            from daari.gateway.provider_prefs import VerifiedZdrConflict

            try:
                provider_prefs = parse_provider(body.provider)
            except VerifiedZdrConflict as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            internal = InternalRequest(
                messages=internal_messages,
                tools=internal_tools,
                model=body.model or ctx.settings.models.l3,
                temperature=body.temperature,
                stream=False,
                meta=meta,
                sampling=SamplingParams.from_anthropic_body(body.model_dump()),
                provider=provider_prefs,
            )
            apply_service_tier_allowlist_degrade(body, request, internal)
            if (
                internal.provider
                and internal.provider.zdr
                and ctx.settings.frontier.enabled
            ):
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

            if body.stream:
                internal.stream = True
                outcome = StreamOutcome()

                async def event_stream():
                    try:
                        async for event in stream_with_keepalive(
                            ctx.router.stream_anthropic_events(internal, outcome=outcome),
                            interval_seconds=ctx.settings.server.sse_keepalive_seconds,
                            idle_timeout_seconds=ctx.settings.server.stream_idle_timeout_seconds,
                            on_cancel=lambda: note_request_cancelled(
                                ctx.metrics, "stream", model=body.model
                            ),
                        ):
                            yield event
                    except Exception as exc:
                        overload = overload_stream_frame(exc, anthropic=True)
                        if overload is not None:
                            yield overload
                            return
                        error_payload = {
                            "type": "error",
                            "error": {"type": "stream_error", "message": safe_detail(exc)},
                        }
                        error_frame = f"event: error\ndata: {json.dumps(error_payload)}\n\n"
                        # Resolve the non-stream fallback before the first SSE byte so
                        # fast-mode rate-limit headers from that hop are on the response.
                        fallback = internal.model_copy(deep=True)
                        fallback.stream = False
                        try:
                            fallback_result = await ctx.router.route(fallback)
                        except Exception:
                            yield error_frame
                            raise
                        from daari.router.anthropic_messages import fold_refusal_for_anthropic

                        fallback_stop = (
                            "refusal" if getattr(fallback_result, "refusal", None) else "end_turn"
                        )
                        fallback_result = fold_refusal_for_anthropic(fallback_result)
                        outcome.note(fallback_result.daari_meta.tier)
                        yield error_frame
                        fallback_meta = fallback_result.daari_meta.model_dump()
                        fallback_meta["warning"] = "stream_failed_fell_back_to_non_stream"
                        from daari.router.anthropic_messages import (
                            client_anthropic_message_id,
                            served_anthropic_l6,
                        )

                        fallback_id = client_anthropic_message_id(
                            fallback_result,
                            fallback,
                            minted=f"msg_{uuid.uuid4().hex[:12]}",
                        )
                        fallback_message: dict[str, Any] = {
                            "id": fallback_id,
                            "type": "message",
                            "role": "assistant",
                            "model": fallback_result.model,
                            "content": [],
                            "stop_reason": None,
                            "stop_sequence": None,
                            "usage": {"input_tokens": 0, "output_tokens": 0},
                        }
                        if served_anthropic_l6(fallback_result) and getattr(
                            fallback_result, "anthropic_has_diagnostics", False
                        ):
                            fallback_message["diagnostics"] = getattr(
                                fallback_result, "anthropic_diagnostics", None
                            )
                        message_start = {
                            "type": "message_start",
                            "message": fallback_message,
                            "daari_meta": fallback_meta,
                        }
                        fallback_geo = fallback_result.daari_meta.usage_inference_geo
                        if fallback_geo:
                            message_start["message"]["usage"]["inference_geo"] = fallback_geo
                        yield f"event: message_start\ndata: {json.dumps(message_start)}\n\n"
                        block_start = {
                            "type": "content_block_start",
                            "index": 0,
                            "content_block": {"type": "text", "text": ""},
                            "daari_meta": fallback_meta,
                        }
                        yield f"event: content_block_start\ndata: {json.dumps(block_start)}\n\n"
                        block_delta = {
                            "type": "content_block_delta",
                            "index": 0,
                            "delta": {"type": "text_delta", "text": fallback_result.content},
                            "daari_meta": fallback_meta,
                        }
                        yield f"event: content_block_delta\ndata: {json.dumps(block_delta)}\n\n"
                        yield f"event: content_block_stop\ndata: {json.dumps({'type': 'content_block_stop', 'index': 0, 'daari_meta': fallback_meta})}\n\n"
                        yield f"event: message_delta\ndata: {json.dumps({'type': 'message_delta', 'delta': {'stop_reason': fallback_stop, 'stop_sequence': None}, 'usage': {'output_tokens': 0, 'cost': 0.0}, 'daari_meta': fallback_meta})}\n\n"
                        yield f"event: message_stop\ndata: {json.dumps({'type': 'message_stop', 'daari_meta': fallback_meta})}\n\n"

                def _stream_headers() -> dict[str, str]:
                    headers = outcome.headers()
                    headers.update(
                        fast_rate_headers_for_client(ctx, tier=outcome.tier)
                    )
                    return headers

                return DeferredHeadersStreamingResponse(
                    event_stream(),
                    media_type="text/event-stream",
                    headers={"X-Request-ID": request_id},
                    late_headers=_stream_headers,
                )

            try:
                result = await await_unless_disconnected(
                    request,
                    ctx.router.route(internal),
                    metrics=ctx.metrics,
                    phase="anthropic",
                    model=body.model,
                )
            except ClientDisconnected:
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
                note_zdr_retention_conflict(ctx.metrics, exc)
                raise HTTPException(status_code=400, detail=safe_detail(exc)) from exc
            except LegacyComputerToolRejected as exc:
                raise HTTPException(status_code=400, detail=safe_detail(exc)) from exc
            except AdvisorModelRejected as exc:
                raise HTTPException(status_code=400, detail=safe_detail(exc)) from exc
            except UnsupportedCapability as exc:
                raise HTTPException(status_code=422, detail=safe_detail(exc)) from exc
            except CloudEgressBlocked as exc:
                from daari.gateway.model_access import cloud_egress_blocked_response

                return cloud_egress_blocked_response(exc)
            except EgressUrlBlocked as exc:
                raise HTTPException(status_code=403, detail=safe_detail(exc)) from exc
            except BackendUnavailable as exc:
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
                return request_deadline_response(exc)
            except Exception as exc:
                linked = linked_billing_refusal_response(exc)
                if linked is not None:
                    ctx.metrics.record_error(status=linked.status_code)
                    return linked
                overloaded = overload_json_response(exc, anthropic=True)
                if overloaded is not None:
                    ctx.metrics.record_error(status=overloaded.status_code)
                    return overloaded
                ctx.metrics.record_error(status=503)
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
                        phase="messages_mcp",
                        model=body.model,
                    )
                except ClientDisconnected:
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
                    return request_deadline_response(exc)
                except Exception as exc:
                    overloaded = overload_json_response(exc, anthropic=True)
                    if overloaded is not None:
                        ctx.metrics.record_error(status=overloaded.status_code)
                        return overloaded
                    ctx.metrics.record_error(status=503)
                    raise HTTPException(
                        status_code=503, detail=routing_failure_detail(exc)
                    ) from exc

            if internal.provider and result.daari_meta.provider_prefs is None:
                result.daari_meta.provider_prefs = as_openrouter_payload(internal.provider)
            if getattr(request.state, "request_quota_soft", False):
                result.daari_meta.warning = "request_quota_warning"
            elif getattr(request.state, "budget_soft", False):
                result.daari_meta.warning = "budget_warning"
            elif getattr(request.state, "rate_limit_soft", False):
                result.daari_meta.warning = "rate_limit_warning"
            # Message-threads are Anthropic-server-side only (#2093).
            served_anthropic_l6 = (
                result.daari_meta.tier == "L6"
                and result.daari_meta.executor == "frontier"
            )
            if not served_anthropic_l6:
                if thread and thread.get("type") == "create":
                    warn = "anthropic_message_thread_create_ignored"
                    existing = result.daari_meta.warning
                    result.daari_meta.warning = (
                        f"{existing}; {warn}" if existing else warn
                    )
                elif meta.anthropic_thread_soft_ignored:
                    warn = "anthropic_message_thread_continue_ignored"
                    existing = result.daari_meta.warning
                    result.daari_meta.warning = (
                        f"{existing}; {warn}" if existing else warn
                    )
            usage: dict[str, Any] = {
                "input_tokens": int(result.daari_meta.input_tokens or 0),
                "output_tokens": int(result.daari_meta.output_tokens or 0),
            }
            reported_speed = getattr(result.daari_meta, "usage_speed", None)
            if isinstance(reported_speed, str) and reported_speed.strip():
                usage["speed"] = reported_speed.strip().lower()
            reported_geo = getattr(result.daari_meta, "usage_inference_geo", None)
            if isinstance(reported_geo, str) and reported_geo:
                usage["inference_geo"] = reported_geo
            iterations = getattr(result, "anthropic_usage_iterations", None)
            if served_anthropic_l6 and isinstance(iterations, list):
                usage["iterations"] = iterations
            from daari.gateway.cost_headers import stream_cached_tokens

            cached = stream_cached_tokens(
                tier=result.daari_meta.tier,
                prompt_tokens=int(usage["input_tokens"]),
                cached_from_meta=result.daari_meta.cached_tokens,
            )
            if cached:
                usage["cache_read_input_tokens"] = cached
            from daari.router.anthropic_messages import (
                client_anthropic_message_id,
                served_anthropic_l6 as _served_anthropic_l6,
            )

            message_id = client_anthropic_message_id(
                result, internal, minted=f"msg_{uuid.uuid4().hex[:12]}"
            )
            from daari.router.openai_encrypted_reasoning import (
                anthropic_content_with_encrypted_reasoning,
            )

            # Pack OpenAI encrypted reasoning as redacted_thinking for replay (#2214);
            # local-tier thinking becomes a plain thinking block (#2299).
            # Anthropic L6 keeps the provider's signed thinking in written order (#2749).
            from daari.router.anthropic_messages import fold_refusal_for_anthropic

            result = fold_refusal_for_anthropic(result)
            provider_blocks = getattr(result, "anthropic_content", None)
            if (
                served_anthropic_l6
                and isinstance(provider_blocks, list)
                and provider_blocks
            ):
                content_blocks = [dict(block) for block in provider_blocks if isinstance(block, dict)]
            else:
                content_blocks = anthropic_content_with_encrypted_reasoning(
                    result.content or "",
                    reasoning_encrypted=getattr(result, "reasoning_encrypted", None),
                    reasoning_content=getattr(result, "reasoning_content", None),
                )
            if result.tool_calls and not any(
                isinstance(block, dict) and block.get("type") == "tool_use"
                for block in content_blocks
            ):
                for call in result.tool_calls:
                    if not isinstance(call, dict):
                        continue
                    function = call.get("function") if isinstance(call.get("function"), dict) else {}
                    arguments = function.get("arguments") or {}
                    if isinstance(arguments, str):
                        try:
                            arguments = json.loads(arguments or "{}")
                        except json.JSONDecodeError:
                            arguments = {}
                    content_blocks.append(
                        {
                            "type": "tool_use",
                            "id": call.get("id") or "toolu_unknown",
                            "name": function.get("name") or "",
                            "input": arguments if isinstance(arguments, dict) else {},
                        }
                    )
            from daari.router.anthropic_messages import finish_reason_to_anthropic_stop

            stop_details = getattr(result, "stop_details", None)
            incomplete_content = getattr(result, "incomplete_content", None)
            payload = AnthropicMessageResponse(
                id=message_id,
                model=result.model,
                content=content_blocks,  # type: ignore[arg-type]
                stop_reason=finish_reason_to_anthropic_stop(result.finish_reason),
                stop_details=stop_details if isinstance(stop_details, dict) else None,
                incomplete_content=(
                    incomplete_content if isinstance(incomplete_content, list) else None
                ),
                context_management=(
                    getattr(result, "anthropic_context_management", None)
                    if served_anthropic_l6
                    else None
                ),
                usage=usage,
                daari_meta=result.daari_meta.model_dump(exclude_none=True),
            ).model_dump(exclude_none=True)
            if _served_anthropic_l6(result) and getattr(
                result, "anthropic_has_diagnostics", False
            ):
                payload["diagnostics"] = getattr(result, "anthropic_diagnostics", None)
            if served_anthropic_l6 and thread and thread.get("type") in {
                "create",
                "continue",
            }:
                note_anthropic_thread_create(message_id)
                note_anthropic_thread_create("*")
                kind = str(thread.get("type") or "create")
                if kind in {"create", "continue"}:
                    ctx.metrics.record_anthropic_message_thread(kind)
            prompt_chars = sum(len(message.content or "") for message in internal.messages)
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

        @router.post("/v1/messages/count_tokens")
        async def count_tokens(body: AnthropicRequest) -> dict[str, int]:
            """Claude-family clients call this for context budgeting (#166).

            Count locally: this is an ingress helper, not an L6 round-trip.
            """
            chars = 0
            media = 0
            if body.system:
                chars += len(content_to_text(body.system) or "")
                media += count_media_blocks(body.system)
            for message in body.messages:
                if isinstance(message.content, str):
                    chars += len(message.content)
                else:
                    chars += len(content_to_text(message.content) or "")
                    media += count_media_blocks(message.content)
            if body.tools:
                chars += len(json.dumps(body.tools))
            return {"input_tokens": max(1, estimate_tokens(chars)) + media}

        @router.post("/v1/messages/moderations", response_model=None)
        async def messages_moderations(body: dict[str, Any], request: Request) -> Any:
            """Anthropic-native moderations ingress — same L6 slot as OpenAI (#1100).

            Accepts OpenAI-shaped ``input`` or Anthropic ``messages`` (text
            extracted). Frontier off / no key → 501 via handle_moderations.
            """
            from daari.gateway.moderations import ModerationsRequest, handle_moderations

            raw_input = body.get("input")
            if raw_input is None and isinstance(body.get("messages"), list):
                parts: list[str] = []
                for message in body["messages"]:
                    if not isinstance(message, dict):
                        continue
                    text = content_to_text(message.get("content"))
                    if text:
                        parts.append(text)
                raw_input = "\n".join(parts) if parts else ""
            if raw_input is None:
                raw_input = ""
            parsed = ModerationsRequest(
                input=raw_input,
                model=body.get("model"),
            )
            return await handle_moderations(request, parsed)

        @router.get("/v1/messages/health")
        async def health() -> dict[str, str]:
            return {"status": "ok", "adapter": "anthropic", "time": str(int(time.time()))}

        return router
