"""Hermetic gateway fence for the 2026-11-26/11-28 tenancy and wire wave (#2544).

Pins exclusive / byok-only refusal (no shared-pool 200), trusted-custom-host
refusal on a private frontier URL, MCP Events list/poll smoke, the GPT-6.2
Ultrafast allowlist pricing pin, Seed-TTS catalog discovery, and batch
annotation round-trip. Sibling features have landed, so this module uses no
skip / xfail markers. Same convention as other non-@integration modules under
``tests/integration/``.
"""

from __future__ import annotations

import json
import socket

import httpx
import pytest
from httpx import ASGITransport, AsyncClient

from daari.auth.virtual_keys import VirtualKeyStore
from daari.config.settings import FrontierProviderConfig, McpServerSettings, Settings
from daari.gateway.batches import STATUS_COMPLETED, BatchStore
from daari.gateway.cost_headers import COST_HEADER
from daari.gateway.files import FileStore
from daari.gateway.internal import DaariMeta, InternalRequest, InternalResponse
from daari.gateway.mcp_tasks import EVENTS_EXTENSION
from daari.pricing import cost_usd
from daari.router.router import AppContext
from daari.server.app import create_app
from tests.conftest import META_HEADERS, mock_all_ollama_executors

LONG_PROMPT = (
    "Provide a thorough architectural comparison of Raft and Paxos "
    "consensus protocols with failure mode analysis."
)
SHARED_LEAK = "leaked org shared slot"
GPT62_SOL = "gpt-6.2-sol"
ULTRAFAST_TOKENS = (100_000, 10_000)
SEED_TTS = "bytedance-seed/seed-tts-3-0"
SEED_TTS_ALIAS = "seed-tts-3-0"
FILE_ANNOTATION = {
    "type": "file",
    "file": {
        "hash": "abc123",
        "name": "report.pdf",
        "content": [{"type": "text", "text": "Quarterly revenue grew 12%."}],
    },
}
URL_CITATION = {
    "type": "url_citation",
    "url_citation": {
        "url": "https://openrouter.ai/docs",
        "title": "OpenRouter docs",
        "start_index": 0,
        "end_index": 42,
    },
}


def _app(settings: Settings):
    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)
    return application


async def _short_local(request: InternalRequest) -> InternalResponse:
    return InternalResponse(
        content="no",
        model="llama3.2:3b",
        daari_meta=DaariMeta(
            tier="L3",
            executor="ollama",
            provider_id="ollama",
            latency_ms=1,
            confidence=0.1,
        ),
    )


def _enable_l6_pool(settings, tmp_path, providers: list[FrontierProviderConfig]) -> None:
    settings.server.api_key = "master-secret"
    settings.server.virtual_keys.enabled = True
    settings.server.virtual_keys.path = str(tmp_path / "vk.sqlite3")
    settings.frontier.enabled = True
    settings.frontier.confidence_threshold = 0.99
    settings.frontier.providers = providers
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False


def _wire_store(application, store: VirtualKeyStore) -> None:
    application.state.virtual_key_store = store
    application.state.ctx.virtual_key_store = store


def _shared_slot_ok(seen: list[str], slot_id: str):
    async def _ok(request, *, escalated_from, local_confidence):
        seen.append(slot_id)
        return InternalResponse(
            content=SHARED_LEAK,
            model="claude-opus-4",
            daari_meta=DaariMeta(
                tier="L6",
                executor="frontier",
                provider_id=slot_id,
            ),
        )

    return _ok


def _bound_slot_401(seen: list[str], slot_id: str, url: str):
    async def _fail(request, *, escalated_from, local_confidence):
        seen.append(slot_id)
        req = httpx.Request("POST", url)
        raise httpx.HTTPStatusError(
            "401", request=req, response=httpx.Response(401, request=req)
        )

    return _fail


def _assert_no_shared_pool_200(response, seen: list[str], *, dialect: str) -> None:
    """Fail loudly if exclusive / byok-only let the shared slot answer 200."""
    leaked = response.status_code == 200 and SHARED_LEAK in response.text
    assert not leaked, (
        f"{dialect} shared-pool fallthrough returned 200: {response.text}"
    )
    assert "anthropic-shared" not in seen


