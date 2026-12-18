"""Hermetic gateway fence for the 2026-10-29/30 wave (#2041).

Pins mid-stream fallback continuation, agent_access_default_deny 403,
pricing alias_of / pricing_provider spend truth, and opt-in team Prometheus
labels. Same convention as other non-@integration modules under
``tests/integration/``.
"""

from __future__ import annotations

import json

import pytest
from httpx import ASGITransport, AsyncClient

from daari.auth.virtual_keys import VirtualKeyStore
from daari.config.settings import ModelPrice
from daari.gateway.cost_headers import COST_HEADER
from daari.gateway.internal import DaariMeta, InternalRequest, InternalResponse
from daari.observability.metrics import sync_team_metrics_allowlist
from daari.pricing import cost_usd
from daari.router.router import AppContext
from daari.server.app import create_app
from tests.conftest import META_HEADERS, mock_all_ollama_executors


def _app(settings):
    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)
    return application


@pytest.mark.asyncio
async def test_midstream_continue_happy_path_same_sse_id(settings, monkeypatch):
    """#2003: opt-in mid-stream continue yields fallback tokens on one SSE id."""
    app = _app(settings)
    router = app.state.ctx.router
    router.stream_fallback_continue = True
    calls = {"n": 0}

    async def dying_then_continue(request: InternalRequest):
        calls["n"] += 1
        if calls["n"] == 1:
            yield {"message": {"content": "HI "}}
            raise RuntimeError("upstream died mid-chunk")
        yield {"message": {"content": "THERE"}}
        yield {"done": True}

    for attr in ("ollama_l3", "ollama_l4", "ollama_l5", "ollama"):
        executor = getattr(router, attr, None)
        if executor is not None:
            monkeypatch.setattr(executor, "stream", dying_then_continue)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/v1/chat/completions",
            json={
                "model": "daari",
                "stream": True,
                "messages": [
                    {
                        "role": "user",
                        "content": "explain quantum decoherence in detail please",
                    }
                ],
            },
            headers={**META_HEADERS, "X-Daari-Tier-Override": "L4"},
        )
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    texts: list[str] = []
    ids: set[str] = set()
    for line in response.text.splitlines():
        if not line.startswith("data: ") or line.endswith("[DONE]"):
            continue
        payload = json.loads(line[len("data: ") :])
        if isinstance(payload, dict) and payload.get("id"):
            ids.add(payload["id"])
        if "error" in payload:
            continue
        for choice in payload.get("choices", []):
            texts.append(choice.get("delta", {}).get("content") or "")
    joined = "".join(texts)
    assert "HI " in joined
    assert "THERE" in joined
    assert len(ids) == 1
    assert router.metrics.stream_fallback_continue >= 1


@pytest.mark.asyncio
async def test_agent_access_default_deny_403_without_grant(
    settings, tmp_path, monkeypatch
):
    """#2004: empty grants → 403 when agent_access_default_deny is on."""
    settings.server.api_key = "master"
    settings.server.virtual_keys.path = str(tmp_path / "vk.sqlite3")
    settings.server.virtual_keys.agent_access_default_deny = True
    settings.frontier.enabled = True
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    store = VirtualKeyStore(settings.virtual_keys_path)
    denied = store.create("nogrant", client_id="nogrant")
    granted = store.create(
        "withgrant", client_id="withgrant", metadata={"agents_access": True}
    )
    application = _app(settings)
    application.state.virtual_key_store = store
    application.state.ctx.virtual_key_store = store
    application.state.ctx.router.frontier_enabled = True
    application.state.ctx.router.frontier = type("F", (), {"api_key": "sk-test"})()

    async def fake_route(request: InternalRequest) -> InternalResponse:
        return InternalResponse(
            content="ok",
            model="m",
            daari_meta=DaariMeta(tier="L6", executor="openai", latency_ms=1),
        )

    application.state.ctx.router.route = fake_route
    body = {
        "model": "gpt-6.1-sol",
        "input": "delegate",
        "multi_agent": {"enabled": True},
    }
    async with AsyncClient(
        transport=ASGITransport(app=application), base_url="http://test"
    ) as client:
        blocked = await client.post(
            "/v1/responses",
            headers={"Authorization": f"Bearer {denied.plaintext}"},
            json=body,
        )
        allowed = await client.post(
            "/v1/responses",
            headers={"Authorization": f"Bearer {granted.plaintext}"},
            json=body,
        )
    assert blocked.status_code == 403
    detail = str(blocked.json().get("detail", "")).lower()
    assert "agent" in detail or "grant" in detail
    assert allowed.status_code != 403


