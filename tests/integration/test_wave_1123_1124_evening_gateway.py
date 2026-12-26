"""Hermetic gateway fence for the 2026-11-23/24 evening wave (#2449).

Pins OCR/image ``X-Daari-Deadline-Ms`` 504s with no upstream call, live
deadline budgets that still reach the mocked hop, and server-side tool-fee
Prometheus/stats counters on a billed settle versus a zero-fee tool. Same
convention as other non-@integration modules under ``tests/integration/``.
"""

from __future__ import annotations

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
from tests.conftest import META_HEADERS, mock_all_ollama_executors

_DOC = {
    "type": "image_url",
    "image_url": "data:image/png;base64,iVBORw0KGgo=",
}
IMAGE_USAGE = {
    "created": 1_700_000_000,
    "data": [{"url": "https://cdn.example/generated.png"}],
    "usage": {"input_tokens": 10, "output_tokens": 0},
}


def _app(settings):
    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)
    return application


def _zero_retry() -> RetryPolicy:
    return RetryPolicy(attempts=1, base_delay=0.0, max_delay=0.0, jitter=0.0)


def _frontier_images_settings(tmp_path) -> Settings:
    settings = Settings.model_validate(
        {
            "models": {"l3": "llama3.2:3b"},
            "cache": {"l0": {"enabled": False, "path": str(tmp_path / "l0")}},
            "upstream": {"request_deadline_seconds": 30},
            "frontier": {
                "enabled": True,
                "providers": [
                    {
                        "id": "openai",
                        "base_url": "https://api.openai.com/v1",
                        "model": "dall-e-3",
                        "keys": ["sk-test"],
                    }
                ],
            },
        }
    )
    if settings.frontier.providers and not isinstance(
        settings.frontier.providers[0], FrontierProviderConfig
    ):
        settings.frontier.providers = [
            FrontierProviderConfig.model_validate(p) if isinstance(p, dict) else p
            for p in settings.frontier.providers
        ]
    return settings


def _patch_modality_upstream(monkeypatch, handler) -> list:
    seen: list[httpx.Request] = []

    def wrapped(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return handler(request)

    real = httpx.AsyncClient

    class Patched(real):
        def __init__(self, *args, **kwargs):
            if kwargs.get("transport") is None:
                kwargs["transport"] = httpx.MockTransport(wrapped)
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", Patched)
    for mod in ("daari.gateway.ocr", "daari.gateway.images"):
        monkeypatch.setattr(f"{mod}.httpx.AsyncClient", Patched)
        import importlib

        module = importlib.import_module(mod)
        if hasattr(module, "_http"):
            module._http = None
    return seen


def _ocr_ok(_request: httpx.Request) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "object": "ocr",
            "model": "mistral-ocr-latest",
            "pages": [{"index": 0, "markdown": "page 0", "images": []}],
            "usage_info": {"pages_processed": 1, "doc_size_bytes": 12},
        },
    )


def _image_ok(_request: httpx.Request) -> httpx.Response:
    return httpx.Response(200, json=IMAGE_USAGE)


@pytest.mark.asyncio
async def test_ocr_spent_deadline_is_504_without_upstream(tmp_path, monkeypatch):
    """#2445: spent X-Daari-Deadline-Ms on OCR is 504 and never calls upstream."""
    seen = _patch_modality_upstream(monkeypatch, _ocr_ok)
    settings = _frontier_images_settings(tmp_path)
    settings.ocr.base_url = ""
    settings.ocr.vision_model = ""
    app = _app(settings)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/v1/ocr",
            json={"model": "mistral-ocr-latest", "document": _DOC},
            headers={"X-Daari-Deadline-Ms": "0"},
        )
    assert response.status_code == 504, response.text
    body = response.json()["error"]
    assert body["type"] == "request_deadline_exceeded"
    assert seen == []


@pytest.mark.asyncio
async def test_images_spent_deadline_is_504_without_upstream(tmp_path, monkeypatch):
    """#2445: spent X-Daari-Deadline-Ms on generations is 504 and skips upstream."""
    seen = _patch_modality_upstream(monkeypatch, _image_ok)
    settings = _frontier_images_settings(tmp_path)
    app = _app(settings)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/v1/images/generations",
            json={"prompt": "a red cube", "model": "dall-e-3"},
            headers={"X-Daari-Deadline-Ms": "0"},
        )
    assert response.status_code == 504, response.text
    body = response.json()["error"]
    assert body["type"] == "request_deadline_exceeded"
    assert seen == []


@pytest.mark.asyncio
async def test_ocr_live_deadline_reaches_mocked_upstream(tmp_path, monkeypatch):
    """#2445: a live OCR deadline budget still completes the mocked hop."""
    seen = _patch_modality_upstream(monkeypatch, _ocr_ok)
    settings = _frontier_images_settings(tmp_path)
    settings.ocr.base_url = ""
    settings.ocr.vision_model = ""
    app = _app(settings)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/v1/ocr",
            json={"model": "mistral-ocr-latest", "document": _DOC},
            headers={"X-Daari-Deadline-Ms": "30000"},
        )
    assert response.status_code == 200, response.text
    assert len(seen) == 1


@pytest.mark.asyncio
async def test_images_live_deadline_reaches_mocked_upstream(tmp_path, monkeypatch):
    """#2445: a live generations deadline budget still completes the mocked hop."""
    seen = _patch_modality_upstream(monkeypatch, _image_ok)
    settings = _frontier_images_settings(tmp_path)
    app = _app(settings)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/v1/images/generations",
            json={"prompt": "a red cube", "model": "dall-e-3"},
            headers={"X-Daari-Deadline-Ms": "30000"},
        )
    assert response.status_code == 200, response.text
    assert len(seen) == 1


