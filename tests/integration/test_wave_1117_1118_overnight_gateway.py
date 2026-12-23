"""Hermetic gateway fence for the 2026-11-17/18 overnight wave (#2350).

Pins assistant ``tool_calls`` argument scanning, opt-in system prompt
scan, non-stream L0 skip for ``tool_calls`` replies, and the
coding-router doctor tip. Same convention as other non-@integration
modules under ``tests/integration/``.
"""

from __future__ import annotations

import json

import pytest
from httpx import ASGITransport, AsyncClient

from daari.config.settings import GuardrailRuleSettings, GuardrailSettings, SignalOverrideRule
from daari.gateway.internal import DaariMeta, InternalRequest, InternalResponse
from daari.router.router import AppContext
from daari.server.app import create_app
from daari.setup.doctor import run_doctor
from tests.conftest import META_HEADERS, mock_all_ollama_executors

LEAKED_AWS = "AKIAIOSFODNN7EXAMPLE"
PLAIN = {
    "model": "llama3.2:3b",
    "messages": [{"role": "user", "content": "plain cache fence prompt"}],
}


def _app(settings):
    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)
    return application


def _ok(content: str = "plain cached answer with enough length") -> InternalResponse:
    return InternalResponse(
        content=content,
        model="llama3.2:3b",
        daari_meta=DaariMeta(
            tier="L3",
            executor="ollama",
            provider_id="ollama",
            latency_ms=1,
            confidence=0.9,
        ),
    )


def _tool_call_history(*, secret: str) -> dict:
    args = json.dumps({"path": "/tmp/keys", "token": secret})
    return {
        "model": "llama3.2:3b",
        "messages": [
            {"role": "system", "content": "you are helpful"},
            {"role": "user", "content": "read the key file"},
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": "c1",
                        "type": "function",
                        "function": {"name": "read", "arguments": args},
                    }
                ],
            },
            {"role": "tool", "content": "ok", "tool_call_id": "c1"},
        ],
        "tools": [{"type": "function", "function": {"name": "read", "parameters": {}}}],
    }


def _assistant_args(request: InternalRequest) -> str:
    for message in request.messages:
        if message.role == "assistant" and message.tool_calls:
            call = message.tool_calls[0]
            fn = call.get("function") if isinstance(call, dict) else None
            if isinstance(fn, dict):
                return str(fn.get("arguments") or "")
    return ""


@pytest.mark.asyncio
async def test_scan_tool_results_redacts_assistant_tool_call_secret(settings, monkeypatch):
    """#2233: opt-in scan rewrites secret-bearing assistant tool_calls arguments."""
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    settings.routing.max_tier_for_chat = "L3"
    settings.guardrails = GuardrailSettings(
        enabled=True,
        scan_tool_results=True,
        output_rules=[GuardrailRuleSettings(name="secrets", kind="secret", action="redact")],
    )
    app = _app(settings)
    seen: list[str] = []

    async def fake_execute(request: InternalRequest) -> InternalResponse:
        seen.append(_assistant_args(request))
        return _ok()

    mock_all_ollama_executors(monkeypatch, app.state.ctx.router, fake_execute)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/v1/chat/completions",
            json=_tool_call_history(secret=LEAKED_AWS),
            headers=META_HEADERS,
        )

    assert response.status_code == 200, response.text
    assert seen
    assert LEAKED_AWS not in seen[0]
    assert "<aws_key>" in seen[0]
    parsed = json.loads(seen[0])
    assert parsed["token"] == "<aws_key>"
    assert parsed["path"] == "/tmp/keys"
    assert LEAKED_AWS not in response.text


