"""MCP egress client — daari calls external MCP servers as tools (issue #121).

Minimal JSON-RPC over HTTP (streamable HTTP / simple POST). Configured via
`integrations.mcp_servers` list. Triggered with `@mcp <server> <tool> ...`.

Outbound calls reuse frontier-style `RetryPolicy` + per-server `CircuitBreaker`
and emit an OTel client span (`mcp.tools/call` / `mcp.tools/list`) (#1203).
"""

from __future__ import annotations

import asyncio
import itertools
import json
import re
import time
from dataclasses import dataclass, field
from typing import Any

import httpx

from daari.gateway.internal import ContentImage, DaariMeta, InternalRequest, InternalResponse
from daari.gateway.mcp_guardrails import McpGuardrails, first_rule
from daari.providers.integrations import HttpIntegrationProvider
from daari.router.breaker_redis import share_key_for
from daari.router.circuit_breaker import CircuitBreaker
from daari.router.retry import RetryPolicy, run_upstream


# Default httpx timeout when McpServerConfig.timeout_seconds is 0 (#1995).
DEFAULT_HTTP_TIMEOUT_SECONDS = 30.0
# Default tools/call result cap — 2 MiB so a 1 MiB text item survives (#2180).
DEFAULT_MAX_RESULT_CHARS = 2_097_152
WARNING_RESULT_TRUNCATED = "mcp_result_truncated"
WARNING_CREDENTIAL_REFRESH_FAILED = "mcp_credential_refresh_failed"
WARNING_TOOL_DENIED = "mcp_tool_denied"
_LIST_TOOL_NAMES = frozenset({"tools/list", "list"})
# Methods that are not tools/call — skip per-tool server_tools subset checks.
_NON_TOOL_METHODS = frozenset(
    {"tools/list", "list", "initialize", "events/list", "events/poll"}
)
ACCEPT_JSON_AND_SSE = "application/json, text/event-stream"


def parse_mcp_http_response(response: httpx.Response, *, request_id: Any = None) -> dict[str, Any]:
    """Parse a Streamable HTTP JSON-RPC reply (plain JSON or SSE-framed) (#2181)."""
    content_type = (response.headers.get("content-type") or "").lower()
    if "text/event-stream" not in content_type:
        data = response.json()
        if isinstance(data, dict):
            return data
        raise RuntimeError(f"MCP JSON-RPC response must be an object, got {type(data).__name__}")

    chosen: dict[str, Any] | None = None
    event_name = "message"
    data_lines: list[str] = []

    def flush() -> None:
        nonlocal chosen, event_name, data_lines
        if data_lines and (event_name or "message") == "message":
            raw = "\n".join(data_lines)
            try:
                payload = json.loads(raw)
            except json.JSONDecodeError as exc:
                raise RuntimeError(f"invalid SSE JSON-RPC payload: {exc}") from exc
            if isinstance(payload, dict):
                if request_id is None or payload.get("id") == request_id or chosen is None:
                    chosen = payload
        event_name = "message"
        data_lines = []

    for line in response.text.splitlines():
        if line == "":
            flush()
            continue
        if line.startswith(":"):
            continue
        if line.startswith("event:"):
            event_name = line[6:].strip() or "message"
            continue
        if line.startswith("data:"):
            data_lines.append(line[5:].lstrip())
            continue
    flush()
    if chosen is None:
        raise RuntimeError("SSE stream ended without a JSON-RPC message event")
    return chosen


def format_mcp_call_result(result: Any) -> str:
    """Turn a tools/call JSON-RPC result into model-facing text (#2180).

    Prefer ``content[]`` text items joined in order. Non-text items get a short
    deliberate summary (never ``str()`` of the whole dict). Results without a
    content list fall back to JSON (not Python repr).
    """
    if isinstance(result, dict) and isinstance(result.get("content"), list):
        parts: list[str] = []
        for item in result["content"]:
            if isinstance(item, dict) and item.get("type") == "text":
                parts.append(str(item.get("text") or ""))
                continue
            if isinstance(item, dict):
                typ = str(item.get("type") or "item")
                mime = item.get("mimeType") or item.get("mime_type") or ""
                parts.append(f"[{typ}:{mime}]" if mime else f"[{typ}]")
                continue
            parts.append(f"[{type(item).__name__}]")
        return "\n".join(parts)
    if isinstance(result, str):
        return result
    return json.dumps(result, default=str)


def _image_item_fields(item: dict[str, Any]) -> tuple[str, str | None, str | None]:
    """``(mime, base64 data, url)`` for MCP-native or Anthropic ``source`` shapes."""
    source = item.get("source") if isinstance(item.get("source"), dict) else None
    if source is not None:
        mime = str(source.get("media_type") or source.get("mimeType") or "")
        if source.get("type") == "url":
            return mime, None, str(source.get("url") or "") or None
        return mime, str(source.get("data") or "") or None, None
    mime = str(item.get("mimeType") or item.get("mime_type") or "")
    return mime, str(item.get("data") or "") or None, str(item.get("url") or "") or None


