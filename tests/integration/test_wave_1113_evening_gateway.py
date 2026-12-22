"""Hermetic gateway fence for the 2026-11-13 evening wave (#2275).

Pins POST /v1/extractions envelope answers, refused/safeguard L6 failover
cost summing, Grafana input/output cost panel ids, and the compare-doc
LiteLLM 1.108.8 LTS notes. Same convention as other non-@integration
modules under ``tests/integration/``.
"""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
from httpx import ASGITransport, AsyncClient

from daari.config.settings import FrontierProviderConfig
from daari.gateway.internal import DaariMeta, InternalRequest, InternalResponse
from daari.router.router import AppContext
from daari.server.app import create_app
from tests.conftest import META_HEADERS

ROOT = Path(__file__).resolve().parents[2]
DASHBOARD = ROOT / "deploy" / "grafana" / "daari-dashboard.json"
COMPARE = ROOT / "docs" / "developer" / "resources" / "compare-litellm.md"

_LOCAL_OK = {
    "model": "d1",
    "answers": {
        "invoice_number": {
            "type": "text",
            "value": "INV-2291",
            "confidence": 0.99,
        },
        "total": {"type": "number", "value": 1080, "confidence": 0.98},
    },
    "usage": {"input_tokens": 80, "output_tokens": 0},
}

_BODY = {
    "model": "d1",
    "state": "Invoice INV-2291. Total $1080.",
    "fields": {
        "invoice_number": {"type": "text"},
        "total": {"type": "number", "decimals": 2, "unit": "USD"},
    },
}


def _app(settings):
    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)
    return application


def _patch_local(monkeypatch, handler):
    from daari.gateway import extractions

    extractions._http = None
    real = httpx.AsyncClient

    class Patched(real):
        def __init__(self, *args, **kwargs):
            if kwargs.get("transport") is None:
                kwargs["transport"] = httpx.MockTransport(handler)
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", Patched)
    monkeypatch.setattr("daari.gateway.extractions.httpx.AsyncClient", Patched)
    monkeypatch.setattr("daari.gateway.systemone.httpx.AsyncClient", Patched)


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
        content="here is a safe answer with enough detail.",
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


@pytest.mark.asyncio
async def test_extractions_schema_answers_on_composed_app(settings, monkeypatch):
    """#2271: POST /v1/extractions returns typed answers on a composed app."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=_LOCAL_OK)

    _patch_local(monkeypatch, handler)
    settings.ollama.base_url = "http://ollama.local:11434"
    settings.systemone.enabled = True
    app = _app(settings)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post("/v1/extractions", json=_BODY)

    assert response.status_code == 200, (
        f"extractions schema: expected 200, got {response.status_code}: {response.text}"
    )
    body = response.json()
    answers = body.get("answers") or {}
    assert "invoice_number" in answers, f"extractions schema: missing answers.invoice_number in {body}"
    assert answers["invoice_number"]["value"] == "INV-2291", (
        f"extractions schema: unexpected invoice_number {answers['invoice_number']}"
    )
    assert body["daari_meta"]["tier"] == "local", (
        f"extractions schema: expected local tier, got {body.get('daari_meta')}"
    )
    assert body["daari_meta"]["cost_usd"] == 0, (
        f"extractions schema: local cost_usd should be 0, got {body['daari_meta']}"
    )


@pytest.mark.asyncio
async def test_extractions_missing_fields_is_400(settings):
    """#2271: extractions envelope fail-closes without fields."""
    app = _app(settings)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/v1/extractions",
            json={"model": "d1", "state": "hello"},
        )
    assert response.status_code == 400, (
        f"extractions schema: missing fields should 400, got {response.status_code}: {response.text}"
    )
    assert response.json()["error"]["type"] == "invalid_request", (
        f"extractions schema: expected invalid_request, got {response.json()}"
    )


@pytest.mark.asyncio
async def test_refused_leg_failover_sums_cost_on_gateway(settings, monkeypatch):
    """#2272: discarded refused L6 leg cost is added to the serving attempt."""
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
    app = _app(settings)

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
    app.state.ctx.router.frontier = frontier
    app.state.ctx.router.frontier_enabled = True

    async def boom(_request: InternalRequest) -> InternalResponse:
        raise AssertionError("local executor must not serve virtual L6 candidates")

    monkeypatch.setattr(app.state.ctx.router.ollama_l3, "execute", boom)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/v1/chat/completions",
            json={
                "model": "safe-chat",
                "messages": [{"role": "user", "content": "do something borderline"}],
            },
            headers={**META_HEADERS, "X-Daari-No-Cache": "true"},
        )

    assert response.status_code == 200, (
        f"refused-leg cost sum: expected 200, got {response.status_code}: {response.text}"
    )
    meta = response.json()["daari_meta"]
    assert frontier.calls == 2, f"refused-leg cost sum: expected 2 frontier hops, got {frontier.calls}"
    assert meta["cost_usd"] == pytest.approx(0.16), (
        f"refused-leg cost sum: expected 0.16 (0.12+0.04), got {meta.get('cost_usd')}"
    )


def test_grafana_cost_panel_id_and_exprs():
    """#2273: dashboard JSON parses and panel 62 queries input/output cost counters."""
    try:
        dashboard = json.loads(DASHBOARD.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise AssertionError(f"dashboard JSON parse failed: {exc}") from exc
    panels = dashboard.get("panels") or []
    by_id = {p.get("id"): p for p in panels}
    assert 62 in by_id, f"dashboard JSON parse / panel ids: missing panel id 62 in {sorted(by_id)}"
    panel = by_id[62]
    assert panel.get("title") == "Input / output cost USD", (
        f"dashboard JSON parse / panel ids: panel 62 title {panel.get('title')!r}"
    )
    exprs = " ".join(t.get("expr", "") for t in panel.get("targets", []))
    assert "daari_cost_input_usd_total" in exprs, (
        f"dashboard JSON parse / panel ids: panel 62 missing input cost expr: {exprs}"
    )
    assert "daari_cost_output_usd_total" in exprs, (
        f"dashboard JSON parse / panel ids: panel 62 missing output cost expr: {exprs}"
    )


def test_compare_doc_retains_litellm_11088_floor_notes():
    """#2274: compare floor string 1.108.8 and Azure Decisions notes remain."""
    text = COMPARE.read_text(encoding="utf-8")
    assert "1.108.8" in text, "compare floor string: 1.108.8 missing from compare-litellm.md"
    assert "releases/tag/v1.108.8" in text, (
        "compare floor string: v1.108.8 release tag missing from compare-litellm.md"
    )
    lower = text.lower()
    assert "azure" in lower and "decisions" in lower, (
        "compare floor string: 1.108.8 Azure Decisions notes missing"
    )
    assert "mcp_all" in text, "compare floor string: 1.108.8 mcp_all scope notes missing"