@pytest.mark.asyncio
async def test_pricing_alias_reflected_in_cost_and_meta(settings, monkeypatch):
    """#2005: alias_of / pricing_provider rates land in cost header + meta."""
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-key")
    settings.frontier.enabled = True
    settings.pricing.models["openrouter/gpt-4o-mini"] = ModelPrice(
        alias_of="gpt-4o-mini"
    )
    settings.frontier.model = "openrouter/gpt-4o-mini"
    app = _app(settings)

    async def _low_confidence(request: InternalRequest) -> InternalResponse:
        return InternalResponse(
            content="short",
            model="llama3.2:3b",
            daari_meta=DaariMeta(
                tier="L3",
                executor="ollama",
                provider_id="ollama",
                latency_ms=1,
                confidence=0.1,
            ),
        )

    async def fake_l6(
        request: InternalRequest, *, escalated_from: str, local_confidence: float
    ):
        return InternalResponse(
            content="Frontier answer priced via catalog alias.",
            model="openrouter/gpt-4o-mini",
            daari_meta=DaariMeta(
                tier="L6",
                executor="frontier",
                provider_id="openai",
                model="openrouter/gpt-4o-mini",
                escalated_from=escalated_from,
                input_tokens=1_000_000,
                output_tokens=500_000,
            ),
        )

    mock_all_ollama_executors(monkeypatch, app.state.ctx.router, _low_confidence)
    monkeypatch.setattr(app.state.ctx.router.frontier, "execute", fake_l6)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/v1/chat/completions",
            json={
                "model": "llama3.2:3b",
                "messages": [{"role": "user", "content": "hard question"}],
            },
            headers=META_HEADERS,
        )
    expected = cost_usd(
        "openrouter/gpt-4o-mini",
        1_000_000,
        500_000,
        settings.pricing,
        fallback_per_1k=settings.usage.frontier_price_per_1k_tokens,
    )
    assert expected > 0
    assert response.status_code == 200, response.text
    assert float(response.headers[COST_HEADER]) == pytest.approx(expected)
    meta = response.json()["daari_meta"]
    assert meta["tier"] == "L6"
    assert float(meta.get("cost_usd", 0)) == pytest.approx(expected)


@pytest.mark.asyncio
async def test_team_metrics_label_on_prometheus_scrape(
    settings, tmp_path, monkeypatch
):
    """#1997: observability.team_metrics adds team= on request series."""
    settings.server.api_key = "master"
    settings.server.virtual_keys.path = str(tmp_path / "vk.sqlite3")
    settings.observability.team_metrics = True
    settings.observability.prometheus = True
    settings.usage.spend.enabled = True
    settings.usage.spend.path = str(tmp_path / "spend.sqlite3")
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False

    store = VirtualKeyStore(settings.virtual_keys_path)
    team = store.create_team("acme")
    key = store.create("alice", client_id="alice", team="acme")
    app = _app(settings)
    app.state.virtual_key_store = store
    app.state.ctx.virtual_key_store = store
    sync_team_metrics_allowlist(app.state.ctx.metrics, store)
    assert app.state.ctx.metrics.team_metrics is True

    async def fake_stream(_request: InternalRequest):
        yield {"message": {"content": "ok from fence enough length here"}, "done": False}
        yield {"message": {"content": ""}, "done": True}

    for attr in ("ollama", "ollama_l3", "ollama_l4", "ollama_l5"):
        executor = getattr(app.state.ctx.router, attr, None)
        if executor is not None:
            monkeypatch.setattr(executor, "stream", fake_stream)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        chat = await client.post(
            "/v1/chat/completions",
            json={
                "model": "llama3.2:3b",
                "stream": True,
                "messages": [{"role": "user", "content": "team fence"}],
            },
            headers={
                "Authorization": f"Bearer {key.plaintext}",
                "X-Daari-No-Cache": "true",
            },
        )
        assert chat.status_code == 200, chat.text
        metrics = await client.get(
            "/metrics", headers={"Authorization": "Bearer master"}
        )
    assert metrics.status_code == 200
    body = metrics.text
    # Stream path binds spend context before metrics.record, so the VK team
    # id appears; legacy tier-only series must not when team_metrics is on.
    assert f'daari_requests_total{{tier="L3",team="{team.team_id}"}}' in body
    assert 'daari_requests_total{tier="L3"} ' not in body
