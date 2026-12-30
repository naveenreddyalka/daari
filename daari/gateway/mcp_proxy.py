"""POST /mcp/proxy — opt-in OpenAPI → MCP tools schema discovery (#1264)."""

from __future__ import annotations

import json
import re
from typing import Any

import httpx
import yaml
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from daari.gateway.request_log import log_gateway_event
from daari.security.egress_url import (
    EgressUrlBlocked,
    port_allowlist_from,
    validate_egress_url,
)

_DISABLED = (
    "OpenAPI MCP proxy is disabled. Set integrations.mcp_openapi_proxy.enabled=true "
    "and configure at least one spec under integrations.mcp_openapi_proxy.specs."
)

_http: httpx.AsyncClient | None = None


def _shared_client() -> httpx.AsyncClient:
    global _http
    if _http is None or getattr(_http, "is_closed", False):
        from daari.router.http_pool import build_async_client

        _http = build_async_client(httpx)
    return _http


async def aclose_http() -> None:
    global _http
    if _http is not None and not getattr(_http, "is_closed", True):
        await _http.aclose()
    _http = None


def _error(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(
        status_code=status,
        content={"error": {"type": code, "message": message}},
    )


def proxy_settings(settings: Any):
    from daari.config.settings import McpOpenApiProxySettings

    integrations = getattr(settings, "integrations", None)
    raw = getattr(integrations, "mcp_openapi_proxy", None) if integrations else None
    if raw is None:
        return McpOpenApiProxySettings()
    if isinstance(raw, McpOpenApiProxySettings):
        return raw
    return McpOpenApiProxySettings.model_validate(raw)


def _allow_private(settings: Any) -> bool:
    integrations = getattr(settings, "integrations", None)
    egress = getattr(integrations, "mcp_egress", None) if integrations else None
    return bool(getattr(egress, "allow_private_networks", False))


def _find_spec(settings: Any, spec_id: str):
    from daari.config.settings import McpOpenApiSpecSettings

    cfg = proxy_settings(settings)
    needle = (spec_id or "").strip()
    for item in cfg.specs:
        if item.id == needle:
            return item if isinstance(item, McpOpenApiSpecSettings) else McpOpenApiSpecSettings.model_validate(item)
    return None


def _parse_spec_document(raw: bytes, content_type: str = "") -> dict[str, Any]:
    text = raw.decode("utf-8")
    ctype = (content_type or "").lower()
    if "yaml" in ctype or "yml" in ctype or text.lstrip().startswith(("openapi:", "swagger:")):
        data = yaml.safe_load(text)
    else:
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            data = yaml.safe_load(text)
    if not isinstance(data, dict):
        raise ValueError("OpenAPI document must be an object")
    return data


def _tool_name(path: str, method: str, operation: dict[str, Any]) -> str:
    op_id = str(operation.get("operationId") or "").strip()
    if op_id:
        return op_id
    cleaned = re.sub(r"[^a-zA-Z0-9_]+", "_", f"{method}_{path}").strip("_")
    return cleaned or f"{method}_op"


def _param_schema(param: dict[str, Any]) -> dict[str, Any]:
    schema = param.get("schema")
    if isinstance(schema, dict):
        return dict(schema)
    return {"type": "string"}


def openapi_operations_to_tools(
    spec: dict[str, Any], *, operation_filter: list[str] | None = None
) -> list[dict[str, Any]]:
    """Convert OpenAPI 3 paths into MCP tools/list entries."""
    paths = spec.get("paths") if isinstance(spec.get("paths"), dict) else {}
    allow = {item.strip() for item in (operation_filter or []) if item and item.strip()}
    tools: list[dict[str, Any]] = []
    for path, item in paths.items():
        if not isinstance(item, dict):
            continue
        for method, operation in item.items():
            if method.startswith("x-") or method in {"parameters", "summary", "description"}:
                continue
            if not isinstance(operation, dict):
                continue
            name = _tool_name(str(path), str(method).lower(), operation)
            if allow and name not in allow and str(operation.get("operationId") or "") not in allow:
                continue
            properties: dict[str, Any] = {}
            required: list[str] = []
            for param in operation.get("parameters") or []:
                if not isinstance(param, dict):
                    continue
                pname = str(param.get("name") or "").strip()
                if not pname:
                    continue
                properties[pname] = _param_schema(param)
                if param.get("required"):
                    required.append(pname)
            body = operation.get("requestBody")
            if isinstance(body, dict):
                content = body.get("content") if isinstance(body.get("content"), dict) else {}
                json_body = content.get("application/json") if isinstance(content, dict) else None
                schema = (
                    json_body.get("schema")
                    if isinstance(json_body, dict) and isinstance(json_body.get("schema"), dict)
                    else None
                )
                if schema is not None:
                    properties["body"] = schema
                    if body.get("required"):
                        required.append("body")
            input_schema: dict[str, Any] = {"type": "object", "properties": properties}
            if required:
                input_schema["required"] = required
            tools.append(
                {
                    "name": name,
                    "description": str(
                        operation.get("summary")
                        or operation.get("description")
                        or f"{method.upper()} {path}"
                    ),
                    "inputSchema": input_schema,
                    "_daari": {
                        "path": path,
                        "method": str(method).upper(),
                        "operationId": operation.get("operationId"),
                    },
                }
            )
    return tools


def _base_url_from_spec(spec: dict[str, Any], override: str) -> str:
    if override.strip():
        return override.strip().rstrip("/")
    servers = spec.get("servers")
    if isinstance(servers, list) and servers:
        first = servers[0]
        if isinstance(first, dict):
            url = str(first.get("url") or "").strip().rstrip("/")
            if url:
                return url
    return ""


async def _upstream_request(
    method: str,
    url: str,
    *,
    params: dict[str, Any] | None = None,
    json_body: Any = None,
    timeout: float = 30.0,
    upstream: str = "mcp_proxy",
    retry: Any | None = None,
    metrics: Any | None = None,
) -> httpx.Response:
    """HTTP via ``run_upstream`` so transient 5xx retries with per-attempt traces (#1476)."""
    from daari.router.retry import RetryPolicy, is_retryable_status, run_upstream

    policy = (
        retry
        if isinstance(retry, RetryPolicy)
        else (RetryPolicy(attempts=1) if retry is None else RetryPolicy.from_settings(retry))
    )

    async def attempt() -> httpx.Response:
        response = await _shared_client().request(
            method, url, params=params, json=json_body, timeout=timeout
        )
        if is_retryable_status(
            response.status_code, failover_on_http_5xx=policy.failover_on_http_5xx
        ):
            response.raise_for_status()
        return response

    return await run_upstream(
        attempt,
        upstream=upstream,
        policy=policy,
        timeout=timeout,
        metrics=metrics,
    )


async def _load_spec(
    settings: Any,
    entry: Any,
    *,
    retry: Any | None = None,
    metrics: Any | None = None,
) -> tuple[dict[str, Any], str]:
    url = (entry.openapi_url or "").strip()
    if not url:
        raise ValueError(f"spec {entry.id!r} has empty openapi_url")
    with port_allowlist_from(settings):
        validate_egress_url(url, allow_private_networks=_allow_private(settings))
    response = await _upstream_request(
        "GET",
        url,
        timeout=30.0,
        upstream="mcp_proxy_spec",
        retry=retry,
        metrics=metrics,
    )
    response.raise_for_status()
    document = _parse_spec_document(
        response.content, content_type=response.headers.get("content-type", "")
    )
    base = _base_url_from_spec(document, entry.base_url)
    if not base:
        raise ValueError(f"spec {entry.id!r} has no base_url and OpenAPI servers[] is empty")
    with port_allowlist_from(settings):
        validate_egress_url(base, allow_private_networks=_allow_private(settings))
    return document, base


def _resolve_tool_policy(request: Request, ctx: Any) -> Any:
    from daari.gateway.mcp_policy import resolve_policy

    claims = getattr(request.state, "auth_claims", None)
    return resolve_policy(claims, ctx.settings)


def _meter_proxy_call(ctx: Any, request: Request, *, tool: str, arguments: dict[str, Any]) -> None:
    from daari.gateway.mcp import _meter_mcp_tool_call

    prompt = json.dumps(arguments, sort_keys=True, default=str)
    _meter_mcp_tool_call(
        ctx,
        request,
        tool=f"openapi:{tool}",
        call_input=prompt,
        model="mcp-openapi-proxy",
        provider_id="mcp:openapi_proxy",
    )


def _record_proxy_call(ctx: Any, *, tool: str, outcome: str) -> None:
    """Bump Prom series for /mcp/proxy tools/call outcomes (#1632)."""
    metrics = getattr(ctx, "metrics", None)
    if metrics is None:
        metrics = getattr(getattr(ctx, "router", None), "metrics", None)
    if metrics is None:
        return
    tool_label = f"proxy.{(tool or 'unknown').strip()}"
    if hasattr(metrics, "record_mcp_tool_call"):
        try:
            metrics.record_mcp_tool_call(tool=tool_label, outcome=outcome)
        except Exception:
            pass
    if outcome == "ok" and hasattr(metrics, "record"):
        try:
            metrics.record("mcp", modality="mcp", latency_ms=0)
        except Exception:
            pass


async def handle_proxy(request: Request, body: dict[str, Any]) -> JSONResponse:
    ctx = request.app.state.ctx
    settings = ctx.settings
    cfg = proxy_settings(settings)
    if not cfg.enabled or not cfg.specs:
        log_gateway_event("mcp_openapi_proxy_disabled", {})
        return _error(503, "service_unavailable", _DISABLED)

    action = str(body.get("action") or "tools/list").strip().lower()
    spec_id = str(body.get("spec_id") or "").strip()
    if not spec_id:
        return _error(400, "invalid_request_error", "spec_id is required")
    entry = _find_spec(settings, spec_id)
    if entry is None:
        return _error(400, "invalid_request_error", f"unknown spec_id {spec_id!r}")

    retry_settings = getattr(getattr(settings, "upstream", None), "retry", None)
    metrics = getattr(ctx, "metrics", None)
    from daari.observability.metrics import genai_operation_name
    from daari.observability.otel import modality_client_span

    span_attrs = {
        "daari.modality": "mcp",
        "gen_ai.operation.name": genai_operation_name("mcp"),
        "daari.mcp.spec_id": spec_id,
    }

    try:
        with modality_client_span("daari.mcp_proxy", attributes=span_attrs):
            document, base_url = await _load_spec(
                settings, entry, retry=retry_settings, metrics=metrics
            )
    except EgressUrlBlocked as exc:
        log_gateway_event("mcp_openapi_proxy_ssrf", {"spec_id": spec_id, "error": str(exc)})
        return _error(400, "egress_blocked", str(exc))
    except Exception as exc:
        log_gateway_event(
            "mcp_openapi_proxy_fetch_error", {"spec_id": spec_id, "error": str(exc)[:200]}
        )
        return _error(502, "bad_gateway", f"failed to load OpenAPI spec: {exc}")

    tools = openapi_operations_to_tools(document, operation_filter=list(entry.operations or []))
    # Strip internal routing metadata from list responses.
    public_tools = [
        {k: v for k, v in tool.items() if k != "_daari"} for tool in tools
    ]

    if action in {"tools/list", "list"}:
        log_gateway_event(
            "mcp_openapi_proxy_list", {"spec_id": spec_id, "tools": len(public_tools)}
        )
        # List/schema responses omit cost headers (no proxied call / no tokens).
        return JSONResponse({"tools": public_tools})

    if action not in {"tools/call", "call"}:
        return _error(400, "invalid_request_error", "action must be tools/list or tools/call")

    name = str(body.get("name") or "").strip()
    if not name:
        return _error(400, "invalid_request_error", "name is required for tools/call")
    arguments = body.get("arguments") if isinstance(body.get("arguments"), dict) else {}

    policy = _resolve_tool_policy(request, ctx)
    if policy is not None and hasattr(policy, "allows") and not policy.allows(name):
        log_gateway_event("mcp_openapi_proxy_denied", {"spec_id": spec_id, "tool": name})
        _record_proxy_call(ctx, tool=name, outcome="deny")
        return _error(403, "tool_denied", f"tool {name!r} denied by mcp policy")

    from daari.enterprise.postgres_audit import audit_log_from_settings
    from daari.gateway.mcp_guardrails import McpGuardrails, first_rule

    guardrails = McpGuardrails.from_settings(
        settings,
        audit=audit_log_from_settings(settings),
        claims=getattr(request.state, "auth_claims", None),
        transport="mcp_proxy",
        metrics=getattr(ctx, "metrics", None),
    )
    input_result = guardrails.check_arguments(name, arguments)
    if input_result.blocked:
        rule = first_rule(input_result)
        denial = guardrails.denial_text(
            input_result,
            legacy=f"Tool call blocked by guardrail {rule}: {name}",
        )
        log_gateway_event(
            "mcp_openapi_proxy_guardrail",
            {"spec_id": spec_id, "tool": name, "rule": rule, "direction": "input"},
        )
        _record_proxy_call(ctx, tool=name, outcome="guardrail")
        return _error(
            403,
            "guardrail_blocked",
            denial,
        )

    match = next((tool for tool in tools if tool["name"] == name), None)
    if match is None:
        _record_proxy_call(ctx, tool=name, outcome="error")
        return _error(404, "not_found", f"tool {name!r} not in spec {spec_id!r}")

    meta = match.get("_daari") if isinstance(match.get("_daari"), dict) else {}
    method = str(meta.get("method") or "GET").upper()
    path_template = str(meta.get("path") or "/")
    path = path_template
    query: dict[str, Any] = {}
    json_body: Any = None
    for key, value in arguments.items():
        token = "{" + key + "}"
        if token in path:
            path = path.replace(token, str(value))
        elif key == "body":
            json_body = value
        else:
            query[key] = value
    url = f"{base_url.rstrip('/')}{path if path.startswith('/') else '/' + path}"
    try:
        with port_allowlist_from(settings):
            validate_egress_url(url, allow_private_networks=_allow_private(settings))
    except EgressUrlBlocked as exc:
        return _error(400, "egress_blocked", str(exc))

    call_attrs = {**span_attrs, "daari.mcp.tool": name}
    try:
        with modality_client_span("daari.mcp_proxy", attributes=call_attrs):
            upstream = await _upstream_request(
                method,
                url,
                params=query or None,
                json_body=json_body,
                timeout=30.0,
                upstream="mcp_proxy",
                retry=retry_settings,
                metrics=metrics,
            )
    except Exception as exc:
        log_gateway_event(
            "mcp_openapi_proxy_call_error",
            {"spec_id": spec_id, "tool": name, "error": str(exc)[:200]},
        )
        _record_proxy_call(ctx, tool=name, outcome="error")
        return _error(503, "upstream_error", f"upstream request failed: {exc}")

    _meter_proxy_call(ctx, request, tool=name, arguments=arguments)
    try:
        payload = upstream.json()
    except Exception:
        payload = {"text": upstream.text[:4000]}
    result = {
        "content": [{"type": "text", "text": json.dumps(payload, default=str)}],
        "isError": upstream.status_code >= 400,
        "status_code": upstream.status_code,
    }
    result, _ = guardrails.check_tool_result(name, result)
    from daari.gateway.mcp import (
        DEFAULT_PROTOCOL_VERSION,
        _per_request_protocol_version,
        _stamp_call_result_type,
    )

    protocol = _per_request_protocol_version(body) or DEFAULT_PROTOCOL_VERSION
    result = _stamp_call_result_type(result, protocol)
    outcome = "error" if upstream.status_code >= 400 or result.get("isError") else "ok"
    _record_proxy_call(ctx, tool=name, outcome=outcome)
    log_gateway_event(
        "mcp_openapi_proxy_call",
        {"spec_id": spec_id, "tool": name, "status": upstream.status_code},
    )
    from daari.gateway.cost_headers import modality_response_headers, session_id_from_request

    prompt_chars = len(json.dumps(arguments, sort_keys=True, default=str))
    cost_headers = modality_response_headers(
        settings,
        tier="mcp",
        model="mcp-openapi-proxy",
        prompt_chars=prompt_chars,
        input_tokens=max(0, prompt_chars // 4),
        output_tokens=0,
        cost_usd=0.0,
        session_id=session_id_from_request(request),
        savings=getattr(getattr(ctx, "router", None), "session_savings", None),
    )
    return JSONResponse(result, headers=cost_headers)


def build_mcp_proxy_router() -> APIRouter:
    router = APIRouter()

    @router.post("/mcp/proxy", response_model=None)
    async def mcp_proxy(body: dict[str, Any], request: Request) -> JSONResponse:
        return await handle_proxy(request, body)

    return router
