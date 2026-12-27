"""Hermetic gateway fence for the 2026-11-28/11-29 BYOK and Responses wave (#2556).

Pins BYOK ``is_required`` model-scoped shared-capacity skip, Safety Retention
google/other deny under ZDR, ``tool_search_call`` on ``/v1/responses``, and
cancelled native Responses streams billing provider-reported usage. Same
convention as other non-@integration modules under ``tests/integration/``.
"""

from __future__ import annotations

import httpx
import pytest
from httpx import ASGITransport, AsyncClient

from daari.auth.virtual_keys import VirtualKeyStore
from daari.cache.exact import ExactCache
from daari.cache.semantic import SemanticCache
from daari.config.settings import FrontierProviderConfig, Settings
from daari.gateway.internal import DaariMeta, InternalRequest, InternalResponse, Message, RequestMeta
from daari.observability.metrics import Metrics
from daari.observability.usage import UsageLedger
from daari.router.router import AppContext, OllamaExecutor, Router
from daari.server.app import create_app
from tests.conftest import META_HEADERS, NoopEmbedder, mock_all_ollama_executors

LONG_PROMPT = (
    "Provide a thorough architectural comparison of Raft and Paxos "
    "consensus protocols with failure mode analysis."
)
SHARED_LEAK = "leaked org shared slot"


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


