"""Deferred tool schema protocol — defer_loading + tool_search (#2392)."""

from __future__ import annotations

from pathlib import Path

import pytest

from daari.gateway.deferred_tools import (
    DeferredToolsError,
    apply_deferred_tools_control,
    filter_deferred_by_policy,
    is_search_tool,
    load_tools_by_query,
    partition_tools,
    prepare_model_tools,
    search_tool_openai,
    validate_deferred_tools_control,
)
from daari.gateway.mcp_policy import McpToolPolicy

DOC = Path(__file__).resolve().parents[2] / "docs/developer/concepts/clients-and-gateways.md"
MCP_DOC = Path(__file__).resolve().parents[2] / "docs/developer/guides/clients/mcp.md"


def _fn(name: str, *, defer: bool = False, description: str = "", namespace: str = "functions"):
    tool: dict = {
        "type": "function",
        "name": name,
        "description": description or f"Tool {name}",
        "parameters": {"type": "object", "properties": {}},
    }
    if defer:
        tool["defer_loading"] = True
    if namespace != "functions":
        tool["namespace"] = namespace
    return tool


def test_docs_note_openrouter_gemini_parity():
    text = DOC.read_text(encoding="utf-8")
    assert "defer_loading" in text
    assert "tool_search" in text
    assert "OpenRouter" in text
    assert "Gemini" in text or "Interactions" in text
    mcp = MCP_DOC.read_text(encoding="utf-8")
    assert "deferred" in mcp.lower() or "defer_loading" in mcp


def test_is_search_tool_recognizes_aliases():
    assert is_search_tool({"type": "openrouter:tool_search"})
    assert is_search_tool({"type": "tool_search"})
    assert is_search_tool({"type": "tool_search_tool_regex"})
    assert is_search_tool({"type": "tool_search_tool_regex_20251119"})
    assert is_search_tool({"name": "tool_search", "type": "function"})
    assert is_search_tool(
        {"type": "function", "function": {"name": "openrouter_tool_search"}}
    )
    assert not is_search_tool(_fn("get_weather"))


def test_partition_hides_deferred_until_loaded():
    tools = [
        {"type": "openrouter:tool_search"},
        _fn("always_on"),
        _fn("get_weather", defer=True, description="weather in a city"),
        _fn("book_flight", defer=True, description="book flights"),
    ]
    visible, deferred = partition_tools(tools)
    names = {t.get("name") or (t.get("function") or {}).get("name") for t in visible}
    assert "get_weather" not in names
    assert "book_flight" not in names
    assert "always_on" in names
    assert any(is_search_tool(t) for t in visible)
    deferred_names = {t["name"] for t in deferred}
    assert deferred_names == {"get_weather", "book_flight"}


def test_search_loads_by_query():
    deferred = [
        _fn("get_weather", defer=True, description="current weather"),
        _fn("book_flight", defer=True, description="airline tickets"),
        _fn("github_issues_list", defer=True, description="list github issues"),
    ]
    loaded = load_tools_by_query(deferred, query="weather", max_results=5)
    assert [t["name"] for t in loaded] == ["get_weather"]

    loaded_gh = load_tools_by_query(deferred, query="github", max_results=5)
    assert [t["name"] for t in loaded_gh] == ["github_issues_list"]


def test_prepare_model_tools_appends_loaded_after_visible():
    tools = [
        {"type": "tool_search"},
        _fn("ping"),
        _fn("get_weather", defer=True, description="weather"),
    ]
    visible, deferred = partition_tools(tools)
    loaded = load_tools_by_query(deferred, query="weather")
    model_tools = prepare_model_tools(visible, loaded)
    names = [t.get("name") or (t.get("function") or {}).get("name") for t in model_tools]
    assert "ping" in names
    assert names[-1] == "get_weather"
    assert all(not t.get("defer_loading") for t in model_tools if isinstance(t, dict))


def test_scope_mcp_vs_all():
    tools = [
        _fn("local_helper"),
        _fn("mcp__weather__get", description="MCP weather"),
        {**_fn("ns_tool", description="namespaced"), "namespace": "weather"},
    ]
    scoped_all = apply_deferred_tools_control(tools, {"scope": "all"})
    deferred_all = [t for t in scoped_all if t.get("defer_loading")]
    assert {t["name"] for t in deferred_all} == {
        "local_helper",
        "mcp__weather__get",
        "ns_tool",
    }

    scoped_mcp = apply_deferred_tools_control(tools, {"scope": "mcp"})
    deferred_mcp = [t for t in scoped_mcp if t.get("defer_loading")]
    assert {t["name"] for t in deferred_mcp} == {"mcp__weather__get", "ns_tool"}
    assert not next(t for t in scoped_mcp if t["name"] == "local_helper").get("defer_loading")


def test_invalid_scope_client_raises():
    with pytest.raises(DeferredToolsError, match="scope"):
        validate_deferred_tools_control({"scope": "client"})


def test_validate_accepts_all_and_mcp():
    validate_deferred_tools_control({"scope": "all"})
    validate_deferred_tools_control({"scope": "mcp"})
    validate_deferred_tools_control({})
    validate_deferred_tools_control(None)


def test_grants_filter_deferred_names():
    deferred = [
        _fn("allowed_tool", defer=True),
        _fn("denied_tool", defer=True),
    ]
    policy = McpToolPolicy(allow=("allowed_*",), deny=())
    filtered = filter_deferred_by_policy(deferred, policy)
    assert [t["name"] for t in filtered] == ["allowed_tool"]


def test_search_tool_openai_shape():
    entry = search_tool_openai()
    assert entry["type"] == "function"
    assert entry["function"]["name"] == "tool_search"
    assert "query" in (entry["function"]["parameters"].get("properties") or {})


def test_chat_completions_marks_dropped_params():
    from daari.gateway.deferred_tools import chat_deferred_dropped_params

    tools = [
        {
            "type": "function",
            "function": {"name": "x", "parameters": {}, "defer_loading": True},
        }
    ]
    dropped = chat_deferred_dropped_params(tools=tools, deferred_tools={"scope": "all"})
    assert "defer_loading" in dropped
    assert "deferred_tools" in dropped
