"""Hermetic gateway fence for the 2026-11-15 evening wave (#2307).

Pins midstream continue refusal after delivered tool_calls (chat +
Responses), the Grafana ``stream_fallback_continue`` panel, the doctor tip
when ``routing.stream_fallback_continue`` is on, Prom/stats Responses
truncation counters, and the shipped ``truncation: auto`` / ``disabled``
regression. Same convention as other non-@integration modules under
``tests/integration/``.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient

from daari.gateway.internal import DaariMeta, InternalRequest, InternalResponse
from daari.router.router import AppContext
from daari.server.app import create_app
from daari.setup.doctor import _check_stream_fallback_continue, run_doctor
from tests.conftest import META_HEADERS

ROOT = Path(__file__).resolve().parents[2]
DASHBOARD = ROOT / "deploy" / "grafana" / "daari-dashboard.json"

CHAT_TOOLS = [{"type": "function", "function": {"name": "read_file", "parameters": {}}}]
RESPONSES_TOOLS = [{"type": "function", "name": "read_file", "parameters": {}}]


def _app(settings):
    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)
    return application


def _patch_dying_after_tool_calls(monkeypatch, router) -> dict[str, int]:
    calls = {"n": 0}

    async def dying_then_continue(request: InternalRequest):
        calls["n"] += 1
        if calls["n"] == 1:
            yield {
                "message": {
                    "content": "",
                    "tool_calls": [
                        {
                            "function": {
                                "name": "read_file",
                                "arguments": {"path": "a.py"},
                            }
                        }
                    ],
                }
            }
            raise RuntimeError("upstream died after tool_calls")
        yield {"message": {"content": "CONTINUED"}}
        yield {"done": True}

    seen: set[int] = set()
    for attr in ("ollama_l3", "ollama_l4", "ollama_l5", "ollama"):
        executor = getattr(router, attr, None)
        if executor is None or id(executor) in seen:
            continue
        seen.add(id(executor))
        monkeypatch.setattr(executor, "stream", dying_then_continue)
    return calls


def _mock_route(app, *, content: str = "ok"):
    async def fake_route(request: InternalRequest) -> InternalResponse:
        fake_route.last_request = request
        meta = DaariMeta(tier="L3", executor="ollama", latency_ms=1)
        if request.meta.compact_to_fit:
            meta.compact_to_fit = dict(request.meta.compact_to_fit)
        return InternalResponse(content=content, model="m", daari_meta=meta)

    app.state.ctx.router.route = fake_route
    return fake_route


def _tiny_windows(app, *, l3: int = 40) -> None:
    app.state.ctx.router.context_windows = {"L3": l3, "L4": 200, "L5": 1000}


def _oversized_input(*, chars: int = 400) -> str:
    return "x" * chars


def _chat_tool_deltas(body: str) -> int:
    count = 0
    for line in body.splitlines():
        if not line.startswith("data: ") or line.endswith("[DONE]"):
            continue
        payload = json.loads(line[len("data: ") :])
        if "error" in payload:
            continue
        for choice in payload.get("choices", []):
            if choice.get("delta", {}).get("tool_calls"):
                count += 1
    return count


def _chat_has_error(body: str, error_type: str) -> bool:
    for line in body.splitlines():
        if not line.startswith("data: ") or line.endswith("[DONE]"):
            continue
        payload = json.loads(line[len("data: ") :])
        err = payload.get("error") if isinstance(payload, dict) else None
        if isinstance(err, dict) and err.get("type") == error_type:
            return True
    return False


@pytest.mark.asyncio
async def test_chat_stream_refuses_continue_after_tool_calls(settings, monkeypatch):
    """#2303: chat SSE must not midstream-continue after delivered tool_calls."""
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    app = _app(settings)
    router = app.state.ctx.router
    router.stream_fallback_continue = True
    calls = _patch_dying_after_tool_calls(monkeypatch, router)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/v1/chat/completions",
            json={
                "model": "daari",
                "stream": True,
                "tools": CHAT_TOOLS,
                "messages": [{"role": "user", "content": "read a.py"}],
            },
            headers={
                **META_HEADERS,
                "X-Daari-Tier-Override": "L4",
                "X-Daari-No-Cache": "true",
                "X-Daari-Tools": "passthrough",
            },
        )

    assert response.status_code == 200, response.text
    body = response.text
    assert _chat_tool_deltas(body) >= 1
    assert "CONTINUED" not in body
    assert _chat_has_error(body, "stream_incomplete")
    assert calls["n"] == 1
    assert router.metrics.stream_fallback_continue == 0


