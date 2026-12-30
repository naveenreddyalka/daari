from __future__ import annotations

import asyncio
import json
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field

from daari import __version__
from daari.enterprise.postgres_audit import audit_log_from_settings
from daari.gateway.base import GatewayAdapter
from daari.gateway.client_errors import request_deadline_response, safe_detail
from daari.gateway.disconnect import ClientDisconnected, await_unless_disconnected
from daari.gateway.internal import InternalRequest, Message, RequestMeta
from daari.gateway.mcp_activity import principal_from_claims, track_awaitable
from daari.gateway.mcp_guardrails import (
    GUARDRAIL_BLOCKED,
    LEGACY_ERROR_CODE,
    McpGuardrails,
    first_rule,
)
from daari.gateway.mcp_policy import (
    CLIENT_DENIED,
    TOOL_DENIED,
    McpServerPolicy,
    McpServerToolSubset,
    McpToolPolicy,
    apply_server_tool_subset_to_meta,
    audit_client_decision,
    audit_tool_call,
    resolve_client_identity,
    resolve_client_policy,
    resolve_policy,
    resolve_server_policy,
    resolve_server_tool_subset,
    server_id_from_provider,
    virtual_key_lacks_mcp_grant,
)
from daari.gateway.mcp_tasks import (
    EVENTS_EXTENSION,
    client_opted_into_tasks,
    create_task_result,
    initialize_capabilities,
    spawn_tool_task,
    tool_should_become_task,
)
from daari.gateway.request_log import log_gateway_event
from daari.gateway.responses_mcp import (
    configured_mcp_server_ids,
    function_name_for,
    parse_mcp_function_name,
)
from daari.providers.mcp_egress import (
    McpEgressProvider,
    McpServerRateLimited,
    record_mcp_server_rate_limit_reject,
)
from daari.router.deadline import (
    RequestDeadlineExceeded,
    bind_request_deadline,
    deadline_active,
    guard_upstream,
    parse_deadline_ms,
    resolve_deadline_seconds,
)
from daari.router.router import AppContext

JSONRPC_VERSION = "2.0"
PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603
# MCP 2026-07-28 reserved range (-32020..-32099); see SEP-2575.
UNSUPPORTED_PROTOCOL_VERSION = -32022
# Mcp-Method / Mcp-Name disagree with JSON-RPC body (#1233).
HEADER_MISMATCH = -32023

DEFAULT_PROTOCOL_VERSION = "2025-03-26"
MODERN_PROTOCOL_VERSION = "2026-07-28"
SUPPORTED_PROTOCOL_VERSIONS = {
    "2024-11-05",
    "2025-03-26",
    "2025-06-18",
    "2025-11-25",
    "2026-07-28",
}
PROTOCOL_VERSION_META_KEY = "io.modelcontextprotocol/protocolVersion"
SERVER_INFO_META_KEY = "io.modelcontextprotocol/serverInfo"

LEGACY_HEADERS = {
    "Deprecation": "true",
    "Link": '</mcp>; rel="successor-version"',
}


def _record_mcp_tool(ctx: AppContext, tool: str, outcome: str) -> None:
    """Bump MCP Prometheus counters when exposition is enabled (#603)."""
    if not getattr(ctx.settings.observability, "prometheus", True):
        return
    metrics = getattr(ctx.router, "metrics", None)
    if metrics is None or not hasattr(metrics, "record_mcp_tool_call"):
        return
    metrics.record_mcp_tool_call(tool=tool.strip().lower() or "unknown", outcome=outcome)


def _record_mcp_grant_denied(ctx: AppContext) -> None:
    """Bump grant fail-closed counter when Prometheus exposition is on (#1390)."""
    if not getattr(ctx.settings.observability, "prometheus", True):
        return
    metrics = getattr(ctx.router, "metrics", None)
    if metrics is None or not hasattr(metrics, "record_mcp_grant_denied"):
        return
    metrics.record_mcp_grant_denied()


class MCPQueryRequest(BaseModel):
    tool: str = Field(default="route")
    input: str | None = None
    model: str | None = None
    args: dict[str, Any] = Field(default_factory=dict)


class MCPQueryResponse(BaseModel):
    ok: bool = True
    tool: str
    result: Any
    daari_meta: dict[str, Any] = Field(default_factory=dict)


def _error(code: str, message: str, *, details: Any = None) -> dict[str, Any]:
    payload: dict[str, Any] = {"code": code, "message": message}
    if details is not None:
        payload["details"] = details
    return payload


def _matches_type(value: Any, expected_type: str) -> bool:
    if expected_type == "string":
        return isinstance(value, str)
    if expected_type == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if expected_type == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if expected_type == "boolean":
        return isinstance(value, bool)
    if expected_type == "object":
        return isinstance(value, dict)
    if expected_type == "array":
        return isinstance(value, list)
    return True


def _validate_input(schema: dict[str, Any], arguments: Any) -> list[dict[str, Any]]:
    errors: list[dict[str, Any]] = []
    if schema.get("type") == "object":
        if not isinstance(arguments, dict):
            return [_error("MCP_ERR_INVALID_ARGUMENTS", "Arguments must be an object.")]
        properties = schema.get("properties") or {}
        required = schema.get("required") or []
        for key in required:
            if key not in arguments:
                errors.append(
                    _error(
                        "MCP_ERR_MISSING_ARGUMENT",
                        f"Missing required argument: {key}",
                        details={"path": key},
                    )
                )
        additional_allowed = schema.get("additionalProperties", True)
        for key, value in arguments.items():
            prop = properties.get(key)
            if prop is None and additional_allowed is False:
                errors.append(
                    _error(
                        "MCP_ERR_UNKNOWN_ARGUMENT",
                        f"Unexpected argument: {key}",
                        details={"path": key},
                    )
                )
                continue
            expected_type = (prop or {}).get("type")
            if expected_type and not _matches_type(value, expected_type):
                errors.append(
                    _error(
                        "MCP_ERR_INVALID_ARGUMENT_TYPE",
                        f"Invalid type for {key}: expected {expected_type}.",
                        details={"path": key, "expected": expected_type},
                    )
                )
    return errors


def _basic_input_schema() -> dict[str, Any]:
    return {
        "type": "object",
        "properties": {"input": {"type": "string"}},
        "additionalProperties": True,
    }


def _empty_input_schema() -> dict[str, Any]:
    return {"type": "object", "properties": {}, "additionalProperties": False}


def _tool_name_for_provider(provider_id: str) -> str | None:
    if provider_id.startswith("integration:"):
        return provider_id.split(":", 1)[1].replace(":", "_")
    if provider_id.startswith("mcp:"):
        return "mcp_" + provider_id.split(":", 1)[1].replace(":", "_")
    return None


def _core_catalog() -> list[dict[str, Any]]:
    basic_output = {
        "type": "object",
        "properties": {"content": {"type": "string"}, "daari_meta": {"type": "object"}},
    }
    return [
        {
            "name": "health",
            "description": "MCP adapter health check",
            "input_schema": _empty_input_schema(),
            "output_schema": {"type": "object", "properties": {"status": {"type": "string"}}},
        },
        {
            "name": "stats",
            "description": "Current daari tier metrics snapshot",
            "input_schema": _empty_input_schema(),
            "output_schema": {"type": "object"},
        },
        {
            "name": "route",
            "description": "Route a prompt through daari's local-first pipeline",
            "input_schema": _basic_input_schema(),
            "output_schema": basic_output,
        },
    ]


def ingress_aggregate_egress_enabled(settings: Any) -> bool:
    integrations = getattr(settings, "integrations", None)
    agg = getattr(integrations, "mcp_aggregate_egress", None)
    return bool(getattr(agg, "enabled", False))


def resolve_aggregated_egress_tool(name: str, settings: Any) -> tuple[str, str] | None:
    """Map `{server_id}__{tool}` to (configured_server_id, upstream_tool)."""
    known = configured_mcp_server_ids(settings)
    if not known:
        return None
    lower_map = {sid.lower(): sid for sid in known}
    parsed = parse_mcp_function_name(name.strip().lower(), frozenset(lower_map))
    if parsed is None:
        return None
    sid_lower, tool = parsed
    return lower_map[sid_lower], tool


def _provider_catalog(ctx: AppContext, *, skip_mcp_providers: bool = False) -> list[dict[str, Any]]:
    tools: list[dict[str, Any]] = []
    seen: set[str] = set()
    for provider_id in ctx.providers.list_ids():
        if skip_mcp_providers and provider_id.startswith("mcp:"):
            continue
        name = _tool_name_for_provider(provider_id)
        if not name or name in seen:
            continue
        seen.add(name)
        tools.append(
            {
                "name": name,
                "description": f"Call configured provider {provider_id}",
                "input_schema": _basic_input_schema(),
                "output_schema": {
                    "type": "object",
                    "properties": {"content": {"type": "string"}, "daari_meta": {"type": "object"}},
                },
                "provider_id": provider_id,
            }
        )
    return tools


