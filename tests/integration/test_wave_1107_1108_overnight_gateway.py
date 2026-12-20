"""Hermetic gateway fence for the 2026-11-07/11-08 overnight wave (#2184).

Pins PATCH of ``routing.virtual_model_latency_slo_ms`` under config ownership,
Anthropic message-thread counters on ``/metrics`` and ``/v1/daari/stats``,
opt-in ``user_agent.original`` on the root GenAI span, SLO map on stats (the
web-ui inventory source), and audit ``client_ip`` omission. Same convention
as other non-@integration modules under ``tests/integration/``.
"""

from __future__ import annotations

import pytest
import yaml
from httpx import ASGITransport, AsyncClient

from daari.auth.virtual_keys import VirtualKeyStore
from daari.enterprise.audit import OMITTED_CLIENT_IP, AuditLog, _invalid_key_seen
from daari.gateway.internal import DaariMeta, InternalRequest, InternalResponse
from daari.router.anthropic_messages import (
    THREAD_BETA,
    clear_anthropic_thread_creates,
    note_anthropic_thread_create,
)
from daari.router.router import AppContext
from daari.server.app import create_app
from tests.conftest import META_HEADERS, MOCK_MODEL_CONTENT, mock_all_ollama_executors

CHAT = {"model": "daari", "messages": [{"role": "user", "content": "hi"}]}
REQUESTER_IP = "203.0.113.50"


@pytest.fixture(autouse=True)
def _reset_thread_and_invalid_key_state() -> None:
    clear_anthropic_thread_creates()
    _invalid_key_seen.clear()
    yield
    clear_anthropic_thread_creates()
    _invalid_key_seen.clear()


def _app(settings):
    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)
    return application


def _fake_local(content: str = MOCK_MODEL_CONTENT, *, tier: str = "L3"):
    async def fake(request: InternalRequest) -> InternalResponse:
        return InternalResponse(
            content=content,
            model=request.model or "llama3.2:3b",
            daari_meta=DaariMeta(tier=tier, executor="ollama", provider_id="ollama", latency_ms=1),
        )

    return fake


def _isolate_tracer(monkeypatch):
    pytest.importorskip("opentelemetry.sdk")
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import (
        InMemorySpanExporter,
    )

    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))

    def get_tracer(name: str, *args, **kwargs):
        return provider.get_tracer(name)

    monkeypatch.setattr("opentelemetry.trace.get_tracer", get_tracer)
    return exporter


def _bind_keys(settings, tmp_path, app) -> VirtualKeyStore:
    settings.server.api_key = "master"
    settings.server.virtual_keys.path = str(tmp_path / "vk.sqlite3")
    settings.server.virtual_keys.enabled = True
    store = VirtualKeyStore(settings.virtual_keys_path)
    app.state.virtual_key_store = store
    app.state.ctx.virtual_key_store = store
    return store


@pytest.mark.asyncio
async def test_patch_virtual_model_latency_slo_ms_honors_ownership(
    settings, tmp_path, monkeypatch
):
    """#2125: PATCH SLO map is 403 for non-editors and reloads the live router."""
    settings.observability.config_editor = True
    settings.server.api_key = "master-sekret"
    settings.server.virtual_keys.path = str(tmp_path / "vk.sqlite3")
    settings.enterprise.sso.enabled = False
    settings.enterprise.audit_path = str(tmp_path / "audit.sqlite3")
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    settings.routing.virtual_models = {"chat": ["L3", "L4"]}
    settings.routing.virtual_model_selection = "ordered"
    settings.routing.virtual_model_latency_slo_ms = {}
    monkeypatch.setenv("HOME", str(tmp_path))
    daari_dir = tmp_path / ".daari"
    daari_dir.mkdir()
    (daari_dir / "config.yaml").write_text(
        yaml.safe_dump(
            {
                "routing": {
                    "virtual_models": {"chat": ["L3", "L4"]},
                    "virtual_model_latency_slo_ms": {},
                }
            }
        ),
        encoding="utf-8",
    )
    store = VirtualKeyStore(settings.virtual_keys_path)
    created = store.create("agent", client_id="agent", daily_budget_usd=1.0)
    app = _app(settings)
    app.state.virtual_key_store = store
    app.state.ctx.virtual_key_store = store

    headers_vk = {"Authorization": f"Bearer {created.plaintext}"}
    headers_master = {"Authorization": "Bearer master-sekret"}
    slo_map = {"chat": 500.0}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        got = await client.get("/v1/daari/config", headers=headers_master)
        assert got.status_code == 200, got.text
        assert got.json()["routing"]["virtual_model_latency_slo_ms"] == {}
        assert got.json()["ownership"]["routing.virtual_model_latency_slo_ms"]["editable"] is True

        denied = await client.patch(
            "/v1/daari/config",
            headers=headers_vk,
            json={"routing": {"virtual_model_latency_slo_ms": slo_map}},
        )
        assert denied.status_code == 403
        assert settings.routing.virtual_model_latency_slo_ms == {}

        unknown = await client.patch(
            "/v1/daari/config",
            headers=headers_master,
            json={"routing": {"virtual_model_latency_slo_ms": {"nope": 100.0}}},
        )
        assert unknown.status_code == 400
        assert settings.routing.virtual_model_latency_slo_ms == {}

        patched = await client.patch(
            "/v1/daari/config",
            headers=headers_master,
            json={"routing": {"virtual_model_latency_slo_ms": slo_map}},
        )
        assert patched.status_code == 200, patched.text
        assert patched.json()["routing"]["virtual_model_latency_slo_ms"] == slo_map
        assert settings.routing.virtual_model_latency_slo_ms == slo_map
        assert app.state.ctx.router.virtual_model_latency_slo_ms == slo_map

        stats = await client.get("/v1/daari/stats", headers=headers_master)
        assert stats.status_code == 200, stats.text
        assert stats.json()["virtual_model_latency_slo_ms"] == slo_map


