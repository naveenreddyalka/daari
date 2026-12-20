"""Hermetic gateway fence for the 2026-11-08/11-09 overnight wave (#2200).

Pins virtual-key CIDR allowlist deny/allow, SSO subject revoke-subject
offboarding, AutoTrust catalog routing on mocked /v1/decisions, and MiMo
V2.6 L4 recipe parse/route. Same convention as other non-@integration
modules under ``tests/integration/``.
"""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
import yaml
from httpx import ASGITransport, AsyncClient

from daari.auth.virtual_keys import VirtualKeyStore
from daari.config.settings import Settings
from daari.gateway.internal import DaariMeta, InternalRequest, InternalResponse
from daari.router.router import AppContext
from daari.server.app import create_app
from daari.setup.models import MIMO_MODEL, apply_mimo_l4_recipe
from tests.conftest import META_HEADERS, MOCK_MODEL_CONTENT, mock_all_ollama_executors

CHAT = {
    "model": "llama3.2:3b",
    "messages": [{"role": "user", "content": "hi"}],
}
AUTOTRUST_FAMILY = (
    "autotrust-jev",
    "autotrust-jev:9b",
    "autotrust-jev:35b",
    "autotrust-jev:27b-vl",
)
DECISION_BODY = {
    "input": "charged twice",
    "questions": [
        {
            "type": "choice",
            "name": "department",
            "instructions": "Which department?",
            "choices": [{"value": "billing"}, {"value": "other"}],
        }
    ],
}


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


def _patch_systemone(monkeypatch, handler):
    from daari.gateway import systemone

    systemone._http = None
    real = httpx.AsyncClient

    class Patched(real):
        def __init__(self, *args, **kwargs):
            if kwargs.get("transport") is None:
                kwargs["transport"] = httpx.MockTransport(handler)
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", Patched)
    monkeypatch.setattr("daari.gateway.systemone.httpx.AsyncClient", Patched)


@pytest.mark.asyncio
async def test_virtual_key_ip_allowlist_denies_and_admits_cidr(
    settings, tmp_path, monkeypatch
):
    """#2144: key-bound CIDR 403s a foreign client IP and admits a match."""
    from daari.auth import invalid_key_throttle

    settings.server.api_key = "master"
    settings.server.virtual_keys.path = str(tmp_path / "vk-ip-wave.sqlite3")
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

        monkeypatch.setattr(
            invalid_key_throttle,
            "client_ip_from_request",
            lambda _req: "203.0.113.44",
        )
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
async def test_revoke_subject_kills_sso_keys_and_spares_others(
    settings, tmp_path, monkeypatch
):
    """#2145: revoke-subject fails every minted key for that subject only."""
    settings.server.api_key = "master"
    settings.server.virtual_keys.path = str(tmp_path / "vk-revoke-wave.sqlite3")
    settings.enterprise.audit_path = str(tmp_path / "audit-revoke-wave.sqlite3")
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    store = VirtualKeyStore(settings.virtual_keys_path)
    alice_keys = [store.create(f"alice-{i}", client_id="sso:alice") for i in range(3)]
    bob = store.create("bob", client_id="sso:bob")
    application = _app(settings)
    _bind_store(application, store)
    mock_all_ollama_executors(monkeypatch, application.state.ctx.router, _fake_ok)

    async with AsyncClient(
        transport=ASGITransport(app=application), base_url="http://test"
    ) as client:
        revoked = await client.post(
            "/v1/daari/keys/revoke-subject",
            headers={"Authorization": "Bearer master"},
            json={"subject": "alice"},
        )
        assert revoked.status_code == 200, revoked.text
        assert revoked.json() == {"revoked": 3}

        for created in alice_keys:
            chat = await client.post(
                "/v1/chat/completions",
                headers={
                    "Authorization": f"Bearer {created.plaintext}",
                    "X-Daari-No-Cache": "true",
                },
                json=CHAT,
            )
            assert chat.status_code in (401, 403), chat.text

        bob_ok = await client.post(
            "/v1/chat/completions",
            headers={
                "Authorization": f"Bearer {bob.plaintext}",
                "X-Daari-No-Cache": "true",
            },
            json=CHAT,
        )
        assert bob_ok.status_code == 200, bob_ok.text


