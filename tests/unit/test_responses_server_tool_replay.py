"""previous_response_id never replays undeclared server-tool blocks (#2402).

LiteLLM 1.108.14 LTS / #50821 patched Claude tool-search history leaking
`server_tool_use` into Anthropic follow-ups. daari rebuilds chains from the
flattened `_conversation` store, so provider-raw server-tool blocks never
reach the next upstream body.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient

from daari.gateway.internal import DaariMeta, InternalRequest, InternalResponse
from daari.router.frontier import FrontierExecutor
from daari.router.router import AppContext
from daari.server.app import create_app
from tests.conftest import META_HEADERS

COMPARE = Path("docs/developer/resources/compare-litellm.md")
COMPARE_SHORT = Path("docs/developer/resources/compare.md")

_FORBIDDEN = (
    "server_tool_use",
    "tool_search_call",
    "tool_search_output",
    "tool_search_tool_result",
    "web_search_call",
    "srvtoolu_",
)


def _app(settings):
    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)
    return application


def _assert_no_server_tool_blocks(payload: dict) -> None:
    blob = json.dumps(payload)
    for needle in _FORBIDDEN:
        assert needle not in blob, f"upstream body leaked {needle}: {blob[:500]}"
    for message in payload.get("messages") or []:
        content = message.get("content") if isinstance(message, dict) else None
        if isinstance(content, list):
            for block in content:
                if isinstance(block, dict):
                    assert block.get("type") not in {
                        "server_tool_use",
                        "tool_search_tool_result",
                        "web_search_tool_result",
                    }


def _server_tool_output_items() -> list[dict]:
    """Anthropic/OpenAI-shaped server-tool items that must not chain-replay."""
    return [
        {
            "type": "web_search_call",
            "id": "ws_poison",
            "status": "completed",
            "action": {"type": "search", "query": "latest headlines"},
        },
        {
            "type": "tool_search_call",
            "id": "tsc_srvtoolu_poison",
            "call_id": "srvtoolu_poison",
            "arguments": {"pattern": "weather"},
            "execution": "server",
            "status": "completed",
        },
        {
            "type": "tool_search_output",
            "id": "tso_poison",
            "tools": [{"type": "function", "name": "get_weather"}],
        },
        {
            "type": "message",
            "id": "msg_search",
            "status": "completed",
            "role": "assistant",
            "content": [
                {
                    "type": "output_text",
                    "text": "Headlines from the web search hop.",
                    "annotations": [],
                }
            ],
        },
    ]


def _enable_frontier(settings, monkeypatch) -> None:
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    settings.frontier.enabled = True
    settings.frontier.base_url = "http://frontier.test/v1"
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")


async def _store_web_search_turn(app, monkeypatch) -> str:
    """POST a Responses turn that escalates web_search and stores server-tool output."""

    async def fake_local(request: InternalRequest) -> InternalResponse:
        raise AssertionError("web_search_options must not answer on local tiers")

    async def fake_l6(
        request: InternalRequest,
        *,
        escalated_from: str,
        local_confidence: float,
    ) -> InternalResponse:
        assert request.sampling.web_search_options
        return InternalResponse(
            content="Headlines from the web search hop.",
            model="gpt-4o-mini",
            daari_meta=DaariMeta(
                tier="L6",
                executor="frontier",
                provider_id="openai",
                latency_ms=12,
                escalated_from=escalated_from,
                confidence=local_confidence,
                warning="web_search_required",
            ),
            output_items=_server_tool_output_items(),
        )

    for tier in ("ollama_l3", "ollama_l4", "ollama_l5"):
        monkeypatch.setattr(getattr(app.state.ctx.router, tier), "execute", fake_local)
    monkeypatch.setattr(app.state.ctx.router.frontier, "execute", fake_l6)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        first = await client.post(
            "/v1/responses",
            json={
                "model": "daari",
                "input": "latest headlines?",
                "web_search_options": {"search_context_size": "low"},
            },
            headers=META_HEADERS,
        )
    assert first.status_code == 200, first.text
    body = first.json()
    assert body["daari_meta"]["warning"] == "web_search_required"
    types = [item["type"] for item in body["output"]]
    assert "web_search_call" in types
    assert "tool_search_call" in types
    return body["id"]


@pytest.mark.asyncio
async def test_followup_after_web_search_escalation_omits_server_tool_blocks(
    settings, monkeypatch
):
    """Store a web_search L6 Responses turn, then chain without tools (#2402)."""
    _enable_frontier(settings, monkeypatch)
    app = _app(settings)
    rid = await _store_web_search_turn(app, monkeypatch)

    captured: dict = {}

    async def fake_followup(request: InternalRequest) -> InternalResponse:
        captured["request"] = request
        captured["openai"] = request.sampling.openai_payload()
        captured["messages"] = [m.model_dump(exclude_none=True) for m in request.messages]
        captured["tools"] = request.tools
        return InternalResponse(
            content="follow-up ok",
            model="llama3.2:3b",
            daari_meta=DaariMeta(tier="L3", executor="ollama", latency_ms=3),
        )

    for tier in ("ollama_l3", "ollama_l4", "ollama_l5"):
        monkeypatch.setattr(getattr(app.state.ctx.router, tier), "execute", fake_followup)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        second = await client.post(
            "/v1/responses",
            json={"model": "daari", "input": "summarize that", "previous_response_id": rid},
            headers=META_HEADERS,
        )

    assert second.status_code == 200, second.text
    assert "openai" in captured
    _assert_no_server_tool_blocks(
        {"messages": captured["messages"], "tools": captured.get("tools")}
    )
    _assert_no_server_tool_blocks(captured["openai"])
    assert not captured.get("tools")
    assert "web_search_options" not in captured["openai"]
    contents = [m.get("content") for m in captured["messages"] if isinstance(m, dict)]
    assert "Headlines from the web search hop." in contents


@pytest.mark.asyncio
async def test_anthropic_l6_followup_never_emits_provider_raw_blocks(settings, monkeypatch):
    """Same chain against the Anthropic-shaped L6 leg never emits server_tool_use."""
    _enable_frontier(settings, monkeypatch)
    app = _app(settings)
    rid = await _store_web_search_turn(app, monkeypatch)

    captured: dict = {}

    async def fake_followup(request: InternalRequest) -> InternalResponse:
        stub = FrontierExecutor(
            api_key="sk-ant-test",
            base_url="https://api.anthropic.com",
            default_model="claude-sonnet-4-0",
            provider="anthropic",
        )
        captured["anthropic"] = stub._anthropic_payload(request, stream=False)
        captured["messages"] = [m.model_dump(exclude_none=True) for m in request.messages]
        return InternalResponse(
            content="follow-up ok",
            model="llama3.2:3b",
            daari_meta=DaariMeta(tier="L3", executor="ollama", latency_ms=3),
        )

    for tier in ("ollama_l3", "ollama_l4", "ollama_l5"):
        monkeypatch.setattr(getattr(app.state.ctx.router, tier), "execute", fake_followup)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        second = await client.post(
            "/v1/responses",
            json={"model": "daari", "input": "and then?", "previous_response_id": rid},
            headers=META_HEADERS,
        )

    assert second.status_code == 200, second.text
    assert "anthropic" in captured
    _assert_no_server_tool_blocks(captured["anthropic"])
    assert "tools" not in captured["anthropic"]
    _assert_no_server_tool_blocks({"messages": captured["messages"]})


def test_compare_notes_litellm_50821_server_tool_replay_immunity():
    text = COMPARE.read_text(encoding="utf-8")
    assert "50821" in text
    assert "1.108.14" in text
    lowered = text.lower()
    assert "server_tool" in lowered or "tool search" in lowered or "tool-search" in lowered
    assert "immune" in lowered
    short = COMPARE_SHORT.read_text(encoding="utf-8")
    assert "compare-litellm" in short
