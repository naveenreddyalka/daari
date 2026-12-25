"""Hermetic gateway fence for the 2026-11-20/21 overnight wave (#2406).

Pins MCP ``notifications/cancelled`` on abort, spend settlement for
client-abandoned frontier streams, and session pins scoped by conversation
prefix. Same convention as other non-@integration modules under
``tests/integration/``.
"""

from __future__ import annotations

import asyncio
import json
import socket

import httpx
import pytest
from httpx import ASGITransport, AsyncClient

from daari.config.settings import McpServerSettings
from daari.gateway.internal import DaariMeta, InternalRequest, InternalResponse
from daari.router.frontier import FrontierExecutor
from daari.router.router import AppContext
from daari.server.app import create_app
from tests.conftest import META_HEADERS

LONG_PROMPT = "please explain this " + "word " * 300
OTHER_PROMPT = "side quest for the subagent " + "token " * 20


@pytest.fixture(autouse=True)
def _public_dns_for_fake_mcp_hosts(monkeypatch):
    def fake_getaddrinfo(host, port, *args, **kwargs):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port or 0))]

    monkeypatch.setattr("daari.security.egress_url.socket.getaddrinfo", fake_getaddrinfo)


def _app(settings):
    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)
    return application


def _mcp_settings(settings):
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    settings.integrations.mcp_servers = [
        McpServerSettings(id="demo", url="http://mcp.test/rpc", triggers=["@mcp:demo"])
    ]
    return settings


def _patched_async_client(handler):
    class Patched(httpx.AsyncClient):
        def __init__(self, *args, **kwargs):
            kwargs["transport"] = httpx.MockTransport(handler)
            super().__init__(*args, **kwargs)

        async def post(self, url, **kwargs):  # type: ignore[override]
            content = kwargs.get("content")
            if content is None and "json" in kwargs:
                content = json.dumps(kwargs["json"]).encode("utf-8")
            req = httpx.Request("POST", url, headers=kwargs.get("headers"), content=content)
            return await handler(req)

    return Patched


@pytest.mark.asyncio
async def test_mcp_ingress_cancel_relays_and_skips_result(settings, monkeypatch):
    """Client notifications/cancelled stops the in-flight /mcp tools/call (#2265)."""
    app = _app(settings)
    gate = asyncio.Event()
    saw_cancel = asyncio.Event()

    async def blocked_health(*_a, **_k):
        gate.set()
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            saw_cancel.set()
            raise
        from daari.gateway.mcp import MCPQueryResponse

        return MCPQueryResponse(tool="health", result={"status": "ok"})

    monkeypatch.setattr("daari.gateway.mcp._run_tool", blocked_health)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        call_task = asyncio.create_task(
            client.post(
                "/mcp",
                json={
                    "jsonrpc": "2.0",
                    "id": 42,
                    "method": "tools/call",
                    "params": {"name": "health", "arguments": {}},
                },
                headers={**META_HEADERS, "X-Request-ID": "mcp-cancel-42"},
            )
        )
        await asyncio.wait_for(gate.wait(), timeout=2.0)
        for _ in range(50):
            registry = app.state.ctx.mcp_activity
            if registry.get_by_rpc_id(42) is not None or registry.get("mcp-cancel-42"):
                break
            await asyncio.sleep(0.02)

        note = await client.post(
            "/mcp",
            json={
                "jsonrpc": "2.0",
                "method": "notifications/cancelled",
                "params": {"requestId": 42},
            },
            headers=META_HEADERS,
        )
        assert note.status_code == 202
        response = await call_task
        assert response.status_code in {204, 499}
        if response.content:
            body = response.json()
            assert body.get("id") != 42 or "result" not in body
        assert saw_cancel.is_set()


@pytest.mark.asyncio
async def test_mcp_egress_abort_emits_notifications_cancelled(settings, monkeypatch):
    """Aborting a gateway @mcp call POSTs notifications/cancelled downstream (#2265)."""
    _mcp_settings(settings)
    seen: list[dict] = []
    call_started = asyncio.Event()
    release_call = asyncio.Event()

    async def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        seen.append(body)
        method = body.get("method")
        if method == "tools/call":
            call_started.set()
            await release_call.wait()
            return httpx.Response(
                200,
                json={
                    "jsonrpc": "2.0",
                    "id": body.get("id"),
                    "result": {"content": [{"type": "text", "text": "late"}]},
                },
            )
        if method == "notifications/cancelled":
            return httpx.Response(202)
        return httpx.Response(
            200, json={"jsonrpc": "2.0", "id": body.get("id"), "result": {}}
        )

    monkeypatch.setattr(
        "daari.providers.mcp_egress.httpx.AsyncClient", _patched_async_client(handler)
    )
    app = _app(settings)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        call_task = asyncio.create_task(
            client.post(
                "/v1/chat/completions",
                json={
                    "model": "daari",
                    "messages": [
                        {"role": "user", "content": "@mcp:demo slow_tool {\"q\": 1}"}
                    ],
                },
                headers={**META_HEADERS, "X-Daari-No-Cache": "true"},
            )
        )
        await asyncio.wait_for(call_started.wait(), timeout=3.0)
        call_task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await call_task
        release_call.set()
        for _ in range(50):
            if any(b.get("method") == "notifications/cancelled" for b in seen):
                break
            await asyncio.sleep(0.02)

    cancelled = [b for b in seen if b.get("method") == "notifications/cancelled"]
    assert cancelled, f"expected notifications/cancelled, saw {seen!r}"
    tools_call = next(b for b in seen if b.get("method") == "tools/call")
    assert cancelled[0]["params"]["requestId"] == tools_call["id"]
    assert "id" not in cancelled[0]


