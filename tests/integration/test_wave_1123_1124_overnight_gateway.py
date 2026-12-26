"""Hermetic gateway fence for the 2026-11-23/24 overnight wave (#2443).

Pins Fable/Mythos param_compat on a mocked L6 hop, ``provider.zdr``
retention-required honesty (400 unless ``models.retention_authorized``),
the authorized override hop, Opus 4.5 lifecycle, zdr_retention reject
counters, and the EFS doctor tip. Same convention as other non-@integration
modules under ``tests/integration/``.
"""

from __future__ import annotations

import json

import httpx
import pytest
from httpx import ASGITransport, AsyncClient

from daari.config.settings import FrontierProviderConfig, Settings
from daari.gateway.internal import DaariMeta, InternalRequest, InternalResponse
from daari.router.frontier import FrontierExecutor
from daari.router.frontier_pool import FrontierPool
from daari.router.retry import RetryPolicy
from daari.router.router import AppContext
from daari.server.app import create_app
from daari.setup.doctor import _check_retention_authorized_efs
from tests.conftest import META_HEADERS, mock_all_ollama_executors

FABLE = "claude-fable-5-2"
MYTHOS = "claude-mythos-5-2"
OPUS_45 = "claude-opus-4-5"
TOOLS = [{"type": "function", "function": {"name": "lookup", "parameters": {}}}]
ANTHROPIC_TOOLS = [
    {
        "name": "lookup",
        "description": "lookup",
        "input_schema": {"type": "object", "properties": {}},
    }
]


def _app(settings):
    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)
    return application


def _zero_retry() -> RetryPolicy:
    return RetryPolicy(attempts=1, base_delay=0.0, max_delay=0.0, jitter=0.0)


async def _short_local(_request: InternalRequest) -> InternalResponse:
    return InternalResponse(
        content="no",
        model="llama3.2:3b",
        daari_meta=DaariMeta(
            tier="L3",
            executor="ollama",
            latency_ms=1,
            confidence=0.1,
        ),
    )


def _anthropic_ok(model: str) -> dict:
    return {
        "id": "msg_1",
        "type": "message",
        "role": "assistant",
        "model": model,
        "content": [
            {"type": "text", "text": "Anthropic frontier answer with enough detail."}
        ],
        "stop_reason": "end_turn",
        "usage": {"input_tokens": 40, "output_tokens": 20},
    }


def _enable_fable_frontier(settings, *, zdr: bool = False, model: str = FABLE) -> None:
    settings.frontier.enabled = True
    settings.frontier.provider = "anthropic"
    settings.frontier.model = model
    settings.frontier.base_url = "https://api.anthropic.com/v1"
    settings.frontier.providers = [
        FrontierProviderConfig(
            id="anthropic",
            base_url="https://api.anthropic.com/v1",
            model=model,
            keys=["sk-ant-test"],
            zdr=zdr,
        )
    ]
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False


def _bind_anthropic(application, handler, *, model: str) -> None:
    transport = httpx.MockTransport(handler)
    frontier = application.state.ctx.router.frontier
    slots = getattr(frontier, "slots", None)
    if slots:
        for slot in slots:
            slot.executor.transport = transport
            slot.executor.retry = _zero_retry()
            slot.executor.prompt_cache = False
        application.state.ctx.router.frontier_enabled = True
        return
    executor = FrontierExecutor(
        base_url="https://api.anthropic.com/v1",
        default_model=model,
        api_key="sk-ant-test",
        provider="anthropic",
        prompt_cache=False,
        transport=transport,
        retry=_zero_retry(),
    )
    pool = FrontierPool.from_single(executor)
    pool.slots[0].zdr = bool(
        getattr(application.state.ctx.settings.frontier.providers[0], "zdr", False)
        if application.state.ctx.settings.frontier.providers
        else False
    )
    pool.retention_authorized = tuple(
        application.state.ctx.settings.models.retention_authorized or ()
    )
    application.state.ctx.router.frontier = pool
    application.state.ctx.router.frontier_enabled = True