def _server_tools_deny(
    server_tools: McpServerToolSubset | None,
    server: str | None,
    egress_tool: str | None,
) -> bool:
    """Per-server tool subset (#1288). A coarse ``mcp_<id>`` stub has no upstream
    tool name yet, so it is hidden only when the subset is empty (fail closed);
    the egress client enforces the parsed tool name at call time."""
    if server_tools is None or server is None or not server_tools.restricts(server):
        return False
    if egress_tool is None:
        return server_tools.for_server(server) == ()
    return not server_tools.allows(server, egress_tool)


def _catalog_item_allowed(
    item: dict[str, Any],
    policy: McpToolPolicy | None,
    server_policy: McpServerPolicy | None,
    server_tools: McpServerToolSubset | None = None,
) -> bool:
    if policy is not None and not policy.allows(item["name"]):
        return False
    sid = server_id_from_provider(item.get("provider_id"))
    if server_policy is not None and sid is not None and not server_policy.allows(sid):
        return False
    if _server_tools_deny(server_tools, sid, item.get("egress_tool")):
        return False
    return True


def _tool_catalog(
    ctx: AppContext,
    policy: McpToolPolicy | None = None,
    server_policy: McpServerPolicy | None = None,
    server_tools: McpServerToolSubset | None = None,
    *,
    skip_mcp_providers: bool | None = None,
) -> list[dict[str, Any]]:
    if skip_mcp_providers is None:
        skip_mcp_providers = ingress_aggregate_egress_enabled(ctx.settings)
    catalog = [
        *_core_catalog(),
        *_provider_catalog(ctx, skip_mcp_providers=skip_mcp_providers),
    ]
    if policy is None and server_policy is None and server_tools is None:
        return catalog
    return [
        item
        for item in catalog
        if _catalog_item_allowed(item, policy, server_policy, server_tools)
    ]


async def _aggregated_egress_catalog(
    ctx: AppContext,
    request: Request | None,
    policy: McpToolPolicy | None,
    server_policy: McpServerPolicy | None,
    server_tools: McpServerToolSubset | None = None,
) -> list[dict[str, Any]]:
    """Fetch per-server egress tools; degrade on failure (#1294)."""
    if not ingress_aggregate_egress_enabled(ctx.settings):
        return []
    known = configured_mcp_server_ids(ctx.settings)
    if not known:
        return []
    meta = _governed_meta(request, ctx, None)
    internal = InternalRequest(
        messages=[Message(role="user", content="")],
        model="",
        meta=meta,
    )
    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    for sid in sorted(known):
        if server_policy is not None and not server_policy.allows(sid):
            continue
        provider = ctx.providers.get(f"mcp:{sid}")
        if not isinstance(provider, McpEgressProvider):
            continue
        catalog, err = await provider.list_tools_catalog(internal)
        if err is not None:
            warning = getattr(err.daari_meta, "warning", None) or err.content or "list failed"
            log_gateway_event(
                "mcp_aggregate_egress_list_failed",
                {"server_id": sid, "warning": str(warning)[:500]},
            )
            continue
        assert catalog is not None
        for entry in catalog:
            upstream = str(entry.get("name") or "").strip()
            if not upstream:
                continue
            namespaced = function_name_for(sid, upstream).lower()
            if namespaced in seen:
                continue
            schema = entry.get("inputSchema") or entry.get("parameters") or _basic_input_schema()
            if not isinstance(schema, dict):
                schema = _basic_input_schema()
            item = {
                "name": namespaced,
                "description": str(entry.get("description") or f"MCP {sid}/{upstream}"),
                "input_schema": schema,
                "output_schema": {
                    "type": "object",
                    "properties": {
                        "content": {"type": "string"},
                        "daari_meta": {"type": "object"},
                    },
                },
                "provider_id": f"mcp:{sid}",
                "egress_tool": upstream,
            }
            if not _catalog_item_allowed(item, policy, server_policy, server_tools):
                continue
            seen.add(namespaced)
            items.append(item)
    return items


def _mcp_list_tools_from_catalog(catalog: list[dict[str, Any]]) -> list[dict[str, Any]]:
    listed: list[dict[str, Any]] = []
    for item in catalog:
        if item["name"] == "health":
            continue
        listed.append(
            {
                "name": item["name"],
                "description": item["description"],
                "inputSchema": item["input_schema"],
            }
        )
    return listed


def _mcp_list_tools(
    ctx: AppContext,
    policy: McpToolPolicy | None = None,
    server_policy: McpServerPolicy | None = None,
) -> list[dict[str, Any]]:
    return _mcp_list_tools_from_catalog(_tool_catalog(ctx, policy, server_policy))


def _list_cache_scope(
    policy: McpToolPolicy | None,
    server_policy: McpServerPolicy | None = None,
    server_tools: McpServerToolSubset | None = None,
) -> str:
    """Kong-style: public only when no ACL allow/deny filters the catalog (#979)."""
    if policy is not None and (policy.allow or policy.deny):
        return "private"
    if server_policy is not None and server_policy.is_restrictive():
        return "private"
    if server_tools is not None and server_tools.is_restrictive():
        return "private"
    return "public"


def _protocol_requires_list_result_type(protocol: str | None) -> bool:
    """MCP list pages gained resultType in 2026-07-28 (Claude Code 2.1.302)."""
    if protocol not in SUPPORTED_PROTOCOL_VERSIONS:
        return False
    return protocol >= MODERN_PROTOCOL_VERSION


def _list_cache_meta(
    ctx: AppContext,
    policy: McpToolPolicy | None,
    server_policy: McpServerPolicy | None,
    server_tools: McpServerToolSubset | None = None,
) -> dict[str, Any]:
    cache = getattr(getattr(ctx.settings, "integrations", None), "mcp_list_cache", None)
    ttl_ms = int(getattr(cache, "ttl_ms", 60_000) or 0)
    if ttl_ms < 0:
        ttl_ms = 0
    return {
        "ttlMs": ttl_ms,
        "cacheScope": _list_cache_scope(policy, server_policy, server_tools),
    }


def _empty_catalog_list(
    key: str,
    ctx: AppContext,
    policy: McpToolPolicy | None,
    server_policy: McpServerPolicy | None,
    protocol: str | None,
) -> dict[str, Any]:
    """resources/list and prompts/list: one page, no cursor (#1730)."""
    payload: dict[str, Any] = {key: []}
    if _protocol_requires_list_result_type(protocol):
        payload["resultType"] = "complete"
        payload["_meta"] = _list_cache_meta(ctx, policy, server_policy)
    return payload


def _skill_list_entries() -> list[dict[str, Any]]:
    from daari.skills.catalog import iter_local_skills, skill_entry_payload

    return [skill_entry_payload(skill) for skill in iter_local_skills()]


def _skills_list_payload(
    ctx: AppContext,
    policy: McpToolPolicy | None,
    server_policy: McpServerPolicy | None,
    protocol: str | None,
) -> dict[str, Any]:
    """SEP-2640 skills/list over on-box flat + AAIF skills (#1965, #1979)."""
    payload: dict[str, Any] = {"skills": _skill_list_entries()}
    if _protocol_requires_list_result_type(protocol):
        payload["resultType"] = "complete"
        meta = _list_cache_meta(ctx, policy, server_policy)
        payload["_meta"] = meta
        payload["ttlMs"] = meta["ttlMs"]
        payload["cacheScope"] = meta["cacheScope"]
    return payload


def _resources_list_payload(
    ctx: AppContext,
    policy: McpToolPolicy | None,
    server_policy: McpServerPolicy | None,
    protocol: str | None,
) -> dict[str, Any]:
    """resources/list including skill:// URIs for local skills (#1965, #1979)."""
    from daari.skills.catalog import iter_local_skills, list_skill_resources

    resources: list[dict[str, Any]] = []
    for skill in iter_local_skills():
        resources.extend(list_skill_resources(skill))
    payload: dict[str, Any] = {"resources": resources}
    if _protocol_requires_list_result_type(protocol):
        payload["resultType"] = "complete"
        payload["_meta"] = _list_cache_meta(ctx, policy, server_policy)
    return payload


def _skills_get_result(params: dict[str, Any]) -> dict[str, Any] | None:
    from daari.skills.catalog import get_local_skill, skill_entry_payload

    raw = params.get("uri") or params.get("name") or params.get("id") or ""
    skill = get_local_skill(str(raw))
    if skill is None:
        return None
    result: dict[str, Any] = {
        "resultType": "complete",
        "skill": skill_entry_payload(skill),
    }
    return result