@pytest.mark.asyncio
async def test_scan_tool_results_blocks_assistant_tool_call_secret(settings, monkeypatch):
    """#2233: secret-bearing tool_calls arguments block at the gateway when opted in."""
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    settings.routing.max_tier_for_chat = "L3"
    settings.guardrails = GuardrailSettings(
        enabled=True,
        scan_tool_results=True,
        block_message="tool args blocked",
        output_rules=[GuardrailRuleSettings(name="secrets", kind="secret", action="block")],
    )
    app = _app(settings)

    async def boom(_request: InternalRequest) -> InternalResponse:
        raise AssertionError("model must not run on tool_calls argument block")

    mock_all_ollama_executors(monkeypatch, app.state.ctx.router, boom)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/v1/chat/completions",
            json=_tool_call_history(secret=LEAKED_AWS),
            headers=META_HEADERS,
        )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["daari_meta"]["tier"] == "guardrail"
    assert body["choices"][0]["message"]["content"] == "tool args blocked"
    assert LEAKED_AWS not in json.dumps(body)


@pytest.mark.asyncio
async def test_scan_tool_results_default_off_leaves_tool_call_secret(settings, monkeypatch):
    """#2233: default-off scan lets assistant tool_calls secrets reach the model."""
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    settings.routing.max_tier_for_chat = "L3"
    settings.guardrails = GuardrailSettings(
        enabled=True,
        scan_tool_results=False,
        output_rules=[GuardrailRuleSettings(name="secrets", kind="secret", action="redact")],
    )
    app = _app(settings)
    seen: list[str] = []

    async def fake_execute(request: InternalRequest) -> InternalResponse:
        seen.append(_assistant_args(request))
        return _ok()

    mock_all_ollama_executors(monkeypatch, app.state.ctx.router, fake_execute)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/v1/chat/completions",
            json=_tool_call_history(secret=LEAKED_AWS),
            headers=META_HEADERS,
        )

    assert response.status_code == 200, response.text
    assert seen and LEAKED_AWS in seen[0]


@pytest.mark.asyncio
async def test_scan_system_dial_flips_system_secret_block(settings, monkeypatch):
    """#2233: system secrets stay unscanned until guardrails.scan_system is on."""
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    settings.routing.max_tier_for_chat = "L3"
    payload = {
        "model": "llama3.2:3b",
        "messages": [
            {"role": "system", "content": f"key={LEAKED_AWS}"},
            {"role": "user", "content": "hello"},
        ],
    }

    settings.guardrails = GuardrailSettings(
        enabled=True,
        scan_system=False,
        input_rules=[GuardrailRuleSettings(name="secrets", kind="secret", action="block")],
    )
    app = _app(settings)
    seen = {"n": 0}

    async def fake_execute(_request: InternalRequest) -> InternalResponse:
        seen["n"] += 1
        return _ok("system scan off still answers with enough length")

    mock_all_ollama_executors(monkeypatch, app.state.ctx.router, fake_execute)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        off = await client.post("/v1/chat/completions", json=payload, headers=META_HEADERS)

    assert off.status_code == 200, off.text
    assert off.json()["daari_meta"]["tier"] != "guardrail"
    assert seen["n"] == 1

    settings.guardrails = GuardrailSettings(
        enabled=True,
        scan_system=True,
        block_message="system blocked",
        input_rules=[GuardrailRuleSettings(name="secrets", kind="secret", action="block")],
    )
    app_on = _app(settings)

    async def boom(_request: InternalRequest) -> InternalResponse:
        raise AssertionError("model must not run when scan_system blocks")

    mock_all_ollama_executors(monkeypatch, app_on.state.ctx.router, boom)
    async with AsyncClient(transport=ASGITransport(app=app_on), base_url="http://test") as client:
        on = await client.post("/v1/chat/completions", json=payload, headers=META_HEADERS)

    assert on.status_code == 200, on.text
    body = on.json()
    assert body["daari_meta"]["tier"] == "guardrail"
    assert body["choices"][0]["message"]["content"] == "system blocked"
    assert LEAKED_AWS not in json.dumps(body)