@pytest.mark.asyncio
async def test_message_thread_counters_on_metrics_and_stats(settings):
    """#2133: L6 create/continue increment thread counters on metrics and stats."""
    settings.frontier.enabled = True
    settings.frontier.provider = "anthropic"
    settings.frontier.base_url = "https://api.anthropic.com"
    settings.frontier.model = "claude-sonnet-5-5"
    settings.observability.prometheus = True
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    app = _app(settings)
    app.state.ctx.router.frontier_enabled = True

    async def fake_route(request: InternalRequest) -> InternalResponse:
        return InternalResponse(
            content="thread-ok-enough-length",
            model="claude-sonnet-5-5",
            daari_meta=DaariMeta(tier="L6", executor="frontier", latency_ms=1),
        )

    app.state.ctx.router.route = fake_route  # type: ignore[method-assign]
    headers = {
        **META_HEADERS,
        "anthropic-version": "2023-06-01",
        "anthropic-beta": THREAD_BETA,
        "x-api-key": "test",
        "X-Daari-Tier-Override": "L6",
    }
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        created = await client.post(
            "/v1/messages",
            headers=headers,
            json={
                "model": "claude-sonnet-5-5",
                "max_tokens": 16,
                "messages": [{"role": "user", "content": "hi"}],
                "thread": {"type": "create"},
            },
        )
        assert created.status_code == 200, created.text
        prior = created.json().get("id") or "msg_prior"
        note_anthropic_thread_create(str(prior))
        note_anthropic_thread_create("*")
        continued = await client.post(
            "/v1/messages",
            headers=headers,
            json={
                "model": "claude-sonnet-5-5",
                "max_tokens": 16,
                "messages": [{"role": "user", "content": "again"}],
                "thread": {"type": "continue", "previous_message_id": str(prior)},
            },
        )
        metrics = await client.get("/metrics")
        stats = await client.get("/v1/daari/stats")

    assert continued.status_code == 200, continued.text
    assert 'daari_anthropic_message_thread_total{kind="create"} 1' in metrics.text
    assert 'daari_anthropic_message_thread_total{kind="continue"} 1' in metrics.text
    counts = stats.json().get("anthropic_message_thread") or {}
    assert counts.get("create") == 1
    assert counts.get("continue") == 1


@pytest.mark.asyncio
async def test_otel_user_agent_opt_in_on_root_span(settings, monkeypatch):
    """#2134: User-Agent copies to user_agent.original only when opted in."""
    exporter = _isolate_tracer(monkeypatch)
    settings.observability.otel = True
    settings.observability.otel_include_user_agent = True
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    app = _app(settings)
    app.state.ctx.router.otel_enabled = True
    app.state.ctx.router.otel_include_user_agent = True
    mock_all_ollama_executors(monkeypatch, app.state.ctx.router, _fake_local())

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        flagged = await client.post(
            "/v1/chat/completions",
            json=CHAT,
            headers={
                **META_HEADERS,
                "User-Agent": "Cursor/1.0",
                "X-Daari-No-Cache": "true",
            },
        )

    assert flagged.status_code == 200, flagged.text
    roots = [span for span in exporter.get_finished_spans() if span.parent is None]
    assert roots, "expected a root GenAI span"
    assert dict(roots[-1].attributes or {})["user_agent.original"] == "Cursor/1.0"

    exporter.clear()
    settings.observability.otel_include_user_agent = False
    app_off = _app(settings)
    app_off.state.ctx.router.otel_enabled = True
    app_off.state.ctx.router.otel_include_user_agent = False
    mock_all_ollama_executors(monkeypatch, app_off.state.ctx.router, _fake_local())

    async with AsyncClient(transport=ASGITransport(app=app_off), base_url="http://test") as client:
        flag_off = await client.post(
            "/v1/chat/completions",
            json={"model": "daari", "messages": [{"role": "user", "content": "flag off"}]},
            headers={
                **META_HEADERS,
                "User-Agent": "Cursor/1.0",
                "X-Daari-No-Cache": "true",
            },
        )

    assert flag_off.status_code == 200, flag_off.text
    roots_off = [span for span in exporter.get_finished_spans() if span.parent is None]
    assert roots_off, "expected a root GenAI span with the flag off"
    assert "user_agent.original" not in dict(roots_off[-1].attributes or {})