def _resources_read_result(params: dict[str, Any]) -> dict[str, Any] | None:
    from daari.skills.catalog import read_skill_resource

    uri = str(params.get("uri") or "").strip()
    if not uri.startswith("skill://"):
        return None
    return read_skill_resource(uri)


async def _tools_list_payload(
    ctx: AppContext,
    policy: McpToolPolicy | None = None,
    server_policy: McpServerPolicy | None = None,
    server_tools: McpServerToolSubset | None = None,
    *,
    legacy: bool = False,
    request: Request | None = None,
    protocol: str | None = None,
) -> dict[str, Any]:
    """tools/list body with MCP 2026-07-28 _meta cache hints (#979, #1294, #1730)."""
    catalog = list(_tool_catalog(ctx, policy, server_policy, server_tools))
    if ingress_aggregate_egress_enabled(ctx.settings):
        catalog.extend(
            await _aggregated_egress_catalog(ctx, request, policy, server_policy, server_tools)
        )
    tools = catalog if legacy else _mcp_list_tools_from_catalog(catalog)
    payload: dict[str, Any] = {
        "tools": tools,
        "_meta": _list_cache_meta(ctx, policy, server_policy, server_tools),
    }
    if not legacy and _protocol_requires_list_result_type(protocol):
        payload["resultType"] = "complete"
    return payload


def _legacy(payload: dict[str, Any]) -> JSONResponse:
    return JSONResponse(payload, headers=LEGACY_HEADERS)


def _jsonrpc_result(rpc_id: Any, result: Any) -> dict[str, Any]:
    return {"jsonrpc": JSONRPC_VERSION, "id": rpc_id, "result": result}


def _jsonrpc_error(rpc_id: Any, code: int, message: str, *, data: Any = None) -> dict[str, Any]:
    error: dict[str, Any] = {"code": code, "message": message}
    if data is not None:
        error["data"] = data
    return {"jsonrpc": JSONRPC_VERSION, "id": rpc_id, "error": error}


def _header_body_mismatch(
    rpc_id: Any,
    *,
    header: str,
    header_value: str,
    body_value: str,
) -> dict[str, Any]:
    return _jsonrpc_error(
        rpc_id,
        HEADER_MISMATCH,
        f"{header} does not match JSON-RPC body",
        data={
            "header": header,
            "header_value": header_value,
            "body_value": body_value,
        },
    )


def _check_mcp_routing_headers(
    request: Request,
    *,
    method: str,
    params: dict[str, Any],
    rpc_id: Any,
) -> dict[str, Any] | None:
    """Reject Mcp-Method / Mcp-Name when they disagree with the body (#1233).

    Absent headers remain allowed (backward compatible).
    """
    header_method = (request.headers.get("mcp-method") or "").strip()
    if header_method and header_method != method:
        return _header_body_mismatch(
            rpc_id,
            header="Mcp-Method",
            header_value=header_method,
            body_value=method,
        )
    if method == "tools/call":
        header_name = (request.headers.get("mcp-name") or "").strip()
        body_name = str(params.get("name") or "").strip()
        if header_name and header_name != body_name:
            return _header_body_mismatch(
                rpc_id,
                header="Mcp-Name",
                header_value=header_name,
                body_value=body_name,
            )
    return None


def _wants_sse(request: Request) -> bool:
    accept = (request.headers.get("accept") or "").lower()
    return "text/event-stream" in accept and "application/json" not in accept


def _rpc_response(request: Request, payload: dict[str, Any], *, status_code: int = 200) -> Response:
    if _wants_sse(request) and "error" not in payload:
        body = f"event: message\ndata: {json.dumps(payload)}\n\n"
        return Response(content=body, media_type="text/event-stream", status_code=status_code)
    return JSONResponse(payload, status_code=status_code)


def _text_result(text: str, *, is_error: bool = False) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": text}], "isError": is_error}


def _stamp_call_result_type(result: dict[str, Any], protocol: str | None) -> dict[str, Any]:
    """Call results gained resultType in 2026-07-28 (Claude Code 2.1.302)."""
    if not _protocol_requires_list_result_type(protocol):
        return result
    stamped = dict(result)
    stamped["resultType"] = "complete"
    return stamped


class _Governance:
    """Per-request policy, guardrails and audit sink for the MCP ingress (#277, #317, #1201, #1215)."""

    def __init__(self, request: Request, ctx: AppContext, *, transport: str) -> None:
        self.claims = getattr(request.state, "auth_claims", None)
        self.policy = resolve_policy(self.claims, ctx.settings)
        self.server_policy = resolve_server_policy(self.claims, ctx.settings)
        self.server_tools = resolve_server_tool_subset(self.claims, ctx.settings)
        self.client_policy = resolve_client_policy(self.claims, ctx.settings)
        self._request = request
        self._ctx = ctx
        self._audit = audit_log_from_settings(ctx.settings)
        self.guardrails = McpGuardrails.from_settings(
            ctx.settings,
            audit=self._audit,
            claims=self.claims,
            transport=transport,
            metrics=getattr(ctx, "metrics", None),
        )
        # MCP 2026-07-28 lets infrastructure route/limit on these without
        # parsing JSON-RPC; when a client sends them they govern too.
        self.header_method = (request.headers.get("mcp-method") or "").strip()
        self.header_name = (request.headers.get("mcp-name") or "").strip()
        self.transport = transport

    def _server_and_egress_tool(self, name: str) -> tuple[str | None, str | None]:
        """(server_id, upstream tool) for a catalog name; upstream is None for stubs."""
        catalog = {item["name"]: item for item in _tool_catalog(self._ctx)}
        item = catalog.get(name.strip().lower()) or {}
        sid = server_id_from_provider(item.get("provider_id"))
        if sid is not None:
            return sid, item.get("egress_tool")
        if ingress_aggregate_egress_enabled(self._ctx.settings):
            parsed = resolve_aggregated_egress_tool(name, self._ctx.settings)
            if parsed is not None:
                return parsed
        return None, None

    def _server_for_tool(self, name: str) -> str | None:
        return self._server_and_egress_tool(name)[0]

    def denied_tool(self, name: str) -> tuple[str, str | None] | None:
        """Return (tool, server_id|None) the caller may not call, else None."""
        candidates = [self.header_name] if self.header_method in ("", "tools/call") else []
        candidates.append(name)
        for candidate in candidates:
            if not candidate:
                continue
            tool = candidate.strip().lower()
            server, egress_tool = self._server_and_egress_tool(tool)
            if not self.policy.allows(tool):
                return tool, server
            if server is not None and not self.server_policy.allows(server):
                return tool, server
            if _server_tools_deny(self.server_tools, server, egress_tool):
                return tool, server
        return None

    def check_client(self, params: dict[str, Any] | None, *, method: str) -> str | None:
        """Return denied client identity when client policy rejects the caller (#1215)."""
        if not self.client_policy.is_restrictive():
            return None
        identity = resolve_client_identity(
            params,
            claims=self.claims,
            user_agent=self._request.headers.get("user-agent"),
        )
        if self.client_policy.allows(identity):
            return None
        audit_client_decision(
            self._audit,
            self.claims,
            client=identity,
            decision="deny",
            method=method,
            transport=self.transport,
        )
        return identity or ""

    def audit(self, *, tool: str, decision: str, transport: str, server: str | None = None) -> None:
        audit_tool_call(
            self._audit,
            self.claims,
            tool=tool.strip().lower(),
            decision=decision,
            method="tools/call",
            transport=transport,
            server=server,
        )

    def check(self, name: str, *, transport: str) -> tuple[str, str | None] | None:
        """Audit the call and return (denied tool, server_id) if any."""
        denied = self.denied_tool(name)
        if denied is not None:
            tool, server = denied
            self.audit(tool=tool, decision="deny", transport=transport, server=server)
            if virtual_key_lacks_mcp_grant(self.claims, self._ctx.settings):
                _record_mcp_grant_denied(self._ctx)
            return denied
        server = self._server_for_tool(name)
        self.audit(tool=name, decision="allow", transport=transport, server=server)
        return None

    def tripped_rule(self, name: str, arguments: Any) -> str | None:
        """Run input guardrails over the arguments; return the blocking rule name."""
        result = self.guardrails.check_arguments(name.strip().lower(), arguments)
        return first_rule(result) if result.blocked else None

    def tripped_guardrail(self, name: str, arguments: Any) -> tuple[str, str] | None:
        """Return (rule, denial_text) when input guardrails block (#1994)."""
        tool = name.strip().lower()
        result = self.guardrails.check_arguments(tool, arguments)
        if not result.blocked:
            return None
        rule = first_rule(result)
        denial = self.guardrails.denial_text(
            result,
            legacy=f"Tool call blocked by guardrail {rule}: {tool}",
        )
        return rule, denial

    def guard_tool_result(self, name: str, payload: dict[str, Any]) -> dict[str, Any]:
        return self.guardrails.check_tool_result(name.strip().lower(), payload)[0]

    def guard_legacy(self, tool_response: MCPQueryResponse) -> MCPQueryResponse:
        if not tool_response.ok:
            return tool_response
        result, outcome = self.guardrails.check_legacy_result(
            tool_response.tool, tool_response.result
        )
        if not outcome.hits:
            return tool_response
        return tool_response.model_copy(update={"result": result, "ok": not outcome.blocked})


