"""Hermetic gateway fence for the 2026-11-11 afternoon wave (#2242).

Pins coding-router compose parse + cost-mode local preference, Gemini 4
Carbon/Argon catalog rates from Settings defaults, abort/missing-finish
stream honesty, and per-model daily quota virtual-model failover. Same
convention as other non-@integration modules under ``tests/integration/``.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml
from httpx import ASGITransport, AsyncClient

from daari.config.settings import ModelRateLimitSettings, Settings, SignalOverrideRule
from daari.gateway.internal import DaariMeta, InternalRequest, InternalResponse
from daari.pricing import resolve_price
from daari.router.router import AppContext
from daari.server.app import create_app
from tests.conftest import META_HEADERS, MOCK_MODEL_CONTENT, mock_all_ollama_executors

ROOT = Path(__file__).resolve().parents[2]
TUTORIAL = ROOT / "docs/developer/tutorials/coding-router.md"
FRONTIER_STUB = "openai/gpt-4o-mini"


def _app(settings):
    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)
    application.state.ctx.rate_limiter = application.state.rate_limiter
    application.state.ctx.router.rate_limiter = application.state.rate_limiter
    return application


async def _fake_local(_request: InternalRequest) -> InternalResponse:
    return InternalResponse(
        content=MOCK_MODEL_CONTENT,
        model="llama3.2:3b",
        daari_meta=DaariMeta(
            tier="L3",
            executor="ollama",
            provider_id="ollama:l3",
            latency_ms=1,
        ),
    )


def _tutorial_yaml() -> dict:
    text = TUTORIAL.read_text(encoding="utf-8")
    start = text.find("```yaml")
    assert start >= 0, "coding-router tutorial must include a yaml example"
    rest = text[start + len("```yaml") :]
    end = rest.find("```")
    assert end >= 0
    loaded = yaml.safe_load(rest[:end].strip())
    assert isinstance(loaded, dict)
    return loaded


def _stream_finish_and_errors(body: str) -> tuple[list[str], list[dict]]:
    finish_reasons: list[str] = []
    errors: list[dict] = []
    for line in body.splitlines():
        if not line.startswith("data: ") or line == "data: [DONE]":
            continue
        payload = json.loads(line[len("data: ") :])
        if "error" in payload:
            errors.append(payload["error"])
        for choice in payload.get("choices") or []:
            if choice.get("finish_reason"):
                finish_reasons.append(choice["finish_reason"])
    return finish_reasons, errors


def test_coding_router_compose_yaml_loads_virtual_models_and_code_overrides():
    """#2238: tutorial compose still parses as virtual_models + code signal_overrides."""
    loaded = _tutorial_yaml()
    settings = Settings.model_validate(loaded)
    routing = settings.routing
    assert routing.virtual_models
    assert routing.virtual_model_selection == "cost"
    assert routing.signal_overrides
    assert any(
        (rule.match or {}).get("category") in {"code", "code_gen", "code_explain"}
        for rule in routing.signal_overrides
    )


@pytest.mark.asyncio
async def test_coding_cost_mode_prefers_local_over_priced_frontier(settings, monkeypatch):
    """#2238/#2164: cost-mode coding compose serves local before a priced frontier stub."""
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    settings.frontier.enabled = True
    settings.routing.virtual_models = {"coding": ["L3", FRONTIER_STUB]}
    settings.routing.virtual_model_selection = "cost"
    settings.routing.signal_overrides = [
        SignalOverrideRule(
            id="code-effort",
            match={"category": "code_gen"},
            reasoning_effort="high",
        )
    ]
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    app = _app(settings)

    frontier_calls: list[str] = []

    async def fake_l6(request, *, escalated_from: str, local_confidence: float):
        frontier_calls.append(request.model)
        return InternalResponse(
            content=MOCK_MODEL_CONTENT,
            model=request.model,
            daari_meta=DaariMeta(
                tier="L6",
                executor="frontier",
                provider_id="openai",
                escalated_from=escalated_from,
                latency_ms=1,
            ),
        )

    monkeypatch.setattr(app.state.ctx.router.frontier, "execute", fake_l6)
    mock_all_ollama_executors(monkeypatch, app.state.ctx.router, _fake_local)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/v1/chat/completions",
            json={
                "model": "coding",
                "messages": [{"role": "user", "content": "write a python function"}],
                "stream": False,
            },
            headers={**META_HEADERS, "X-Daari-No-Cache": "true"},
        )

    assert response.status_code == 200, response.text
    meta = response.json()["daari_meta"]
    assert meta["virtual_model"] == "coding"
    assert meta["virtual_candidate"] == "L3"
    assert meta["tier"] == "L3"
    assert frontier_calls == []