@pytest.mark.asyncio
async def test_slo_map_visible_on_stats_and_admin_inventory(settings, tmp_path):
    """#2135: configured SLO map is on stats and config inventory used by the console."""
    settings.observability.config_editor = True
    settings.server.api_key = "master"
    settings.routing.virtual_models = {"chat": ["L3", "L4"]}
    settings.routing.virtual_model_latency_slo_ms = {"chat": 250.0}
    app = _app(settings)
    store = _bind_keys(settings, tmp_path, app)
    store.create_team("eng")
    store.create("agent", team="eng", client_id="agent")

    master = {"Authorization": "Bearer master"}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        stats = await client.get("/v1/daari/stats", headers=master)
        config = await client.get("/v1/daari/config", headers=master)
        keys = await client.get("/v1/daari/keys", headers=master)
        teams = await client.get("/v1/daari/teams", headers=master)

    assert stats.status_code == 200, stats.text
    assert stats.json()["virtual_model_latency_slo_ms"] == {"chat": 250.0}
    assert config.status_code == 200, config.text
    assert config.json()["routing"]["virtual_model_latency_slo_ms"] == {"chat": 250.0}
    assert keys.status_code == 200, keys.text
    assert teams.status_code == 200, teams.text
    assert keys.json().get("keys")
    assert teams.json().get("teams")

    settings.routing.virtual_model_latency_slo_ms = {}
    app_empty = _app(settings)
    async with AsyncClient(
        transport=ASGITransport(app=app_empty), base_url="http://test"
    ) as client:
        empty = await client.get("/v1/daari/stats", headers=master)
    assert empty.status_code == 200, empty.text
    assert empty.json()["virtual_model_latency_slo_ms"] == {}


async def _trip_auth_throttle(settings, tmp_path, *, omit: bool) -> list[dict]:
    settings.server.api_key = "master-secret"
    settings.auth.max_failures = 2
    settings.auth.exempt_loopback = False
    settings.security.audit.omit_client_ip = omit
    settings.enterprise.audit_path = str(tmp_path / f"audit-{'omit' if omit else 'keep'}.sqlite3")
    app = _app(settings)
    app.state.auth_throttle.exempt_loopback = False
    transport = ASGITransport(app=app, client=(REQUESTER_IP, 50000))
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        for _ in range(2):
            bad = await client.post(
                "/v1/chat/completions",
                json=CHAT,
                headers={"Authorization": "Bearer dk_badsecret999"},
            )
            assert bad.status_code == 401, bad.text
        throttled = await client.post(
            "/v1/chat/completions",
            json=CHAT,
            headers={"Authorization": "Bearer dk_badsecret999"},
        )
    assert throttled.status_code == 429, throttled.text
    assert throttled.json()["error"]["code"] == "auth_throttled"
    return AuditLog(settings.enterprise.audit_path).list(action="auth.throttled")


@pytest.mark.asyncio
async def test_audit_omits_client_ip_only_when_flag_on(settings, tmp_path):
    """#2136: auth.throttled rows keep client_ip unless omit_client_ip is on."""
    kept = await _trip_auth_throttle(settings, tmp_path, omit=False)
    assert len(kept) == 1
    assert kept[0]["actor"] == REQUESTER_IP
    assert kept[0]["detail"]["client_ip"] == REQUESTER_IP

    omitted = await _trip_auth_throttle(settings, tmp_path, omit=True)
    assert len(omitted) == 1
    assert omitted[0]["actor"] == OMITTED_CLIENT_IP
    assert omitted[0]["detail"]["client_ip"] == OMITTED_CLIENT_IP
    assert REQUESTER_IP not in omitted[0]["actor"]
    assert REQUESTER_IP not in str(omitted[0]["detail"])