def _legacy_guardrail_blocked(name: str, rule: str, *, denial: str | None = None) -> JSONResponse:
    message = denial or f"Tool call blocked by guardrail {rule}: {name}"
    payload = MCPQueryResponse(
        ok=False,
        tool="tools/call",
        result={
            "name": name,
            "error": _error(
                LEGACY_ERROR_CODE,
                message,
                details={"tool": name, "rule": rule, "direction": "input"},
            ),
        },
    ).model_dump()
    return JSONResponse(payload, status_code=403, headers=LEGACY_HEADERS)


def _legacy_denied(name: str, server: str | None = None) -> JSONResponse:
    details: dict[str, Any] = {"tool": name}
    if server:
        details["server"] = server
    payload = MCPQueryResponse(
        ok=False,
        tool="tools/call",
        result={
            "name": name,
            "error": _error(
                "MCP_ERR_TOOL_DENIED", f"Tool denied by policy: {name}", details=details
            ),
        },
    ).model_dump()
    return JSONResponse(payload, status_code=403, headers=LEGACY_HEADERS)


def _denial_data(tool: str, server: str | None = None) -> dict[str, Any]:
    data: dict[str, Any] = {"tool": tool}
    if server:
        data["server"] = server
    return data


def _grant_denied_initialize_response(request: Request, rpc_id: Any) -> Response:
    return _rpc_response(
        request,
        _jsonrpc_error(
            rpc_id,
            TOOL_DENIED,
            "MCP initialize denied: virtual key has no MCP grant",
            data={"method": "initialize"},
        ),
        status_code=403,
    )


def _client_denied_response(request: Request, rpc_id: Any, client: str, *, method: str) -> Response:
    label = client or "(unknown)"
    return _rpc_response(
        request,
        _jsonrpc_error(
            rpc_id,
            CLIENT_DENIED,
            f"MCP client denied by policy: {label}",
            data={"client": client or None, "method": method},
        ),
    )


def _negotiate_protocol(params: Any) -> str:
    requested = ""
    if isinstance(params, dict):
        requested = str(params.get("protocolVersion") or "")
    if requested in SUPPORTED_PROTOCOL_VERSIONS:
        return requested
    return DEFAULT_PROTOCOL_VERSION


def _sorted_supported_versions() -> list[str]:
    return sorted(SUPPORTED_PROTOCOL_VERSIONS)


def _server_info() -> dict[str, str]:
    return {"name": "daari", "version": __version__}


def _per_request_protocol_version(params: dict[str, Any] | None) -> str | None:
    """Read modern per-request protocol from params._meta (MCP 2026-07-28)."""
    if not isinstance(params, dict):
        return None
    meta = params.get("_meta")
    if not isinstance(meta, dict):
        return None
    raw = meta.get(PROTOCOL_VERSION_META_KEY)
    if raw is None or raw == "":
        return None
    return str(raw)


def _unsupported_protocol_error(rpc_id: Any, requested: str) -> dict[str, Any]:
    return _jsonrpc_error(
        rpc_id,
        UNSUPPORTED_PROTOCOL_VERSION,
        "Unsupported protocol version",
        data={
            "supported": _sorted_supported_versions(),
            "requested": requested,
        },
    )


async def _collect_upstream_extensions(
    ctx: AppContext,
    request: Request | None,
    server_policy: McpServerPolicy | None,
) -> dict[str, Any]:
    """Merge capabilities.extensions from allowed egress servers (#2368)."""
    known = configured_mcp_server_ids(ctx.settings)
    if not known:
        return {}
    meta = _governed_meta(request, ctx, None)
    internal = InternalRequest(
        messages=[Message(role="user", content="")],
        model="",
        meta=meta,
    )
    merged: dict[str, Any] = {}
    for sid in sorted(known):
        if server_policy is not None and not server_policy.allows(sid):
            continue
        provider = ctx.providers.get(f"mcp:{sid}")
        if not isinstance(provider, McpEgressProvider):
            continue
        extensions = await provider.capture_upstream_extensions(internal)
        for key, value in extensions.items():
            if key not in merged:
                merged[key] = value
    return merged


async def _initialize_capabilities_async(
    ctx: AppContext,
    request: Request | None,
    protocol: str,
    server_policy: McpServerPolicy | None = None,
) -> dict[str, Any]:
    upstream: dict[str, Any] | None = None
    if protocol >= MODERN_PROTOCOL_VERSION:
        upstream = await _collect_upstream_extensions(ctx, request, server_policy)
    return initialize_capabilities(protocol, upstream_extensions=upstream or None)


def _bound_events_provider(
    ctx: AppContext,
    server_policy: McpServerPolicy | None,
) -> McpEgressProvider | None:
    """First allowed egress provider that advertised the events extension."""
    known = configured_mcp_server_ids(ctx.settings)
    for sid in sorted(known):
        if server_policy is not None and not server_policy.allows(sid):
            continue
        provider = ctx.providers.get(f"mcp:{sid}")
        if not isinstance(provider, McpEgressProvider):
            continue
        if EVENTS_EXTENSION in provider.upstream_extensions:
            return provider
    return None


async def _discover_result(
    ctx: AppContext,
    request: Request | None,
    protocol: str | None = None,
    server_policy: McpServerPolicy | None = None,
) -> dict[str, Any]:
    """Build server/discover DiscoverResult (MCP 2026-07-28 / #1213)."""
    version = protocol if protocol in SUPPORTED_PROTOCOL_VERSIONS else MODERN_PROTOCOL_VERSION
    info = _server_info()
    caps = await _initialize_capabilities_async(ctx, request, version, server_policy)
    return {
        "resultType": "complete",
        "supportedVersions": _sorted_supported_versions(),
        "capabilities": caps,
        "serverInfo": info,
        "_meta": {SERVER_INFO_META_KEY: info},
        "ttlMs": 3_600_000,
        "cacheScope": "public",
    }


async def _relay_events_method(
    ctx: AppContext,
    request: Request,
    *,
    method: str,
    params: dict[str, Any],
    rpc_id: Any,
    server_policy: McpServerPolicy | None,
) -> Response:
    """Relay events/list or events/poll through the bound egress server (#2368)."""
    provider = _bound_events_provider(ctx, server_policy)
    if provider is None:
        # Probe once more in case initialize was skipped.
        await _collect_upstream_extensions(ctx, request, server_policy)
        provider = _bound_events_provider(ctx, server_policy)
    if provider is None:
        return _rpc_response(
            request,
            _jsonrpc_error(rpc_id, METHOD_NOT_FOUND, f"Method not found: {method}"),
        )
    meta = _governed_meta(request, ctx, None)
    internal = InternalRequest(
        messages=[Message(role="user", content="")],
        model="",
        meta=meta,
    )
    result, err = await provider.relay_jsonrpc(internal, method=method, params=params)
    log_gateway_event(
        "mcp_events_list" if method == "events/list" else "mcp_events_poll",
        {
            "server_id": provider.server.id,
            "method": method,
            "ok": err is None and isinstance(result, dict) and "error" not in result,
            "cursor": params.get("cursor"),
            "name": params.get("name") if method == "events/poll" else None,
        },
    )
    if err is not None:
        warning = getattr(err.daari_meta, "warning", None) or ""
        if warning == "guardrail_blocked":
            return _rpc_response(
                request,
                _jsonrpc_error(
                    rpc_id,
                    GUARDRAIL_BLOCKED,
                    err.content or "blocked by guardrail",
                    data={"method": method, "direction": "input"},
                ),
            )
        return _rpc_response(
            request,
            _jsonrpc_error(rpc_id, INTERNAL_ERROR, safe_detail(RuntimeError(err.content))[:200]),
        )
    assert result is not None
    if "error" in result:
        upstream_err = result["error"]
        code = int(upstream_err.get("code", INTERNAL_ERROR))
        message = str(upstream_err.get("message") or "upstream error")
        return _rpc_response(
            request,
            _jsonrpc_error(rpc_id, code, message, data=upstream_err.get("data")),
        )
    return _rpc_response(request, _jsonrpc_result(rpc_id, result))


class ModelNotAllowed(Exception):
    """Raised when a virtual-key allowlist rejects the MCP model (#839)."""

    def __init__(self, response: JSONResponse) -> None:
        self.response = response
        super().__init__("model_not_allowed")


