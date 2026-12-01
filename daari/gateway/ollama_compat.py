"""Ollama-compatible facade (issue #81, #343).

Any client that speaks the native Ollama API — JetBrains AI Assistant,
ChatGPT Desktop, Zed, Continue, etc. — can point at daari as if it were an
Ollama server and get the full router (caching, tiering, escalation) underneath.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any, AsyncIterator

from fastapi import APIRouter, Header, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict

from daari.gateway.client_errors import (
    backend_unavailable_message,
    overload_json_response,
    request_deadline_response,
    routing_failure_detail,
    safe_detail,
)
from daari.gateway.base import GatewayAdapter
from daari.gateway.content import content_to_text, extract_images
from daari.gateway.embeddings_api import (
    compute_embeddings,
    embedding_texts,
    resolve_embedding_model,
)
from daari.gateway.internal import ContentImage, InternalRequest, Message, RequestMeta
from daari.gateway.sampling import SamplingParams
from daari.gateway.disconnect import (
    ClientDisconnected,
    await_unless_disconnected,
    note_request_cancelled,
)
from daari.gateway.streaming import NDJSON_KEEPALIVE_FRAME, stream_with_keepalive
from daari.router.capabilities import UnsupportedCapability
from daari.router.local_pool import BackendUnavailable, CloudEgressBlocked
from daari.router.router import AppContext

DEFAULT_CLIENT_ID = "ollama-compat"


class OllamaChatMessage(BaseModel):
    model_config = ConfigDict(extra="ignore")

    role: str
    content: str | list[dict[str, Any]] | None = None
    images: list[str] | None = None
    # Assistant replay and tool results (#2405). Declared so extra="ignore"
    # does not drop the tool loop. Arguments stay untyped so object-valued
    # Ollama arguments are not coerced into a string.
    tool_calls: list[Any] | None = None
    tool_name: str | None = None
    tool_call_id: str | None = None


class OllamaChatRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    model: str
    messages: list[OllamaChatMessage]
    # Native Ollama defaults to streaming NDJSON.
    stream: bool = True
    options: dict[str, Any] | None = None
    # Top-level Ollama knobs (#1011 / #1031). Permissive so odd shapes stay 200s.
    think: Any | None = None
    format: Any | None = None
    keep_alive: Any | None = None
    logprobs: Any | None = None
    top_logprobs: Any | None = None
    # Ollama 0.34 (#1066).
    tool_search: Any | None = None
    response_compaction: Any | None = None
    # Ollama 0.40.17 tool loop (#2405). ``list[Any]`` keeps JSON Schema
    # keywords daari does not model ($schema, additionalProperties, pattern,
    # minLength, default, …) verbatim instead of dropping them.
    tools: list[Any] | None = None
    # Same governance object as /v1/chat/completions (allowed_tools / none).
    tool_choice: Any | None = None


class OllamaGenerateRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    model: str = "daari"
    prompt: str = ""
    system: str | None = None
    images: list[str] | None = None
    stream: bool = True
    options: dict[str, Any] | None = None
    format: Any | None = None
    think: Any | None = None
    keep_alive: Any | None = None
    logprobs: Any | None = None
    top_logprobs: Any | None = None
    # Ollama 0.34 (#1066).
    tool_search: Any | None = None
    response_compaction: Any | None = None


class OllamaEmbedRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    model: str = "daari"
    input: str | list[str] = ""


class OllamaEmbeddingsRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    model: str = "daari"
    prompt: str = ""


def _now_iso() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _model_entry(name: str, *, capabilities: list[str] | None = None) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "name": name,
        "model": name,
        "modified_at": _now_iso(),
        "size": 0,
        "digest": "daari-virtual",
        "details": {
            "format": "daari",
            "family": "daari",
            "parameter_size": "routed",
            "quantization_level": "none",
        },
    }
    if capabilities is not None:
        entry["capabilities"] = list(capabilities)
    from daari.pricing import is_ollama_cloud_model

    if is_ollama_cloud_model(name):
        entry["details"]["family"] = "ollama-cloud"
        caps = list(entry.get("capabilities") or [])
        if "remote" not in caps:
            caps.append("remote")
        entry["capabilities"] = caps
    return entry


def ollama_wire_tool_calls(tool_calls: list[Any] | None) -> list[dict[str, Any]] | None:
    """Map internal / OpenAI tool calls onto Ollama's wire shape (#2405).

    Arguments are a JSON object, not a string. ``index`` is always present
    (Ollama's ToolCallFunction encodes it without omitempty).
    """
    if not tool_calls:
        return None
    wired: list[dict[str, Any]] = []
    for index, call in enumerate(tool_calls):
        if not isinstance(call, dict):
            continue
        function = call.get("function") if isinstance(call.get("function"), dict) else {}
        name = function.get("name") or call.get("name") or ""
        arguments = function.get("arguments", call.get("arguments"))
        if isinstance(arguments, str):
            try:
                arguments = json.loads(arguments) if arguments.strip() else {}
            except json.JSONDecodeError:
                arguments = {}
        if arguments is None:
            arguments = {}
        if not isinstance(arguments, dict):
            arguments = {"value": arguments}
        raw_index = function.get("index", call.get("index"))
        fn: dict[str, Any] = {
            "name": name if isinstance(name, str) else str(name),
            "arguments": arguments,
            "index": raw_index if isinstance(raw_index, int) else index,
        }
        item: dict[str, Any] = {"type": call.get("type") or "function", "function": fn}
        if call.get("id"):
            item["id"] = call["id"]
        wired.append(item)
    return wired or None


def ollama_done_reason(finish_reason: str | None, *, has_tool_calls: bool = False) -> str:
    """Map an internal finish_reason onto Ollama ``done_reason``.

    A tool stop is ``stop``: Ollama 0.40.17 reports that reason and carries
    the calls on ``message.tool_calls``. Truncation stays ``length``.
    """
    token = (finish_reason or "").strip().lower()
    if has_tool_calls or token in {"tool_calls", "tool_use"}:
        return "stop"
    if token in {"length", "max_tokens"}:
        return "length"
    if token in {"unload", "load"}:
        return token
    return "stop"


def _merge_openai_tool_deltas(deltas: list[Any]) -> list[dict[str, Any]]:
    """Reassemble streamed OpenAI ``delta.tool_calls`` into complete calls."""
    order: list[int] = []
    slots: dict[int, dict[str, Any]] = {}
    for delta in deltas:
        if not isinstance(delta, dict):
            continue
        try:
            index = int(delta.get("index") or 0)
        except (TypeError, ValueError):
            index = 0
        slot = slots.get(index)
        if slot is None:
            slot = {"id": None, "type": "function", "function": {"name": "", "arguments": ""}}
            slots[index] = slot
            order.append(index)
        if delta.get("id"):
            slot["id"] = delta["id"]
        if delta.get("type"):
            slot["type"] = delta["type"]
        function = delta.get("function")
        if not isinstance(function, dict):
            continue
        name = function.get("name")
        if isinstance(name, str) and name:
            slot["function"]["name"] += name
        arguments = function.get("arguments")
        if isinstance(arguments, str):
            slot["function"]["arguments"] += arguments
        elif isinstance(arguments, dict):
            slot["function"]["arguments"] += json.dumps(arguments)
    merged: list[dict[str, Any]] = []
    for index in order:
        slot = slots[index]
        item: dict[str, Any] = {
            "type": slot["type"] or "function",
            "function": {
                "name": slot["function"]["name"],
                "arguments": slot["function"]["arguments"],
                "index": index,
            },
        }
        if slot["id"]:
            item["id"] = slot["id"]
        merged.append(item)
    return merged


def _text_field(value: str | None) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _messages_from_ollama(messages: list[OllamaChatMessage]) -> list[Message]:
    """Map Ollama chat messages onto the router's internal tool contract."""
    internal: list[Message] = []
    for message in messages:
        if message.role == "tool" and isinstance(message.content, str):
            text: str | None = message.content
        else:
            text = content_to_text(message.content)
            if message.role == "tool" and text is None:
                text = ""
        calls = list(message.tool_calls) if message.tool_calls else None
        images = extract_images(message.content) + [
            ContentImage(data=item) for item in (message.images or []) if item
        ]
        internal.append(
            Message(
                role=message.role,
                content=text,
                tool_calls=calls,
                tool_call_id=_text_field(message.tool_call_id),
                tool_name=_text_field(message.tool_name),
                images=images,
            )
        )
    return internal


def _verbatim_tools(tools: list[Any] | None) -> list[Any] | None:
    """Keep client tool objects, including unmodeled JSON Schema keywords."""
    if not tools:
        return None
    kept = [tool for tool in tools if isinstance(tool, dict)]
    return kept or None


def _govern_ollama_tools(
    messages: list[Message],
    tools: list[Any] | None,
    *,
    tools_mode: str | None,
    tool_choice: Any,
) -> tuple[list[Message], list[Any] | None]:
    """Apply the same tool switches as ``/v1/chat/completions``.

    Ollama clients that send ``tools`` are agent loops (``ollama launch claude``,
    OpenCode), so the default is passthrough. ``X-Daari-Tools: strip`` and
    ``tool_choice: none`` match the OpenAI facade. ``allowed_tools`` is applied
    later by the executor, on the same ``SamplingParams.tool_choice``.
    """
    mode = (tools_mode or "").strip().lower()
    if mode == "strip":
        from daari.gateway.content import sanitize_messages_for_ollama
        from daari.gateway.openai import NO_TOOLS_HINT

        tools = None
        already = any(
            message.role == "system" and NO_TOOLS_HINT in (message.content or "")
            for message in messages
        )
        if not already:
            messages = [Message(role="system", content=NO_TOOLS_HINT), *messages]
        messages = sanitize_messages_for_ollama(messages)
    if tool_choice == "none":
        tools = None
    return messages, tools


def _chat_line(
    model: str,
    content: str,
    *,
    done: bool,
    done_reason: str | None = None,
    usage: tuple[int, int] | None = None,
    tool_calls: list[Any] | None = None,
) -> str:
    message: dict[str, Any] = {"role": "assistant", "content": content}
    wired = ollama_wire_tool_calls(tool_calls)
    if wired:
        message["tool_calls"] = wired
    payload: dict[str, Any] = {
        "model": model,
        "created_at": _now_iso(),
        "message": message,
        "done": done,
    }
    if done:
        prompt_tokens, completion_tokens = usage if usage is not None else (0, 0)
        payload["done_reason"] = done_reason or ollama_done_reason(None, has_tool_calls=bool(wired))
        payload.update(
            {
                "total_duration": 0,
                "load_duration": 0,
                "prompt_eval_count": prompt_tokens,
                "eval_count": completion_tokens,
            }
        )
    return json.dumps(payload) + "\n"


def _generate_line(
    model: str,
    content: str,
    *,
    done: bool,
    done_reason: str | None = None,
    usage: tuple[int, int] | None = None,
    tool_calls: list[Any] | None = None,
) -> str:
    del tool_calls
    payload: dict[str, Any] = {
        "model": model,
        "created_at": _now_iso(),
        "response": content,
        "done": done,
    }
    if done:
        prompt_tokens, completion_tokens = usage if usage is not None else (0, 0)
        payload["done_reason"] = done_reason or "stop"
        payload.update(
            {
                "total_duration": 0,
                "load_duration": 0,
                "prompt_eval_count": prompt_tokens,
                "eval_count": completion_tokens,
            }
        )
    return json.dumps(payload) + "\n"


def _extract_stream_parts(
    sse_chunk: str,
) -> tuple[list[str], list[Any], str | None, bool, tuple[int, int] | None]:
    """Pull content, tool-call deltas, finish_reason, [DONE], and usage from SSE."""
    deltas: list[str] = []
    tool_deltas: list[Any] = []
    finish_reason: str | None = None
    done = False
    usage: tuple[int, int] | None = None
    for line in sse_chunk.splitlines():
        line = line.strip()
        if not line.startswith("data:"):
            continue
        data = line[len("data:") :].strip()
        if data == "[DONE]":
            done = True
            continue
        try:
            parsed = json.loads(data)
        except json.JSONDecodeError:
            continue
        for choice in parsed.get("choices", []):
            if not isinstance(choice, dict):
                continue
            delta = choice.get("delta") or {}
            if isinstance(delta, dict):
                content = delta.get("content")
                if isinstance(content, str) and content:
                    deltas.append(content)
                calls = delta.get("tool_calls")
                if isinstance(calls, list):
                    tool_deltas.extend(calls)
            reason = choice.get("finish_reason")
            if isinstance(reason, str) and reason:
                finish_reason = reason
        reported = parsed.get("usage")
        if isinstance(reported, dict):
            usage = (
                int(reported.get("prompt_tokens") or 0),
                int(reported.get("completion_tokens") or 0),
            )
    return deltas, tool_deltas, finish_reason, done, usage


def _temperature_from_options(options: dict[str, Any] | None) -> float | None:
    if options and isinstance(options.get("temperature"), (int, float)):
        return float(options["temperature"])
    return None


def _resolve_model(client_model: str, ctx: AppContext) -> str:
    return client_model if client_model != "daari" else ctx.settings.models.l3


def _enforce_ollama_model(request: Request, ctx: AppContext, meta: RequestMeta, *models: str):
    """Bind virtual-key allowlists and 403/410 if any candidate model is blocked."""
    from daari.gateway.model_access import reject_disallowed_model, reject_retired_model
    from daari.server.auth import apply_auth_claims_to_meta

    apply_auth_claims_to_meta(
        meta,
        getattr(request.state, "auth_claims", None),
        model_groups=getattr(ctx.settings, "model_groups", None),
    )
    seen: set[str] = set()
    for model in models:
        name = (model or "").strip()
        if not name or name in seen:
            continue
        seen.add(name)
        denied = reject_disallowed_model(request, name, ctx.settings, meta)
        if denied is not None:
            return denied
        retired = reject_retired_model(request, name, ctx.settings)
        if retired is not None:
            return retired
    return None


class OllamaCompatGatewayAdapter(GatewayAdapter):
    id = "ollama-compat"

    def router(self) -> APIRouter:
        router = APIRouter()

        @router.get("/api/version")
        async def version() -> dict[str, str]:
            # Recent-enough version string so clients don't demand upgrades.
            return {"version": "0.5.0", "daari": "ollama-compat-facade"}

        @router.get("/api/tags")
        async def tags(request: Request) -> dict[str, Any]:
            from daari.gateway.decisions import local_decisions_models
            from daari.router.capabilities import ollama_facade_capabilities_for_name

            ctx: AppContext = request.app.state.ctx
            names = [
                "daari",
                ctx.settings.models.l3,
                ctx.settings.models.l4,
                ctx.settings.models.l5,
            ]
            systemone = getattr(ctx.settings, "systemone", None)
            if bool(getattr(systemone, "enabled", True)):
                names.extend(sorted(local_decisions_models(ctx.settings)))
            unique: list[str] = []
            for name in names:
                if name and name not in unique:
                    unique.append(name)
            return {
                "models": [
                    _model_entry(
                        name,
                        capabilities=ollama_facade_capabilities_for_name(name, ctx.settings),
                    )
                    for name in unique
                ]
            }

        @router.post("/api/show")
        async def show(request: Request, body: dict[str, Any]) -> dict[str, Any]:
            from daari.gateway.sampling import ollama_thinking_controls
            from daari.router.capabilities import (
                ollama_facade_capabilities_for_name,
                ollama_facade_limits_for_name,
            )

            ctx: AppContext = request.app.state.ctx
            name = str(body.get("model") or body.get("name") or "daari")
            caps = ollama_facade_capabilities_for_name(name, ctx.settings)
            entry = _model_entry(name, capabilities=caps)
            limits = ollama_facade_limits_for_name(name, ctx.settings)
            model_info: dict[str, Any] = {"general.architecture": "daari-router"}
            param_lines: list[str] = []
            details = dict(entry["details"])
            # Ollama ≥0.40.14 clients read any model_info key ending in
            # `.context_length` (cmd/launch modelInfoContextLength). Architecture
            # is `daari-router`, so `daari-router.context_length` is the
            # conventional `<arch>.context_length` shape (#2104).
            ctx_len = limits.get("context_length")
            if ctx_len is not None and int(ctx_len) > 0:
                model_info["daari-router.context_length"] = int(ctx_len)
                details["context_length"] = int(ctx_len)
                param_lines.append(f"num_ctx                        {int(ctx_len)}")
            # Max output: catalog-known only. Exposed as model_info
            # `daari-router.max_output_tokens` (forward-compatible with Ollama's
            # TODO to read output caps from model info) plus top-level
            # `max_output_tokens` matching ModelRecommendation JSON, and
            # `num_predict` in parameters (Modelfile PARAMETER shape).
            max_out = limits.get("max_output_tokens")
            if max_out is not None and int(max_out) > 0:
                model_info["daari-router.max_output_tokens"] = int(max_out)
                param_lines.append(f"num_predict                    {int(max_out)}")
            payload: dict[str, Any] = {
                "modelfile": f"# daari virtual model: {name}",
                "parameters": "\n".join(param_lines),
                "template": "",
                # Ollama ≥0.40.7 show fields (#1846); empty renderer/parser +
                # template_source "model" match a templateless native model.
                "renderer": "",
                "parser": "",
                "template_source": "model",
                "details": details,
                "model_info": model_info,
                "capabilities": entry.get("capabilities", caps),
            }
            if max_out is not None and int(max_out) > 0:
                payload["max_output_tokens"] = int(max_out)
            # Ollama ≥0.34.3 advertises think levels only on show (#789).
            if "thinking" in caps:
                payload["thinking"] = ollama_thinking_controls()
            return payload

        async def _stream_ndjson(
            ctx: AppContext,
            internal: InternalRequest,
            client_model: str,
            *,
            line_fn,
            request_id: str | None = None,
        ) -> StreamingResponse:
            async def ndjson_stream() -> AsyncIterator[str]:
                # The router emits its usage chunk right before [DONE]; the
                # last report wins so the final NDJSON line carries the
                # provider's real counts (#320).
                usage: tuple[int, int] | None = None
                tool_deltas: list[Any] = []
                finish_reason: str | None = None
                try:
                    async for sse_chunk in stream_with_keepalive(
                        ctx.router.stream_openai_chunks(internal),
                        interval_seconds=ctx.settings.server.sse_keepalive_seconds,
                        idle_timeout_seconds=ctx.settings.server.stream_idle_timeout_seconds,
                        frame=NDJSON_KEEPALIVE_FRAME,
                        on_cancel=lambda: note_request_cancelled(
                            ctx.metrics, "stream", model=client_model
                        ),
                    ):
                        if sse_chunk == NDJSON_KEEPALIVE_FRAME:
                            yield sse_chunk
                            continue
                        deltas, new_tools, finish, done, reported = _extract_stream_parts(sse_chunk)
                        if reported is not None:
                            usage = reported
                        if finish:
                            finish_reason = finish
                        tool_deltas.extend(new_tools)
                        for delta in deltas:
                            yield line_fn(client_model, delta, done=False)
                        if done:
                            wired = ollama_wire_tool_calls(_merge_openai_tool_deltas(tool_deltas))
                            yield line_fn(
                                client_model,
                                "",
                                done=True,
                                done_reason=ollama_done_reason(
                                    finish_reason, has_tool_calls=bool(wired)
                                ),
                                usage=usage,
                                tool_calls=wired,
                            )
                except Exception as exc:
                    yield json.dumps({"error": safe_detail(exc), "done": True}) + "\n"

            headers = {"X-Request-ID": request_id} if request_id else None
            return StreamingResponse(
                ndjson_stream(), media_type="application/x-ndjson", headers=headers
            )

        async def _route_non_stream(
            ctx: AppContext, internal: InternalRequest, request: Request
        ) -> Any:
            try:
                return await await_unless_disconnected(
                    request,
                    ctx.router.route(internal),
                    metrics=ctx.metrics,
                    phase="chat",
                    model=internal.model,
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
            except UnsupportedCapability as exc:
                raise HTTPException(status_code=422, detail=safe_detail(exc)) from exc
            except CloudEgressBlocked as exc:
                from daari.gateway.model_access import cloud_egress_blocked_response

                return cloud_egress_blocked_response(exc)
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
            except Exception as exc:
                from daari.router.deadline import RequestDeadlineExceeded

                if isinstance(exc, RequestDeadlineExceeded):
                    return request_deadline_response(exc)
                ctx.metrics.record_error(status=503)
                overloaded = overload_json_response(exc)
                if overloaded is not None:
                    return overloaded
                raise HTTPException(status_code=503, detail=routing_failure_detail(exc)) from exc

        @router.post("/api/chat", response_model=None)
        async def chat(
            body: OllamaChatRequest,
            request: Request,
            x_daari_client_id: str | None = Header(default=None, alias="X-Daari-Client-Id"),
            x_daari_deadline_ms: str | None = Header(default=None, alias="X-Daari-Deadline-Ms"),
            x_daari_tools: str | None = Header(default=None, alias="X-Daari-Tools"),
        ) -> Any:
            from daari.router.deadline import (
                RequestDeadlineExceeded,
                bind_request_deadline,
                guard_upstream,
                parse_deadline_ms,
                resolve_deadline_seconds,
            )

            ctx: AppContext = request.app.state.ctx
            client_model = body.model or "daari"
            deadline_ms = parse_deadline_ms(x_daari_deadline_ms)
            from daari.gateway.request_id import request_id_from_request

            request_id = request_id_from_request(request)
            sampling = SamplingParams.from_ollama_facade(
                body.options,
                think=body.think,
                format=body.format,
                keep_alive=body.keep_alive,
                logprobs=body.logprobs,
                top_logprobs=body.top_logprobs,
                tool_search=body.tool_search,
                response_compaction=body.response_compaction,
                tool_choice=body.tool_choice,
            )
            messages, tools = _govern_ollama_tools(
                _messages_from_ollama(body.messages),
                _verbatim_tools(body.tools),
                tools_mode=x_daari_tools,
                tool_choice=sampling.tool_choice,
            )
            internal = InternalRequest(
                messages=messages,
                model=_resolve_model(client_model, ctx),
                temperature=_temperature_from_options(body.options),
                tools=tools,
                stream=body.stream,
                meta=RequestMeta(
                    client_id=(x_daari_client_id or DEFAULT_CLIENT_ID).strip(),
                    deadline_ms=deadline_ms,
                    request_id=request_id,
                ),
                sampling=sampling,
            )
            denied = _enforce_ollama_model(
                request, ctx, internal.meta, client_model, internal.model
            )
            if denied is not None:
                return denied
            from daari.gateway.mcp_policy import apply_server_tool_subset_to_meta

            apply_server_tool_subset_to_meta(
                internal.meta,
                getattr(request.state, "auth_claims", None),
                ctx.settings,
            )

            if body.stream:
                seconds = resolve_deadline_seconds(
                    deadline_ms,
                    getattr(ctx.settings.upstream, "request_deadline_seconds", None),
                )
                if seconds is not None and seconds <= 0:
                    try:
                        with bind_request_deadline(seconds, metrics=ctx.metrics):
                            guard_upstream("stream")
                    except RequestDeadlineExceeded as exc:
                        return request_deadline_response(exc)
                return await _stream_ndjson(
                    ctx, internal, client_model, line_fn=_chat_line, request_id=request_id
                )

            result = await _route_non_stream(ctx, internal, request)
            if isinstance(result, JSONResponse):
                return result
            wired = ollama_wire_tool_calls(result.tool_calls)
            payload = json.loads(
                _chat_line(
                    client_model,
                    result.content,
                    done=True,
                    done_reason=ollama_done_reason(
                        result.finish_reason, has_tool_calls=bool(wired)
                    ),
                    tool_calls=wired,
                )
            )
            payload["daari_meta"] = result.daari_meta.model_dump(exclude_none=True)
            return JSONResponse(payload, headers={"X-Request-ID": request_id})

        @router.post("/api/generate", response_model=None)
        async def generate(
            body: OllamaGenerateRequest,
            request: Request,
            x_daari_client_id: str | None = Header(default=None, alias="X-Daari-Client-Id"),
            x_daari_deadline_ms: str | None = Header(default=None, alias="X-Daari-Deadline-Ms"),
        ) -> Any:
            from daari.router.deadline import (
                RequestDeadlineExceeded,
                bind_request_deadline,
                guard_upstream,
                parse_deadline_ms,
                resolve_deadline_seconds,
            )

            ctx: AppContext = request.app.state.ctx
            client_model = body.model or "daari"
            deadline_ms = parse_deadline_ms(x_daari_deadline_ms)
            from daari.gateway.request_id import request_id_from_request

            request_id = request_id_from_request(request)
            messages: list[Message] = []
            if body.system:
                messages.append(Message(role="system", content=body.system))
            messages.append(
                Message(
                    role="user",
                    content=body.prompt,
                    images=[
                        ContentImage(data=item) for item in (body.images or []) if item
                    ],
                )
            )
            options = dict(body.options or {})
            if body.format is not None and "format" not in options:
                options["format"] = body.format
            internal = InternalRequest(
                messages=messages,
                model=_resolve_model(client_model, ctx),
                temperature=_temperature_from_options(body.options),
                stream=body.stream,
                meta=RequestMeta(
                    client_id=(x_daari_client_id or DEFAULT_CLIENT_ID).strip(),
                    deadline_ms=deadline_ms,
                    request_id=request_id,
                ),
                sampling=SamplingParams.from_ollama_facade(
                    options,
                    think=body.think,
                    keep_alive=body.keep_alive,
                    logprobs=body.logprobs,
                    top_logprobs=body.top_logprobs,
                    tool_search=body.tool_search,
                    response_compaction=body.response_compaction,
                ),
            )
            denied = _enforce_ollama_model(
                request, ctx, internal.meta, client_model, internal.model
            )
            if denied is not None:
                return denied

            if body.stream:
                seconds = resolve_deadline_seconds(
                    deadline_ms,
                    getattr(ctx.settings.upstream, "request_deadline_seconds", None),
                )
                if seconds is not None and seconds <= 0:
                    try:
                        with bind_request_deadline(seconds, metrics=ctx.metrics):
                            guard_upstream("stream")
                    except RequestDeadlineExceeded as exc:
                        return request_deadline_response(exc)
                return await _stream_ndjson(
                    ctx,
                    internal,
                    client_model,
                    line_fn=_generate_line,
                    request_id=request_id,
                )

            result = await _route_non_stream(ctx, internal, request)
            if isinstance(result, JSONResponse):
                return result
            payload = json.loads(_generate_line(client_model, result.content, done=True))
            payload["daari_meta"] = result.daari_meta.model_dump(exclude_none=True)
            return JSONResponse(payload, headers={"X-Request-ID": request_id})

        @router.post("/api/embed")
        async def embed(body: OllamaEmbedRequest, request: Request) -> Any:
            ctx: AppContext = request.app.state.ctx
            from daari.gateway.internal import RequestMeta

            meta = RequestMeta()
            denied = _enforce_ollama_model(request, ctx, meta, body.model or "daari")
            if denied is not None:
                return denied
            model = resolve_embedding_model(ctx, body.model)
            texts = embedding_texts(body.input)
            try:
                vectors = await await_unless_disconnected(
                    request,
                    compute_embeddings(ctx, texts, model=model, request=request),
                    metrics=ctx.metrics,
                    phase="embed",
                    model=model,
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
            return {"model": model, "embeddings": vectors}

        @router.post("/api/embeddings")
        async def embeddings(body: OllamaEmbeddingsRequest, request: Request) -> Any:
            ctx: AppContext = request.app.state.ctx
            from daari.gateway.internal import RequestMeta

            meta = RequestMeta()
            denied = _enforce_ollama_model(request, ctx, meta, body.model or "daari")
            if denied is not None:
                return denied
            model = resolve_embedding_model(ctx, body.model)
            texts = embedding_texts(body.prompt)
            try:
                vectors = await await_unless_disconnected(
                    request,
                    compute_embeddings(ctx, texts, model=model, request=request),
                    metrics=ctx.metrics,
                    phase="embed",
                    model=model,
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
            return {"embedding": vectors[0] if vectors else []}

        @router.get("/api/ps")
        async def ps() -> dict[str, Any]:
            return {"models": []}

        return router
