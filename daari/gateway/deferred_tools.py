"""Deferred tool schema protocol — ``defer_loading`` + tool search (#2392).

OpenRouter Tool Search / Gemini Tool Retrieval parity at the on-box edge:
tools marked ``defer_loading: true`` (or deferred via ``deferred_tools``
control) are withheld from the model until a search tool loads them.
``scope: client`` is rejected with 400 (OpenRouter parity).
"""

from __future__ import annotations

import re
from typing import Any

from daari.gateway.mcp_policy import McpToolPolicy
from daari.gateway.mcp_tool_search import apply_governance

# Responses + Messages search tool type aliases (OpenRouter / Anthropic).
SEARCH_TOOL_TYPES: frozenset[str] = frozenset(
    {
        "openrouter:tool_search",
        "tool_search",
        "tool_search_tool_regex",
        "tool_search_tool_regex_20251119",
    }
)

SEARCH_FUNCTION_NAMES: frozenset[str] = frozenset(
    {
        "tool_search",
        "openrouter_tool_search",
        "openrouter:tool_search",
        "tool_search_tool_regex",
        "tool_search_tool_regex_20251119",
    }
)

_VALID_SCOPES: frozenset[str] = frozenset({"all", "mcp"})
_DEFAULT_MAX_RESULTS = 5
_MAX_RESULTS_CAP = 50
_QUERY_MAX_LEN = 200

# Name patterns that look like a client-side search tool (OpenRouter parity).
_SEARCH_NAME_HINTS = (
    "tool_search",
    "tool-search",
    "toolsearch",
    "search_tools",
    "find_tools",
)


class DeferredToolsError(ValueError):
    """Invalid deferred_tools control — map to HTTP 400."""


def _tool_name(tool: dict[str, Any]) -> str:
    if not isinstance(tool, dict):
        return ""
    name = tool.get("name")
    if isinstance(name, str) and name.strip():
        return name.strip()
    function = tool.get("function")
    if isinstance(function, dict):
        fname = function.get("name")
        if isinstance(fname, str) and fname.strip():
            return fname.strip()
    return ""


def _tool_type(tool: dict[str, Any]) -> str:
    if not isinstance(tool, dict):
        return ""
    return str(tool.get("type") or "").strip()


def _tool_description(tool: dict[str, Any]) -> str:
    if not isinstance(tool, dict):
        return ""
    desc = tool.get("description")
    if isinstance(desc, str):
        return desc
    function = tool.get("function")
    if isinstance(function, dict) and isinstance(function.get("description"), str):
        return function["description"]
    return ""


def _parameters_blob(tool: dict[str, Any]) -> str:
    """Flatten parameter names/descriptions for regex search."""
    params = tool.get("parameters")
    if params is None and isinstance(tool.get("function"), dict):
        params = tool["function"].get("parameters")
    if params is None:
        params = tool.get("input_schema")
    if not isinstance(params, dict):
        return ""
    parts: list[str] = []
    props = params.get("properties")
    if isinstance(props, dict):
        for key, schema in props.items():
            parts.append(str(key))
            if isinstance(schema, dict) and isinstance(schema.get("description"), str):
                parts.append(schema["description"])
    return " ".join(parts)


def is_search_tool(tool: dict[str, Any] | None) -> bool:
    """True when the tool is a deferred-library search tool."""
    if not isinstance(tool, dict):
        return False
    kind = _tool_type(tool)
    if kind in SEARCH_TOOL_TYPES:
        return True
    name = _tool_name(tool).lower()
    if name in {n.lower() for n in SEARCH_FUNCTION_NAMES}:
        return True
    if name.endswith("_search") or name.endswith("-search"):
        return True
    return any(hint in name for hint in _SEARCH_NAME_HINTS)


def is_deferred_flag(tool: dict[str, Any]) -> bool:
    """True when the client marked this tool with ``defer_loading: true``."""
    if not isinstance(tool, dict):
        return False
    if tool.get("defer_loading") is True:
        return True
    function = tool.get("function")
    if isinstance(function, dict) and function.get("defer_loading") is True:
        return True
    return False


def validate_deferred_tools_control(control: dict[str, Any] | None) -> None:
    """Validate ``deferred_tools``; raise ``DeferredToolsError`` on bad scope."""
    if control is None:
        return
    if not isinstance(control, dict):
        raise DeferredToolsError("deferred_tools must be an object")
    scope = control.get("scope")
    if scope is None:
        return
    if not isinstance(scope, str):
        raise DeferredToolsError("deferred_tools.scope must be a string")
    scope_norm = scope.strip().lower()
    if scope_norm == "client":
        raise DeferredToolsError(
            "deferred_tools.scope 'client' is not supported "
            "(OpenRouter parity: use 'all' or 'mcp')"
        )
    if scope_norm not in _VALID_SCOPES:
        raise DeferredToolsError(
            f"deferred_tools.scope must be 'all' or 'mcp', got {scope!r}"
        )