@pytest.mark.asyncio
async def test_responses_stream_refuses_continue_after_tool_calls(settings, monkeypatch):
    """#2303: Responses SSE must not midstream-continue after delivered tool_calls."""
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    app = _app(settings)
    router = app.state.ctx.router
    router.stream_fallback_continue = True
    calls = _patch_dying_after_tool_calls(monkeypatch, router)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/v1/responses",
            json={
                "model": "daari",
                "stream": True,
                "tools": RESPONSES_TOOLS,
                "input": "read a.py",
            },
            headers={**META_HEADERS, "X-Daari-Tier-Override": "L4", "X-Daari-No-Cache": "true"},
        )

    assert response.status_code == 200, response.text
    body = response.text
    assert "response.output_item.added" in body
    assert "function_call" in body
    assert "CONTINUED" not in body
    assert calls["n"] == 1
    assert router.metrics.stream_fallback_continue == 0


def test_grafana_dashboard_includes_stream_fallback_continue_panel():
    """#2304: overview Grafana JSON charts stream_fallback_continue."""
    payload = json.loads(DASHBOARD.read_text(encoding="utf-8"))
    panel = next(
        (
            p
            for p in payload["panels"]
            if "stream fallback continue" in p.get("title", "").lower()
            or "midstream continue" in p.get("title", "").lower()
        ),
        None,
    )
    assert panel is not None, "expected a stream_fallback_continue panel"
    exprs = [t.get("expr", "") for t in panel.get("targets", [])]
    assert any("daari_stream_fallback_continue_total" in expr for expr in exprs)


def test_doctor_tips_when_stream_fallback_continue_on(settings):
    """#2305: doctor tips when routing.stream_fallback_continue is on."""
    settings.routing.stream_fallback_continue = True
    row = _check_stream_fallback_continue(settings)
    assert row is not None
    assert row.name == "stream_fallback_continue"
    detail = row.detail.lower()
    assert "stream_fallback_continue" in detail or "midstream" in detail

    settings.routing.stream_fallback_continue = False
    assert _check_stream_fallback_continue(settings) is None
    rows = run_doctor(settings, httpx_client=None)
    assert not any(r.name == "stream_fallback_continue" for r in rows)


@pytest.mark.asyncio
async def test_prom_and_stats_expose_truncation_counters(settings):
    """#2306: Prom/stats expose Responses truncation auto/rejected counters."""
    app = _app(settings)
    _tiny_windows(app, l3=40)
    _mock_route(app)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        before_stats = await client.get("/v1/daari/stats")
        assert before_stats.status_code == 200
        assert before_stats.json()["responses_truncation_auto"] == 0
        assert before_stats.json()["responses_truncation_rejected"] == 0

        rejected = await client.post(
            "/v1/responses",
            json={"model": "daari", "input": _oversized_input(), "truncation": "disabled"},
        )
        turns = [{"role": "user", "content": f"t{i} " + ("y" * 80)} for i in range(8)]
        compacted = await client.post(
            "/v1/responses",
            json={"model": "daari", "input": turns, "truncation": "auto"},
        )
        after_stats = await client.get("/v1/daari/stats")
        metrics = await client.get("/metrics")

    assert rejected.status_code == 400
    assert compacted.status_code == 200, compacted.text
    assert after_stats.status_code == 200
    body = after_stats.json()
    assert body["responses_truncation_auto"] == 1
    assert body["responses_truncation_rejected"] == 1
    assert metrics.status_code == 200, metrics.text
    assert "daari_responses_truncation_auto_total 1" in metrics.text
    assert "daari_responses_truncation_rejected_total 1" in metrics.text


@pytest.mark.asyncio
async def test_truncation_auto_compacts_and_disabled_400s(settings):
    """#2215 regression: auto still compact; disabled still 400 on oversized input."""
    app = _app(settings)
    _tiny_windows(app, l3=40)
    fake = _mock_route(app)
    turns = [{"role": "user", "content": f"turn-{i} " + ("y" * 80)} for i in range(8)]

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        auto = await client.post(
            "/v1/responses",
            json={"model": "daari", "input": turns, "truncation": "auto"},
            headers=META_HEADERS,
        )
        disabled = await client.post(
            "/v1/responses",
            json={"model": "daari", "input": _oversized_input(), "truncation": "disabled"},
        )

    assert auto.status_code == 200, auto.text
    compact = auto.json()["daari_meta"]["compact_to_fit"]
    assert compact["tokens_after"] < compact["tokens_before"]
    assert disabled.status_code == 400
    assert disabled.json()["error"]["code"] == "context_length_exceeded"
    assert hasattr(fake, "last_request")