@pytest.mark.asyncio
async def test_is_required_skips_covered_shared_slot_without_shared_200(
    settings, tmp_path, monkeypatch
):
    """is_required 401 must not succeed via the covered shared slot (#2552)."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-org-anth")
    settings.server.api_key = "master-secret"
    settings.server.virtual_keys.enabled = True
    settings.server.virtual_keys.path = str(tmp_path / "vk.sqlite3")
    settings.frontier.enabled = True
    settings.frontier.confidence_threshold = 0.99
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    settings.frontier.providers = [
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
    ]
    store = VirtualKeyStore(settings.virtual_keys_path)
    created = store.create(
        "required-user",
        frontier_api_key="sk-tenant-revoked",
        frontier_is_required=True,
    )
    application = _app(settings)
    application.state.virtual_key_store = store
    application.state.ctx.virtual_key_store = store
    mock_all_ollama_executors(monkeypatch, application.state.ctx.router, _short_local)

    seen: list[str] = []
    pool = application.state.ctx.router.frontier

    async def fail_401(request, *, escalated_from, local_confidence):
        seen.append("anthropic-byok")
        req = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
        raise httpx.HTTPStatusError(
            "401", request=req, response=httpx.Response(401, request=req)
        )

    async def should_not_run(request, *, escalated_from, local_confidence):
        seen.append("anthropic-shared")
        return InternalResponse(
            content=SHARED_LEAK,
            model="claude-opus-4",
            daari_meta=DaariMeta(
                tier="L6", executor="frontier", provider_id="anthropic-shared"
            ),
        )

    pool.slots[0].executor.execute = fail_401  # type: ignore[method-assign]
    pool.slots[1].executor.execute = should_not_run  # type: ignore[method-assign]

    async with AsyncClient(
        transport=ASGITransport(app=application), base_url="http://test"
    ) as client:
        response = await client.post(
            "/v1/chat/completions",
            json={
                "model": "daari",
                "messages": [{"role": "user", "content": LONG_PROMPT}],
            },
            headers={**META_HEADERS, "Authorization": f"Bearer {created.plaintext}"},
        )

    assert "anthropic-shared" not in seen, "is_required gap: covered shared slot ran"
    assert SHARED_LEAK not in response.text, (
        f"is_required shared-pool fallthrough returned 200: {response.text}"
    )
    assert seen == ["anthropic-byok"]
    if response.status_code == 200:
        assert response.json()["daari_meta"]["tier"] == "L3"
    snap = application.state.ctx.metrics.snapshot(include_histograms=True)[
        "frontier_binding"
    ]
    assert snap.get("key:is_required_skip") == 1
    assert snap.get("key:is_required_miss") == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("dial", "model", "provider_flag", "needle"),
    (
        (
            "allow_safety_retention_google",
            "google/gemini-2.5-pro",
            "allow_safety_retention_google",
            "google",
        ),
        (
            "allow_safety_retention_other",
            "anthropic/claude-sonnet-4",
            "allow_safety_retention_other",
            "other",
        ),
    ),
)
async def test_zdr_safety_retention_google_other_fail_closed(
    settings, monkeypatch, dial, model, provider_flag, needle
):
    """ZDR Safety Retention google/other deny is HTTP 400 (#2553)."""
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-test")
    settings.frontier.enabled = True
    setattr(settings.frontier, dial, False)
    settings.frontier.confidence_threshold = 0.99
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    settings.frontier.providers = [
        FrontierProviderConfig(
            id="openrouter-sr",
            base_url="https://openrouter.ai/api/v1",
            model=model,
            api_key_env="OPENROUTER_API_KEY",
            zdr=True,
            safety_retention=True,
        )
    ]
    application = _app(settings)
    mock_all_ollama_executors(monkeypatch, application.state.ctx.router, _short_local)

    async with AsyncClient(
        transport=ASGITransport(app=application), base_url="http://test"
    ) as client:
        response = await client.post(
            "/v1/chat/completions",
            json={
                "model": model,
                "messages": [{"role": "user", "content": "hello"}],
                "provider": {"zdr": True, provider_flag: True},
            },
            headers=META_HEADERS,
        )
    assert response.status_code == 400, (
        f"Safety Retention {needle} deny gap: {response.status_code} {response.text}"
    )
    assert "safety retention" in response.text.lower()
    assert needle in response.text.lower()


@pytest.mark.asyncio
async def test_responses_emits_tool_search_call(settings, monkeypatch):
    """/v1/responses maps tool_search function calls to tool_search_call (#2554)."""
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    application = _app(settings)

    async def search_execute(request: InternalRequest) -> InternalResponse:
        return InternalResponse(
            content="",
            model="llama3.2:3b",
            finish_reason="tool_calls",
            tool_calls=[
                {
                    "id": "call_search_1",
                    "type": "function",
                    "function": {
                        "name": "tool_search",
                        "arguments": '{"query":"weather","max_results":3}',
                    },
                }
            ],
            daari_meta=DaariMeta(tier="L3", executor="ollama", provider_id="ollama"),
        )

    mock_all_ollama_executors(monkeypatch, application.state.ctx.router, search_execute)

    async with AsyncClient(
        transport=ASGITransport(app=application), base_url="http://test"
    ) as client:
        response = await client.post(
            "/v1/responses",
            json={
                "model": "daari",
                "input": "weather?",
                "tools": [{"type": "openrouter:tool_search"}],
            },
            headers=META_HEADERS,
        )
    assert response.status_code == 200, response.text
    output = response.json()["output"]
    search_items = [item for item in output if item.get("type") == "tool_search_call"]
    assert search_items, f"tool_search_call gap: output was {output!r}"
    item = search_items[0]
    assert item["call_id"] == "call_search_1"
    assert item["execution"] == "server"
    assert "function_call" not in {row.get("type") for row in output}


class _FiniteFrontier:
    def __init__(self, *, with_usage: bool) -> None:
        self.api_key = "sk-test"
        self.default_model = "gpt-4o-mini"
        self.provider = "openai"
        self.last_stream_input_tokens = 100 if with_usage else None
        self.last_stream_output_tokens = 50 if with_usage else None
        self.last_stream_cache_write_tokens = None
        self.last_stream_cached_tokens = None
        self.last_stream_usage_speed = None

    async def execute(self, request, escalated_from=None, local_confidence=None):
        raise AssertionError("buffered escalate must not run")

    async def stream(self, request, escalated_from=None, local_confidence=None):
        for i in range(40):
            yield f"token-{i} "


class _LowConfLocal(OllamaExecutor):
    async def execute(self, request, model=None, **kwargs):  # type: ignore[override]
        return InternalResponse(
            content="no",
            model=self.default_model,
            daari_meta=DaariMeta(tier="L3", executor="ollama", provider_id="ollama"),
        )

    async def stream(self, request, **kwargs):  # type: ignore[override]
        yield {"message": {"content": "idk"}}
        yield {"done": True}


def _cancel_router(tmp_path, frontier, *, ledger: UsageLedger) -> Router:
    local = _LowConfLocal(base_url="http://test", default_model="llama3.2:3b")
    return Router(
        cache=ExactCache(str(tmp_path / "l0"), enabled=False),
        semantic_cache=SemanticCache(str(tmp_path / "l1"), NoopEmbedder(), enabled=False),
        ollama=local,
        ollama_l3=local,
        ollama_l4=local,
        ollama_l5=local,
        metrics=Metrics(),
        frontier=frontier,
        frontier_enabled=True,
        confidence_threshold=0.99,
        usage_ledger=ledger,
        frontier_price_per_1k_tokens=0.002,
    )


def _responses_cancel_request() -> InternalRequest:
    return InternalRequest(
        messages=[Message(role="user", content="explain quantum decoherence carefully")],
        model="daari",
        meta=RequestMeta(responses_cancel_provider_usage_only=True),
    )


@pytest.mark.asyncio
async def test_cancelled_responses_stream_bills_provider_usage(tmp_path):
    """Cancelled Responses streams bill catalog rates from provider usage (#2555)."""
    ledger = UsageLedger(tmp_path / "usage.sqlite3")
    router = _cancel_router(tmp_path, _FiniteFrontier(with_usage=True), ledger=ledger)
    agen = router.stream_openai_chunks(_responses_cancel_request())
    seen = 0
    async for chunk in agen:
        if '"content"' in chunk:
            seen += 1
        if seen >= 3:
            break
    await agen.aclose()
    spend = ledger.frontier_spend_usd(price_per_1k_tokens=0.002)
    assert spend == pytest.approx(0.0003, abs=1e-9), (
        f"cancelled Responses billing gap: spend={spend}"
    )


@pytest.mark.asyncio
async def test_cancelled_responses_stream_without_usage_does_not_invent_spend(tmp_path):
    """Cancel before provider usage must not invent Responses spend (#2555)."""
    ledger = UsageLedger(tmp_path / "usage.sqlite3")
    router = _cancel_router(tmp_path, _FiniteFrontier(with_usage=False), ledger=ledger)
    agen = router.stream_openai_chunks(_responses_cancel_request())
    seen = 0
    async for chunk in agen:
        if '"content"' in chunk:
            seen += 1
        if seen >= 3:
            break
    await agen.aclose()
    assert ledger.frontier_spend_usd(price_per_1k_tokens=0.002) == 0.0