def _governed_meta(
    request: Request | None, ctx: AppContext, deadline_ms: int | None
) -> RequestMeta:
    """Build RequestMeta with virtual-key claims (tier_cap, cache_scope, key/team)."""
    meta = RequestMeta(deadline_ms=deadline_ms)
    if request is None:
        return meta
    from daari.providers.mcp_token_exchange import bearer_from_authorization
    from daari.server.auth import apply_auth_claims_to_meta

    claims = getattr(request.state, "auth_claims", None)
    apply_auth_claims_to_meta(
        meta,
        claims,
        model_groups=getattr(ctx.settings, "model_groups", None),
    )
    apply_server_tool_subset_to_meta(meta, claims, ctx.settings)
    meta.authorization_bearer = bearer_from_authorization(request.headers.get("authorization"))
    return meta


def _resolve_tool_model(
    ctx: AppContext,
    model: str | None,
    call_args: dict[str, Any],
) -> str:
    arg_model = call_args.get("model")
    if isinstance(arg_model, str) and arg_model.strip():
        return arg_model.strip()
    if model and str(model).strip():
        return str(model).strip()
    return ctx.settings.models.l3


def _enforce_mcp_model(
    request: Request | None, ctx: AppContext, meta: RequestMeta, model: str
) -> None:
    if request is None:
        return
    from daari.gateway.model_access import reject_disallowed_model, reject_retired_model

    denied = reject_disallowed_model(request, model, ctx.settings, meta)
    if denied is not None:
        raise ModelNotAllowed(denied)
    retired = reject_retired_model(request, model, ctx.settings)
    if retired is not None:
        raise ModelNotAllowed(retired)


