"""Hermetic gateway fence for the 2026-11-06/07 overnight wave (#2165).

Pins Codex PAT (`at-`) L6 egress to the Codex backend host while local
tiers still win first, ``X-Daari-Priority`` admission incrementing
``daari_admission_priority_total`` on ``/metrics``, and
``allowed_service_tiers`` on keys/teams inventory JSON. Same convention
as other non-@integration modules under ``tests/integration/``.
"""

from __future__ import annotations

import httpx
import pytest
from httpx import ASGITransport, AsyncClient

from daari.auth.virtual_keys import VirtualKeyStore
from daari.gateway.internal import DaariMeta, InternalRequest, InternalResponse
from daari.router.frontier import DEFAULT_CODEX_BASE_URL
from daari.router.retry import RetryPolicy
from daari.router.router import AppContext
from daari.server.app import create_app
from tests.conftest import META_HEADERS, MOCK_MODEL_CONTENT, mock_all_ollama_executors

CHAT = {"model": "daari", "messages": [{"role": "user", "content": "hi"}]}
CODEX_PAT = "at-codex-fence-pat"


def _app(settings):
    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)
    return application


def _fake_local(content: str = MOCK_MODEL_CONTENT):
    async def fake(request: InternalRequest) -> InternalResponse:
        return InternalResponse(
            content=content,
            model=request.model or "llama3.2:3b",
            daari_meta=DaariMeta(tier="L3", executor="ollama", latency_ms=1),
        )

    return fake


def _bind_keys(settings, tmp_path, app) -> VirtualKeyStore:
    settings.server.api_key = "master"
    settings.server.virtual_keys.path = str(tmp_path / "vk.sqlite3")
    settings.server.virtual_keys.enabled = True
    store = VirtualKeyStore(settings.virtual_keys_path)
    app.state.virtual_key_store = store
    app.state.ctx.virtual_key_store = store
    return store


def _codex_json() -> dict:
    return {
        "id": "chatcmpl-codex",
        "choices": [
            {
                "message": {"role": "assistant", "content": "codex hop"},
                "finish_reason": "stop",
            }
        ],
        "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
    }


def _arm_codex_transport(app, seen: list[str]) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(200, json=_codex_json())

    pool = app.state.ctx.router.frontier
    slot = pool.slots[0]
    executor = slot.executor
    executor.transport = httpx.MockTransport(handler)
    executor.retry = RetryPolicy(attempts=1, base_delay=0.0, max_delay=0.0, jitter=0.0)
    executor._http = None
    executor._http_base_url = None


@pytest.mark.asyncio
async def test_codex_pat_local_tiers_win_before_codex_host(settings, monkeypatch):
    """#2159: confident local answer never egresses to the Codex backend."""
    settings.frontier.enabled = True
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    monkeypatch.setenv("OPENAI_API_KEY", CODEX_PAT)
    app = _app(settings)
    mock_all_ollama_executors(monkeypatch, app.state.ctx.router, _fake_local())
    seen: list[str] = []
    _arm_codex_transport(app, seen)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/v1/chat/completions",
            json=CHAT,
            headers=META_HEADERS,
        )

    assert response.status_code == 200, response.text
    assert (response.json().get("daari_meta") or {}).get("tier") == "L3"
    assert seen == [], f"local hop should win; Codex saw {seen}"


@pytest.mark.asyncio
async def test_codex_pat_escalation_hits_codex_backend_host(settings, monkeypatch):
    """#2159: after a low-confidence local hop, Codex PAT egresses to Codex."""
    settings.frontier.enabled = True
    settings.frontier.confidence_threshold = 0.99
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    monkeypatch.setenv("OPENAI_API_KEY", CODEX_PAT)
    app = _app(settings)
    mock_all_ollama_executors(monkeypatch, app.state.ctx.router, _fake_local("no"))
    seen: list[str] = []
    _arm_codex_transport(app, seen)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/v1/chat/completions",
            json={
                "model": "daari",
                "messages": [{"role": "user", "content": "escalate please"}],
            },
            headers=META_HEADERS,
        )

    assert response.status_code == 200, response.text
    assert seen, "expected Codex PAT L6 hop to hit the Codex backend"
    assert seen[0].startswith(f"{DEFAULT_CODEX_BASE_URL}/chat/completions")
    assert "api.openai.com" not in seen[0]


@pytest.mark.asyncio
async def test_priority_admission_increments_metrics_counter(settings, tmp_path, monkeypatch):
    """#2160: X-Daari-Priority admission shows up on /metrics."""
    settings.server.api_key = "master"
    settings.server.virtual_keys.path = str(tmp_path / "vk.sqlite3")
    settings.server.virtual_keys.enabled = True
    settings.server.virtual_keys.allow_request_priority_boost = True
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    settings.observability.prometheus = True
    settings.rate_limit.max_in_flight = 4
    app = _app(settings)
    mock_all_ollama_executors(monkeypatch, app.state.ctx.router, _fake_local())
    store = _bind_keys(settings, tmp_path, app)
    created = store.create("ide", priority="normal")

    headers = {
        "Authorization": f"Bearer {created.plaintext}",
        "X-Daari-Priority": "high",
        "X-Daari-No-Cache": "true",
    }
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        raised = await client.post("/v1/chat/completions", json=CHAT, headers=headers)
        metrics = await client.get("/metrics", headers={"Authorization": "Bearer master"})

    assert raised.status_code == 200, raised.text
    assert 'daari_admission_priority_total{outcome="raised"} 1' in metrics.text


@pytest.mark.asyncio
async def test_keys_and_teams_inventory_carry_allowed_service_tiers(settings, tmp_path):
    """#2158: admin keys/teams JSON exposes allowed_service_tiers."""
    settings.server.api_key = "master"
    settings.server.virtual_keys.path = str(tmp_path / "vk.sqlite3")
    settings.server.virtual_keys.enabled = True
    app = _app(settings)
    store = _bind_keys(settings, tmp_path, app)
    store.create_team("eng", allowed_service_tiers=["default", "flex"])
    created = store.create(
        "locked",
        team="eng",
        allowed_service_tiers=["default", "priority"],
    )

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        keys = await client.get(
            "/v1/daari/keys",
            headers={"Authorization": "Bearer master"},
        )
        teams = await client.get(
            "/v1/daari/teams",
            headers={"Authorization": "Bearer master"},
        )

    assert keys.status_code == 200, keys.text
    assert teams.status_code == 200, teams.text
    key_row = next(
        (row for row in keys.json().get("keys") or [] if row.get("key_id") == created.key.key_id),
        None,
    )
    team_row = next(
        (row for row in teams.json().get("teams") or [] if row.get("name") == "eng"),
        None,
    )
    assert key_row is not None, keys.json()
    assert team_row is not None, teams.json()
    assert key_row["allowed_service_tiers"] == ["default", "priority"]
    assert team_row["allowed_service_tiers"] == ["default", "flex"]