@pytest.mark.asyncio
async def test_autotrust_family_lists_and_routes_mocked_decisions(settings, monkeypatch):
    """#2146: AutoTrust ids appear on /api/tags and route to mocked systemone."""
    seen: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.read())
        seen.append(body)
        model = body.get("model", "autotrust-jev:9b")
        return httpx.Response(
            200,
            json={
                "model": model,
                "answers": {
                    "department": {
                        "type": "choice",
                        "choice": "billing",
                        "probabilities": {"billing": 0.9, "other": 0.1},
                        "confidence": 0.9,
                    }
                },
                "usage": {"input_tokens": 40, "output_tokens": 1},
            },
        )

    _patch_systemone(monkeypatch, handler)
    settings.ollama.base_url = "http://ollama.local:11434"
    settings.decisions.cache_enabled = False
    application = _app(settings)

    async with AsyncClient(
        transport=ASGITransport(app=application), base_url="http://test"
    ) as client:
        tags = await client.get("/api/tags")
        assert tags.status_code == 200, tags.text
        names = {entry["name"] for entry in tags.json()["models"]}
        for model_id in AUTOTRUST_FAMILY:
            assert model_id in names

        for model_id in ("autotrust-jev:9b", "autotrust-jev:35b"):
            response = await client.post(
                "/v1/decisions",
                json={**DECISION_BODY, "model": model_id},
            )
            assert response.status_code == 200, response.text
            assert response.json()["daari_meta"]["executor"] == "ollama"

    routed = {body["model"] for body in seen}
    assert "autotrust-jev:9b" in routed
    assert "autotrust-jev:35b" in routed


@pytest.mark.asyncio
async def test_mimo_recipe_parses_and_routes_l4(tmp_path, monkeypatch):
    """#2147: MiMo recipe writes models.l4 and an L4 override hits that model."""
    config_path = tmp_path / "config.yaml"
    config_path.write_text("models:\n  l3: llama3.2:3b\n  l4: llama3.1:8b\n", encoding="utf-8")
    applied = apply_mimo_l4_recipe(config_path=config_path, dry_run=False)
    assert applied.changed is True
    loaded = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    assert loaded["models"]["l4"] == MIMO_MODEL

    parsed = Settings.model_validate(
        {
            "models": {"l3": "llama3.2:3b", "l4": loaded["models"]["l4"]},
            "ollama": {"base_url": "http://127.0.0.1:11434"},
            "cache": {
                "l0": {"enabled": False, "path": str(tmp_path / "l0-mimo")},
                "l1": {"enabled": False, "path": str(tmp_path / "l1-mimo")},
            },
            "server": {
                "virtual_keys": {"path": str(tmp_path / "auth-mimo" / "vk.sqlite3")},
            },
        }
    )
    assert parsed.models.l4 == MIMO_MODEL

    l4_calls = {"n": 0}

    async def capture_l4(request: InternalRequest) -> InternalResponse:
        l4_calls["n"] += 1
        return InternalResponse(
            content=MOCK_MODEL_CONTENT,
            model=MIMO_MODEL,
            daari_meta=DaariMeta(
                tier="L4",
                executor="ollama",
                model=MIMO_MODEL,
                latency_ms=1,
            ),
        )

    application = _app(parsed)
    assert application.state.ctx.router.ollama_l4.default_model == MIMO_MODEL
    monkeypatch.setattr(application.state.ctx.router.ollama_l4, "execute", capture_l4)

    async with AsyncClient(
        transport=ASGITransport(app=application), base_url="http://test"
    ) as client:
        response = await client.post(
            "/v1/chat/completions",
            json={
                "model": "daari",
                "messages": [{"role": "user", "content": "write a unit test"}],
            },
            headers={
                **META_HEADERS,
                "X-Daari-No-Cache": "true",
                "X-Daari-Tier-Override": "L4",
            },
        )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["daari_meta"]["tier"] == "L4"
    assert body["daari_meta"].get("model") in (None, MIMO_MODEL)
    assert l4_calls["n"] == 1
    ollama_guide = Path(__file__).resolve().parents[2] / "docs/developer/guides/backends/ollama.md"
    text = ollama_guide.read_text(encoding="utf-8")
    assert "daari setup models --mimo" in text
    assert MIMO_MODEL in text
    assert "0.40.15" in text