@pytest.mark.asyncio
async def test_nonstream_tool_calls_reply_misses_l0_plain_text_hits(settings, monkeypatch):
    """#2234: a non-stream tool_calls turn is never served from L0 on the identical follow-up."""
    settings.cache.l0.enabled = True
    settings.cache.l1.enabled = False
    settings.routing.max_tier_for_chat = "L3"
    app = _app(settings)
    seen = {"tool": 0, "text": 0}
    tool_headers = {**META_HEADERS, "X-Daari-Tools": "passthrough"}

    tool_payload = {
        "model": "llama3.2:3b",
        "messages": [{"role": "user", "content": "look something up for the cache fence"}],
        "tools": [{"type": "function", "function": {"name": "lookup", "parameters": {}}}],
    }

    async def fake_execute(request: InternalRequest) -> InternalResponse:
        if request.tools:
            seen["tool"] += 1
            return InternalResponse(
                content="calling tool with enough length",
                model="llama3.2:3b",
                tool_calls=[
                    {
                        "id": "c1",
                        "type": "function",
                        "function": {"name": "lookup", "arguments": "{}"},
                    }
                ],
                finish_reason="tool_calls",
                daari_meta=DaariMeta(
                    tier="L3",
                    executor="ollama",
                    provider_id="ollama",
                    latency_ms=1,
                    confidence=0.9,
                ),
            )
        seen["text"] += 1
        return _ok()

    mock_all_ollama_executors(monkeypatch, app.state.ctx.router, fake_execute)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        first_tool = await client.post(
            "/v1/chat/completions", json=tool_payload, headers=tool_headers
        )
        repeat_tool = await client.post(
            "/v1/chat/completions", json=tool_payload, headers=tool_headers
        )
        first_text = await client.post("/v1/chat/completions", json=PLAIN, headers=META_HEADERS)
        repeat_text = await client.post("/v1/chat/completions", json=PLAIN, headers=META_HEADERS)
        stats = await client.get("/v1/daari/stats")

    assert first_tool.status_code == 200, first_tool.text
    assert repeat_tool.status_code == 200, repeat_tool.text
    assert first_text.status_code == 200, first_text.text
    assert repeat_text.status_code == 200, repeat_text.text
    first_tool_body = first_tool.json()
    repeat_tool_body = repeat_tool.json()
    assert first_tool_body["daari_meta"]["tier"] == "L3"
    assert first_tool_body["choices"][0]["message"]["tool_calls"]
    assert repeat_tool_body["daari_meta"]["tier"] != "L0"
    assert seen["tool"] == 2
    assert first_text.json()["daari_meta"]["tier"] == "L3"
    assert repeat_text.json()["daari_meta"]["tier"] == "L0"
    assert seen["text"] == 1
    assert stats.status_code == 200, stats.text
    snap = stats.json()
    assert snap["tiers"]["L0"]["cache_hits"] >= 1


def test_coding_router_doctor_finding_appears_and_stays_quiet(settings):
    """#2238: doctor tips incomplete coding-router compose and stays silent otherwise."""
    settings.routing.virtual_models = {}
    settings.routing.signal_overrides = [
        SignalOverrideRule(
            id="code-effort",
            match={"category": "code_gen"},
            reasoning_effort="high",
        )
    ]
    rows = run_doctor(settings, httpx_client=None)
    tip = next((row for row in rows if row.name == "coding_router_compose"), None)
    assert tip is not None
    assert tip.optional is True
    assert tip.ok is True
    assert "virtual_models" in tip.detail.lower()

    settings.routing.virtual_models = {"coding": ["L4", "openai/gpt-4o-mini"]}
    quiet = run_doctor(settings, httpx_client=None)
    assert not any(row.name == "coding_router_compose" for row in quiet)

    settings.routing.virtual_models = {}
    settings.routing.signal_overrides = [
        SignalOverrideRule(
            id="img-doc",
            match={"has_images": True},
            category="doc_qa",
        )
    ]
    silent = run_doctor(settings, httpx_client=None)
    assert not any(row.name == "coding_router_compose" for row in silent)
