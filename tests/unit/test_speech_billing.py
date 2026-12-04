"""Duration-based frontier TTS billing (#2421)."""

from __future__ import annotations

import struct

import httpx
import pytest
from httpx import ASGITransport, AsyncClient

from daari.auth.virtual_keys import VirtualKeyStore
from daari.config.settings import Settings, _DEFAULT_MODEL_PRICES
from daari.gateway.cost_headers import COST_HEADER, TIER_HEADER
from daari.gateway.speech import (
    audio_output_tokens_from_duration,
    estimate_audio_duration_seconds,
    is_frontier_tts_base,
    price_speech,
)
from daari.router.router import AppContext
from daari.server.app import create_app


def _wav_bytes(
    *,
    duration_seconds: float = 1.0,
    sample_rate: int = 24_000,
    channels: int = 1,
    sample_width: int = 2,
) -> bytes:
    n_frames = int(round(duration_seconds * sample_rate))
    data_size = n_frames * channels * sample_width
    byte_rate = sample_rate * channels * sample_width
    block_align = channels * sample_width
    header = struct.pack(
        "<4sI4s4sIHHIIHH4sI",
        b"RIFF",
        36 + data_size,
        b"WAVE",
        b"fmt ",
        16,
        1,
        channels,
        sample_rate,
        byte_rate,
        block_align,
        sample_width * 8,
        b"data",
        data_size,
    )
    return header + (b"\x00" * data_size)


def _mpeg2_layer3_frame(*, bitrate_kbps: int = 128, sample_rate: int = 24_000) -> bytes:
    """One MPEG-2 Layer III frame matching LiteLLM's OpenAI-TTS shape."""
    bitrate_table = (0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160)
    rate_table = (22050, 24000, 16000)
    bi = bitrate_table.index(bitrate_kbps)
    sri = rate_table.index(sample_rate)
    # sync + MPEG2 + Layer3 + no CRC
    b0, b1 = 0xFF, 0xF2
    b2 = (bi << 4) | (sri << 2)
    b3 = 0x00
    frame_bytes = 72000 * bitrate_kbps // sample_rate
    return bytes([b0, b1, b2, b3]) + (b"\x00" * (frame_bytes - 4))


def _mp3_bytes(*, frames: int = 50, bitrate_kbps: int = 128) -> bytes:
    frame = _mpeg2_layer3_frame(bitrate_kbps=bitrate_kbps)
    return frame * frames


def _app(settings: Settings):
    app = create_app(settings)
    app.state.ctx = AppContext.from_settings(settings)
    return app


def _spend_rows(app):
    ledger = app.state.ctx.router.spend_ledger
    return list(ledger.iter_rows(since="2000-01-01T00:00:00+00:00"))


def _enable_spend(settings: Settings, tmp_path) -> None:
    settings.usage.spend.enabled = True
    settings.usage.spend.path = str(tmp_path / "spend.sqlite3")


def _patch_upstream(monkeypatch, handler) -> None:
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


def test_wav_duration_from_header():
    audio = _wav_bytes(duration_seconds=2.5)
    seconds, estimated = estimate_audio_duration_seconds(audio, "wav")
    assert estimated is False
    assert seconds == pytest.approx(2.5, abs=0.01)


def test_pcm_duration_from_byte_rate():
    # OpenAI speech PCM: 24 kHz mono 16-bit → 48_000 bytes/s.
    audio = b"\x00" * 96_000
    seconds, estimated = estimate_audio_duration_seconds(audio, "pcm")
    assert estimated is False
    assert seconds == pytest.approx(2.0)


def test_mp3_duration_is_bitrate_estimate():
    audio = _mp3_bytes(frames=100)
    seconds, estimated = estimate_audio_duration_seconds(audio, "mp3")
    assert estimated is True
    assert seconds > 0
    # 100 frames × 576 samples @ 24 kHz minus encoder delay ≈ 2.35 s
    assert seconds == pytest.approx(2.354, abs=0.05)


def test_audio_output_tokens_are_20_per_second():
    assert audio_output_tokens_from_duration(8.1) == 162
    assert audio_output_tokens_from_duration(1.0, speed=2.0) == 40