@pytest.mark.asyncio
async def test_exclusive_byok_miss_refuses_without_shared_pool_200(
    settings, tmp_path, monkeypatch
):
    """Exclusive BYOK 401 must not succeed via another slot's shared key (#2510)."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-org-anth")
    _enable_l6_pool(
        settings,
        tmp_path,
        [
            FrontierProviderConfig(
                id="anthropic-byok",
                base_url="https://api.anthropic.com",
                model="claude-sonnet-4",
                keys=["sk-org-anth"],
            ),
            FrontierProviderConfig(
                id="anthropic-shared",
                base_url="https://api.anthropic.com",
                model="claude-opus-4",
                keys=["sk-org-anth"],
            ),
        ],
    )
    store = VirtualKeyStore(settings.virtual_keys_path)
    created = store.create(
        "exclusive-user",
        frontier_api_key="sk-tenant-revoked",
        frontier_is_exclusive=True,
    )
    application = _app(settings)
    _wire_store(application, store)
    mock_all_ollama_executors(monkeypatch, application.state.ctx.router, _short_local)

    seen: list[str] = []
    pool = application.state.ctx.router.frontier
    pool.slots[0].executor.execute = _bound_slot_401(  # type: ignore[method-assign]
        seen, "anthropic-byok", "https://api.anthropic.com/v1/messages"
    )
    pool.slots[1].executor.execute = _shared_slot_ok(  # type: ignore[method-assign]
        seen, "anthropic-shared"
    )

    async with AsyncClient(
        transport=ASGITransport(app=application), base_url="http://test"
    ) as client:
        response = await client.post(
            "/v1/chat/completions",
            json={
                "model": "daari",
                "messages": [{"role": "user", "content": LONG_PROMPT}],
            },
            headers={
                **META_HEADERS,
                "Authorization": f"Bearer {created.plaintext}",
                "X-Daari-Tier-Override": "L6",
            },
        )

    _assert_no_shared_pool_200(response, seen, dialect="exclusive")
    assert seen == ["anthropic-byok"]
    if response.status_code == 200:
        # Chat may keep the local L3 answer after the exclusive miss; shared L6
        # content must never land as a 200.
        body = response.json()
        assert body["daari_meta"]["tier"] == "L3"
        assert body["choices"][0]["message"]["content"] != SHARED_LEAK
    else:
        assert "exclusive" in response.text.lower()
    snap = application.state.ctx.metrics.snapshot(include_histograms=True)[
        "frontier_binding"
    ]
    assert snap.get("key:exclusive_miss") == 1


@pytest.mark.asyncio
async def test_byok_only_miss_refuses_without_shared_pool_200(
    settings, tmp_path, monkeypatch
):
    """byok-only 401 must not succeed via the same-provider shared slot (#2541)."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-org-anth")
    _enable_l6_pool(
        settings,
        tmp_path,
        [
            FrontierProviderConfig(
                id="anthropic-byok",
                base_url="https://api.anthropic.com",
                model="claude-sonnet-4",
                keys=["sk-org-anth"],
            ),
            FrontierProviderConfig(
                id="anthropic-shared",
                base_url="https://api.anthropic.com",
                model="claude-opus-4",
                keys=["sk-org-anth"],
            ),
        ],
    )
    store = VirtualKeyStore(settings.virtual_keys_path)
    created = store.create(
        "byok-user",
        frontier_api_key="sk-tenant-revoked",
        frontier_is_byok_only=True,
    )
    application = _app(settings)
    _wire_store(application, store)
    mock_all_ollama_executors(monkeypatch, application.state.ctx.router, _short_local)

    seen: list[str] = []
    pool = application.state.ctx.router.frontier
    pool.slots[0].executor.execute = _bound_slot_401(  # type: ignore[method-assign]
        seen, "anthropic-byok", "https://api.anthropic.com/v1/messages"
    )
    pool.slots[1].executor.execute = _shared_slot_ok(  # type: ignore[method-assign]
        seen, "anthropic-shared"
    )

    async with AsyncClient(
        transport=ASGITransport(app=application), base_url="http://test"
    ) as client:
        response = await client.post(
            "/v1/chat/completions",
            json={
                "model": "daari",
                "messages": [{"role": "user", "content": LONG_PROMPT}],
            },
            headers={
                **META_HEADERS,
                "Authorization": f"Bearer {created.plaintext}",
                "X-Daari-Tier-Override": "L6",
            },
        )

    _assert_no_shared_pool_200(response, seen, dialect="byok-only")
    assert seen == ["anthropic-byok"]
    if response.status_code == 200:
        body = response.json()
        assert body["daari_meta"]["tier"] == "L3"
        assert body["choices"][0]["message"]["content"] != SHARED_LEAK
    else:
        assert (
            "byok_only" in response.text.lower() or "byok-only" in response.text.lower()
        )
    snap = application.state.ctx.metrics.snapshot(include_histograms=True)[
        "frontier_binding"
    ]
    assert snap.get("key:byok_only_skip") == 1
    assert snap.get("key:byok_only_miss") == 1


@pytest.mark.asyncio
async def test_trusted_custom_host_refuses_private_frontier_url(settings, monkeypatch):
    """Unallowlisted private / metadata frontier URLs fail closed with 403 (#2529)."""
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    monkeypatch.delenv("TRUSTED_CUSTOM_HOSTS", raising=False)
    settings.frontier.enabled = True
    settings.frontier.base_url = "http://169.254.169.254/v1"
    settings.frontier.trusted_custom_hosts = []
    settings.frontier.confidence_threshold = 0.99
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    application = _app(settings)
    mock_all_ollama_executors(monkeypatch, application.state.ctx.router, _short_local)

    async with AsyncClient(
        transport=ASGITransport(app=application), base_url="http://test"
    ) as client:
        response = await client.post(
            "/v1/chat/completions",
            json={
                "model": "daari",
                "messages": [{"role": "user", "content": LONG_PROMPT}],
            },
            headers=META_HEADERS,
        )
    assert response.status_code == 403, response.text
    assert "blocked" in response.text.lower()
    assert response.status_code != 200


def _events_upstream():
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode())
        method = body.get("method")
        rpc_id = body.get("id", 1)
        if method == "initialize":
            return httpx.Response(
                200,
                json={
                    "jsonrpc": "2.0",
                    "id": rpc_id,
                    "result": {
                        "protocolVersion": "2026-07-28",
                        "capabilities": {
                            "extensions": {EVENTS_EXTENSION: {"listChanged": False}}
                        },
                        "serverInfo": {"name": "upstream-events", "version": "0"},
                    },
                },
            )
        if method == "events/list":
            return httpx.Response(
                200,
                json={
                    "jsonrpc": "2.0",
                    "id": rpc_id,
                    "result": {
                        "resultType": "complete",
                        "events": [
                            {
                                "name": "email.received",
                                "delivery": ["poll"],
                                "inputSchema": {"type": "object"},
                                "payloadSchema": {"type": "object"},
                            }
                        ],
                        "nextCursor": body.get("params", {}).get("cursor"),
                    },
                },
            )
        if method == "events/poll":
            return httpx.Response(
                200,
                json={
                    "jsonrpc": "2.0",
                    "id": rpc_id,
                    "result": {
                        "resultType": "complete",
                        "events": [],
                        "cursor": body.get("params", {}).get("cursor")
                        or "opaque-cursor-1",
                        "hasMore": False,
                        "nextPollMs": 5000,
                    },
                },
            )
        return httpx.Response(
            200,
            json={
                "jsonrpc": "2.0",
                "id": rpc_id,
                "error": {"code": -32601, "message": f"unknown {method}"},
            },
        )

    return handler


