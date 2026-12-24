"""Speech-model discovery: modality filter + voice metadata on /v1/models (#2370)."""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient

from daari.auth.virtual_keys import VirtualKeyStore
from daari.config.settings import Settings
from daari.router.capabilities import (
    anthropic_models_payload,
    openai_model_cards,
    openai_models_payload,
)
from daari.router.router import AppContext
from daari.server.app import create_app

SEED_TTS = "seed-tts-3-0"
PHONON_VOICES = ("default", "Zoey", "Easton", "Freya")


def _phonon_settings(**overrides: object) -> Settings:
    data: dict[str, object] = {
        "tts": {
            "base_url": "http://127.0.0.1:11434/v1",
            "model": "phonon",
        }
    }
    data.update(overrides)
    return Settings.model_validate(data)


def test_unfiltered_models_payload_unchanged_without_modality():
    settings = Settings()
    baseline = openai_models_payload(settings)
    again = openai_models_payload(settings, modality=None)
    assert again == baseline
    ids = {card["id"] for card in baseline["data"]}
    assert "llama3.2:3b" in ids or settings.models.l3 in ids
    assert SEED_TTS in ids
    assert "phonon" not in ids


def test_openai_modality_filter_tts_keeps_speech_cards_only():
    settings = _phonon_settings()
    unfiltered = {card["id"] for card in openai_models_payload(settings)["data"]}
    filtered = openai_models_payload(settings, modality="tts")
    ids = {card["id"] for card in filtered["data"]}
    assert SEED_TTS in ids
    assert "phonon" in ids
    assert settings.models.l3 not in ids
    assert "daari" not in ids
    assert ids < unfiltered
    for card in filtered["data"]:
        assert "speech" in card["capabilities"]


def test_repeatable_and_comma_modality_filter():
    settings = _phonon_settings()
    by_repeat = openai_models_payload(settings, modality=["tts", "speech"])
    by_comma = openai_models_payload(settings, modality="tts,speech")
    tts_only = openai_models_payload(settings, modality="tts")
    assert {c["id"] for c in by_repeat["data"]} == {c["id"] for c in tts_only["data"]}
    assert {c["id"] for c in by_comma["data"]} == {c["id"] for c in tts_only["data"]}


def test_speech_cards_carry_voice_list_and_accepted_parameters():
    settings = _phonon_settings()
    cards = {card["id"]: card for card in openai_model_cards(settings)}
    phonon = cards["phonon"]
    assert "speech" in phonon["capabilities"]
    voices = phonon["voices"]
    listed = voices["ids"] if isinstance(voices, dict) else voices
    for name in PHONON_VOICES:
        assert name in listed
    params = phonon["accepted_parameters"]
    assert "voice" in params
    assert "response_format" in params
    formats = {fmt.lower() for fmt in phonon["response_formats"]}
    assert formats >= {"wav", "pcm"}

    seed = cards[SEED_TTS]
    assert "speech" in seed["capabilities"]
    seed_voices = seed["voices"]
    assert int(seed_voices["count"]) >= 502


def test_anthropic_speech_cards_carry_capability_and_voices():
    settings = _phonon_settings()
    payload = anthropic_models_payload(settings, modality="tts")
    by_id = {card["id"]: card for card in payload["data"]}
    assert "phonon" in by_id
    caps = by_id["phonon"]["capabilities"]
    assert caps["speech"]["supported"] is True
    voices = caps["speech"]["voices"]
    listed = voices["ids"] if isinstance(voices, dict) else voices
    assert "Zoey" in listed
    assert "response_format" in caps["speech"]["accepted_parameters"]


def test_modality_filter_composes_with_allowlist():
    settings = _phonon_settings()
    filtered = openai_models_payload(
        settings,
        modality="tts",
        key_patterns=["seed-tts-*"],
        team_patterns=None,
    )
    ids = {card["id"] for card in filtered["data"]}
    assert SEED_TTS in ids
    assert "phonon" not in ids


@pytest.mark.asyncio
async def test_http_models_modality_filter_and_unfiltered_regression():
    settings = _phonon_settings()
    app = create_app(settings)
    app.state.ctx = AppContext.from_settings(settings)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        default = await client.get("/v1/models")
        assert default.status_code == 200
        default_ids = {card["id"] for card in default.json()["data"]}
        assert settings.models.l3 in default_ids
        assert "phonon" in default_ids

        tts = await client.get("/v1/models", params={"modality": "tts"})
        assert tts.status_code == 200
        tts_ids = {card["id"] for card in tts.json()["data"]}
        assert tts_ids == {"phonon", SEED_TTS, "bytedance-seed/seed-tts-3-0"}
        phonon = next(card for card in tts.json()["data"] if card["id"] == "phonon")
        assert "speech" in phonon["capabilities"]
        assert "accepted_parameters" in phonon

        repeat = await client.get(
            "/v1/models", params=[("modality", "tts"), ("modality", "speech")]
        )
        assert {card["id"] for card in repeat.json()["data"]} == tts_ids


@pytest.mark.asyncio
async def test_http_modality_filter_respects_vk_allowlist(tmp_path):
    settings = _phonon_settings(server={"api_key": "master"})
    settings.server.virtual_keys.path = str(tmp_path / "vk.sqlite3")
    store = VirtualKeyStore(settings.virtual_keys_path)
    locked = store.create("locked", allowed_models=["seed-tts-*"])
    app = create_app(settings)
    app.state.ctx = AppContext.from_settings(settings)
    app.state.virtual_key_store = store
    app.state.ctx.virtual_key_store = store
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        master = await client.get(
            "/v1/models",
            params={"modality": "tts"},
            headers={"Authorization": "Bearer master"},
        )
        assert master.status_code == 200
        master_ids = {card["id"] for card in master.json()["data"]}
        assert "phonon" in master_ids
        assert SEED_TTS in master_ids

        scoped = await client.get(
            "/v1/models",
            params={"modality": "tts"},
            headers={"Authorization": f"Bearer {locked.plaintext}"},
        )
        assert scoped.status_code == 200
        scoped_ids = {card["id"] for card in scoped.json()["data"]}
        assert SEED_TTS in scoped_ids
        assert "phonon" not in scoped_ids
        assert scoped_ids <= master_ids