async def _short_local(_request: InternalRequest) -> InternalResponse:
    return InternalResponse(
        content="no",
        model="llama3.2:3b",
        daari_meta=DaariMeta(
            tier="L3", executor="ollama", latency_ms=1, confidence=0.1
        ),
    )


def _bind_openai_responses(app, monkeypatch, handler) -> None:
    executor = FrontierExecutor(
        base_url="https://api.openai.com/v1",
        default_model="gpt-4o-mini",
        api_key="sk-test",
        provider="openai",
        transport=httpx.MockTransport(handler),
        retry=_zero_retry(),
    )
    app.state.ctx.router.frontier = FrontierPool.from_single(executor)
    app.state.ctx.router.frontier_enabled = True
    mock_all_ollama_executors(monkeypatch, app.state.ctx.router, _short_local)


@pytest.mark.asyncio
async def test_billed_web_search_increments_server_tool_fee_metrics(
    settings, monkeypatch
):
    """#2446: billed web_search settle increments Prom and stats tool-fee counters."""
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    settings.frontier.enabled = True
    settings.frontier.provider = "openai"
    settings.frontier.model = "gpt-4o-mini"
    settings.frontier.base_url = "https://api.openai.com/v1"
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    settings.observability.prometheus = True
    app = _app(settings)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "id": "resp_ws",
                "object": "response",
                "status": "completed",
                "model": "gpt-4o-mini",
                "output": [
                    {
                        "type": "web_search_call",
                        "id": "ws_1",
                        "status": "completed",
                        "action": {"type": "search", "query": "headlines"},
                    },
                    {
                        "type": "message",
                        "id": "msg_1",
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
                ],
                "usage": {"input_tokens": 1000, "output_tokens": 100},
            },
        )

    _bind_openai_responses(app, monkeypatch, handler)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        before = await client.get("/metrics")
        response = await client.post(
            "/v1/responses",
            json={
                "model": "gpt-4o-mini",
                "input": "latest headlines?",
                "web_search_options": {"search_context_size": "low"},
            },
            headers={
                **META_HEADERS,
                "X-Daari-No-Cache": "true",
                "X-Daari-Tier-Override": "L6",
            },
        )
        after = await client.get("/metrics")
        stats = await client.get("/v1/daari/stats")

    assert before.status_code == 200, before.text
    assert 'daari_server_tool_cost_usd_total{tool="web_search"}' not in before.text
    assert response.status_code == 200, response.text
    meta = response.json()["daari_meta"]
    assert meta.get("tool_usage", {}).get("web_search") == 1
    assert float(meta.get("tool_cost_usd") or 0) > 0
    assert after.status_code == 200, after.text
    fee_line = next(
        line
        for line in after.text.splitlines()
        if line.startswith('daari_server_tool_cost_usd_total{tool="web_search"}')
    )
    assert float(fee_line.split()[-1]) == pytest.approx(float(meta["tool_cost_usd"]))
    snap = app.state.ctx.metrics.snapshot(include_histograms=True)
    assert snap["server_tool_cost_usd"]["web_search"] == pytest.approx(
        float(meta["tool_cost_usd"])
    )
    assert stats.status_code == 200, stats.text
    assert stats.json()["server_tool_cost_usd"]["web_search"] == pytest.approx(
        float(meta["tool_cost_usd"])
    )


@pytest.mark.asyncio
async def test_zero_fee_web_fetch_emits_no_server_tool_cost(settings, monkeypatch):
    """#2446: a $0 web_fetch settle does not emit tool-fee counters."""
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    settings.frontier.enabled = True
    settings.frontier.provider = "openai"
    settings.frontier.model = "gpt-4o-mini"
    settings.frontier.base_url = "https://api.openai.com/v1"
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    settings.observability.prometheus = True
    app = _app(settings)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "id": "resp_fetch",
                "object": "response",
                "status": "completed",
                "model": "gpt-4o-mini",
                "output": [
                    {
                        "type": "web_fetch_call",
                        "id": "wf_1",
                        "status": "completed",
                    },
                    {
                        "type": "message",
                        "id": "msg_1",
                        "status": "completed",
                        "role": "assistant",
                        "content": [
                            {
                                "type": "output_text",
                                "text": "Fetched page body with enough detail.",
                                "annotations": [],
                            }
                        ],
                    },
                ],
                "usage": {"input_tokens": 100, "output_tokens": 20},
            },
        )

    _bind_openai_responses(app, monkeypatch, handler)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/v1/responses",
            json={"model": "gpt-4o-mini", "input": "fetch this page"},
            headers={
                **META_HEADERS,
                "X-Daari-No-Cache": "true",
                "X-Daari-Tier-Override": "L6",
            },
        )
        metrics = await client.get("/metrics")
        stats = await client.get("/v1/daari/stats")

    assert response.status_code == 200, response.text
    usage = (response.json().get("daari_meta") or {}).get("tool_usage") or {}
    assert usage.get("web_fetch") == 1
    assert float((response.json().get("daari_meta") or {}).get("tool_cost_usd") or 0) == 0
    assert metrics.status_code == 200, metrics.text
    assert 'daari_server_tool_cost_usd_total{tool="web_fetch"}' not in metrics.text
    snap = app.state.ctx.metrics.snapshot(include_histograms=True)
    assert "web_fetch" not in (snap.get("server_tool_cost_usd") or {})
    assert stats.status_code == 200, stats.text
    assert "web_fetch" not in (stats.json().get("server_tool_cost_usd") or {})