@pytest.mark.asyncio
async def test_mcp_events_list_and_poll_smoke(settings, monkeypatch):
    """Ingress /mcp relays events/list and events/poll with opaque cursors (#2368)."""

    def fake_getaddrinfo(host, port, *args, **kwargs):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port or 0))]

    monkeypatch.setattr("daari.security.egress_url.socket.getaddrinfo", fake_getaddrinfo)
    settings.integrations.mcp_servers = [
        McpServerSettings(id="demo", url="http://mcp.test/rpc"),
    ]
    seen: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content.decode()))
        return _events_upstream()(request)

    class Patched(httpx.AsyncClient):
        def __init__(self, *args, **kwargs):
            kwargs["transport"] = httpx.MockTransport(handler)
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", Patched)
    application = _app(settings)

    async def _rpc(client, method, params=None, rpc_id=1):
        body: dict = {"jsonrpc": "2.0", "id": rpc_id, "method": method}
        if params is not None:
            body["params"] = params
        return await client.post("/mcp", json=body, headers=META_HEADERS)

    async with AsyncClient(
        transport=ASGITransport(app=application), base_url="http://test"
    ) as client:
        init = await _rpc(
            client,
            "initialize",
            {
                "protocolVersion": "2026-07-28",
                "capabilities": {},
                "clientInfo": {"name": "wave-fence", "version": "0"},
            },
        )
        listed = await _rpc(client, "events/list", {"cursor": "page-token-a"}, rpc_id=2)
        polled = await _rpc(
            client,
            "events/poll",
            {
                "name": "email.received",
                "arguments": {"from": "*@example.com"},
                "cursor": "opaque-from-client",
            },
            rpc_id=3,
        )

    caps = init.json()["result"]["capabilities"]
    assert EVENTS_EXTENSION in caps.get("extensions", {})
    assert listed.status_code == 200
    assert listed.json()["result"]["events"][0]["name"] == "email.received"
    assert listed.json()["result"]["nextCursor"] == "page-token-a"
    assert polled.status_code == 200
    assert polled.json()["result"]["cursor"] == "opaque-from-client"
    assert [b["params"]["cursor"] for b in seen if b.get("method") == "events/list"] == [
        "page-token-a"
    ]
    poll_calls = [b for b in seen if b.get("method") == "events/poll"]
    assert poll_calls[0]["params"]["cursor"] == "opaque-from-client"


