"""Hermetic gateway fence for the 2026-11-22/23 overnight wave (#2435).

Pins frontier OCR pages × catalog page-rate billing and OpenRouter
``reasoning`` object handling on ``/v1/chat/completions``. Same convention
as other non-@integration modules under ``tests/integration/``.
"""

from __future__ import annotations

import json

import httpx
import pytest
from httpx import ASGITransport, AsyncClient

from daari.config.settings import FrontierProviderConfig
from daari.gateway.cost_headers import COST_HEADER
from daari.gateway.internal import DaariMeta, InternalRequest, InternalResponse
from daari.router.router import AppContext
from daari.server.app import create_app
from tests.conftest import META_HEADERS, mock_all_ollama_executors

_DOC = {
    "type": "image_url",
    "image_url": "data:image/png;base64,iVBORw0KGgo=",
}


def _app(settings):
    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)
    return application


def _enable_frontier(settings) -> None:
    settings.frontier.enabled = True
    settings.frontier.providers = [
        FrontierProviderConfig(
            id="openai",
            base_url="https://api.openai.com/v1",
            model="gpt-4o",
            keys=["sk-test"],
        )
    ]


def _enable_spend(settings, tmp_path) -> None:
    settings.usage.spend.enabled = True
    settings.usage.spend.path = str(tmp_path / "spend.sqlite3")


def _spend_rows(app):
    ledger = app.state.ctx.router.spend_ledger
    return list(ledger.iter_rows(since="2000-01-01T00:00:00+00:00"))


def _patch_ocr_upstream(monkeypatch, handler) -> None:
    from daari.gateway import ocr

    ocr._http = None
    real = httpx.AsyncClient

    class Patched(real):
        def __init__(self, *args, **kwargs):
            if kwargs.get("transport") is None:
                kwargs["transport"] = httpx.MockTransport(handler)
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", Patched)
    monkeypatch.setattr("daari.gateway.ocr.httpx.AsyncClient", Patched)


def _ocr_body(*, pages: int) -> dict:
    return {
        "object": "ocr",
        "model": "mistral-ocr-latest",
        "pages": [
            {"index": i, "markdown": f"page {i}", "images": []} for i in range(pages)
        ],
        "usage_info": {"pages_processed": pages, "doc_size_bytes": 99_999},
    }


async def _fake_execute(request: InternalRequest) -> InternalResponse:
    return InternalResponse(
        content="reasoned answer",
        model="llama3.2:3b",
        reasoning_content="secret chain",
        daari_meta=DaariMeta(
            tier="L3",
            executor="ollama",
            provider_id="ollama",
            latency_ms=5,
            input_tokens=10,
            output_tokens=50,
            usage_estimated=False,
        ),
    )


@pytest.mark.asyncio
async def test_frontier_ocr_ledger_bills_pages_times_catalog_rate(
    settings, tmp_path, monkeypatch
):
    """OCR spend is pages × catalog page rate, not document bytes (#2282)."""

    async def post_pages(pages: int, spend_dir):
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json=_ocr_body(pages=pages))

        _patch_ocr_upstream(monkeypatch, handler)
        _enable_frontier(settings)
        _enable_spend(settings, spend_dir)
        settings.ocr.base_url = ""
        settings.ocr.vision_model = ""
        app = _app(settings)
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.post(
                "/v1/ocr",
                json={"model": "mistral-ocr-latest", "document": _DOC},
            )
        return app, response

    one_dir = tmp_path / "one"
    four_dir = tmp_path / "four"
    one_dir.mkdir()
    four_dir.mkdir()
    one_app, one = await post_pages(1, one_dir)
    four_app, four = await post_pages(4, four_dir)
    assert one.status_code == 200, one.text
    assert four.status_code == 200, four.text
    one_cost = 1 * 0.001
    four_cost = 4 * 0.001
    assert float(one.headers[COST_HEADER]) == pytest.approx(one_cost)
    assert float(four.headers[COST_HEADER]) == pytest.approx(four_cost)
    assert four_cost == pytest.approx(4 * one_cost)
    one_rows = [r for r in _spend_rows(one_app) if r["tier"] == "L6"]
    four_rows = [r for r in _spend_rows(four_app) if r["tier"] == "L6"]
    assert len(one_rows) == 1 and len(four_rows) == 1
    assert float(one_rows[0]["cost_usd"]) == pytest.approx(one_cost)
    assert float(four_rows[0]["cost_usd"]) == pytest.approx(four_cost)
    # 99_999-byte documents must not drive spend.
    assert float(one_rows[0]["cost_usd"]) != pytest.approx(99_999 * 0.001)