def test_catalog_ships_tts_rates():
    assert _DEFAULT_MODEL_PRICES["tts-1"]["billing_unit"] == "per_character"
    assert _DEFAULT_MODEL_PRICES["tts-1"]["input_per_1m"] == pytest.approx(15.0)
    assert _DEFAULT_MODEL_PRICES["tts-1-hd"]["billing_unit"] == "per_character"
    assert _DEFAULT_MODEL_PRICES["tts-1-hd"]["input_per_1m"] == pytest.approx(30.0)
    mini = _DEFAULT_MODEL_PRICES["gpt-4o-mini-tts"]
    assert mini["input_per_1m"] == pytest.approx(0.60)
    assert mini["output_per_1m"] == pytest.approx(12.00)


def test_price_speech_token_model_from_duration():
    settings = Settings()
    audio = _wav_bytes(duration_seconds=2.0)
    charge = price_speech(
        "gpt-4o-mini-tts",
        "hello world",
        audio=audio,
        response_format="wav",
        pricing=settings.pricing,
        frontier=True,
    )
    assert charge.duration_seconds == pytest.approx(2.0, abs=0.01)
    assert charge.output_tokens == 40  # 2s × 20
    assert charge.input_tokens == max(0, len("hello world") // 4)
    expected = (charge.input_tokens / 1e6) * 0.60 + (40 / 1e6) * 12.0
    assert charge.cost_usd == pytest.approx(expected)


def test_price_speech_character_model():
    settings = Settings()
    text = "a" * 1000
    audio = _wav_bytes(duration_seconds=1.0)
    charge = price_speech(
        "tts-1",
        text,
        audio=audio,
        response_format="wav",
        pricing=settings.pricing,
        frontier=True,
    )
    assert charge.cost_usd == pytest.approx(1000 / 1e6 * 15.0)
    assert charge.input_tokens == 1000  # characters for per_character billing
    assert charge.output_tokens == 20  # duration still recorded


def test_price_speech_local_is_zero_but_keeps_duration_tokens():
    settings = Settings()
    audio = _wav_bytes(duration_seconds=3.0)
    charge = price_speech(
        "kokoro",
        "hi",
        audio=audio,
        response_format="wav",
        pricing=settings.pricing,
        frontier=False,
    )
    assert charge.cost_usd == 0.0
    assert charge.duration_seconds == pytest.approx(3.0, abs=0.01)
    assert charge.output_tokens == 60


def test_is_frontier_tts_base():
    assert is_frontier_tts_base("https://api.openai.com/v1")
    assert is_frontier_tts_base("https://openrouter.ai/api/v1")
    assert not is_frontier_tts_base("http://tts.local/v1")
    assert not is_frontier_tts_base("http://127.0.0.1:11434/v1")


@pytest.mark.asyncio
async def test_frontier_tts_ledger_and_cost_header(settings, tmp_path, monkeypatch):
    audio = _wav_bytes(duration_seconds=2.0)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            content=audio,
            headers={"content-type": "audio/wav", "content-length": str(len(audio))},
        )

    _patch_upstream(monkeypatch, handler)
    _enable_spend(settings, tmp_path)
    settings.server.api_key = "master"
    settings.server.virtual_keys.path = str(tmp_path / "vk.sqlite3")
    settings.tts.base_url = "https://api.openai.com/v1"
    settings.tts.model = "gpt-4o-mini-tts"
    store = VirtualKeyStore(settings.virtual_keys_path)
    key = store.create("bot", client_id="client-bot", team="eng")
    app = _app(settings)
    app.state.virtual_key_store = store
    app.state.ctx.virtual_key_store = store

    text = "charge me please"
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/v1/audio/speech",
            json={
                "model": "gpt-4o-mini-tts",
                "input": text,
                "voice": "alloy",
                "response_format": "wav",
            },
            headers={"Authorization": f"Bearer {key.plaintext}"},
        )
    assert response.status_code == 200, response.text
    rows = _spend_rows(app)
    assert len(rows) == 1
    assert rows[0]["tier"] == "L6"
    assert rows[0]["model"] == "gpt-4o-mini-tts"
    assert int(rows[0]["output_tokens"]) == 40
    expected = (max(0, len(text) // 4) / 1e6) * 0.60 + (40 / 1e6) * 12.0
    assert float(rows[0]["cost_usd"]) == pytest.approx(expected)
    assert float(response.headers[COST_HEADER]) == pytest.approx(expected)
    assert response.headers[TIER_HEADER] == "L6"
    # Must not be the old audio_bytes // 4 fiction (~ WAV size / 4).
    assert int(rows[0]["output_tokens"]) != len(audio) // 4


@pytest.mark.asyncio
async def test_local_tts_stays_zero_with_duration_tokens(settings, tmp_path, monkeypatch):
    audio = _wav_bytes(duration_seconds=1.0)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            content=audio,
            headers={"content-type": "audio/wav", "content-length": str(len(audio))},
        )

    _patch_upstream(monkeypatch, handler)
    _enable_spend(settings, tmp_path)
    settings.server.api_key = "master"
    settings.server.virtual_keys.path = str(tmp_path / "vk.sqlite3")
    settings.tts.base_url = "http://tts.local/v1"
    settings.tts.model = "kokoro"
    store = VirtualKeyStore(settings.virtual_keys_path)
    key = store.create("bot", client_id="client-bot", team="eng")
    app = _app(settings)
    app.state.virtual_key_store = store
    app.state.ctx.virtual_key_store = store

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/v1/audio/speech",
            json={
                "model": "ignored",
                "input": "hello",
                "voice": "alloy",
                "response_format": "wav",
            },
            headers={"Authorization": f"Bearer {key.plaintext}"},
        )
    assert response.status_code == 200, response.text
    rows = _spend_rows(app)
    assert len(rows) == 1
    assert rows[0]["tier"] == "tts"
    assert float(rows[0]["cost_usd"]) == 0.0
    assert float(response.headers[COST_HEADER]) == 0.0
    assert int(rows[0]["output_tokens"]) == 20