def _is_mcp_shaped(tool: dict[str, Any]) -> bool:
    """MCP tools: ``mcp__*`` names or Responses namespaces outside ``functions``."""
    name = _tool_name(tool)
    if name.startswith("mcp__"):
        return True
    namespace = tool.get("namespace")
    if isinstance(namespace, str) and namespace.strip() and namespace.strip() != "functions":
        return True
    return False


def apply_deferred_tools_control(
    tools: list[dict[str, Any]] | None,
    control: dict[str, Any] | None,
) -> list[dict[str, Any]]:
    """Mark wrappable tools deferred per ``deferred_tools.scope`` (universal-ish).

    ``scope: all`` (default when control present without scope): every non-search
    function tool. ``scope: mcp``: only MCP-shaped tools. Existing explicit
    ``defer_loading`` flags are preserved.
    """
    if not tools:
        return []
    validate_deferred_tools_control(control)
    if control is None:
        return [dict(t) if isinstance(t, dict) else t for t in tools]

    scope = str(control.get("scope") or "all").strip().lower()
    out: list[dict[str, Any]] = []
    for tool in tools:
        if not isinstance(tool, dict):
            out.append(tool)
            continue
        copy = dict(tool)
        if is_search_tool(copy):
            copy.pop("defer_loading", None)
            function = copy.get("function")
            if isinstance(function, dict) and "defer_loading" in function:
                function = dict(function)
                function.pop("defer_loading", None)
                copy["function"] = function
            out.append(copy)
            continue
        if is_deferred_flag(copy):
            out.append(copy)
            continue
        should_defer = scope == "all" or (scope == "mcp" and _is_mcp_shaped(copy))
        if should_defer and _tool_type(copy) in {"", "function"} and _tool_name(copy):
            copy["defer_loading"] = True
        out.append(copy)
    return out


def partition_tools(
    tools: list[dict[str, Any]] | None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Split into (visible-to-model, deferred catalog).

    Search tools are never deferred. Deferred tools are withheld until loaded.
    """
    visible: list[dict[str, Any]] = []
    deferred: list[dict[str, Any]] = []
    for tool in tools or []:
        if not isinstance(tool, dict):
            continue
        if is_search_tool(tool):
            copy = dict(tool)
            copy.pop("defer_loading", None)
            visible.append(copy)
            continue
        if is_deferred_flag(tool):
            deferred.append(dict(tool))
            continue
        visible.append(dict(tool))
    return visible, deferred


def filter_deferred_by_policy(
    deferred: list[dict[str, Any]],
    policy: McpToolPolicy | None,
) -> list[dict[str, Any]]:
    """Apply MCP grants to deferred names — denied tools stay unloadable."""
    return apply_governance(deferred, policy)


def _searchable_text(tool: dict[str, Any]) -> str:
    return " ".join(
        part
        for part in (_tool_name(tool), _tool_description(tool), _parameters_blob(tool))
        if part
    )


def load_tools_by_query(
    deferred: list[dict[str, Any]],
    *,
    query: str,
    max_results: int = _DEFAULT_MAX_RESULTS,
) -> list[dict[str, Any]]:
    """Regex search (case-insensitive) over deferred name/description/args.

    Malformed patterns return an empty list (model can retry) rather than 400.
    """
    if not query or not isinstance(query, str):
        return []
    pattern = query.strip()[:_QUERY_MAX_LEN]
    if not pattern:
        return []
    try:
        compiled = re.compile(pattern, re.IGNORECASE)
    except re.error:
        return []
    cap = max(1, min(int(max_results or _DEFAULT_MAX_RESULTS), _MAX_RESULTS_CAP))
    hits: list[dict[str, Any]] = []
    for tool in deferred:
        if compiled.search(_searchable_text(tool)):
            loaded = dict(tool)
            loaded.pop("defer_loading", None)
            function = loaded.get("function")
            if isinstance(function, dict) and "defer_loading" in function:
                function = dict(function)
                function.pop("defer_loading", None)
                loaded["function"] = function
            hits.append(loaded)
            if len(hits) >= cap:
                break
    return hits


def prepare_model_tools(
    visible: list[dict[str, Any]],
    loaded: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Visible tools first; newly loaded deferred tools appended (cache-stable)."""
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for tool in list(visible) + list(loaded or []):
        if not isinstance(tool, dict):
            continue
        copy = dict(tool)
        copy.pop("defer_loading", None)
        name = _tool_name(copy)
        if name and name in seen:
            continue
        if name:
            seen.add(name)
        out.append(copy)
    return out


def search_tool_openai() -> dict[str, Any]:
    """OpenAI-shaped ``tool_search`` function for local / frontier model hops."""
    return {
        "type": "function",
        "function": {
            "name": "tool_search",
            "description": (
                "Search the deferred tool library by regular expression. "
                "Matched tools become available for subsequent calls."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "Case-insensitive regex matched against tool names and descriptions.",
                    },
                    "max_results": {
                        "type": "integer",
                        "description": "Maximum tools to return (default 5, max 50).",
                    },
                },
                "required": ["query"],
            },
        },
    }


