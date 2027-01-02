"""OpenAI-compatible local executor (vLLM, llama.cpp server, LM Studio) — #275.

Duck-types OllamaExecutor: same execute/stream contract, and stream events
are converted to Ollama's shape so the router tier loops work unchanged.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from typing import Any, AsyncIterator

import httpx

from daari.gateway.internal import DaariMeta, InternalRequest, InternalResponse
from daari.router.retry import RetryPolicy, run_upstream


class OpenAICompatRequestError(RuntimeError):
    """HTTP error from an OpenAI-compat local server with the body preserved."""

    def __init__(self, status_code: int, url: str, body: str):
        self.status_code = status_code
        self.url = url
        self.body = body[:2000]
        super().__init__(f"openai-compat returned {status_code} for {url}: {self.body}")


@dataclass
class OpenAICompatExecutor:
    base_url: str
    default_model: str
    tier: str = "L3"
    timeout: float = 120.0
    retry: RetryPolicy | None = None
    metrics: Any = None
    pool_limits: Any = None
    _http: httpx.AsyncClient | None = field(default=None, init=False, repr=False)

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
        messages: list[dict[str, Any]] = []
        for m in request.messages:
            data = m.model_dump(
                exclude_none=True,
                exclude={"images", "audio", "tool_name", "anthropic_system_extras"},
            )
            tool_calls = data.get("tool_calls")
            if m.images:
                parts: list[dict[str, Any]] = []
                if data.get("content"):
                    parts.append({"type": "text", "text": data["content"]})
                for image in m.images:
                    url = image.as_data_url()
                    if url:
                        parts.append({"type": "image_url", "image_url": {"url": url}})
                if parts:
                    data["content"] = parts
            if tool_calls:
                for call in tool_calls:
                    function = call.get("function") if isinstance(call, dict) else None
                    if isinstance(function, dict) and not isinstance(
                        function.get("arguments"), str
                    ):
                        function["arguments"] = json.dumps(function.get("arguments") or {})
            elif not data.get("content"):
                continue
            messages.append(data)
        payload: dict[str, Any] = {"model": model, "messages": messages, "stream": stream}
        if stream:
            # vLLM / llama.cpp / LM Studio only send token counts on a stream
            # when asked; without this the ledger falls back to chars/4 (#320).
            payload["stream_options"] = {"include_usage": True}
        from daari.gateway.sampling import filter_tools_by_allowed

        tools = filter_tools_by_allowed(request.tools, request.sampling.tool_choice)
        if tools:
            payload["tools"] = tools
        if request.temperature is not None:
            payload["temperature"] = request.temperature
        payload.update(request.sampling.openai_payload(degrade_allowed_tools=True))
        return payload

    def _meta(self, model: str, latency_ms: int) -> DaariMeta:
        return DaariMeta(
            tier=self.tier,
            cache_hit=False,
            executor="openai",
            provider_id=f"openai:{self.tier.lower()}",
            latency_ms=latency_ms,
            model=model,
        )

    async def execute(self, request: InternalRequest) -> InternalResponse:
        model = request.model or self.default_model
        started = time.perf_counter()
        payload = self._payload(request, model, stream=False)
        from daari.router.deadline import nonstream_timeout

        timeout = nonstream_timeout(self.timeout, self.tier)

        async def attempt() -> dict[str, Any]:
            from daari.observability.otel import inject_trace_headers

            response = await self._client().post(
                "/v1/chat/completions",
                json=payload,
                headers=inject_trace_headers(),
                timeout=timeout,
            )
            if response.status_code >= 400:
                raise OpenAICompatRequestError(
                    response.status_code, str(response.request.url), response.text
                )
            return response.json()

        data = await run_upstream(
            attempt,
            upstream=f"openai:{self.tier}",
            policy=self.retry,
            timeout=timeout,
            metrics=self.metrics,
        )
        choice = (data.get("choices") or [{}])[0]
        message = choice.get("message") or {}
        content = message.get("content") or ""
        tool_calls = message.get("tool_calls") or None
        raw_reasoning = message.get("reasoning_content")
        reasoning_content = (
            raw_reasoning.strip()
            if isinstance(raw_reasoning, str) and raw_reasoning.strip()
            else None
        )
        from daari.gateway.openai import normalize_chat_annotations

        from daari.router.stream_terminal import refusal_text

        annotations = normalize_chat_annotations(message.get("annotations"))
        latency_ms = int((time.perf_counter() - started) * 1000)
        from daari.observability.tokens import openai_cached_tokens

        meta = self._meta(model, latency_ms)
        meta.cached_tokens = openai_cached_tokens(data)
        return InternalResponse(
            content=content,
            model=model,
            finish_reason="tool_calls" if tool_calls else (choice.get("finish_reason") or "stop"),
            tool_calls=tool_calls,
            reasoning_content=reasoning_content,
            refusal=refusal_text(message.get("refusal")),
            daari_meta=meta,
            annotations=annotations if annotations else None,
        )

    async def stream(self, request: InternalRequest) -> AsyncIterator[dict]:
        """Yield Ollama-style events converted from OpenAI SSE chunks."""
        model = request.model or self.default_model
        payload = self._payload(request, model, stream=True)
        from daari.observability.otel import inject_trace_headers
        from daari.router.deadline import (
            aiter_with_ttft_deadline,
            deadline_bounded_stream,
            guard_upstream,
        )
        from daari.router.stream_terminal import StreamTerminalError, is_abort_finish_reason

        guard_upstream(self.tier)
        had_output = False
        last_finish: str | None = None
        async with deadline_bounded_stream(
            self._client(),
            "POST",
            "/v1/chat/completions",
            json=payload,
            headers=inject_trace_headers(),
            timeout=self.timeout,
        ) as response:
            if response.status_code >= 400:
                body = (await response.aread()).decode("utf-8", errors="replace")
                raise OpenAICompatRequestError(
                    response.status_code, str(response.request.url), body
                )
            async for line in aiter_with_ttft_deadline(response.aiter_lines()):
                if not line.startswith("data:"):
                    continue
                data = line[len("data:") :].strip()
                if data == "[DONE]":
                    if is_abort_finish_reason(last_finish):
                        raise StreamTerminalError(
                            "abort", detail="upstream finish_reason=abort"
                        )
                    if had_output and not (last_finish or "").strip():
                        raise StreamTerminalError(
                            "missing_finish_reason",
                            detail="stream ended without terminal finish_reason",
                        )
                    done_event: dict[str, Any] = {
                        "message": {"role": "assistant", "content": ""},
                        "done": True,
                    }
                    if last_finish:
                        done_event["finish_reason"] = last_finish
                    yield done_event
                    return
                try:
                    chunk = json.loads(data)
                except json.JSONDecodeError:
                    continue
                choice = (chunk.get("choices") or [{}])[0]
                delta = choice.get("delta") or {}
                message: dict[str, Any] = {
                    "role": "assistant",
                    "content": delta.get("content") or "",
                }
                if delta.get("tool_calls"):
                    message["tool_calls"] = delta["tool_calls"]
                refusal = delta.get("refusal")
                if isinstance(refusal, str) and refusal:
                    message["refusal"] = refusal
                # Map OpenAI-compat reasoning deltas onto Ollama's thinking field
                # so the tier loop can emit delta.reasoning_content (#2299).
                raw_reasoning = delta.get("reasoning_content")
                if isinstance(raw_reasoning, str) and raw_reasoning:
                    message["thinking"] = raw_reasoning
                raw_finish = choice.get("finish_reason")
                if isinstance(raw_finish, str) and raw_finish.strip():
                    last_finish = raw_finish.strip()
                if (
                    message.get("content")
                    or message.get("tool_calls")
                    or message.get("thinking")
                    or message.get("refusal")
                ):
                    had_output = True
                event: dict[str, Any] = {"message": message, "done": False}
                if last_finish and raw_finish:
                    event["finish_reason"] = last_finish
                # Whether the backend sends one usage-only chunk before
                # [DONE] or running totals on every chunk, each report is
                # passed through as-is; the router keeps the last one.
                usage = chunk.get("usage")
                if isinstance(usage, dict):
                    event["prompt_eval_count"] = int(usage.get("prompt_tokens") or 0)
                    event["eval_count"] = int(usage.get("completion_tokens") or 0)
                    details = usage.get("prompt_tokens_details")
                    if isinstance(details, dict) and details.get("cached_tokens") is not None:
                        event["prompt_eval_cached_count"] = int(details.get("cached_tokens") or 0)
                if is_abort_finish_reason(raw_finish if isinstance(raw_finish, str) else None):
                    yield event
                    raise StreamTerminalError(
                        "abort", detail="upstream finish_reason=abort"
                    )
                yield event
        if had_output:
            raise StreamTerminalError(
                "missing_finish_reason",
                detail="stream ended without terminal finish_reason",
            )
        yield {"message": {"role": "assistant", "content": ""}, "done": True}
