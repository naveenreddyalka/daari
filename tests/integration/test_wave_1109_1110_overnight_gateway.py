"""Hermetic gateway fence for the 2026-11-09/11-10 overnight wave (#2218).

Pins admin PATCH of ``allowed_ips`` deny/allow, AU/IN/JP residency 1.10×
ledger cost, ``signal_overrides`` ``reasoning_effort`` on the captured
upstream body, and last-known-good virtual-key auth across a Postgres
blip. Same convention as other non-@integration modules under
``tests/integration/``.
"""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient

from daari.auth.postgres_virtual_keys import PostgresBackendUnavailable
from daari.auth.virtual_keys import VirtualKeyStore
from daari.config.settings import SignalOverrideRule
from daari.gateway.cost_headers import COST_HEADER
from daari.gateway.internal import DaariMeta, InternalRequest, InternalResponse
from daari.pricing import cost_usd
from daari.router.frontier import FrontierExecutor
from daari.router.router import AppContext
from daari.server.app import create_app
from tests.conftest import META_HEADERS, MOCK_MODEL_CONTENT, mock_all_ollama_executors

CHAT = {
    "model": "llama3.2:3b",
    "messages": [{"role": "user", "content": "hi"}],
}
RESIDENCY_MODEL = "gpt-6-luna"
RESIDENCY_TOKENS = (1_000_000, 1_000_000)


def _app(settings):
    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)
    return application


def _bind_store(application, store):
    application.state.virtual_key_store = store
    application.state.ctx.virtual_key_store = store