def extract_mcp_image_items(
    result: Any, *, max_chars: int
) -> tuple[list[ContentImage], list[str]]:
    """Image items of a tools/call result as ``ContentImage`` (#2768).

    Returns ``(kept, dropped_mimes)``. An item whose payload exceeds
    ``max_chars`` is dropped whole — never truncated mid-base64.
    """
    kept: list[ContentImage] = []
    dropped: list[str] = []
    if not (isinstance(result, dict) and isinstance(result.get("content"), list)):
        return kept, dropped
    for item in result["content"]:
        if not (isinstance(item, dict) and item.get("type") == "image"):
            continue
        mime, data, url = _image_item_fields(item)
        mime = mime or "image/png"
        payload = data or url
        if not payload:
            continue
        if len(payload) > max_chars:
            dropped.append(mime)
            continue
        kept.append(ContentImage(media_type=mime, data=data, url=None if data else url))
    return kept, dropped


@dataclass
class McpServerConfig:
    id: str
    url: str
    token: str = ""
    triggers: list[str] = field(default_factory=list)
    auth_type: str = ""
    token_exchange_endpoint: str = ""
    client_id: str = ""
    client_secret: str = ""
    audience: str = ""
    scopes: list[str] = field(default_factory=list)
    subject_token_type: str = "access_token"
    rpm: int = 0
    tpm: int = 0
    timeout_seconds: float = 0.0
    scrub_pii: bool | None = None


WARNING_SERVER_RATE_LIMITED = "mcp_server_rate_limited"


class McpServerRateLimited(Exception):
    """Egress per-server rpm/tpm ceiling tripped (#1620)."""

    def __init__(self, decision: Any, server_id: str) -> None:
        self.decision = decision
        self.server_id = server_id
        super().__init__(f"mcp_server:{server_id} rate limited")


def record_mcp_server_rate_limit_reject(
    exc: McpServerRateLimited,
    *,
    metrics: Any = None,
    settings: Any = None,
) -> None:
    """Bump ``daari_rejects_total`` + ``rate_limit.exceeded`` audit (#1654)."""
    if metrics is not None and hasattr(metrics, "record_reject"):
        try:
            from daari.auth.rate_limit import rate_limit_metric_kind

            metrics.record_reject(rate_limit_metric_kind(getattr(exc.decision, "scope", None)))
        except Exception:  # noqa: BLE001 — metrics must never break a request
            pass
    if settings is None:
        return
    try:
        from daari.enterprise.audit import record_rate_limit_exceeded
        from daari.enterprise.postgres_audit import audit_log_from_settings

        decision = exc.decision
        bucket = getattr(decision, "bucket", None) or f"mcp_server:{exc.server_id}"
        record_rate_limit_exceeded(
            audit_log_from_settings(settings),
            scope=getattr(decision, "scope", None) or None,
            bucket=bucket,
            remaining=int(getattr(decision, "remaining", 0) or 0),
            limit=int(getattr(decision, "limit", 0) or 0),
        )
    except Exception:  # noqa: BLE001 — audit must never break a request
        pass


# A misbehaving upstream that always returns nextCursor must not hang listing.
LIST_PAGE_CAP = 20
LIST_TIMEOUT_SECONDS = 15.0


