"""Hermetic gateway fence for the 2026-11-21/22 overnight wave (#2422).

Pins refused/safeguard L6 failover spend, Grafana input/output cost USD
panels, and GPT-6.2 param_compat (sampler strip, effort none→low, tools
Responses transport). Same convention as other non-@integration modules
under ``tests/integration/``.
"""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
from httpx import ASGITransport, AsyncClient

from daari.config.settings import FrontierProviderConfig
from daari.gateway.internal import DaariMeta, InternalRequest, InternalResponse
from daari.router.frontier import FrontierExecutor
from daari.router.retry import RetryPolicy
from daari.router.router import AppContext
from daari.server.app import create_app
from tests.conftest import META_HEADERS, mock_all_ollama_executors

ROOT = Path(__file__).resolve().parents[2]
DASHBOARD = ROOT / "deploy" / "grafana" / "daari-dashboard.json"
HELM_DASHBOARD = (
    ROOT / "deploy" / "helm" / "daari" / "files" / "grafana" / "daari-dashboard.json"
)

GPT62 = "gpt-6.2-sol"
TOOLS = [{"type": "function", "function": {"name": "lookup", "parameters": {}}}]


def _app(settings):
    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)
    return application


def _zero_retry() -> RetryPolicy:
    return RetryPolicy(attempts=1, base_delay=0.0, max_delay=0.0, jitter=0.0)


def _enable_spend(settings, tmp_path) -> None:
    settings.usage.spend.enabled = True
    settings.usage.spend.path = str(tmp_path / "spend.sqlite3")


def _spend_rows(app):
    ledger = app.state.ctx.router.spend_ledger
    return list(ledger.iter_rows(since="2000-01-01T00:00:00+00:00"))


def _refused_l6(*, cost: float, model: str = "gpt-4o-mini") -> InternalResponse:
    return InternalResponse(
        content="I can't help with that.",
        model=model,
        finish_reason="refusal",
        daari_meta=DaariMeta(
            tier="L6",
            executor="frontier",
            provider_id="openai",
            model=model,
            input_tokens=100,
            output_tokens=10,
            usage_estimated=False,
            cost_usd=cost,
            daari_cost_usd=0.0,
        ),
    )


def _ok_l6(*, cost: float, model: str = "gpt-4o") -> InternalResponse:
    return InternalResponse(
        content="here is a safe answer",
        model=model,
        finish_reason="stop",
        daari_meta=DaariMeta(
            tier="L6",
            executor="frontier",
            provider_id="openai",
            model=model,
            input_tokens=80,
            output_tokens=20,
            usage_estimated=False,
            cost_usd=cost,
            daari_cost_usd=0.0,
        ),
    )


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


def _openai_ok(captured: dict, *, model: str):
    def handler(request: httpx.Request) -> httpx.Response:
        captured["path"] = request.url.path
        captured["payload"] = json.loads(request.content)
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": "Frontier answer with enough detail."
                        }
                    }
                ],
                "usage": {"prompt_tokens": 8, "completion_tokens": 6},
            },
        )

    return handler


def _wire_openai(application, monkeypatch, captured: dict, *, model: str) -> None:
    executor = FrontierExecutor(
        base_url="https://api.openai.com/v1",
        default_model=model,
        api_key="sk-test",
        provider="openai",
        transport=httpx.MockTransport(_openai_ok(captured, model=model)),
        retry=_zero_retry(),
    )
    application.state.ctx.router.frontier = executor
    application.state.ctx.router.frontier_enabled = True
    mock_all_ollama_executors(monkeypatch, application.state.ctx.router, _short_local)