async def _fake_ok(request: InternalRequest) -> InternalResponse:
    return InternalResponse(
        content=MOCK_MODEL_CONTENT,
        model=request.model or "llama3.2:3b",
        daari_meta=DaariMeta(tier="L3", executor="ollama", latency_ms=1),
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


def _enable_spend(settings, tmp_path):
    settings.usage.spend.enabled = True
    settings.usage.spend.path = str(tmp_path / "spend.sqlite3")


def _spend_rows(app):
    ledger = app.state.ctx.router.spend_ledger
    return list(ledger.iter_rows(since="2000-01-01T00:00:00+00:00"))


def _wire_l6(application, monkeypatch, fake_l6):
    frontier = FrontierExecutor(
        base_url="https://api.openai.com/v1",
        default_model=RESIDENCY_MODEL,
        api_key="sk-test",
        provider="openai",
    )
    frontier.execute = fake_l6  # type: ignore[method-assign]
    application.state.ctx.router.frontier = frontier
    application.state.ctx.router.frontier_enabled = True
    mock_all_ollama_executors(monkeypatch, application.state.ctx.router, _short_local)


class _BlipStore:
    """SQLite VK store that can raise PostgresBackendUnavailable on demand."""

    enabled = True
    unreachable = False

    def __init__(self, inner: VirtualKeyStore):
        self._inner = inner
        self.down = False

    def resolve(self, plaintext: str, *, now=None):
        if self.down:
            raise PostgresBackendUnavailable("virtual_keys", "simulated")
        return self._inner.resolve(plaintext, now=now)

    def list(self):
        if self.down:
            raise PostgresBackendUnavailable("virtual_keys", "simulated")
        return self._inner.list()

    def get_team(self, team_id: str | None = None, *, name: str | None = None):
        # Real SQLite/Postgres stores return None without a backend read.
        if not team_id and not name:
            return None
        if self.down:
            raise PostgresBackendUnavailable("virtual_keys", "simulated")
        return self._inner.get_team(team_id, name=name)

    def __getattr__(self, name: str):
        return getattr(self._inner, name)


@pytest.mark.asyncio
async def test_allowed_ips_deny_then_allow_after_admin_patch(
    settings, tmp_path, monkeypatch
):
    """#2154: non-matching IP 403s; admin PATCH then admits the same client."""
    from daari.auth import invalid_key_throttle

    settings.server.api_key = "master"
    settings.server.virtual_keys.path = str(tmp_path / "vk-ip-patch-wave.sqlite3")
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    store = VirtualKeyStore(settings.virtual_keys_path)
    locked = store.create("locked", allowed_ips=["203.0.113.0/24"])
    application = _app(settings)
    _bind_store(application, store)
    mock_all_ollama_executors(monkeypatch, application.state.ctx.router, _fake_ok)

    monkeypatch.setattr(
        invalid_key_throttle,
        "client_ip_from_request",
        lambda _req: "198.51.100.9",
    )
    async with AsyncClient(
        transport=ASGITransport(app=application), base_url="http://test"
    ) as client:
        denied = await client.post(
            "/v1/chat/completions",
            headers={
                "Authorization": f"Bearer {locked.plaintext}",
                "X-Daari-No-Cache": "true",
            },
            json=CHAT,
        )
        assert denied.status_code == 403, denied.text
        assert denied.json()["error"]["code"] == "ip_not_allowed"

        patched = await client.patch(
            f"/v1/daari/keys/{locked.key.key_id}",
            headers={"Authorization": "Bearer master"},
            json={"allowed_ips": ["198.51.100.9"]},
        )
        assert patched.status_code == 200, patched.text
        assert patched.json()["allowed_ips"] == ["198.51.100.9/32"]

        allowed = await client.post(
            "/v1/chat/completions",
            headers={
                "Authorization": f"Bearer {locked.plaintext}",
                "X-Daari-No-Cache": "true",
            },
            json=CHAT,
        )
        assert allowed.status_code == 200, allowed.text


@pytest.mark.asyncio
@pytest.mark.parametrize("pin", ["au", "in", "jp"])
async def test_au_in_jp_residency_pin_records_1_10x_cost(
    settings, tmp_path, monkeypatch, pin
):
    """#2155: AU/IN/JP-pinned L6 cost includes the 1.10× residency multiplier."""
    settings.server.api_key = "master"
    settings.server.virtual_keys.path = str(tmp_path / f"vk-residency-{pin}.sqlite3")
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    settings.frontier.enabled = True
    settings.frontier.confidence_threshold = 0.99
    _enable_spend(settings, tmp_path)
    store = VirtualKeyStore(settings.virtual_keys_path)
    pinned = store.create(f"{pin}-bot", region_pin=pin)
    application = _app(settings)
    _bind_store(application, store)

    async def fake_l6(
        request: InternalRequest, **_kwargs: object
    ) -> InternalResponse:
        return InternalResponse(
            content="Frontier answer with enough detail for billing.",
            model=RESIDENCY_MODEL,
            daari_meta=DaariMeta(
                tier="L6",
                executor="frontier",
                provider_id="openai",
                model=RESIDENCY_MODEL,
                input_tokens=RESIDENCY_TOKENS[0],
                output_tokens=RESIDENCY_TOKENS[1],
                latency_ms=1,
            ),
        )

    _wire_l6(application, monkeypatch, fake_l6)
    fallback = float(settings.usage.frontier_price_per_1k_tokens or 0.002)
    base = cost_usd(
        RESIDENCY_MODEL,
        RESIDENCY_TOKENS[0],
        RESIDENCY_TOKENS[1],
        settings.pricing,
        fallback_per_1k=fallback,
    )
    expected = cost_usd(
        RESIDENCY_MODEL,
        RESIDENCY_TOKENS[0],
        RESIDENCY_TOKENS[1],
        settings.pricing,
        fallback_per_1k=fallback,
        region_pin=pin,
    )
    assert expected == pytest.approx(base * 1.10)

    async with AsyncClient(
        transport=ASGITransport(app=application), base_url="http://test"
    ) as client:
        response = await client.post(
            "/v1/chat/completions",
            json={
                "model": "daari",
                "messages": [{"role": "user", "content": "hard question"}],
            },
            headers={
                "Authorization": f"Bearer {pinned.plaintext}",
                "X-Daari-No-Cache": "true",
                "X-Daari-Meta": "true",
            },
        )
    assert response.status_code == 200, response.text
    assert response.json()["daari_meta"]["tier"] == "L6"
    assert float(response.headers[COST_HEADER]) == pytest.approx(expected)
    rows = _spend_rows(application)
    assert rows
    assert float(rows[-1]["cost_usd"]) == pytest.approx(expected)


@pytest.mark.asyncio
async def test_signal_override_reasoning_effort_on_upstream_body(
    settings, monkeypatch
):
    """#2162: a matching signal_overrides effort lever lands on the L6 body."""
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    settings.frontier.enabled = True
    settings.frontier.confidence_threshold = 0.99
    settings.routing.signal_overrides = [
        SignalOverrideRule(
            id="trivial-high",
            match={"complexity": "trivial"},
            reasoning_effort="high",
        )
    ]
    application = _app(settings)
    frontier_bodies: list[dict] = []
    stub = FrontierExecutor(
        api_key="sk-test",
        base_url="https://api.openai.com/v1",
        default_model="gpt-4o-mini",
        provider="openai",
    )

    async def fake_l6(
        request: InternalRequest, **_kwargs: object
    ) -> InternalResponse:
        frontier_bodies.append(stub._openai_payload(request, stream=False))
        return InternalResponse(
            content="Frontier answer with enough detail for the user.",
            model="gpt-4o-mini",
            daari_meta=DaariMeta(
                tier="L6",
                executor="frontier",
                provider_id="openai",
                latency_ms=20,
            ),
        )

    _wire_l6(application, monkeypatch, fake_l6)
    async with AsyncClient(
        transport=ASGITransport(app=application), base_url="http://test"
    ) as client:
        response = await client.post(
            "/v1/chat/completions",
            json={
                "model": "daari",
                "messages": [{"role": "user", "content": "hi"}],
            },
            headers=META_HEADERS,
        )
    assert response.status_code == 200, response.text
    assert response.json()["daari_meta"]["tier"] == "L6"
    assert frontier_bodies
    assert frontier_bodies[0]["reasoning_effort"] == "high"


@pytest.mark.asyncio
async def test_vk_auth_serves_grace_copy_then_fails_closed(
    settings, tmp_path, monkeypatch
):
    """#2163: LKG VK auth survives a Postgres blip, then fails closed past TTL."""
    settings.server.api_key = "master"
    settings.server.virtual_keys.path = str(tmp_path / "vk-grace-wave.sqlite3")
    settings.auth.resolve_grace_ttl_s = 30.0
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    inner = VirtualKeyStore(settings.virtual_keys_path)
    created = inner.create("grace-bot")
    store = _BlipStore(inner)
    application = _app(settings)
    _bind_store(application, store)
    mock_all_ollama_executors(monkeypatch, application.state.ctx.router, _fake_ok)

    clock = {"now": 1_000.0}
    monkeypatch.setattr("daari.server.auth.time.monotonic", lambda: clock["now"])

    headers = {
        "Authorization": f"Bearer {created.plaintext}",
        "X-Daari-No-Cache": "true",
    }
    async with AsyncClient(
        transport=ASGITransport(app=application), base_url="http://test"
    ) as client:
        primed = await client.post(
            "/v1/chat/completions", headers=headers, json=CHAT
        )
        assert primed.status_code == 200, primed.text

        store.down = True
        during_blip = await client.post(
            "/v1/chat/completions", headers=headers, json=CHAT
        )
        assert during_blip.status_code == 200, during_blip.text

        clock["now"] = 1_000.0 + 31.0
        lapsed = await client.post(
            "/v1/chat/completions", headers=headers, json=CHAT
        )
    assert lapsed.status_code == 503, lapsed.text
    assert lapsed.json()["error"]["code"] == "postgres_unavailable"