@pytest.mark.asyncio
@pytest.mark.parametrize("model", (FABLE, MYTHOS))
async def test_fable_mythos_l6_strips_samplers_and_disabled_thinking(
    settings, monkeypatch, model
):
    """#2437: sampling omitted; disabled thinking never reaches the L6 stub."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")
    _enable_fable_frontier(settings, model=model)
    application = _app(settings)
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["payload"] = json.loads(request.content)
        return httpx.Response(200, json=_anthropic_ok(model))

    _bind_anthropic(application, handler, model=model)
    mock_all_ollama_executors(monkeypatch, application.state.ctx.router, _short_local)

    async with AsyncClient(
        transport=ASGITransport(app=application), base_url="http://test"
    ) as client:
        response = await client.post(
            "/v1/messages",
            json={
                "model": model,
                "max_tokens": 64,
                "temperature": 1,
                "top_p": 1,
                "top_k": 0,
                "thinking": {"type": "disabled"},
                "messages": [{"role": "user", "content": "hard question"}],
            },
            headers={
                "anthropic-version": "2023-06-01",
                **META_HEADERS,
                "X-Daari-No-Cache": "true",
                "X-Daari-Tier-Override": "L6",
            },
        )

    assert response.status_code == 200, response.text
    assert response.json()["daari_meta"]["tier"] == "L6"
    payload = captured["payload"]
    for name in ("temperature", "top_p", "top_k"):
        assert name not in payload, payload
    thinking = payload.get("thinking") or {}
    assert thinking.get("type") != "disabled", payload
    assert "budget_tokens" not in thinking
    dropped = response.json()["daari_meta"].get("dropped_params") or []
    for name in ("temperature", "top_p", "top_k"):
        assert name in dropped


@pytest.mark.asyncio
@pytest.mark.parametrize("model", (FABLE, MYTHOS))
async def test_fable_mythos_l6_degrades_forced_tool_choice(settings, monkeypatch, model):
    """#2437: forced tool_choice any/tool is coerced to auto on the L6 hop."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")
    _enable_fable_frontier(settings, model=model)
    application = _app(settings)
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["payload"] = json.loads(request.content)
        return httpx.Response(200, json=_anthropic_ok(model))

    _bind_anthropic(application, handler, model=model)
    mock_all_ollama_executors(monkeypatch, application.state.ctx.router, _short_local)

    async with AsyncClient(
        transport=ASGITransport(app=application), base_url="http://test"
    ) as client:
        response = await client.post(
            "/v1/chat/completions",
            json={
                "model": model,
                "messages": [{"role": "user", "content": "use a tool"}],
                "tools": TOOLS,
                "tool_choice": "required",
            },
            headers={
                **META_HEADERS,
                "X-Daari-No-Cache": "true",
                "X-Daari-Tier-Override": "L6",
                "X-Daari-Tools": "passthrough",
            },
        )

    assert response.status_code == 200, response.text
    assert response.json()["daari_meta"]["tier"] == "L6"
    payload = captured["payload"]
    assert payload.get("tools"), payload
    assert payload.get("tool_choice") == {"type": "auto"}, payload


@pytest.mark.asyncio
async def test_zdr_retention_required_fable_400_without_authorization(
    settings, monkeypatch
):
    """#2438: provider.zdr + retention-required Fable is 400 unless authorized."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")
    _enable_fable_frontier(settings, zdr=True)
    settings.models.retention_authorized = []
    application = _app(settings)
    hops = {"count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        hops["count"] += 1
        return httpx.Response(200, json=_anthropic_ok(FABLE))

    _bind_anthropic(application, handler, model=FABLE)
    mock_all_ollama_executors(monkeypatch, application.state.ctx.router, _short_local)

    async with AsyncClient(
        transport=ASGITransport(app=application), base_url="http://test"
    ) as client:
        denied = await client.post(
            "/v1/chat/completions",
            json={
                "model": FABLE,
                "messages": [{"role": "user", "content": "keep this off disk"}],
                "provider": {"zdr": True},
            },
            headers={
                **META_HEADERS,
                "X-Daari-No-Cache": "true",
                "X-Daari-Tier-Override": "L6",
            },
        )
        metrics = await client.get("/metrics")

    assert denied.status_code == 400, denied.text
    detail = str(denied.json().get("detail") or denied.text).lower()
    assert "retention" in detail
    assert hops["count"] == 0
    assert application.state.ctx.metrics.rejects.get("zdr_retention_required") == 1
    if metrics.status_code == 200:
        assert 'daari_rejects_total{kind="zdr_retention_required"} 1' in metrics.text


@pytest.mark.asyncio
async def test_zdr_retention_authorized_override_allows_mocked_hop(
    settings, monkeypatch
):
    """#2438: models.retention_authorized lets the mocked Fable hop proceed."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")
    _enable_fable_frontier(settings, zdr=True)
    settings.models.retention_authorized = [FABLE]
    application = _app(settings)
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["payload"] = json.loads(request.content)
        return httpx.Response(200, json=_anthropic_ok(FABLE))

    _bind_anthropic(application, handler, model=FABLE)
    mock_all_ollama_executors(monkeypatch, application.state.ctx.router, _short_local)

    async with AsyncClient(
        transport=ASGITransport(app=application), base_url="http://test"
    ) as client:
        allowed = await client.post(
            "/v1/chat/completions",
            json={
                "model": FABLE,
                "messages": [{"role": "user", "content": "authorized hop"}],
                "provider": {"zdr": True},
            },
            headers={
                **META_HEADERS,
                "X-Daari-No-Cache": "true",
                "X-Daari-Tier-Override": "L6",
            },
        )
        metrics = await client.get("/metrics")

    assert allowed.status_code == 200, allowed.text
    assert allowed.json()["daari_meta"]["tier"] == "L6"
    assert captured.get("payload", {}).get("model") == FABLE
    assert application.state.ctx.metrics.rejects.get("zdr_retention_required") is None
    if metrics.status_code == 200:
        assert 'daari_rejects_total{kind="zdr_retention_required"}' not in metrics.text