@pytest.mark.asyncio
async def test_ultrafast_allowlist_pricing_pin(settings, monkeypatch):
    """GPT-6.2 Sol stays on the Ultrafast allowlist and bills the 3× promo (#2375)."""
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    settings.frontier.enabled = True
    settings.frontier.confidence_threshold = 0.99
    settings.frontier.model = GPT62_SOL
    settings.models.speed_lifecycle_as_of = "2026-12-24"
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "id": "chatcmpl-uf",
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": "fast"},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {
                    "prompt_tokens": ULTRAFAST_TOKENS[0],
                    "completion_tokens": ULTRAFAST_TOKENS[1],
                    "total_tokens": sum(ULTRAFAST_TOKENS),
                },
            },
        )

    application = _app(settings)
    from daari.router.frontier import FrontierExecutor

    application.state.ctx.router.frontier = FrontierExecutor(
        base_url="https://api.openai.com/v1",
        default_model=GPT62_SOL,
        api_key="sk-test",
        provider="openai",
        transport=httpx.MockTransport(handler),
    )
    application.state.ctx.router.frontier_enabled = True
    mock_all_ollama_executors(monkeypatch, application.state.ctx.router, _short_local)

    fallback = float(settings.usage.frontier_price_per_1k_tokens or 0.002)
    standard = cost_usd(
        GPT62_SOL,
        ULTRAFAST_TOKENS[0],
        ULTRAFAST_TOKENS[1],
        settings.pricing,
        fallback_per_1k=fallback,
    )
    expected = cost_usd(
        GPT62_SOL,
        ULTRAFAST_TOKENS[0],
        ULTRAFAST_TOKENS[1],
        settings.pricing,
        fallback_per_1k=fallback,
        service_tier="ultrafast",
    )
    assert expected == pytest.approx(standard * 3.0)

    async with AsyncClient(
        transport=ASGITransport(app=application), base_url="http://test"
    ) as client:
        card = await client.get(f"/v1/models/{GPT62_SOL}", headers=META_HEADERS)
        unsupported = await client.get("/v1/models/gpt-4o-mini", headers=META_HEADERS)
        billed = await client.post(
            "/v1/chat/completions",
            json={
                "model": GPT62_SOL,
                "messages": [{"role": "user", "content": LONG_PROMPT}],
                "service_tier": "ultrafast",
            },
            headers={
                **META_HEADERS,
                "X-Daari-No-Cache": "true",
                "X-Daari-Tier-Override": "L6",
            },
        )

    assert card.status_code == 200, card.text
    assert card.json()["service_tier"]["ultrafast"]["supported"] is True
    assert unsupported.status_code == 200
    assert "service_tier" not in unsupported.json()
    assert billed.status_code == 200, billed.text
    assert billed.json()["daari_meta"]["tier"] == "L6"
    assert float(billed.json()["daari_meta"]["cost_usd"]) == pytest.approx(expected)
    assert float(billed.headers[COST_HEADER]) == pytest.approx(expected)