class McpEgressProvider(HttpIntegrationProvider):
    def __init__(
        self,
        server: McpServerConfig,
        guardrails: McpGuardrails | None = None,
        *,
        tool_search: Any = None,
        embedder: Any = None,
        tool_policy: Any = None,
        server_policy: Any = None,
        server_tools: Any = None,
        allow_private_networks: bool = False,
        retry: RetryPolicy | None = None,
        breaker: CircuitBreaker | None = None,
        metrics: Any = None,
        rate_limiter: Any = None,
        settings: Any = None,
    ) -> None:
        super().__init__(
            id=f"mcp:{server.id}",
            base_url=server.url.rstrip("/"),
            token_env_var="",
        )
        self.server = server
        # Same rules as the ingress (#317): outbound arguments are checked before
        # they leave the machine, results before they reach the model.
        self.guardrails = guardrails or McpGuardrails(transport="egress")
        self.list_page_cap = LIST_PAGE_CAP
        per_server_timeout = float(getattr(server, "timeout_seconds", 0) or 0)
        self.list_timeout_seconds = (
            per_server_timeout if per_server_timeout > 0 else LIST_TIMEOUT_SECONDS
        )
        self._http_timeout_seconds = (
            per_server_timeout if per_server_timeout > 0 else DEFAULT_HTTP_TIMEOUT_SECONDS
        )
        from daari.gateway.mcp_tool_search import ToolEmbeddingCache, settings_from_block

        self.tool_search = settings_from_block(tool_search)
        self.embedder = embedder
        self.tool_policy = tool_policy
        self.server_policy = server_policy
        # Global mcp_policy.server_tools; per-request RequestMeta overrides (#1288).
        self.server_tools = server_tools
        self.allow_private_networks = allow_private_networks
        self.retry = retry or RetryPolicy()
        self.breaker = breaker or CircuitBreaker(
            share_key=share_key_for("mcp", server.id),
        )
        self.metrics = metrics
        self.rate_limiter = rate_limiter
        self.settings = settings
        self._tool_embed_cache = ToolEmbeddingCache()
        self._http: httpx.AsyncClient | None = None
        self._rpc_id_seq = itertools.count(1)
        # Cached after first successful initialize probe (#2368).
        self._upstream_extensions: dict[str, Any] | None = None
        self._upstream_extensions_probed = False
        from daari.providers.mcp_token_exchange import TokenExchangeCache

        self._token_exchange_cache = TokenExchangeCache()

    @property
    def upstream_extensions(self) -> dict[str, Any]:
        return dict(self._upstream_extensions or {})

    def _ensure_egress_url_allowed(self) -> None:
        from daari.security.egress_url import port_allowlist_from, validate_egress_url
        from daari.security.offline_mode import assert_offline_url_allowed

        with port_allowlist_from(self.settings):
            validate_egress_url(self.base_url, allow_private_networks=self.allow_private_networks)
        assert_offline_url_allowed(self.base_url, surface="mcp_egress")

    def _client(self) -> httpx.AsyncClient:
        if self._http is None or self._http.is_closed:
            from daari.security.egress_tls import resolve_httpx_verify
            from daari.security.offline_mode import apply_offline_event_hooks

            opts = apply_offline_event_hooks(
                {
                    "timeout": self._http_timeout_seconds,
                    "verify": resolve_httpx_verify(settings=self.settings),
                },
                sync=False,
            )
            self._http = httpx.AsyncClient(**opts)
        return self._http

    async def aclose(self) -> None:
        if self._http is not None and not self._http.is_closed:
            await self._http.aclose()
        self._http = None

    def _guardrail_blocked(
        self,
        request: InternalRequest,
        tool: str,
        rule: str,
        *,
        denial: str | None = None,
    ) -> InternalResponse:
        content = denial or f"{self.id} call to {tool} blocked by guardrail {rule}."
        return InternalResponse(
            content=content,
            model=request.model,
            daari_meta=DaariMeta(
                tier=self.tier,
                executor="integration",
                provider_id=self.id,
                task_type="tool",
                warning="guardrail_blocked",
            ),
        )

    def _circuit_open(self, request: InternalRequest, tool: str) -> InternalResponse:
        circuit = self.breaker.state
        if self.metrics is not None and hasattr(self.metrics, "record_mcp_egress"):
            try:
                self.metrics.record_mcp_egress(
                    server=self.server.id, outcome="circuit_open", circuit=circuit
                )
            except Exception:  # noqa: BLE001 — metrics must never break a request
                pass
        return InternalResponse(
            content=f"{self.id} circuit open; skipping call to {tool}.",
            model=request.model,
            daari_meta=DaariMeta(
                tier=self.tier,
                executor="integration",
                provider_id=self.id,
                task_type="tool",
                warning="mcp_circuit_open",
            ),
        )

    def _record_egress(self, outcome: str) -> None:
        if self.metrics is None or not hasattr(self.metrics, "record_mcp_egress"):
            return
        try:
            self.metrics.record_mcp_egress(
                server=self.server.id,
                outcome=outcome,
                circuit=self.breaker.state,
            )
        except Exception:  # noqa: BLE001
            pass

    async def health(self) -> bool:
        return True

    async def _post_json(self, payload: dict[str, Any], headers: dict[str, str]) -> httpx.Response:
        async def once() -> httpx.Response:
            client = self._client()
            response = await client.post(self.base_url, json=payload, headers=headers)
            response.raise_for_status()
            return response

        return await run_upstream(
            once,
            upstream=self.id,
            policy=self.retry,
            metrics=self.metrics,
        )

    async def _notify_cancelled(
        self,
        rpc_id: Any,
        headers: dict[str, str],
        *,
        tool: str,
    ) -> None:
        """Best-effort MCP ``notifications/cancelled`` after an aborted call (#2265)."""
        from daari.gateway.request_log import log_gateway_event

        payload = {
            "jsonrpc": "2.0",
            "method": "notifications/cancelled",
            "params": {"requestId": rpc_id},
        }
        notify_headers = {
            **headers,
            "Mcp-Method": "notifications/cancelled",
        }
        notify_headers.pop("Mcp-Name", None)
        try:
            client = self._client()
            await client.post(self.base_url, json=payload, headers=notify_headers)
        except Exception:  # noqa: BLE001 — never mask the cancellation
            log_gateway_event(
                "mcp.egress_cancelled_notify_failed",
                {"server_id": self.server.id, "tool": tool, "rpc_id": rpc_id},
            )
            return
        log_gateway_event(
            "mcp.egress_cancelled",
            {"server_id": self.server.id, "tool": tool, "rpc_id": rpc_id},
        )

    def _policy_denied_response(
        self, request: InternalRequest, *, tool: str | None = None
    ) -> InternalResponse | None:
        if self.server_policy is not None and not self.server_policy.allows(self.server.id):
            return InternalResponse(
                content=f"MCP server '{self.server.id}' denied by policy.",
                model=request.model,
                daari_meta=DaariMeta(
                    tier=self.tier,
                    executor="integration",
                    provider_id=self.id,
                    task_type="tool",
                    warning="mcp_server_denied",
                ),
            )
        if tool is not None and not self._server_tool_subset(request).allows(self.server.id, tool):
            return InternalResponse(
                content=(
                    f"MCP tool '{tool}' on server '{self.server.id}' denied by policy "
                    "(not in the caller's server_tools allowlist)."
                ),
                model=request.model,
                daari_meta=DaariMeta(
                    tier=self.tier,
                    executor="integration",
                    provider_id=self.id,
                    task_type="tool",
                    warning=WARNING_TOOL_DENIED,
                ),
            )
        return None

    def _server_tool_subset(self, request: InternalRequest) -> Any:
        """Per-request subset from RequestMeta, else the global block (#1288)."""
        from daari.gateway.mcp_policy import McpServerToolSubset

        raw = getattr(getattr(request, "meta", None), "mcp_server_tools", None)
        if raw is not None:
            return McpServerToolSubset.from_mapping(raw)
        return self.server_tools if self.server_tools is not None else McpServerToolSubset()

    def _filter_server_tools(
        self, tools: list[dict[str, Any]], request: InternalRequest
    ) -> list[dict[str, Any]]:
        subset = self._server_tool_subset(request)
        if not subset.restricts(self.server.id):
            return tools
        return [
            tool
            for tool in tools
            if subset.allows(self.server.id, str(tool.get("name") or ""))
        ]

    def _auth_failure(
        self, request: InternalRequest, warning: str, message: str
    ) -> InternalResponse:
        return InternalResponse(
            content=message,
            model=request.model,
            daari_meta=DaariMeta(
                tier=self.tier,
                executor="integration",
                provider_id=self.id,
                task_type="tool",
                warning=warning,
            ),
        )

    async def _resolve_authorization(
        self, request: InternalRequest
    ) -> tuple[str | None, InternalResponse | None]:
        """Return Bearer token for upstream, or a fail-closed InternalResponse."""
        from daari.gateway.request_log import log_gateway_event
        from daari.providers.mcp_token_exchange import (
            AUTH_TYPE_TOKEN_EXCHANGE,
            WARNING_MISSING_SUBJECT,
            TokenExchangeError,
            exchange_access_token,
        )

        auth_type = (self.server.auth_type or "").strip().lower()
        if auth_type == AUTH_TYPE_TOKEN_EXCHANGE:
            subject = getattr(request.meta, "authorization_bearer", None) or ""
            subject = str(subject).strip()
            if not subject:
                log_gateway_event(
                    "mcp_token_exchange_missing_subject",
                    {"server_id": self.server.id},
                )
                return None, self._auth_failure(
                    request,
                    WARNING_MISSING_SUBJECT,
                    f"{self.id} token exchange requires an inbound Authorization bearer.",
                )
            from daari.security.egress_url import port_allowlist_from

            try:
                with port_allowlist_from(self.settings):
                    token = await exchange_access_token(
                        server_id=self.server.id,
                        endpoint=self.server.token_exchange_endpoint,
                        client_id=self.server.client_id,
                        client_secret=self.server.client_secret,
                        subject_token=subject,
                        subject_token_type=self.server.subject_token_type,
                        audience=self.server.audience,
                        scopes=list(self.server.scopes or []),
                        allow_private_networks=self.allow_private_networks,
                        cache=self._token_exchange_cache,
                        client=self._client(),
                    )
            except TokenExchangeError as exc:
                return None, self._auth_failure(request, exc.warning, f"{self.id}: {exc}")
            return token, None
        if self.server.token:
            # secret://oauth (and TTL static refs) re-mint near expiry (#2281).
            from daari.security.secret_refs import (
                RefreshableSecret,
                SecretRefError,
                current_secret,
            )

            held = self.server.token
            try:
                token = current_secret(held)
            except SecretRefError as exc:
                log_gateway_event(
                    "mcp_credential_refresh_failed",
                    {"server_id": self.server.id, "error": str(exc)[:200]},
                )
                return None, self._auth_failure(
                    request,
                    WARNING_CREDENTIAL_REFRESH_FAILED,
                    f"{self.id}: credential refresh failed ({exc})",
                )
            if (
                isinstance(held, RefreshableSecret)
                and held.ref
                and token is not None
                and token != held
            ):
                log_gateway_event(
                    "mcp_credential_refreshed",
                    {"server_id": self.server.id},
                )
            return token, None
        return None, None

    async def _request_headers(
        self, request: InternalRequest
    ) -> tuple[dict[str, str] | None, InternalResponse | None]:
        headers = {
            "Content-Type": "application/json",
            "Accept": ACCEPT_JSON_AND_SSE,
        }
        token, err = await self._resolve_authorization(request)
        if err is not None:
            return None, err
        if token:
            headers["Authorization"] = f"Bearer {token}"
        from daari.observability.otel import inject_trace_headers

        return (
            inject_trace_headers(headers, request_id=getattr(request.meta, "request_id", None)),
            None,
        )

    def _enforce_server_rate_limit(self, *, tokens: int = 1) -> None:
        """Raise when per-server rpm/tpm is exhausted (#1620)."""
        rpm = int(getattr(self.server, "rpm", 0) or 0)
        tpm = int(getattr(self.server, "tpm", 0) or 0)
        if rpm <= 0 and tpm <= 0:
            return
        limiter = self.rate_limiter
        if limiter is None or not hasattr(limiter, "check_mcp_server"):
            return
        decision = limiter.check_mcp_server(
            server_id=self.server.id,
            tokens=max(1, int(tokens)),
            rpm=rpm,
            tpm=tpm,
        )
        if not decision.allowed:
            raise McpServerRateLimited(decision, self.server.id)

    async def _prepare_egress(
        self, request: InternalRequest, *, tool: str, tokens: int = 1
    ) -> tuple[dict[str, str] | None, InternalResponse | None]:
        call_tool = None if tool in _NON_TOOL_METHODS else tool
        denied = self._policy_denied_response(request, tool=call_tool)
        if denied is not None:
            return None, denied
        self._enforce_server_rate_limit(tokens=tokens)
        headers, auth_err = await self._request_headers(request)
        if auth_err is not None:
            return None, auth_err
        assert headers is not None
        try:
            self._ensure_egress_url_allowed()
        except Exception as exc:  # noqa: BLE001 — surface as tool failure
            return None, self._failure(request, exc)
        if not self.breaker.allow():
            return None, self._circuit_open(request, tool)
        return headers, None

    def _rate_limited_response(self, request: InternalRequest) -> InternalResponse:
        return InternalResponse(
            content=f"{self.id} rate limited (mcp_server:{self.server.id}).",
            model=request.model,
            daari_meta=DaariMeta(
                tier=self.tier,
                executor="integration",
                provider_id=self.id,
                task_type="tool",
                warning=WARNING_SERVER_RATE_LIMITED,
            ),
        )

    async def capture_upstream_extensions(
        self, request: InternalRequest
    ) -> dict[str, Any]:
        """Probe upstream initialize once; cache capabilities.extensions (#2368)."""
        if self._upstream_extensions_probed:
            return self.upstream_extensions
        try:
            headers, err = await self._prepare_egress(request, tool="initialize")
        except McpServerRateLimited:
            self._upstream_extensions_probed = True
            self._upstream_extensions = {}
            return {}
        if err is not None:
            self._upstream_extensions_probed = True
            self._upstream_extensions = {}
            return {}
        assert headers is not None
        rpc_id = next(self._rpc_id_seq)
        payload = {
            "jsonrpc": "2.0",
            "id": rpc_id,
            "method": "initialize",
            "params": {
                "protocolVersion": "2026-07-28",
                "capabilities": {},
                "clientInfo": {"name": "daari", "version": "0"},
            },
        }
        headers = {**headers, "Mcp-Method": "initialize"}
        try:
            response = await self._post_json(payload, headers)
            data = parse_mcp_http_response(response, request_id=rpc_id)
            if "error" in data:
                self.breaker.record_failure()
                self._upstream_extensions = {}
            else:
                result = data.get("result") if isinstance(data.get("result"), dict) else {}
                caps = result.get("capabilities") if isinstance(result, dict) else {}
                extensions = caps.get("extensions") if isinstance(caps, dict) else {}
                self._upstream_extensions = (
                    dict(extensions) if isinstance(extensions, dict) else {}
                )
                self.breaker.record_success()
        except Exception:  # noqa: BLE001 — probe must never break initialize
            self.breaker.record_failure()
            self._upstream_extensions = {}
        self._upstream_extensions_probed = True
        return self.upstream_extensions

    async def relay_jsonrpc(
        self,
        request: InternalRequest,
        *,
        method: str,
        params: dict[str, Any] | None = None,
    ) -> tuple[dict[str, Any] | None, InternalResponse | None]:
        """Relay a JSON-RPC method to the upstream MCP server (#2368).

        Returns ``(result, None)`` on success or ``(None, InternalResponse)`` on
        transport/policy failure. JSON-RPC errors from upstream are returned as
        ``({"error": ...}, None)`` so callers can forward the code/message.
        """
        try:
            headers, err = await self._prepare_egress(request, tool=method)
        except McpServerRateLimited as exc:
            record_mcp_server_rate_limit_reject(exc, metrics=self.metrics, settings=self.settings)
            return None, self._rate_limited_response(request)
        if err is not None:
            return None, err
        assert headers is not None
        args = dict(params or {})
        if method == "events/poll":
            event_name = str(args.get("name") or "").strip() or "events/poll"
            checked = self.guardrails.check_arguments(event_name, args.get("arguments") or {})
            if checked.blocked:
                rule = first_rule(checked)
                denial = self.guardrails.denial_text(
                    checked,
                    legacy=f"{self.id} events/poll blocked by guardrail {rule}.",
                )
                return None, self._guardrail_blocked(request, event_name, rule, denial=denial)
        rpc_id = next(self._rpc_id_seq)
        payload: dict[str, Any] = {
            "jsonrpc": "2.0",
            "id": rpc_id,
            "method": method,
            "params": args,
        }
        headers = {**headers, "Mcp-Method": method}
        try:
            response = await self._post_json(payload, headers)
            data = parse_mcp_http_response(response, request_id=rpc_id)
            if "error" in data:
                self.breaker.record_failure()
                self._record_egress("error")
                err_body = data["error"]
                if not isinstance(err_body, dict):
                    err_body = {"code": -32603, "message": str(err_body)}
                return {"error": err_body}, None
            self.breaker.record_success()
            self._record_egress("ok")
            result = data.get("result", data)
            return result if isinstance(result, dict) else {"value": result}, None
        except Exception as exc:  # noqa: BLE001
            self.breaker.record_failure()
            self._record_egress("error")
            return None, self._failure(request, exc)

    async def list_tools_catalog(
        self, request: InternalRequest
    ) -> tuple[list[dict[str, Any]] | None, InternalResponse | None]:
        """Structured tools/list for Responses server-side MCP (#1232)."""
        try:
            headers, err = await self._prepare_egress(request, tool="tools/list")
        except McpServerRateLimited as exc:
            record_mcp_server_rate_limit_reject(exc, metrics=self.metrics, settings=self.settings)
            return None, self._rate_limited_response(request)
        if err is not None:
            return None, err
        assert headers is not None
        from daari.observability.otel import mcp_client_span

        with mcp_client_span("mcp.tools/list", server_id=self.server.id, tool_name=None):
            try:
                tools = await self._list_tools({**headers, "Mcp-Method": "tools/list"})
            except Exception as exc:  # noqa: BLE001
                self.breaker.record_failure()
                self._record_egress("error")
                return None, self._failure(request, exc)
            self.breaker.record_success()
            self._record_egress("ok")
            from daari.gateway.mcp_tool_search import extract_list_query, maybe_rank_tools

            tools = self._filter_server_tools(tools, request)
            query = extract_list_query(arg_text="", messages=request.messages)
            tools = await maybe_rank_tools(
                tools,
                query=query,
                settings=self.tool_search,
                policy=self.tool_policy,
                embedder=self.embedder,
                server_id=self.server.id,
                cache=self._tool_embed_cache,
            )
            return tools, None

    async def call_tool(
        self,
        request: InternalRequest,
        *,
        tool: str,
        arguments: dict[str, Any] | None = None,
        vision: bool = False,
    ) -> InternalResponse:
        """Structured tools/call for Responses server-side MCP (#1232).

        ``vision`` keeps result image items on ``tool_images`` (#2768).
        """
        import json as _json

        args = dict(arguments or {})
        token_est = max(1, len(_json.dumps(args, default=str)) // 4)
        headers, err = await self._prepare_egress(request, tool=tool, tokens=token_est)
        if err is not None:
            return err
        assert headers is not None
        from daari.observability.otel import mcp_client_span

        with mcp_client_span("mcp.tools/call", server_id=self.server.id, tool_name=tool):
            return await self._call_tool_under_span(
                request,
                tool=tool,
                arguments=args,
                headers=headers,
                vision=vision,
            )

    async def execute(self, request: InternalRequest) -> InternalResponse:
        text = next((m.content or "" for m in reversed(request.messages) if m.role == "user"), "")
        # "@mcp weather get_forecast Paris" or "@mcp:weather get_forecast Paris"
        match = re.match(
            rf"(?i)^@mcp(?::|{re.escape(self.server.id)}\s+| )(?:{re.escape(self.server.id)}\s+)?(\S+)(?:\s+(.*))?$",
            text.strip(),
        )
        if not match:
            # Fallback: first token after @mcp <id>
            parts = text.strip().split()
            tool = parts[2] if len(parts) >= 3 else "tools/list"
            arg_text = " ".join(parts[3:]) if len(parts) > 3 else ""
        else:
            tool = match.group(1)
            arg_text = (match.group(2) or "").strip()

        try:
            headers, err = await self._prepare_egress(request, tool=tool)
        except McpServerRateLimited as exc:
            record_mcp_server_rate_limit_reject(exc, metrics=self.metrics, settings=self.settings)
            return self._rate_limited_response(request)
        if err is not None:
            return err
        assert headers is not None

        from daari.observability.otel import mcp_client_span

        span_name = "mcp.tools/list" if tool in {"tools/list", "list"} else "mcp.tools/call"
        span_tool = None if tool in {"tools/list", "list"} else tool
        with mcp_client_span(span_name, server_id=self.server.id, tool_name=span_tool):
            return await self._execute_under_span(
                request, tool=tool, arg_text=arg_text, headers=headers
            )

    async def _call_tool_under_span(
        self,
        request: InternalRequest,
        *,
        tool: str,
        arguments: dict[str, Any],
        headers: dict[str, str],
        vision: bool = False,
    ) -> InternalResponse:
        # MCP 2026-07-28 routing headers: let upstream gateways apply
        # per-tool policy without parsing the JSON-RPC body (issue #277).
        headers = {**headers, "Mcp-Method": "tools/call", "Mcp-Name": tool}
        checked = self.guardrails.check_arguments(tool, arguments)
        if checked.blocked:
            rule = first_rule(checked)
            denial = self.guardrails.denial_text(
                checked,
                legacy=f"{self.id} call to {tool} blocked by guardrail {rule}.",
            )
            return self._guardrail_blocked(request, tool, rule, denial=denial)
        if self._scrub_pii_enabled():
            arguments = self._scrub_arguments(request, arguments)
        rpc_id = next(self._rpc_id_seq)
        payload = {
            "jsonrpc": "2.0",
            "id": rpc_id,
            "method": "tools/call",
            "params": {"name": tool, "arguments": arguments},
        }
        try:
            response = await self._post_json(payload, headers)
            data = parse_mcp_http_response(response, request_id=payload.get("id"))
            if "error" in data:
                self.breaker.record_failure()
                self._record_egress("error")
                return self._failure(request, RuntimeError(str(data["error"])))
            result = data.get("result", data)
            text, warning, checked = self._finalize_tool_result_text(tool, result)
            images = self._tool_result_images(tool, checked, vision=vision)
            self.breaker.record_success()
            self._record_egress("ok")
            return self._tool_result_response(request, text, warning=warning, images=images)
        except asyncio.CancelledError:
            # Client disconnect / deadline / abort — tell the MCP server to stop.
            try:
                await self._notify_cancelled(rpc_id, headers, tool=tool)
            except Exception:  # noqa: BLE001 — never mask CancelledError
                pass
            raise
        except Exception as exc:  # noqa: BLE001
            self.breaker.record_failure()
            self._record_egress("error")
            return self._failure(request, exc)

    def _scrub_pii_enabled(self) -> bool:
        if self.server.scrub_pii is not None:
            return bool(self.server.scrub_pii)
        egress = getattr(getattr(self.settings, "integrations", None), "mcp_egress", None)
        return bool(getattr(egress, "scrub_pii", False))

    def _scrub_arguments(
        self, request: InternalRequest, arguments: dict[str, Any]
    ) -> dict[str, Any]:
        from daari.gateway.pii import scrub_arguments
        from daari.observability.trace import add_step, current_trace

        state = request.pii_scrub
        scrubbed, counts = scrub_arguments(arguments, _seen=state.seen)
        if not counts:
            return arguments
        detail = {"server": self.server.id, **counts}
        if current_trace() is not None:
            add_step("mcp_egress_pii_scrub", **detail)
        else:
            # Server-side MCP rounds run between route() calls.
            state.pending_steps.append(("mcp_egress_pii_scrub", detail))
        if self.metrics is not None and hasattr(self.metrics, "record_mcp_egress_pii_scrub"):
            try:
                self.metrics.record_mcp_egress_pii_scrub(counts)
            except Exception:  # noqa: BLE001
                pass
        return scrubbed

    def _max_result_chars(self) -> int:
        egress = getattr(getattr(self.settings, "integrations", None), "mcp_egress", None)
        raw = getattr(egress, "max_result_chars", None)
        try:
            value = int(raw) if raw is not None else DEFAULT_MAX_RESULT_CHARS
        except (TypeError, ValueError):
            value = DEFAULT_MAX_RESULT_CHARS
        return value if value >= 1 else DEFAULT_MAX_RESULT_CHARS

    def _finalize_tool_result_text(
        self, tool: str, result: Any
    ) -> tuple[str, str | None, Any]:
        """Guardrail + extract + optional truncate for a tools/call result (#2180).

        Also returns the guardrail-checked result so image items are taken from
        it: a blocked result collapses to text and carries no images (#2768).
        """
        if isinstance(result, dict):
            result, _outcome = self.guardrails.check_tool_result(tool, result)
            text = format_mcp_call_result(result)
            if not isinstance(result.get("content"), list):
                text, _ = self.guardrails.check_result_text(tool, text)
        else:
            text = format_mcp_call_result(result)
            text, _ = self.guardrails.check_result_text(tool, text)

        max_chars = self._max_result_chars()
        if len(text) <= max_chars:
            return text, None, result

        truncated = text[:max_chars]
        from daari.gateway.request_log import log_gateway_event

        log_gateway_event(
            "mcp_egress_result_truncated",
            {
                "server_id": self.server.id,
                "tool": tool,
                "chars": len(text),
                "max_result_chars": max_chars,
            },
        )
        if self.metrics is not None and hasattr(self.metrics, "record_mcp_egress_result_truncated"):
            try:
                self.metrics.record_mcp_egress_result_truncated(server=self.server.id)
            except Exception:  # noqa: BLE001 — metrics must never break a request
                pass
        return truncated, WARNING_RESULT_TRUNCATED, result

    def _tool_result_images(
        self, tool: str, result: Any, *, vision: bool
    ) -> list[ContentImage] | None:
        """Image items for a vision tier; otherwise log the drop (#2768)."""
        from daari.gateway.request_log import log_gateway_event

        kept, oversized = extract_mcp_image_items(result, max_chars=self._max_result_chars())
        if oversized:
            log_gateway_event(
                "mcp_egress_images_dropped",
                {
                    "server_id": self.server.id,
                    "tool": tool,
                    "count": len(oversized),
                    "mime_types": oversized,
                    "reason": "oversized",
                },
            )
        if kept and not vision:
            log_gateway_event(
                "mcp_egress_images_dropped",
                {
                    "server_id": self.server.id,
                    "tool": tool,
                    "count": len(kept),
                    "mime_types": [img.media_type for img in kept],
                    "reason": "non_vision_tier",
                },
            )
            return None
        return kept or None

    def _tool_result_response(
        self,
        request: InternalRequest,
        content: str,
        *,
        warning: str | None = None,
        images: list[ContentImage] | None = None,
    ) -> InternalResponse:
        """Ok path that does not apply the generic integration 4000-char slice."""
        return InternalResponse(
            content=content,
            model=request.model,
            daari_meta=DaariMeta(
                tier=self.tier,
                executor="integration",
                provider_id=self.id,
                task_type="tool",
                warning=warning,
            ),
            tool_images=images,
        )

    async def _execute_under_span(
        self,
        request: InternalRequest,
        *,
        tool: str,
        arg_text: str,
        headers: dict[str, str],
    ) -> InternalResponse:
        if tool in {"tools/list", "list"}:
            headers = {**headers, "Mcp-Method": "tools/list"}
            try:
                tools = await self._list_tools(headers)
            except Exception as exc:  # noqa: BLE001
                self.breaker.record_failure()
                self._record_egress("error")
                return self._failure(request, exc)
            self.breaker.record_success()
            self._record_egress("ok")
            from daari.gateway.mcp_tool_search import extract_list_query, maybe_rank_tools

            tools = self._filter_server_tools(tools, request)
            query = extract_list_query(arg_text=arg_text, messages=request.messages)
            tools = await maybe_rank_tools(
                tools,
                query=query,
                settings=self.tool_search,
                policy=self.tool_policy,
                embedder=self.embedder,
                server_id=self.server.id,
                cache=self._tool_embed_cache,
            )
            catalog = {"tools": tools}
            text, _outcome = self.guardrails.check_result_text(tool, str(catalog)[:4000])
            return self._ok_response(request, self.id, text)

        arguments = {"query": arg_text} if arg_text else {}
        return await self._call_tool_under_span(
            request, tool=tool, arguments=arguments, headers=headers
        )

    async def _list_tools(self, headers: dict[str, str]) -> list[dict[str, Any]]:
        """Follow tools/list nextCursor until absent, capped so a bad upstream stops."""
        tools: list[dict[str, Any]] = []
        seen: set[str] = set()
        cursor: str | None = None
        started = time.monotonic()
        for page in range(self.list_page_cap):
            if page and time.monotonic() - started >= self.list_timeout_seconds:
                break
            params: dict[str, Any] = {}
            if cursor:
                params["cursor"] = cursor
            payload = {
                "jsonrpc": "2.0",
                "id": page + 1,
                "method": "tools/list",
                "params": params,
            }
            response = await self._post_json(payload, headers)
            data = parse_mcp_http_response(response, request_id=payload.get("id"))
            if "error" in data:
                raise RuntimeError(str(data["error"]))
            result = data.get("result", data)
            if not isinstance(result, dict):
                break
            for tool in result.get("tools") or []:
                if not isinstance(tool, dict):
                    continue
                name = str(tool.get("name") or "")
                if name and name in seen:
                    continue
                if name:
                    seen.add(name)
                tools.append(tool)
            cursor = result.get("nextCursor") or None
            if not cursor:
                break
        return tools


def _entry_get(entry: Any, key: str, default: Any = None) -> Any:
    if isinstance(entry, dict):
        return entry.get(key, default)
    return getattr(entry, key, default)


def wire_mcp_egress_rate_limiters(providers: Any, rate_limiter: Any) -> None:
    """Attach the gateway rate limiter to MCP egress providers (#1620)."""
    if rate_limiter is None or providers is None:
        return
    list_ids = getattr(providers, "list_ids", None)
    get = getattr(providers, "get", None)
    if not callable(list_ids) or not callable(get):
        return
    for provider_id in list_ids():
        provider = get(provider_id)
        if isinstance(provider, McpEgressProvider):
            provider.rate_limiter = rate_limiter


def build_mcp_providers(
    servers: list[Any],
    guardrails: McpGuardrails | None = None,
    *,
    tool_search: Any = None,
    embedder: Any = None,
    tool_policy: Any = None,
    server_policy: Any = None,
    server_tools: Any = None,
    allow_private_networks: bool = False,
    retry: RetryPolicy | None = None,
    failure_threshold: int = 3,
    cooldown_seconds: float = 30.0,
    metrics: Any = None,
    rate_limiter: Any = None,
    settings: Any = None,
) -> list[McpEgressProvider]:
    providers: list[McpEgressProvider] = []
    policy = retry or RetryPolicy()
    for entry in servers or []:
        if isinstance(entry, McpServerConfig):
            cfg = entry
        else:
            cfg = McpServerConfig(
                id=str(_entry_get(entry, "id") or ""),
                url=str(_entry_get(entry, "url") or ""),
                token=str(_entry_get(entry, "token") or ""),
                triggers=list(_entry_get(entry, "triggers") or []),
                auth_type=str(_entry_get(entry, "auth_type") or ""),
                token_exchange_endpoint=str(_entry_get(entry, "token_exchange_endpoint") or ""),
                client_id=str(_entry_get(entry, "client_id") or ""),
                client_secret=str(_entry_get(entry, "client_secret") or ""),
                audience=str(_entry_get(entry, "audience") or ""),
                scopes=[str(s) for s in (_entry_get(entry, "scopes") or [])],
                subject_token_type=str(_entry_get(entry, "subject_token_type") or "access_token"),
                rpm=max(0, int(_entry_get(entry, "rpm") or 0)),
                tpm=max(0, int(_entry_get(entry, "tpm") or 0)),
                timeout_seconds=max(0.0, float(_entry_get(entry, "timeout_seconds") or 0)),
                scrub_pii=_entry_get(entry, "scrub_pii"),
            )
        if not cfg.id or not cfg.url:
            continue
        if not cfg.triggers:
            cfg.triggers = [f"@mcp:{cfg.id}", f"@mcp {cfg.id}"]
        providers.append(
            McpEgressProvider(
                cfg,
                guardrails=guardrails,
                tool_search=tool_search,
                embedder=embedder,
                tool_policy=tool_policy,
                server_policy=server_policy,
                server_tools=server_tools,
                allow_private_networks=allow_private_networks,
                retry=policy,
                breaker=CircuitBreaker(
                    failure_threshold=max(1, int(failure_threshold)),
                    cooldown_seconds=max(1.0, float(cooldown_seconds)),
                    share_key=share_key_for("mcp", cfg.id),
                ),
                metrics=metrics,
                rate_limiter=rate_limiter,
                settings=settings,
            )
        )
    return providers