@pytest.mark.asyncio
async def test_opus_45_models_listing_surfaces_deprecation(settings):
    """#2439: Opus 4.5 lists as deprecated with shutdown and migrate_to."""
    settings.models.lifecycle_as_of = "2026-12-01"
    settings.frontier.enabled = True
    settings.frontier.providers = [
        FrontierProviderConfig(
            id="anthropic",
            base_url="https://api.anthropic.com/v1",
            model=OPUS_45,
            keys=["sk-ant-test"],
        )
    ]
    application = _app(settings)
    async with AsyncClient(
        transport=ASGITransport(app=application), base_url="http://test"
    ) as client:
        response = await client.get("/v1/models")
    assert response.status_code == 200, response.text
    by_id = {card["id"]: card for card in response.json()["data"]}
    card = by_id[OPUS_45]
    assert card["lifecycle"] == "deprecated"
    assert card["shutdown_date"] == "2027-01-22"
    assert card["migrate_to"] == "claude-opus-5-5"


def test_efs_doctor_tips_when_retention_authorized_nonempty():
    """#2440: non-empty retention_authorized tips Anthropic EFS honesty."""
    settings = Settings()
    settings.models.retention_authorized = [FABLE]
    tip = _check_retention_authorized_efs(settings)
    assert tip is not None
    assert tip.ok is False
    assert tip.optional is True
    detail = tip.detail.lower()
    assert "efs" in detail or "enterprise frontier safeguards" in detail
    assert "external_storage.failed" in tip.detail
    settings.models.retention_authorized = []
    assert _check_retention_authorized_efs(settings) is None


@pytest.mark.asyncio
async def test_messages_forced_tool_choice_tool_degrades_on_fable(
    settings, monkeypatch
):
    """#2437: Anthropic tool_choice type=tool degrades to auto on Fable L6."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")
    _enable_fable_frontier(settings)
    application = _app(settings)
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["payload"] = json.loads(request.content)
        return httpx.Response(200, json=_anthropic_ok(FABLE))

    _bind_anthropic(application, handler, model=FABLE)
    mock_all_ollama_executors(monkeypatch, application.state.ctx.router, _short_local)

    async with AsyncClient(
        transport=ASGITransport(app=application), base_url="http://test"
    ) as client:
        response = await client.post(
            "/v1/messages",
            json={
                "model": FABLE,
                "max_tokens": 64,
                "messages": [{"role": "user", "content": "lookup please"}],
                "tools": ANTHROPIC_TOOLS,
                "tool_choice": {"type": "tool", "name": "lookup"},
            },
            headers={
                "anthropic-version": "2023-06-01",
                **META_HEADERS,
                "X-Daari-No-Cache": "true",
                "X-Daari-Tier-Override": "L6",
                "X-Daari-Tools": "passthrough",
            },
        )

    assert response.status_code == 200, response.text
    assert captured["payload"].get("tool_choice") == {"type": "auto"}
