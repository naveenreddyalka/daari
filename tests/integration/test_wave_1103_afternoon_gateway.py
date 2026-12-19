"""Hermetic gateway fence for the 2026-11-03 afternoon wave (#2114).

Pins per-key ``allowed_service_tiers`` deny/degrade on chat, Responses, and
Messages, plus the ``lfm3-audio`` speech-only setup recipe. Same convention as
other non-@integration modules under ``tests/integration/``.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from httpx import ASGITransport, AsyncClient
from typer.testing import CliRunner

from daari.auth.virtual_keys import VirtualKeyStore
from daari.cli.app import app as cli_app
from daari.gateway.internal import DaariMeta, InternalRequest, InternalResponse
from daari.router.router import AppContext
from daari.server.app import create_app
from daari.setup.models import LFM3_AUDIO_MODEL
from tests.conftest import MOCK_MODEL_CONTENT

CHAT_ULTRAFAST = {
    "model": "llama3.2:3b",
    "messages": [{"role": "user", "content": "hi"}],
    "service_tier": "ultrafast",
}
RESPONSES_ULTRAFAST = {
    "model": "llama3.2:3b",
    "input": "hi",
    "service_tier": "ultrafast",
}
MESSAGES_ULTRAFAST = {
    "model": "llama3.2:3b",
    "max_tokens": 8,
    "messages": [{"role": "user", "content": "hi"}],
    "service_tier": "ultrafast",
}


def _mock_chat(app) -> None:
    async def fake(request: InternalRequest) -> InternalResponse:
        return InternalResponse(
            content=MOCK_MODEL_CONTENT,
            model="llama3.2:3b",
            daari_meta=DaariMeta(tier="L3", executor="ollama", latency_ms=1),
        )

    app.state.ctx.router.ollama.execute = fake
    app.state.ctx.router.ollama_l3.execute = fake
    app.state.ctx.router.ollama_l4.execute = fake
    app.state.ctx.router.ollama_l5.execute = fake


def _bind_keys(settings, tmp_path, app) -> VirtualKeyStore:
    settings.server.api_key = "master"
    settings.server.virtual_keys.path = str(tmp_path / "vk.sqlite3")
    settings.server.virtual_keys.enabled = True
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    store = VirtualKeyStore(settings.virtual_keys_path)
    app.state.virtual_key_store = store
    app.state.ctx.virtual_key_store = store
    return store


def _app(settings):
    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)
    return application


def _write_speech_config(home: Path, *, ollama_base: str = "http://ollama.test:11434") -> Path:
    config_dir = home / ".daari"
    config_dir.mkdir(parents=True, exist_ok=True)
    path = config_dir / "config.yaml"
    path.write_text(
        f"ollama:\n  base_url: {ollama_base}\n"
        "models:\n  l3: llama3.2:3b\n  l4: llama3.1:8b\n",
        encoding="utf-8",
    )
    return path


@pytest.mark.asyncio
async def test_allowlist_excluding_ultrafast_denies_chat_and_sibling_surface(
    settings, tmp_path
):
    """#2070: key without ultrafast → 403 service_tier_not_allowed."""
    app = _app(settings)
    _mock_chat(app)
    store = _bind_keys(settings, tmp_path, app)
    locked = store.create("locked", allowed_service_tiers=["default"])
    headers = {
        "Authorization": f"Bearer {locked.plaintext}",
        "X-Daari-No-Cache": "true",
    }
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        chat = await client.post("/v1/chat/completions", json=CHAT_ULTRAFAST, headers=headers)
        responses = await client.post("/v1/responses", json=RESPONSES_ULTRAFAST, headers=headers)
        messages = await client.post("/v1/messages", json=MESSAGES_ULTRAFAST, headers=headers)

    assert chat.status_code == 403, chat.text
    assert "service_tier_not_allowed" in chat.text
    denied_sibling = [
        (path, response)
        for path, response in (("/v1/responses", responses), ("/v1/messages", messages))
        if response.status_code == 403 and "service_tier_not_allowed" in response.text
    ]
    assert denied_sibling, (
        "expected Responses or Messages to 403 service_tier_not_allowed; "
        f"responses={responses.status_code} {responses.text!r} "
        f"messages={messages.status_code} {messages.text!r}"
    )


@pytest.mark.asyncio
async def test_opt_in_degrade_returns_warning(settings, tmp_path):
    """#2070: degrade_disallowed_service_tier → 200 + warning."""
    app = _app(settings)
    _mock_chat(app)
    store = _bind_keys(settings, tmp_path, app)
    degrade = store.create(
        "degrade",
        allowed_service_tiers=["default"],
        degrade_disallowed_service_tier=True,
    )
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/v1/chat/completions",
            json=CHAT_ULTRAFAST,
            headers={
                "Authorization": f"Bearer {degrade.plaintext}",
                "X-Daari-No-Cache": "true",
                "X-Daari-Meta": "true",
            },
        )
    assert response.status_code == 200, response.text
    payload = response.json()
    warning = (payload.get("daari_meta") or {}).get("warning") or ""
    assert "service_tier_not_allowed_degraded" in warning


def test_lfm3_audio_setup_dry_run_and_apply_stay_speech_only(isolate_daari_home):
    """#2071: --lfm3-audio wires tts/asr without chat L4 / capabilities."""
    home = Path(isolate_daari_home)
    config_path = _write_speech_config(home)
    before = config_path.read_text(encoding="utf-8")
    runner = CliRunner()

    dry = runner.invoke(cli_app, ["setup", "models", "--lfm3-audio", "--dry-run"])
    assert dry.exit_code == 0, dry.stdout + dry.stderr
    assert config_path.read_text(encoding="utf-8") == before
    assert "lfm3-audio" in (dry.stdout + dry.stderr).lower() or LFM3_AUDIO_MODEL in (
        dry.stdout + dry.stderr
    )

    applied = runner.invoke(cli_app, ["setup", "models", "--lfm3-audio"])
    assert applied.exit_code == 0, applied.stdout + applied.stderr
    loaded = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    assert loaded["tts"]["base_url"] == "http://ollama.test:11434/v1"
    assert loaded["tts"]["model"] == LFM3_AUDIO_MODEL
    assert loaded["asr"]["base_url"] == "http://ollama.test:11434/v1"
    assert loaded["asr"]["model"] == LFM3_AUDIO_MODEL
    assert loaded["models"]["l4"] == "llama3.1:8b"
    caps = (loaded.get("models") or {}).get("capabilities") or {}
    assert LFM3_AUDIO_MODEL not in caps
    for capability in caps.values() if isinstance(caps, dict) else []:
        if isinstance(capability, (list, tuple, set)):
            assert "audio" not in capability
            assert "vision" not in capability