@pytest.mark.asyncio
async def test_chat_reasoning_object_effort_and_flat_wins(settings, monkeypatch):
    """``reasoning.effort`` reaches the executor; flat ``reasoning_effort`` wins."""
    seen: list[str | None] = []

    async def capture(request: InternalRequest) -> InternalResponse:
        seen.append(request.sampling.reasoning_effort)
        return await _fake_execute(request)

    app = _app(settings)
    mock_all_ollama_executors(monkeypatch, app.state.ctx.router, capture)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        effort = await client.post(
            "/v1/chat/completions",
            json={
                "model": "llama3.2:3b",
                "messages": [{"role": "user", "content": "reason carefully"}],
                "reasoning": {"effort": "high"},
            },
            headers=META_HEADERS,
        )
        both = await client.post(
            "/v1/chat/completions",
            json={
                "model": "llama3.2:3b",
                "messages": [{"role": "user", "content": "reason carefully"}],
                "reasoning_effort": "low",
                "reasoning": {"effort": "high"},
            },
            headers=META_HEADERS,
        )
    assert effort.status_code == 200, effort.text
    assert both.status_code == 200, both.text
    assert seen == ["high", "low"]
    assert effort.json()["daari_meta"]["reasoning_effort"] == "high"
    assert both.json()["daari_meta"]["reasoning_effort"] == "low"


@pytest.mark.asyncio
async def test_chat_reasoning_exclude_strips_nonstream_and_stream(settings, monkeypatch):
    """``reasoning.exclude`` hides reasoning while usage still counts tokens."""
    app = _app(settings)
    mock_all_ollama_executors(monkeypatch, app.state.ctx.router, _fake_execute)

    async def fake_stream(_request: InternalRequest):
        yield {"message": {"thinking": "secret chain"}}
        yield {"message": {"content": "reasoned answer"}}
        yield {"done": True, "done_reason": "stop"}

    for attr in ("ollama", "ollama_l3", "ollama_l4", "ollama_l5"):
        monkeypatch.setattr(getattr(app.state.ctx.router, attr), "stream", fake_stream)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        kept = await client.post(
            "/v1/chat/completions",
            json={
                "model": "llama3.2:3b",
                "messages": [{"role": "user", "content": "reason carefully"}],
            },
        )
        stripped = await client.post(
            "/v1/chat/completions",
            json={
                "model": "llama3.2:3b",
                "messages": [{"role": "user", "content": "reason carefully"}],
                "reasoning": {"exclude": True},
            },
        )
        streamed = await client.post(
            "/v1/chat/completions",
            json={
                "model": "llama3.2:3b",
                "messages": [{"role": "user", "content": "reason carefully"}],
                "reasoning": {"exclude": True},
                "stream": True,
                "stream_options": {"include_usage": True},
            },
        )
    assert kept.status_code == 200, kept.text
    assert stripped.status_code == 200, stripped.text
    assert streamed.status_code == 200, streamed.text
    assert kept.json()["choices"][0]["message"].get("reasoning") == "secret chain"
    stripped_msg = stripped.json()["choices"][0]["message"]
    assert "reasoning" not in stripped_msg
    assert "reasoning_content" not in stripped_msg
    assert stripped.json()["usage"]["completion_tokens"] == kept.json()["usage"]["completion_tokens"]
    assert stripped.json()["usage"]["completion_tokens"] == 50
    assert "secret chain" not in streamed.text
    assert "reasoned answer" in streamed.text
    usage_chunks = []
    for line in streamed.text.splitlines():
        if not line.startswith("data: ") or line == "data: [DONE]":
            continue
        payload = json.loads(line[6:])
        if payload.get("usage"):
            usage_chunks.append(payload["usage"])
    assert usage_chunks
    assert usage_chunks[-1]["completion_tokens"] >= 1


@pytest.mark.asyncio
async def test_chat_reasoning_context_and_mode_declared_dropped(settings, monkeypatch):
    """Unsupported OpenRouter reasoning.context / mode land in dropped_params."""
    app = _app(settings)
    mock_all_ollama_executors(monkeypatch, app.state.ctx.router, _fake_execute)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/v1/chat/completions",
            json={
                "model": "llama3.2:3b",
                "messages": [{"role": "user", "content": "reason carefully"}],
                "reasoning": {"effort": "high", "context": "foo", "mode": "bar"},
            },
            headers=META_HEADERS,
        )
    assert response.status_code == 200, response.text
    dropped = response.json()["daari_meta"].get("dropped_params") or []
    assert "reasoning.context" in dropped
    assert "reasoning.mode" in dropped