@pytest.mark.asyncio
async def test_refused_frontier_leg_books_spend_on_failover(settings, tmp_path, monkeypatch):
    """#2415/#2272: refused L6 leg cost is booked when the router falls back."""
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    settings.frontier.enabled = True
    settings.routing.virtual_models = {
        "safe-chat": ["openai/gpt-4o-mini", "openai/gpt-4o"],
    }
    settings.frontier.providers = [
        FrontierProviderConfig(
            id="openai",
            base_url="https://api.openai.com/v1",
            model="gpt-4o-mini",
            keys=["sk-test"],
        )
    ]
    _enable_spend(settings, tmp_path)
    application = _app(settings)

    class _TwoShotFrontier:
        api_key = "sk-test"
        default_model = "gpt-4o-mini"
        provider = "openai"
        calls = 0

        async def execute(self, request, escalated_from=None, local_confidence=None):
            self.calls += 1
            if self.calls == 1:
                return _refused_l6(cost=0.12, model=request.model or "gpt-4o-mini")
            return _ok_l6(cost=0.04, model=request.model or "gpt-4o")

        async def stream(self, request, escalated_from=None, local_confidence=None):
            raise AssertionError("non-stream path")

    frontier = _TwoShotFrontier()
    application.state.ctx.router.frontier = frontier
    application.state.ctx.router.frontier_enabled = True

    async def boom(_request: InternalRequest) -> InternalResponse:
        raise AssertionError("local executor must not serve virtual L6 candidates")

    mock_all_ollama_executors(monkeypatch, application.state.ctx.router, boom)

    async with AsyncClient(
        transport=ASGITransport(app=application), base_url="http://test"
    ) as client:
        response = await client.post(
            "/v1/chat/completions",
            json={
                "model": "safe-chat",
                "messages": [{"role": "user", "content": "do something borderline"}],
            },
            headers={**META_HEADERS, "X-Daari-No-Cache": "true"},
        )

    assert response.status_code == 200, response.text
    meta = response.json()["daari_meta"]
    assert frontier.calls == 2
    assert meta["cost_usd"] == pytest.approx(0.16)
    rows = _spend_rows(application)
    assert rows, "refused-leg failover must book spend"
    assert float(rows[-1]["cost_usd"]) == pytest.approx(0.16)


def test_grafana_dashboard_has_input_output_cost_usd_panels():
    """#2416/#2273: dashboard JSON pins input/output cost USD panel title and exprs."""
    dashboard = json.loads(DASHBOARD.read_text(encoding="utf-8"))
    panels = dashboard.get("panels") or []
    by_title = {p.get("title"): p for p in panels}
    assert "Input / output cost USD" in by_title
    panel = by_title["Input / output cost USD"]
    exprs = " ".join(t.get("expr", "") for t in panel.get("targets", []))
    assert "daari_cost_input_usd_total" in exprs
    assert "daari_cost_output_usd_total" in exprs
    assert DASHBOARD.read_bytes() == HELM_DASHBOARD.read_bytes()


@pytest.mark.asyncio
async def test_gpt_6_2_strips_samplers_floors_effort_and_warns_tools_transport(
    settings, monkeypatch
):
    """#2417/#2374: GPT-6.2 strips samplers, floors effort none→low, warns tools→Responses."""
    events: list[tuple[str, dict]] = []

    def capture(event: str, payload: dict | None = None, **kwargs):
        events.append((event, dict(payload or {}) | dict(kwargs)))

    monkeypatch.setattr("daari.gateway.request_log.log_gateway_event", capture)
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    settings.frontier.enabled = True
    settings.frontier.confidence_threshold = 0.99
    settings.frontier.model = GPT62
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    application = _app(settings)
    captured: dict = {}
    _wire_openai(application, monkeypatch, captured, model=GPT62)

    async with AsyncClient(
        transport=ASGITransport(app=application), base_url="http://test"
    ) as client:
        response = await client.post(
            "/v1/chat/completions",
            json={
                "model": GPT62,
                "messages": [{"role": "user", "content": "escalate with tools"}],
                "temperature": 0.9,
                "top_p": 0.8,
                "logprobs": True,
                "reasoning_effort": "none",
                "tools": TOOLS,
            },
            headers={
                **META_HEADERS,
                "X-Daari-No-Cache": "true",
                "X-Daari-Tier-Override": "L6",
                "X-Daari-Tools": "passthrough",
            },
        )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["daari_meta"]["tier"] == "L6"
    payload = captured["payload"]
    assert "temperature" not in payload
    assert "top_p" not in payload
    assert "logprobs" not in payload
    assert payload.get("reasoning_effort") == "low"
    assert payload["tools"] == TOOLS
    dropped = body["daari_meta"].get("dropped_params") or []
    for name in ("temperature", "top_p", "logprobs"):
        assert name in dropped
    warning = body["daari_meta"].get("warning") or ""
    assert "responses" in warning.lower()
    assert any(name == "frontier.tools_transport" for name, _ in events)