@pytest.mark.parametrize("model", ["gemini-4-carbon", "gemini-4-argon"])
def test_gemini4_carbon_argon_catalog_rates_nonzero(model):
    """#2239: Settings defaults expose non-zero Gemini 4 Carbon/Argon list rates."""
    price = resolve_price(model, Settings().pricing, fallback_per_1k=0.002)
    assert price.is_fallback is False
    assert price.input_per_1m > 0
    assert price.output_per_1m > 0


@pytest.mark.asyncio
async def test_stream_abort_is_not_successful_stop(settings, monkeypatch):
    """#2241: abort finish_reason must not surface as a successful stop."""
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    app = _app(settings)

    async def fake_stream(_request: InternalRequest):
        yield {"message": {"role": "assistant", "content": "partial"}}
        yield {"done": True, "done_reason": "abort"}

    monkeypatch.setattr(app.state.ctx.router.ollama, "stream", fake_stream)
    mock_all_ollama_executors(monkeypatch, app.state.ctx.router, _fake_local)
    monkeypatch.setattr(app.state.ctx.router.ollama, "stream", fake_stream)
    if getattr(app.state.ctx.router, "ollama_l3", None) is not None:
        monkeypatch.setattr(app.state.ctx.router.ollama_l3, "stream", fake_stream)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/v1/chat/completions",
            json={
                "model": "daari",
                "messages": [{"role": "user", "content": "hi"}],
                "stream": True,
            },
            headers={"X-Daari-No-Cache": "true"},
        )

    assert response.status_code == 200
    finish_reasons, errors = _stream_finish_and_errors(response.text)
    assert errors, f"expected stream_incomplete, got: {response.text}"
    assert errors[-1].get("type") == "stream_incomplete"
    assert "stop" not in finish_reasons


@pytest.mark.asyncio
async def test_virtual_model_daily_cap_walks_to_next_candidate(settings, monkeypatch):
    """#2240: exhausting the first candidate's daily cap walks to the next hop."""
    monkeypatch.setattr("daari.auth.rate_limit._wall_time", lambda: 1_700_000_000.0)
    settings.routing.virtual_models = {"chat-default": [FRONTIER_STUB, "L3"]}
    settings.frontier.enabled = True
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    settings.rate_limit.models = {FRONTIER_STUB: ModelRateLimitSettings(rpd=1)}
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    app = _app(settings)

    limiter = app.state.rate_limiter
    assert limiter.check(key_id="master", model=FRONTIER_STUB, tokens=1).allowed
    assert limiter.model_daily_exhausted(key_id="master", model=FRONTIER_STUB, tokens=1)

    frontier_calls: list[int] = []

    async def fake_frontier(*_args, **_kwargs):
        frontier_calls.append(1)
        raise AssertionError("exhausted frontier candidate must be skipped")

    monkeypatch.setattr(app.state.ctx.router.frontier, "execute", fake_frontier)
    mock_all_ollama_executors(monkeypatch, app.state.ctx.router, _fake_local)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/v1/chat/completions",
            json={
                "model": "chat-default",
                "messages": [{"role": "user", "content": "failover please"}],
            },
            headers={**META_HEADERS, "Authorization": "Bearer master"},
        )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["daari_meta"]["virtual_candidate"] == "L3"
    assert body["daari_meta"]["tier"] == "L3"
    assert frontier_calls == []
    assert app.state.ctx.metrics.virtual_model_daily_quota_skip >= 1


@pytest.mark.asyncio
async def test_virtual_model_daily_cap_last_candidate_returns_structured_deny(
    settings, monkeypatch
):
    """#2240: exhausting the last virtual-model candidate is a structured deny."""
    monkeypatch.setattr("daari.auth.rate_limit._wall_time", lambda: 1_700_000_000.0)
    settings.routing.virtual_models = {"solo-local": ["L3"]}
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    settings.rate_limit.models = {"llama3.2:3b": ModelRateLimitSettings(rpd=1)}
    app = _app(settings)

    limiter = app.state.rate_limiter
    assert limiter.check(key_id="master", model="llama3.2:3b", tokens=1).allowed
    assert limiter.model_daily_exhausted(key_id="master", model="llama3.2:3b", tokens=1)
    mock_all_ollama_executors(monkeypatch, app.state.ctx.router, _fake_local)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/v1/chat/completions",
            json={
                "model": "solo-local",
                "messages": [{"role": "user", "content": "deny please"}],
            },
            headers={**META_HEADERS, "Authorization": "Bearer master"},
        )

    assert response.status_code == 503, response.text
    error = response.json()["error"]
    assert error["type"] == "backend_unavailable"
    assert "quota" in error["message"].lower() or "exhausted" in error["message"].lower()