def _meter_mcp_tool_call(
    ctx: AppContext,
    request: Request | None,
    *,
    tool: str,
    call_input: str | None,
    model: str,
    provider_id: str | None = None,
    daari_meta: dict[str, Any] | None = None,
) -> None:
    """Write usage (and spend when hooked) for non-route MCP tools/call (#1202).

    The `route` tool already meters via ``router.route`` → ``_ledger_record``.
    """
    name = tool.strip().lower()
    if name == "route":
        return
    router = getattr(ctx, "router", None)
    usage = getattr(router, "usage_ledger", None) if router is not None else None
    if usage is None:
        return
    prompt = call_input or ""
    prompt_chars = len(prompt)
    input_tokens = max(0, prompt_chars // 4)
    completion_chars = 0
    output_tokens = 0
    reported_cost = 0.0
    tier = "mcp"
    provider = provider_id or f"mcp:{name}"
    meta = daari_meta or {}
    if meta.get("tier"):
        tier = str(meta["tier"])
    if meta.get("provider_id"):
        provider = str(meta["provider_id"])
    if meta.get("cost_usd") is not None:
        try:
            reported_cost = float(meta["cost_usd"] or 0.0)
        except (TypeError, ValueError):
            reported_cost = 0.0
    client_id = None
    user_id = None
    key_id = ""
    team_id = ""
    if request is not None:
        claims = getattr(request.state, "auth_claims", None)
        if claims is not None and getattr(claims, "kind", None) == "virtual":
            client_id = getattr(claims, "client_id", None) or getattr(claims, "key_id", None)
            key_id = str(getattr(claims, "key_id", None) or "")
            virtual_key = getattr(claims, "virtual_key", None)
            if virtual_key is not None:
                team_id = str(getattr(virtual_key, "team_id", None) or "")
                if not client_id:
                    client_id = getattr(virtual_key, "client_id", None) or key_id
    spend_ledger = getattr(router, "spend_ledger", None)
    if spend_ledger is not None and getattr(spend_ledger, "enabled", False):
        from daari.observability.spend import SpendContext, bind_spend_context

        settings = getattr(ctx, "settings", None)
        usage_settings = getattr(settings, "usage", None)
        fallback = float(getattr(usage_settings, "frontier_price_per_1k_tokens", 0.002) or 0.002)
        pricing = getattr(router, "pricing", None)
        if pricing is None and settings is not None:
            pricing = getattr(settings, "pricing", None)
        bind_spend_context(
            SpendContext(
                key_id=key_id,
                team_id=team_id,
                client_id=str(client_id or ""),
                user_id=str(user_id or "").strip(),
                request_id=str(getattr(request.state, "request_id", None) or "") if request else "",
                requested_model=model,
                pricing=pricing,
                fallback_per_1k=fallback,
                reported_cost=reported_cost,
            )
        )
    usage.record(
        tier=tier,
        cache_hit=False,
        prompt_chars=prompt_chars,
        completion_chars=completion_chars,
        client_id=client_id,
        user_id=user_id,
        model=model,
        provider=provider,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        reported_cost=reported_cost,
    )


async def _run_tool(
    ctx: AppContext,
    name: str,
    call_input: str | None,
    call_args: dict[str, Any],
    *,
    model: str | None,
    request: Request | None = None,
) -> MCPQueryResponse:
    normalized = name.strip().lower()
    if normalized == "health":
        response = MCPQueryResponse(tool=normalized, result={"status": "ok", "adapter": "mcp"})
        _meter_mcp_tool_call(
            ctx,
            request,
            tool=normalized,
            call_input=call_input,
            model=_resolve_tool_model(ctx, model, call_args),
        )
        return response

    if normalized == "stats":
        response = MCPQueryResponse(tool=normalized, result=ctx.metrics.snapshot())
        _meter_mcp_tool_call(
            ctx,
            request,
            tool=normalized,
            call_input=call_input,
            model=_resolve_tool_model(ctx, model, call_args),
        )
        return response

    catalog_by_name = {item["name"]: item for item in _tool_catalog(ctx)}
    catalog_item = catalog_by_name.get(normalized) or {}
    provider_id = catalog_item.get("provider_id")
    egress_tool = catalog_item.get("egress_tool")
    aggregated = None
    if egress_tool is None and ingress_aggregate_egress_enabled(ctx.settings):
        aggregated = resolve_aggregated_egress_tool(normalized, ctx.settings)
        if aggregated is not None:
            provider_id = f"mcp:{aggregated[0]}"
            egress_tool = aggregated[1]
    resolved_model = _resolve_tool_model(ctx, model, call_args)
    deadline_ms = None
    if request is not None:
        deadline_ms = parse_deadline_ms(request.headers.get("x-daari-deadline-ms"))
    meta = _governed_meta(request, ctx, deadline_ms)
    if provider_id or normalized == "route":
        _enforce_mcp_model(request, ctx, meta, resolved_model)

    async def _await_work(coro: Any) -> Any:
        if request is None:
            return await coro
        return await await_unless_disconnected(
            request,
            coro,
            metrics=ctx.metrics,
            phase="mcp",
            model=resolved_model,
        )

    if provider_id and egress_tool:
        provider = ctx.providers.get(provider_id)
        if not isinstance(provider, McpEgressProvider):
            return MCPQueryResponse(
                ok=False,
                tool=normalized,
                result={
                    "error": _error(
                        "MCP_ERR_PROVIDER_NOT_FOUND",
                        f"Provider not found: {provider_id}",
                    )
                },
            )
        internal = InternalRequest(
            messages=[Message(role="user", content=call_input or "")],
            model=resolved_model,
            meta=meta,
        )
        provider_result = await _await_work(
            provider.call_tool(internal, tool=str(egress_tool), arguments=call_args)
        )
        response = MCPQueryResponse(
            ok=provider_result.daari_meta.warning is None,
            tool=normalized,
            result={"content": provider_result.content},
            daari_meta=provider_result.daari_meta.model_dump(),
        )
        _meter_mcp_tool_call(
            ctx,
            request,
            tool=normalized,
            call_input=call_input,
            model=resolved_model,
            provider_id=provider_id,
            daari_meta=response.daari_meta,
        )
        return response

    if provider_id:
        provider = ctx.providers.get(provider_id)
        if provider is None:
            return MCPQueryResponse(
                ok=False,
                tool=normalized,
                result={
                    "error": _error(
                        "MCP_ERR_PROVIDER_NOT_FOUND", f"Provider not found: {provider_id}"
                    )
                },
            )
        internal = InternalRequest(
            messages=[Message(role="user", content=call_input or "")],
            model=resolved_model,
            meta=meta,
        )
        provider_result = await _await_work(provider.execute(internal))
        response = MCPQueryResponse(
            ok=provider_result.daari_meta.warning is None,
            tool=normalized,
            result={"content": provider_result.content},
            daari_meta=provider_result.daari_meta.model_dump(),
        )
        _meter_mcp_tool_call(
            ctx,
            request,
            tool=normalized,
            call_input=call_input,
            model=resolved_model,
            provider_id=provider_id,
            daari_meta=response.daari_meta,
        )
        return response

    if normalized != "route":
        return MCPQueryResponse(
            ok=False,
            tool=normalized,
            result={"error": _error("MCP_ERR_UNKNOWN_TOOL", f"Unsupported tool: {normalized}")},
        )

    route_input = call_input or call_args.get("prompt") or ""
    internal = InternalRequest(
        messages=[Message(role="user", content=route_input)],
        model=resolved_model,
        meta=meta,
    )
    routed = await _await_work(ctx.router.route(internal))
    return MCPQueryResponse(
        tool=normalized,
        result={"content": routed.content},
        daari_meta=routed.daari_meta.model_dump(),
    )


def _deadline_seconds_for_request(request: Request, ctx: AppContext) -> float | None:
    header_ms = parse_deadline_ms(request.headers.get("x-daari-deadline-ms"))
    return resolve_deadline_seconds(
        header_ms,
        getattr(ctx.settings.upstream, "request_deadline_seconds", None),
    )


async def _run_tool_with_deadline(
    ctx: AppContext,
    name: str,
    call_input: str | None,
    call_args: dict[str, Any],
    *,
    model: str | None,
    request: Request,
    rpc_id: Any = None,
) -> MCPQueryResponse:
    """Bind wall-clock budget for tools/call, then run the tool (#827)."""

    async def _inner() -> MCPQueryResponse:
        seconds = _deadline_seconds_for_request(request, ctx)
        if seconds is not None and not deadline_active():
            with bind_request_deadline(seconds, metrics=ctx.metrics):
                guard_upstream("mcp")
                return await _run_tool(
                    ctx, name, call_input, call_args, model=model, request=request
                )
        return await _run_tool(ctx, name, call_input, call_args, model=model, request=request)

    registry = getattr(ctx, "mcp_activity", None)
    if registry is None:
        return await _inner()
    request_id = str(getattr(request.state, "request_id", None) or "")
    key_id, principal = principal_from_claims(getattr(request.state, "auth_claims", None))
    try:
        return await track_awaitable(
            registry,
            _inner(),
            request_id=request_id,
            key_id=key_id,
            principal=principal,
            method="tools/call",
            tool_name=name.strip().lower() if name else None,
            rpc_id=rpc_id,
        )
    except asyncio.CancelledError:
        # Admin force-abort / notifications/cancelled / ASGI cancel — 499.
        raise ClientDisconnected() from None


def _handle_notifications_cancelled(ctx: AppContext, params: dict[str, Any]) -> Response:
    """Honor MCP ``notifications/cancelled`` for an in-flight JSON-RPC id (#2265)."""
    request_id = params.get("requestId")
    registry = getattr(ctx, "mcp_activity", None)
    if registry is not None and request_id is not None:
        registry.abort_by_rpc_id(request_id)
    # Unknown / finished ids are ignored without error (spec).
    return Response(status_code=202)


def _client_disconnected_response() -> JSONResponse:
    return JSONResponse(
        status_code=499,
        content={
            "error": {
                "type": "client_disconnected",
                "message": "client disconnected.",
            }
        },
    )


def _token_exchange_error_response(
    request: Request, rpc_id: Any, tool_response: MCPQueryResponse
) -> Response | None:
    """Map OBO exchange failures to HTTP 401/502 (#1319)."""
    from daari.providers.mcp_token_exchange import (
        WARNING_EXCHANGE_FAILED,
        WARNING_MISSING_SUBJECT,
        WARNING_SSRF,
    )

    warning = (tool_response.daari_meta or {}).get("warning")
    if warning == WARNING_MISSING_SUBJECT:
        return JSONResponse(
            _jsonrpc_error(
                rpc_id,
                INVALID_REQUEST,
                "MCP token exchange requires an Authorization bearer",
            ),
            status_code=401,
        )
    if warning in {WARNING_EXCHANGE_FAILED, WARNING_SSRF}:
        return JSONResponse(
            _jsonrpc_error(rpc_id, INTERNAL_ERROR, "MCP token exchange failed"),
            status_code=502,
        )
    return None


def _mcp_server_rate_limited_response(
    exc: McpServerRateLimited,
    *,
    request: Request | None = None,
) -> JSONResponse:
    """HTTP 429 for per-server egress rpm/tpm ceilings (#1620 / #1654)."""
    ctx = None
    if request is not None:
        state = getattr(getattr(request, "app", None), "state", None)
        ctx = getattr(state, "ctx", None) if state is not None else None
    metrics = getattr(ctx, "metrics", None) if ctx is not None else None
    if metrics is None and ctx is not None:
        metrics = getattr(getattr(ctx, "router", None), "metrics", None)
    settings = getattr(ctx, "settings", None) if ctx is not None else None
    record_mcp_server_rate_limit_reject(exc, metrics=metrics, settings=settings)
    decision = exc.decision
    scope = getattr(decision, "scope", None) or "rate"
    bucket = getattr(decision, "bucket", None) or f"mcp_server:{exc.server_id}"
    headers = decision.headers() if hasattr(decision, "headers") else {}
    return JSONResponse(
        status_code=429,
        content={
            "error": {
                "type": "rate_limit_error",
                "message": f"{bucket} {scope} limit exceeded.",
            }
        },
        headers=headers,
    )


def _tool_call_result_payload(name: str, tool_response: MCPQueryResponse) -> dict[str, Any]:
    if not tool_response.ok:
        result = tool_response.result
        if isinstance(result, dict) and "error" in result:
            return _text_result(json.dumps(result["error"]), is_error=True)
        if isinstance(result, dict) and "content" in result:
            # Egress policy denials arrive as content + daari_meta.warning (#1288).
            return _text_result(str(result.get("content") or ""), is_error=True)
        return _text_result(json.dumps(result), is_error=True)
    if name.strip().lower() == "stats":
        text = json.dumps(tool_response.result)
    elif isinstance(tool_response.result, dict) and "content" in tool_response.result:
        text = str(tool_response.result.get("content") or "")
    else:
        text = json.dumps(tool_response.result)
    return _text_result(text)


async def _handle_tasks_get(
    ctx: AppContext, request: Request, rpc_id: Any, params: dict[str, Any]
) -> Response:
    store = getattr(ctx, "mcp_task_store", None)
    task_id = str(params.get("taskId") or params.get("task_id") or "").strip()
    if store is None or not task_id:
        return _rpc_response(
            request,
            _jsonrpc_error(rpc_id, INVALID_PARAMS, "Missing taskId"),
        )
    task = store.get(task_id)
    if task is None:
        return _rpc_response(
            request,
            _jsonrpc_error(rpc_id, INVALID_PARAMS, f"Unknown taskId: {task_id}"),
        )
    if hasattr(store, "_record"):
        store._record("polled", tool=task.tool, task_id=task.task_id)
    return _rpc_response(request, _jsonrpc_result(rpc_id, _public_task_result(store, task, params)))


async def _handle_tasks_update(
    ctx: AppContext, request: Request, rpc_id: Any, params: dict[str, Any]
) -> Response:
    """Report current state (input-required flow minimum for #289)."""
    store = getattr(ctx, "mcp_task_store", None)
    task_id = str(params.get("taskId") or params.get("task_id") or "").strip()
    if store is None or not task_id:
        return _rpc_response(
            request,
            _jsonrpc_error(rpc_id, INVALID_PARAMS, "Missing taskId"),
        )
    task = store.get(task_id)
    if task is None:
        return _rpc_response(
            request,
            _jsonrpc_error(rpc_id, INVALID_PARAMS, f"Unknown taskId: {task_id}"),
        )
    # Input-required acknowledgement: echo status; no mutation required for MVP.
    return _rpc_response(request, _jsonrpc_result(rpc_id, _public_task_result(store, task, params)))


async def _handle_tasks_cancel(
    ctx: AppContext, request: Request, rpc_id: Any, params: dict[str, Any]
) -> Response:
    store = getattr(ctx, "mcp_task_store", None)
    task_id = str(params.get("taskId") or params.get("task_id") or "").strip()
    if store is None or not task_id:
        return _rpc_response(
            request,
            _jsonrpc_error(rpc_id, INVALID_PARAMS, "Missing taskId"),
        )
    task = store.request_cancel(task_id)
    if task is None:
        return _rpc_response(
            request,
            _jsonrpc_error(rpc_id, INVALID_PARAMS, f"Unknown taskId: {task_id}"),
        )
    return _rpc_response(request, _jsonrpc_result(rpc_id, _public_task_result(store, task, params)))


def _public_task_result(store: Any, task: Any, params: dict[str, Any]) -> dict[str, Any]:
    """Stamp resultType on task results for protocol >= 2026-07-28 (#1765)."""
    protocol = _per_request_protocol_version(params) or DEFAULT_PROTOCOL_VERSION
    return _stamp_call_result_type(store.as_public(task), protocol)


class MCPGatewayAdapter(GatewayAdapter):
    id = "mcp"

    def router(self) -> APIRouter:
        router = APIRouter()

        @router.post("/v1/mcp/query", response_model=None)
        async def mcp_query(body: MCPQueryRequest, request: Request) -> JSONResponse:
            ctx: AppContext = request.app.state.ctx
            tool = body.tool.strip().lower()
            governance = _Governance(request, ctx, transport="rest")
            catalog_by_name = {item["name"]: item for item in _tool_catalog(ctx)}

            if tool in {"tools/list", "list_tools"}:
                if virtual_key_lacks_mcp_grant(governance.claims, ctx.settings):
                    _record_mcp_grant_denied(ctx)
                return _legacy(
                    MCPQueryResponse(
                        tool="tools/list",
                        result=await _tools_list_payload(
                            ctx,
                            governance.policy,
                            governance.server_policy,
                            governance.server_tools,
                            legacy=True,
                            request=request,
                        ),
                    ).model_dump()
                )

            if tool in {"tools/call", "call_tool"}:
                name = str(
                    body.args.get("name") or body.args.get("tool") or body.input or ""
                ).strip()
                if not name:
                    return _legacy(
                        MCPQueryResponse(
                            ok=False,
                            tool="tools/call",
                            result={
                                "error": _error(
                                    "MCP_ERR_MISSING_TOOL_NAME", "Missing tool name in tools/call."
                                )
                            },
                        ).model_dump()
                    )
                arguments = body.args.get("arguments") or {}
                if not isinstance(arguments, dict):
                    return _legacy(
                        MCPQueryResponse(
                            ok=False,
                            tool="tools/call",
                            result={
                                "error": _error(
                                    "MCP_ERR_INVALID_ARGUMENTS",
                                    "tools/call.arguments must be an object.",
                                )
                            },
                        ).model_dump()
                    )
                normalized_name = name.strip().lower()
                denied = governance.check(normalized_name, transport="rest")
                if denied is not None:
                    denied_tool, denied_server = denied
                    _record_mcp_tool(ctx, denied_tool, "deny")
                    return _legacy_denied(denied_tool, denied_server)
                schema = (catalog_by_name.get(normalized_name) or {}).get("input_schema")
                if schema is not None:
                    validation_errors = _validate_input(schema, arguments)
                    if validation_errors:
                        return _legacy(
                            MCPQueryResponse(
                                ok=False,
                                tool="tools/call",
                                result={
                                    "name": normalized_name,
                                    "error": _error(
                                        "MCP_ERR_SCHEMA_VALIDATION",
                                        "Tool input validation failed.",
                                        details=validation_errors,
                                    ),
                                },
                            ).model_dump()
                        )
                tripped = governance.tripped_guardrail(normalized_name, arguments)
                if tripped is not None:
                    rule, denial = tripped
                    _record_mcp_tool(ctx, normalized_name, "guardrail")
                    return _legacy_guardrail_blocked(normalized_name, rule, denial=denial)
                try:
                    tool_response = governance.guard_legacy(
                        await _run_tool_with_deadline(
                            ctx,
                            name,
                            arguments.get("input"),
                            arguments,
                            model=body.model,
                            request=request,
                        )
                    )
                except ModelNotAllowed as exc:
                    return exc.response
                except McpServerRateLimited as exc:
                    return _mcp_server_rate_limited_response(exc, request=request)
                except ClientDisconnected:
                    return _client_disconnected_response()
                except RequestDeadlineExceeded as exc:
                    return request_deadline_response(exc)
                _record_mcp_tool(
                    ctx,
                    tool_response.tool or normalized_name,
                    "ok" if tool_response.ok else "error",
                )
                return _legacy(
                    MCPQueryResponse(
                        ok=tool_response.ok,
                        tool="tools/call",
                        result={
                            "name": tool_response.tool,
                            "result": tool_response.result,
                            "daari_meta": tool_response.daari_meta,
                        },
                        daari_meta=tool_response.daari_meta,
                    ).model_dump()
                )

            denied = governance.check(tool, transport="rest")
            if denied is not None:
                denied_tool, denied_server = denied
                _record_mcp_tool(ctx, denied_tool, "deny")
                return _legacy_denied(denied_tool, denied_server)
            tripped = governance.tripped_guardrail(tool, {"input": body.input, **body.args})
            if tripped is not None:
                rule, denial = tripped
                _record_mcp_tool(ctx, tool, "guardrail")
                return _legacy_guardrail_blocked(tool, rule, denial=denial)
            try:
                response = governance.guard_legacy(
                    await _run_tool_with_deadline(
                        ctx, tool, body.input, body.args, model=body.model, request=request
                    )
                )
            except ModelNotAllowed as exc:
                return exc.response
            except McpServerRateLimited as exc:
                return _mcp_server_rate_limited_response(exc, request=request)
            except ClientDisconnected:
                return _client_disconnected_response()
            except RequestDeadlineExceeded as exc:
                return request_deadline_response(exc)
            _record_mcp_tool(ctx, response.tool or tool, "ok" if response.ok else "error")
            return _legacy(response.model_dump())

        @router.post("/mcp")
        async def mcp_jsonrpc(request: Request) -> Response:
            raw = await request.body()
            try:
                message = json.loads(raw.decode("utf-8") or "null")
            except (UnicodeDecodeError, json.JSONDecodeError):
                return JSONResponse(
                    _jsonrpc_error(None, PARSE_ERROR, "Parse error"),
                    status_code=400,
                )
            if not isinstance(message, dict):
                return JSONResponse(
                    _jsonrpc_error(None, INVALID_REQUEST, "Invalid Request"),
                    status_code=400,
                )
            if message.get("jsonrpc") != JSONRPC_VERSION or not message.get("method"):
                return JSONResponse(
                    _jsonrpc_error(message.get("id"), INVALID_REQUEST, "Invalid Request"),
                    status_code=400,
                )

            method = str(message["method"])
            rpc_id = message.get("id")
            params = message.get("params") if isinstance(message.get("params"), dict) else {}
            ctx: AppContext = request.app.state.ctx
            if "id" not in message:
                if method == "notifications/cancelled":
                    return _handle_notifications_cancelled(ctx, params)
                return Response(status_code=202)

            mismatch = _check_mcp_routing_headers(
                request, method=method, params=params, rpc_id=rpc_id
            )
            if mismatch is not None:
                return JSONResponse(mismatch, status_code=400)

            # Modern clients declare version per request in _meta; reject unknown
            # revisions with UnsupportedProtocolVersion before method dispatch.
            requested_meta = _per_request_protocol_version(params)
            if requested_meta is not None and requested_meta not in SUPPORTED_PROTOCOL_VERSIONS:
                return _rpc_response(request, _unsupported_protocol_error(rpc_id, requested_meta))

            governance = _Governance(request, ctx, transport="jsonrpc")
            try:
                governed_methods = {
                    "server/discover",
                    "initialize",
                    "tools/list",
                    "tools/call",
                }
                if method in governed_methods:
                    denied_client = governance.check_client(params, method=method)
                    if denied_client is not None:
                        return _client_denied_response(
                            request, rpc_id, denied_client, method=method
                        )
                if method == "server/discover":
                    return _rpc_response(
                        request,
                        _jsonrpc_result(
                            rpc_id,
                            await _discover_result(
                                ctx,
                                request,
                                requested_meta,
                                governance.server_policy,
                            ),
                        ),
                    )
                if method == "initialize":
                    if virtual_key_lacks_mcp_grant(governance.claims, ctx.settings):
                        _record_mcp_grant_denied(ctx)
                        return _grant_denied_initialize_response(request, rpc_id)
                    protocol = _negotiate_protocol(params)
                    caps = await _initialize_capabilities_async(
                        ctx, request, protocol, governance.server_policy
                    )
                    return _rpc_response(
                        request,
                        _jsonrpc_result(
                            rpc_id,
                            {
                                "protocolVersion": protocol,
                                "capabilities": caps,
                                "serverInfo": _server_info(),
                            },
                        ),
                    )
                if method == "ping":
                    return _rpc_response(request, _jsonrpc_result(rpc_id, {}))
                if method == "tools/list":
                    if virtual_key_lacks_mcp_grant(governance.claims, ctx.settings):
                        _record_mcp_grant_denied(ctx)
                    return _rpc_response(
                        request,
                        _jsonrpc_result(
                            rpc_id,
                            await _tools_list_payload(
                                ctx,
                                governance.policy,
                                governance.server_policy,
                                governance.server_tools,
                                request=request,
                                protocol=requested_meta or DEFAULT_PROTOCOL_VERSION,
                            ),
                        ),
                    )
                if method == "resources/list":
                    if virtual_key_lacks_mcp_grant(governance.claims, ctx.settings):
                        _record_mcp_grant_denied(ctx)
                    return _rpc_response(
                        request,
                        _jsonrpc_result(
                            rpc_id,
                            _resources_list_payload(
                                ctx,
                                governance.policy,
                                governance.server_policy,
                                requested_meta or DEFAULT_PROTOCOL_VERSION,
                            ),
                        ),
                    )
                if method == "resources/read":
                    if virtual_key_lacks_mcp_grant(governance.claims, ctx.settings):
                        _record_mcp_grant_denied(ctx)
                    read_result = _resources_read_result(params)
                    if read_result is None:
                        return _rpc_response(
                            request,
                            _jsonrpc_error(
                                rpc_id,
                                INVALID_PARAMS,
                                "Unknown or unsupported resource uri",
                            ),
                        )
                    return _rpc_response(request, _jsonrpc_result(rpc_id, read_result))
                if method == "skills/list":
                    if virtual_key_lacks_mcp_grant(governance.claims, ctx.settings):
                        _record_mcp_grant_denied(ctx)
                    return _rpc_response(
                        request,
                        _jsonrpc_result(
                            rpc_id,
                            _skills_list_payload(
                                ctx,
                                governance.policy,
                                governance.server_policy,
                                requested_meta or DEFAULT_PROTOCOL_VERSION,
                            ),
                        ),
                    )
                if method == "skills/get":
                    if virtual_key_lacks_mcp_grant(governance.claims, ctx.settings):
                        _record_mcp_grant_denied(ctx)
                    get_result = _skills_get_result(params)
                    if get_result is None:
                        return _rpc_response(
                            request,
                            _jsonrpc_error(
                                rpc_id,
                                INVALID_PARAMS,
                                "Unknown skill",
                            ),
                        )
                    return _rpc_response(request, _jsonrpc_result(rpc_id, get_result))
                if method == "events/list":
                    if virtual_key_lacks_mcp_grant(governance.claims, ctx.settings):
                        _record_mcp_grant_denied(ctx)
                        return _rpc_response(
                            request,
                            _jsonrpc_result(
                                rpc_id,
                                {"resultType": "complete", "events": []},
                            ),
                        )
                    return await _relay_events_method(
                        ctx,
                        request,
                        method="events/list",
                        params=params,
                        rpc_id=rpc_id,
                        server_policy=governance.server_policy,
                    )
                if method == "events/poll":
                    if virtual_key_lacks_mcp_grant(governance.claims, ctx.settings):
                        _record_mcp_grant_denied(ctx)
                        return _rpc_response(
                            request,
                            _jsonrpc_result(
                                rpc_id,
                                {
                                    "resultType": "complete",
                                    "events": [],
                                    "cursor": params.get("cursor"),
                                    "hasMore": False,
                                },
                            ),
                        )
                    return await _relay_events_method(
                        ctx,
                        request,
                        method="events/poll",
                        params=params,
                        rpc_id=rpc_id,
                        server_policy=governance.server_policy,
                    )
                if method in {"events/stream", "events/subscribe"}:
                    return _rpc_response(
                        request,
                        _jsonrpc_error(
                            rpc_id,
                            INTERNAL_ERROR,
                            (
                                f"{method} is not supported yet; "
                                "poll delivery (events/list + events/poll) only "
                                "(SEP-3415 follow-up)"
                            ),
                            data={"method": method, "supported": ["poll"]},
                        ),
                    )
                if method == "prompts/list":
                    return _rpc_response(
                        request,
                        _jsonrpc_result(
                            rpc_id,
                            _empty_catalog_list(
                                "prompts",
                                ctx,
                                governance.policy,
                                governance.server_policy,
                                requested_meta or DEFAULT_PROTOCOL_VERSION,
                            ),
                        ),
                    )
                if method == "tasks/get":
                    return await _handle_tasks_get(ctx, request, rpc_id, params)
                if method == "tasks/update":
                    return await _handle_tasks_update(ctx, request, rpc_id, params)
                if method == "tasks/cancel":
                    return await _handle_tasks_cancel(ctx, request, rpc_id, params)
                if method == "tools/call":
                    call_protocol = requested_meta or DEFAULT_PROTOCOL_VERSION
                    name = str(params.get("name") or "").strip()
                    if not name:
                        return _rpc_response(
                            request,
                            _jsonrpc_error(rpc_id, INVALID_PARAMS, "Missing tool name"),
                        )
                    arguments = params.get("arguments") or {}
                    if not isinstance(arguments, dict):
                        return _rpc_response(
                            request,
                            _jsonrpc_error(rpc_id, INVALID_PARAMS, "arguments must be an object"),
                        )
                    denied = governance.check(name, transport="jsonrpc")
                    if denied is not None:
                        denied_tool, denied_server = denied
                        _record_mcp_tool(ctx, denied_tool, "deny")
                        return _rpc_response(
                            request,
                            _jsonrpc_error(
                                rpc_id,
                                TOOL_DENIED,
                                f"Tool denied by policy: {denied_tool}",
                                data=_denial_data(denied_tool, denied_server),
                            ),
                        )
                    catalog_by_name = {item["name"]: item for item in _tool_catalog(ctx)}
                    schema = (catalog_by_name.get(name.strip().lower()) or {}).get("input_schema")
                    if schema is not None:
                        validation_errors = _validate_input(schema, arguments)
                        if validation_errors:
                            return _rpc_response(
                                request,
                                _jsonrpc_result(
                                    rpc_id,
                                    _stamp_call_result_type(
                                        _text_result(json.dumps(validation_errors), is_error=True),
                                        call_protocol,
                                    ),
                                ),
                            )
                    normalized_name = name.strip().lower()
                    tripped = governance.tripped_guardrail(normalized_name, arguments)
                    if tripped is not None:
                        rule, denial = tripped
                        _record_mcp_tool(ctx, normalized_name, "guardrail")
                        return _rpc_response(
                            request,
                            _jsonrpc_error(
                                rpc_id,
                                GUARDRAIL_BLOCKED,
                                denial,
                                data={"tool": normalized_name, "rule": rule, "direction": "input"},
                            ),
                        )
                    task_cfg = ctx.settings.integrations.mcp_tasks
                    store = getattr(ctx, "mcp_task_store", None)
                    if (
                        task_cfg.enabled
                        and store is not None
                        and client_opted_into_tasks(params)
                        and tool_should_become_task(
                            name,
                            long_running_tools=list(task_cfg.long_running_tools),
                            threshold_ms=int(task_cfg.threshold_ms),
                        )
                    ):
                        task = store.create(tool=name.strip().lower())

                        async def _runner() -> dict[str, Any]:
                            # Do not bind disconnect cancellation to the
                            # tools/call request — it already completed with
                            # taskId; await_unless_disconnected would race
                            # and mark the background task failed.
                            tool_response = await _run_tool(
                                ctx,
                                name,
                                arguments.get("input"),
                                arguments,
                                model=None,
                                request=None,
                            )
                            _record_mcp_tool(
                                ctx,
                                name,
                                "ok" if tool_response.ok else "error",
                            )
                            return governance.guard_tool_result(
                                name, _tool_call_result_payload(name, tool_response)
                            )

                        await spawn_tool_task(store, task, _runner)
                        return _rpc_response(
                            request,
                            _jsonrpc_result(rpc_id, create_task_result(task)),
                        )
                    tool_response = await _run_tool_with_deadline(
                        ctx,
                        name,
                        arguments.get("input"),
                        arguments,
                        model=None,
                        request=request,
                        rpc_id=rpc_id,
                    )
                    exchange_err = _token_exchange_error_response(request, rpc_id, tool_response)
                    if exchange_err is not None:
                        _record_mcp_tool(ctx, name, "error")
                        return exchange_err
                    _record_mcp_tool(ctx, name, "ok" if tool_response.ok else "error")
                    payload = _stamp_call_result_type(
                        governance.guard_tool_result(
                            name, _tool_call_result_payload(name, tool_response)
                        ),
                        call_protocol,
                    )
                    return _rpc_response(request, _jsonrpc_result(rpc_id, payload))
                return _rpc_response(
                    request,
                    _jsonrpc_error(rpc_id, METHOD_NOT_FOUND, f"Method not found: {method}"),
                )
            except ModelNotAllowed as exc:
                return exc.response
            except McpServerRateLimited as exc:
                return _mcp_server_rate_limited_response(exc, request=request)
            except ClientDisconnected:
                return _client_disconnected_response()
            except RequestDeadlineExceeded as exc:
                return request_deadline_response(exc)
            except Exception as exc:  # noqa: BLE001 — JSON-RPC must not leak a 500
                return _rpc_response(
                    request,
                    _jsonrpc_error(rpc_id, INTERNAL_ERROR, safe_detail(exc)[:200]),
                )

        return router
