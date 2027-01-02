"""OpenAI TTS/ASR retirement pins and speech-id lifecycle matching (#2852)."""

from __future__ import annotations

import httpx
import pytest
from httpx import ASGITransport, AsyncClient

from daari.config.settings import Settings, _DEFAULT_MODEL_LIFECYCLE, merged_model_lifecycle
from daari.router.capabilities import openai_lifecycle_fields
from daari.router.router import AppContext
from daari.server.app import create_app
from daari.setup.doctor import _check_model_lifecycle

AUDIO = b"ID3fake-mp3-bytes"


def _as_of(day: str, **extra: object) -> Settings:
    payload: dict[str, object] = {"models": {"lifecycle_as_of": day}}
    payload.update(extra)
    return Settings.model_validate(payload)


def test_default_lifecycle_pins_openai_tts_shutdown():
    for model_id in ("tts-1", "tts-1-hd", "gpt-4o-mini-tts"):
        row = _DEFAULT_MODEL_LIFECYCLE[model_id]
        assert row["lifecycle"] == "deprecated"
        assert row["deprecated_at"] == "2026-10-01"
        assert row["retires_at"] == "2027-01-06"


def test_stock_tts_ids_are_deprecated_with_speech_shutdown_date():
    settings = Settings()
    for model_id in (
        "tts-1",
        "tts-1-hd",
        "gpt-4o-mini-tts",
        "gpt-4o-mini-tts-2025-03-20",
        "gpt-4o-mini-tts-2025-12-15",
    ):
        fields = openai_lifecycle_fields(model_id, settings)
        assert fields["lifecycle"] != "active" or fields["shutdown_date"]
        assert fields["lifecycle"] == "deprecated"
        assert fields["deprecated_at"] == "2026-10-01"
        assert fields["retires_at"] == "2027-01-06"
        assert fields["shutdown_date"] == "2027-01-06"
    assert openai_lifecycle_fields("tts-1", settings)["shutdown_date"] == "2027-01-06"


def test_speech_ids_do_not_inherit_chat_retirement_dates():
    settings = _as_of("2027-01-14")
    for model_id in (
        "gpt-4o-transcribe",
        "gpt-4o-mini-transcribe",
        "gpt-4o-transcribe-diarize",
        "gpt-4o-mini-transcribe-2025-12-15",
    ):
        fields = openai_lifecycle_fields(model_id, settings)
        assert fields["lifecycle"] != "retired", model_id
        assert fields["shutdown_date"] == "2027-02-26"
    snapshot = openai_lifecycle_fields("gpt-4o-mini-transcribe-2025-03-20", settings)
    assert snapshot["lifecycle"] != "retired"
    assert snapshot["shutdown_date"] == "2027-01-20"
    whisper = openai_lifecycle_fields("whisper-1", Settings())
    assert whisper["retires_at"] == "2027-02-26"
    assert whisper["shutdown_date"] == "2027-02-26"


def test_chat_wave_dates_stay_on_chat_ids():
    settings = Settings()
    assert openai_lifecycle_fields("gpt-4o", settings)["shutdown_date"] == "2027-01-14"
    assert openai_lifecycle_fields("gpt-4o-mini", settings)["shutdown_date"] == "2027-01-14"
    assert openai_lifecycle_fields("gpt-4o-2024-08-06", settings)["shutdown_date"] == "2027-01-14"


def test_operator_lifecycle_overrides_still_win_for_tts():
    settings = Settings.model_validate(
        {"models": {"lifecycle": {"tts-1": {"lifecycle": "active"}}}}
    )
    merged = merged_model_lifecycle(settings)
    assert merged["tts-1"]["lifecycle"] == "active"
    assert openai_lifecycle_fields("tts-1", settings)["lifecycle"] == "active"
    assert openai_lifecycle_fields("tts-1-hd", settings)["lifecycle"] == "deprecated"


def test_doctor_flags_deprecated_tts_and_asr_models():
    tts = Settings.model_validate({"tts": {"model": "tts-1"}})
    tts_result = _check_model_lifecycle(tts)
    assert tts_result.ok is False
    assert "tts.model=tts-1" in tts_result.detail
    asr = Settings.model_validate({"asr": {"model": "whisper-1"}})
    asr_result = _check_model_lifecycle(asr)
    assert asr_result.ok is False
    assert "asr.model=whisper-1" in asr_result.detail


def _patch_speech(monkeypatch, handler):
    from daari.gateway import speech

    speech._http = None
    real = httpx.AsyncClient

    class Patched(real):
        def __init__(self, *args, **kwargs):
            if kwargs.get("transport") is None:
                kwargs["transport"] = httpx.MockTransport(handler)
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", Patched)
    monkeypatch.setattr("daari.gateway.speech.httpx.AsyncClient", Patched)


def _ok_handler(seen: list[httpx.Request]):
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, content=AUDIO, headers={"content-type": "audio/mpeg"})

    return handler


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "base_url",
    ["https://api.openai.com/v1", "https://openrouter.ai/api/v1"],
)
async def test_frontier_speech_410s_retired_tts1(settings, monkeypatch, base_url):
    seen: list[httpx.Request] = []
    _patch_speech(monkeypatch, _ok_handler(seen))
    settings.tts.base_url = base_url
    settings.models.lifecycle_as_of = "2027-01-06"
    settings.models.reject_retired = True
    settings.server.api_key = ""
    settings.server.dangerously_permit_weak_or_unset_api_key = True
    app = create_app(settings)
    app.state.ctx = AppContext.from_settings(settings)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/v1/audio/speech",
            json={"model": "tts-1", "input": "hello", "voice": "alloy"},
        )
    assert response.status_code == 410, response.text
    assert response.json()["error"]["code"] == "model_retired"
    assert seen == []


@pytest.mark.asyncio
async def test_local_speech_still_serves_tts1_after_openai_shutdown(settings, monkeypatch):
    seen: list[httpx.Request] = []
    _patch_speech(monkeypatch, _ok_handler(seen))
    settings.tts.base_url = "http://tts.local/v1"
    settings.models.lifecycle_as_of = "2027-01-06"
    settings.models.reject_retired = True
    app = create_app(settings)
    app.state.ctx = AppContext.from_settings(settings)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/v1/audio/speech",
            json={"model": "tts-1", "input": "hello", "voice": "alloy"},
        )
    assert response.status_code == 200, response.text
    assert seen