@pytest.mark.asyncio
async def test_seed_tts_catalog_discovery(settings):
    """GET /v1/models advertises Seed-TTS 3.0 speech capabilities (#2543)."""
    application = _app(settings)
    async with AsyncClient(
        transport=ASGITransport(app=application), base_url="http://test"
    ) as client:
        listing = await client.get("/v1/models", headers=META_HEADERS)
        alias = await client.get(f"/v1/models/{SEED_TTS_ALIAS}", headers=META_HEADERS)

    assert listing.status_code == 200, listing.text
    ids = {row["id"] for row in listing.json()["data"]}
    assert SEED_TTS in ids
    assert SEED_TTS_ALIAS in ids
    assert alias.status_code == 200, alias.text
    body = alias.json()
    assert "speech" in body.get("capabilities", [])
    formats = {fmt.lower() for fmt in body.get("response_formats", [])}
    assert formats >= {"mp3", "pcm", "wav"}
    assert int(body["voices"]["count"]) >= 502


@pytest.mark.asyncio
async def test_batch_annotation_round_trip(settings, tmp_path):
    """Batch create → /results keeps OpenRouter ChatAnnotation variants (#2542)."""
    files = FileStore(tmp_path / "files")
    batches = BatchStore(file_store=files)
    job = batches.create(
        requests=[
            {
                "custom_id": "ann-1",
                "method": "POST",
                "url": "/v1/chat/completions",
                "body": {
                    "model": "m",
                    "messages": [
                        {"role": "user", "content": "summarize with citations"},
                        {
                            "role": "assistant",
                            "content": "prior turn",
                            "annotations": [FILE_ANNOTATION],
                        },
                    ],
                },
            }
        ],
    )
    loaded = batches.get(job.id)
    assert loaded is not None
    assert loaded.items[0].body["messages"][1]["annotations"] == [FILE_ANNOTATION]

    async def execute_one(body: dict) -> dict:
        assert body["messages"][1]["annotations"] == [FILE_ANNOTATION]
        return {
            "id": "chatcmpl-test",
            "object": "chat.completion",
            "created": 1,
            "model": "m",
            "choices": [
                {
                    "index": 0,
                    "message": {
                        "role": "assistant",
                        "content": "with cites",
                        "annotations": [URL_CITATION],
                    },
                    "finish_reason": "stop",
                }
            ],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
        }

    await batches.run_job(job.id, execute_one)
    refreshed = batches.get(job.id)
    assert refreshed is not None
    assert refreshed.status == STATUS_COMPLETED

    settings.files.path = str(tmp_path / "files")
    application = _app(settings)
    application.state.ctx.file_store = files
    application.state.ctx.batch_store = batches
    async with AsyncClient(
        transport=ASGITransport(app=application), base_url="http://test"
    ) as client:
        status = await client.get(f"/v1/batches/{job.id}", headers=META_HEADERS)
        results = await client.get(
            f"/v1/batches/{job.id}/results", headers=META_HEADERS
        )
    assert status.status_code == 200
    assert status.json()["status"] == STATUS_COMPLETED
    assert results.status_code == 200, results.text
    line = json.loads(results.content.decode().splitlines()[0])
    assert line["response"]["body"]["choices"][0]["message"]["annotations"] == [
        URL_CITATION
    ]