@pytest.mark.asyncio
async def test_streaming_settles_from_streamed_bytes(settings, tmp_path, monkeypatch):
    import asyncio
    from contextlib import asynccontextmanager

    from fastapi.responses import StreamingResponse

    from daari.gateway import speech

    audio = _wav_bytes(duration_seconds=2.0)
    mid = len(audio) // 2

    class _FakeUpstream:
        status_code = 200
        headers = httpx.Headers(
            {"content-type": "audio/wav", "transfer-encoding": "chunked"}
        )

        async def aiter_bytes(self, chunk_size: int = 65536):
            yield audio[:mid]
            yield audio[mid:]

        async def aread(self):
            raise AssertionError("stream path must not buffer via aread")

    @asynccontextmanager
    async def _fake_stream(client, method, url, **kwargs):
        yield _FakeUpstream()

    monkeypatch.setattr(speech, "deadline_bounded_stream", _fake_stream)
    speech._http = httpx.AsyncClient()
    _enable_spend(settings, tmp_path)
    settings.server.api_key = "master"
    settings.server.virtual_keys.path = str(tmp_path / "vk.sqlite3")
    settings.tts.base_url = "https://api.openai.com/v1"
    settings.tts.model = "gpt-4o-mini-tts"
    store = VirtualKeyStore(settings.virtual_keys_path)
    key = store.create("stream-bot", client_id="client-stream", team="eng")
    app = _app(settings)
    app.state.virtual_key_store = store
    app.state.ctx.virtual_key_store = store

    from starlette.requests import Request

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/v1/audio/speech",
        "raw_path": b"/v1/audio/speech",
        "query_string": b"",
        "headers": [
            (b"host", b"test"),
            (b"authorization", f"Bearer {key.plaintext}".encode()),
        ],
        "client": ("127.0.0.1", 123),
        "server": ("test", 80),
        "app": app,
    }

    async def _receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    request = Request(scope, _receive)
    request.state.auth_claims = type(
        "Claims",
        (),
        {
            "kind": "virtual",
            "key_id": key.key.key_id,
            "client_id": key.key.client_id,
            "team_id": key.key.team_id,
            "virtual_key": key.key,
        },
    )()
    response = await speech.handle_speech(
        request,
        model="gpt-4o-mini-tts",
        input_text="stream charge me",
        voice="alloy",
        response_format="wav",
    )
    assert isinstance(response, StreamingResponse)
    collected = b""
    async for chunk in response.body_iterator:
        collected += chunk
    assert collected == audio
    await asyncio.sleep(0)
    rows = _spend_rows(app)
    assert len(rows) == 1
    # Settled from streamed WAV bytes (2s → 40 tokens), not len(text)//4.
    assert int(rows[0]["output_tokens"]) == 40
    assert int(rows[0]["output_tokens"]) != max(0, len("stream charge me") // 4)
    assert float(rows[0]["cost_usd"]) > 0.0
    await speech.aclose_http()