def normalize_search_tools_for_model(
    tools: list[dict[str, Any]] | None,
) -> list[dict[str, Any]]:
    """Replace search-type aliases with the OpenAI ``tool_search`` function tool."""
    if not tools:
        return []
    out: list[dict[str, Any]] = []
    injected = False
    for tool in tools:
        if not isinstance(tool, dict):
            continue
        if is_search_tool(tool) and _tool_type(tool) in SEARCH_TOOL_TYPES:
            if not injected:
                out.append(search_tool_openai())
                injected = True
            continue
        out.append(tool)
    return out


def chat_deferred_dropped_params(
    *,
    tools: list[Any] | None = None,
    deferred_tools: dict[str, Any] | None = None,
) -> list[str]:
    """Honesty list for chat/completions — no silent deferral bridge yet."""
    dropped: list[str] = []
    if deferred_tools is not None:
        dropped.append("deferred_tools")
    for tool in tools or []:
        if not isinstance(tool, dict):
            continue
        if tool.get("defer_loading") is True:
            dropped.append("defer_loading")
            break
        function = tool.get("function")
        if isinstance(function, dict) and function.get("defer_loading") is True:
            dropped.append("defer_loading")
            break
    return dropped


def has_deferred_tools_request(
    tools: list[dict[str, Any]] | None,
    deferred_tools: dict[str, Any] | None,
) -> bool:
    """True when the request opts into deferral via flag or control."""
    if deferred_tools is not None:
        return True
    for tool in tools or []:
        if isinstance(tool, dict) and is_deferred_flag(tool):
            return True
    return False


def resolve_tools_for_model(
    tools: list[dict[str, Any]] | None,
    *,
    deferred_tools: dict[str, Any] | None = None,
    policy: McpToolPolicy | None = None,
    loaded_names: set[str] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Full deferral pipeline for Responses/Messages.

    Returns ``(model_tools, deferred_catalog)`` where ``model_tools`` are ready
    for ``responses_tools_to_openai`` / model hops (search types normalized,
    deferred schemas withheld, previously loaded names re-included).
    """
    validate_deferred_tools_control(deferred_tools)
    scoped = apply_deferred_tools_control(tools, deferred_tools)
    visible, deferred = partition_tools(scoped)
    deferred = filter_deferred_by_policy(deferred, policy)
    previously_loaded: list[dict[str, Any]] = []
    if loaded_names:
        remaining: list[dict[str, Any]] = []
        for tool in deferred:
            if _tool_name(tool) in loaded_names:
                copy = dict(tool)
                copy.pop("defer_loading", None)
                previously_loaded.append(copy)
            else:
                remaining.append(tool)
        deferred = remaining
    visible = normalize_search_tools_for_model(visible)
    # Ensure a search tool exists when anything is deferred.
    if deferred and not any(is_search_tool(t) for t in visible):
        visible = [search_tool_openai(), *visible]
    model_tools = prepare_model_tools(visible, previously_loaded)
    return model_tools, deferred


def parse_tool_search_arguments(raw: Any) -> tuple[str, int]:
    """Parse tool_search call arguments → (query, max_results)."""
    import json

    if isinstance(raw, str):
        try:
            raw = json.loads(raw) if raw.strip() else {}
        except json.JSONDecodeError:
            return raw.strip(), _DEFAULT_MAX_RESULTS
    if not isinstance(raw, dict):
        return "", _DEFAULT_MAX_RESULTS
    query = raw.get("query") or raw.get("pattern") or ""
    max_results = raw.get("max_results", _DEFAULT_MAX_RESULTS)
    try:
        max_results_i = int(max_results)
    except (TypeError, ValueError):
        max_results_i = _DEFAULT_MAX_RESULTS
    return str(query), max_results_i


__all__ = [
    "DeferredToolsError",
    "SEARCH_TOOL_TYPES",
    "apply_deferred_tools_control",
    "chat_deferred_dropped_params",
    "filter_deferred_by_policy",
    "has_deferred_tools_request",
    "is_deferred_flag",
    "is_search_tool",
    "load_tools_by_query",
    "normalize_search_tools_for_model",
    "parse_tool_search_arguments",
    "partition_tools",
    "prepare_model_tools",
    "resolve_tools_for_model",
    "search_tool_openai",
    "validate_deferred_tools_control",
]