@pytest.mark.asyncio
async def test_abandoned_frontier_stream_settles_partial_usage(
    settings, tmp_path, monkeypatch
):
    """Client disconnect mid-L6 stream still writes a billed ledger row (#2266)."""
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    settings.usage.enabled = True
    settings.usage.path = str(tmp_path / "usage.sqlite3")
    settings.usage.spend.enabled = True
    settings.usage.spend.path = str(tmp_path / "spend.sqlite3")
    settings.frontier.enabled = True

    class _SlowFrontier(FrontierExecutor):
        def __init__(self) -> None:
            super().__init__(
                base_url="https://api.openai.com/v1",
                default_model="gpt-4o-mini",
                api_key="sk-test",
                provider="openai",
            )
            self.last_stream_input_tokens = None
            self.last_stream_output_tokens = None

        async def execute(self, request, escalated_from=None, local_confidence=None):
            raise AssertionError("buffered escalate must not run")

        async def stream(self, request, escalated_from=None, local_confidence=None):
            for i in range(40):
                await asyncio.sleep(0.02)
                yield f"token-{i} "

    app = _app(settings)
    app.state.ctx.router.frontier = _SlowFrontier()
    app.state.ctx.router.frontier_enabled = True
    app.state.ctx.router.confidence_threshold = 0.99

    async def short_local(request: InternalRequest, **kwargs) -> InternalResponse:
        return InternalResponse(
            content="no",
            model="llama3.2:3b",
            daari_meta=DaariMeta(
                tier="L3", executor="ollama", provider_id="ollama", latency_ms=1
            ),
        )

    async def short_stream(request: InternalRequest, **kwargs):
        yield {"message": {"content": "idk"}}
        yield {"done": True, "done_reason": "stop"}

    for tier in ("ollama", "ollama_l3", "ollama_l4", "ollama_l5"):
        exe = getattr(app.state.ctx.router, tier)
        monkeypatch.setattr(exe, "execute", short_local)
        monkeypatch.setattr(exe, "stream", short_stream)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        async with client.stream(
            "POST",
            "/v1/chat/completions",
            json={
                "model": "daari",
                "stream": True,
                "messages": [
                    {"role": "user", "content": "explain quantum decoherence carefully"}
                ],
            },
            headers={**META_HEADERS, "X-Daari-No-Cache": "true"},
        ) as response:
            assert response.status_code == 200
            seen = 0
            async for line in response.aiter_lines():
                if '"content"' in line:
                    seen += 1
                if seen >= 3:
                    break

    ledger = app.state.ctx.router.usage_ledger
    report = ledger.report(days=1)
    assert report["totals"]["frontier_requests"] >= 1
    spend = ledger.frontier_spend_usd(price_per_1k_tokens=0.002)
    assert spend > 0
    spend_rows = list(
        app.state.ctx.router.spend_ledger.iter_rows(since="2000-01-01T00:00:00+00:00")
    )
    assert spend_rows, "abandoned frontier stream must settle a spend row"
    assert any(float(row.get("cost_usd") or 0) > 0 for row in spend_rows)


def _tier_executor(monkeypatch, router, calls: list[str]) -> None:
    def make(tier: str):
        async def fake_execute(request: InternalRequest, **kwargs) -> InternalResponse:
            calls.append(tier)
            return InternalResponse(
                content="A confident answer with plenty of length to avoid escalation.",
                model=f"model-{tier.lower()}",
                daari_meta=DaariMeta(
                    tier=tier, executor="ollama", provider_id="ollama", latency_ms=1
                ),
            )

        return fake_execute

    monkeypatch.setattr(router.ollama_l3, "execute", make("L3"))
    monkeypatch.setattr(router.ollama_l4, "execute", make("L4"))
    monkeypatch.setattr(router.ollama_l5, "execute", make("L5"))
    monkeypatch.setattr(router.ollama, "execute", make("L3"))


def _tool_continuation(user_text: str) -> list[dict]:
    return [
        {"role": "user", "content": user_text},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": "call_1",
                    "type": "function",
                    "function": {"name": "read_file", "arguments": "{}"},
                }
            ],
        },
        {"role": "tool", "content": "file contents", "tool_call_id": "call_1"},
    ]


@pytest.mark.asyncio
async def test_session_pins_are_scoped_by_conversation_prefix(settings, monkeypatch):
    """Same key/session with different prefixes never share a pin (#2267)."""
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    settings.routing.session_affinity = True
    app = _app(settings)
    calls: list[str] = []
    _tier_executor(monkeypatch, app.state.ctx.router, calls)

    headers = {
        **META_HEADERS,
        "X-Daari-No-Cache": "true",
        "X-Daari-Session": "shared-loop",
    }
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        parent = await client.post(
            "/v1/chat/completions",
            json={
                "model": "daari",
                "messages": [{"role": "user", "content": LONG_PROMPT}],
            },
            headers=headers,
        )
        assert parent.status_code == 200, parent.text
        assert parent.json()["daari_meta"]["tier"] == "L4"

        foreign = await client.post(
            "/v1/chat/completions",
            json={"model": "daari", "messages": _tool_continuation(OTHER_PROMPT)},
            headers=headers,
        )
        assert foreign.status_code == 200, foreign.text
        assert foreign.json()["daari_meta"]["tier"] == "L3"

        pinned = await client.post(
            "/v1/chat/completions",
            json={"model": "daari", "messages": _tool_continuation(LONG_PROMPT)},
            headers=headers,
        )
        assert pinned.status_code == 200, pinned.text
        assert pinned.json()["daari_meta"]["tier"] == "L4"
