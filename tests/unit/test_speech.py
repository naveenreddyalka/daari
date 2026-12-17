"""Local-first POST /v1/audio/speech (#847)."""

from __future__ import annotations

import base64
import json

import httpx
import pytest
from httpx import ASGITransport, AsyncClient

from daari.auth.virtual_keys import VirtualKeyStore
from daari.gateway.speech import resolve_tts_target
from daari.router.router import AppContext
from daari.server.app import create_app

AUDIO = b"ID3fake-mp3-bytes"
TINY_B64 = base64.b64encode(b"RIFFtiny").decode()
SAMPLE_URL = "https://voice.example/clips/narrator-sample.wav"


def _audio_part(*, data: str | None = None, url: str | None = None, fmt: str | None = None) -> dict:
    body: dict = {}
    if data is not None:
        body["data"] = data
    if url is not None:
        body["url"] = url
    if fmt is not None:
        body["format"] = fmt
    return {"type": "input_audio", "input_audio": body}


def _allow_reference_downloads(monkeypatch) -> None:
    monkeypatch.setattr(
        "daari.security.egress_url.validate_egress_url",
        lambda *_args, **_kwargs: None,
    )


def _patch_upstream(monkeypatch, handler):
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


def _app(settings):
    app = create_app(settings)
    app.state.ctx = AppContext.from_settings(settings)
    return app


def _spend_rows(app):
    ledger = app.state.ctx.router.spend_ledger
    return list(ledger.iter_rows(since="2000-01-01T00:00:00+00:00"))


def _enable_spend(settings, tmp_path):
    settings.usage.spend.enabled = True
    settings.usage.spend.path = str(tmp_path / "spend.sqlite3")


def test_default_tts_settings_are_unset(settings):
    assert settings.tts.base_url == ""
    assert settings.tts.model == ""
    assert settings.tts.voice == ""
    assert settings.tts.max_input_chars == 4096
    assert settings.tts.supports_voice_cloning is False
    assert settings.tts.supports_multiple_audio_references is False
    assert settings.tts.supports_image_reference is False
    assert settings.tts.reference_forward == "inline"
    assert resolve_tts_target(settings) is None


def test_openapi_lists_speech(settings):
    schema = create_app(settings).openapi()
    assert "/v1/audio/speech" in schema["paths"]
    assert "post" in schema["paths"]["/v1/audio/speech"]


@pytest.mark.asyncio
async def test_unconfigured_tts_returns_501(settings):
    app = _app(settings)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/v1/audio/speech",
            json={"model": "tts-1", "input": "hello", "voice": "alloy"},
        )
    assert response.status_code == 501
    error = response.json()["error"]
    assert error["type"] == "tts_unavailable"
    assert "tts.base_url" in error["message"]


@pytest.mark.asyncio
async def test_local_tts_proxies_json_and_returns_audio(settings, monkeypatch):
    seen: list[httpx.Request] = []
    _patch_upstream(monkeypatch, _ok_handler(seen))
    settings.tts.base_url = "http://tts.local/v1/"
    app = _app(settings)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/v1/audio/speech",
            json={
                "model": "tts-1",
                "input": "Hello from daari",
                "voice": "alloy",
                "response_format": "mp3",
            },
        )
    assert response.status_code == 200, response.text
    assert response.content == AUDIO
    assert response.headers["content-type"].startswith("audio/mpeg")
    assert len(seen) == 1
    assert seen[0].url.path.endswith("/audio/speech")
    body = seen[0].read()
    import json

    payload = json.loads(body)
    assert payload["model"] == "tts-1"
    assert payload["input"] == "Hello from daari"
    assert payload["voice"] == "alloy"
    assert payload["response_format"] == "mp3"


@pytest.mark.asyncio
async def test_tts_settings_model_overrides_client(settings, monkeypatch):
    seen: list[httpx.Request] = []
    _patch_upstream(monkeypatch, _ok_handler(seen))
    settings.tts.base_url = "http://tts.local/v1"
    settings.tts.model = "kokoro"
    settings.tts.voice = "af_bella"
    app = _app(settings)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/v1/audio/speech",
            json={"model": "tts-1", "input": "hi"},
        )
    assert response.status_code == 200
    import json

    payload = json.loads(seen[0].read())
    assert payload["model"] == "kokoro"
    assert payload["voice"] == "af_bella"


@pytest.mark.asyncio
async def test_tts_empty_input_is_400(settings, monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("must not call upstream")

    _patch_upstream(monkeypatch, handler)
    settings.tts.base_url = "http://tts.local/v1"
    app = _app(settings)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/v1/audio/speech",
            json={"model": "tts-1", "input": "  "},
        )
    assert response.status_code == 400
    assert response.json()["error"]["type"] == "invalid_request_error"


@pytest.mark.asyncio
async def test_tts_input_over_max_chars_is_400(settings, monkeypatch):
    """input longer than tts.max_input_chars fails fast before upstream (#1916)."""

    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("must not call upstream")

    _patch_upstream(monkeypatch, handler)
    settings.tts.base_url = "http://tts.local/v1"
    settings.tts.max_input_chars = 32
    app = _app(settings)
    oversized = "x" * 33
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/v1/audio/speech",
            json={"model": "tts-1", "input": oversized, "voice": "alloy"},
        )
    assert response.status_code == 400
    error = response.json()["error"]
    assert error["type"] == "invalid_request_error"
    assert "32" in error["message"]
    assert "max_input_chars" in error["message"] or "4096" not in error["message"]


@pytest.mark.asyncio
async def test_tts_spend_row_uses_tts_tier(settings, tmp_path, monkeypatch):
    seen: list[httpx.Request] = []
    _patch_upstream(monkeypatch, _ok_handler(seen))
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
            json={"model": "ignored", "input": "charge me"},
            headers={"Authorization": f"Bearer {key.plaintext}"},
        )
    assert response.status_code == 200, response.text
    rows = _spend_rows(app)
    assert len(rows) == 1
    assert rows[0]["tier"] == "tts"
    assert rows[0]["key_id"] == key.key.key_id
    assert rows[0]["team_id"] == key.key.team_id
    assert rows[0]["model"] == "kokoro"
    assert app.state.ctx.metrics.snapshot(include_histograms=True)["tiers"]["tts"]["count"] == 1
    from daari.gateway.cost_headers import COST_HEADER, TIER_HEADER

    assert response.headers[TIER_HEADER] == "tts"
    assert float(response.headers[COST_HEADER]) == float(rows[0]["cost_usd"]) == 0.0


@pytest.mark.asyncio
async def test_tts_model_allowlist_blocks(settings, tmp_path, monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("must not call upstream")

    _patch_upstream(monkeypatch, handler)
    settings.server.api_key = "master"
    settings.server.virtual_keys.path = str(tmp_path / "vk.sqlite3")
    settings.tts.base_url = "http://tts.local/v1"
    store = VirtualKeyStore(settings.virtual_keys_path)
    locked = store.create("locked", allowed_models=["kokoro"])
    app = _app(settings)
    app.state.virtual_key_store = store
    app.state.ctx.virtual_key_store = store

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/v1/audio/speech",
            json={"model": "tts-1", "input": "nope"},
            headers={"Authorization": f"Bearer {locked.plaintext}"},
        )
    assert response.status_code == 403
    assert response.json()["error"]["type"] == "model_not_allowed"


def test_tts_upstream_stream_detection():
    from daari.gateway.speech import tts_response_is_streaming

    assert tts_response_is_streaming({"transfer-encoding": "chunked"})
    assert tts_response_is_streaming({"Transfer-Encoding": "chunked, gzip"})
    assert not tts_response_is_streaming({"content-length": "12"})
    assert tts_response_is_streaming({})  # no length → stream as bytes arrive


@pytest.mark.asyncio
async def test_tts_streams_chunks_without_full_buffer(settings, monkeypatch):
    """Chunked upstream audio is yielded before the body finishes (#1888)."""
    import asyncio
    from contextlib import asynccontextmanager

    from fastapi.responses import StreamingResponse

    from daari.gateway import speech

    gate = asyncio.Event()
    order: list[str] = []

    class _FakeUpstream:
        status_code = 200
        headers = httpx.Headers(
            {"content-type": "audio/mpeg", "transfer-encoding": "chunked"}
        )

        async def aiter_bytes(self, chunk_size: int = 65536):
            order.append("upstream_first")
            yield b"FIRST"
            order.append("upstream_waiting")
            await gate.wait()
            order.append("upstream_second")
            yield b"SECOND"

        async def aread(self):
            raise AssertionError("stream path must not buffer via aread")

    @asynccontextmanager
    async def _fake_stream(client, method, url, **kwargs):
        assert method == "POST"
        assert str(url).endswith("/audio/speech")
        yield _FakeUpstream()

    monkeypatch.setattr(speech, "deadline_bounded_stream", _fake_stream)
    speech._http = httpx.AsyncClient()
    settings.tts.base_url = "http://tts.local/v1"
    app = _app(settings)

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
        "headers": [(b"host", b"test")],
        "client": ("127.0.0.1", 123),
        "server": ("test", 80),
        "app": app,
    }

    async def _receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    request = Request(scope, _receive)
    response = await speech.handle_speech(
        request,
        model="tts-1",
        input_text="stream me",
        voice="alloy",
        response_format="mp3",
    )
    assert isinstance(response, StreamingResponse)
    assert response.media_type == "audio/mpeg"

    iterator = response.body_iterator.__aiter__()
    first = await iterator.__anext__()
    assert first == b"FIRST"
    order.append("client_first")
    assert "upstream_second" not in order
    gate.set()
    second = await iterator.__anext__()
    assert second == b"SECOND"
    order.append("client_second")
    with pytest.raises(StopAsyncIteration):
        await iterator.__anext__()

    assert order.index("client_first") < order.index("upstream_second")
    await speech.aclose_http()


@pytest.mark.asyncio
async def test_tts_stream_finalizes_spend_row(settings, tmp_path, monkeypatch):
    """Streamed TTS still writes a spend row after the body drains (#1930)."""
    import asyncio
    from contextlib import asynccontextmanager

    from fastapi.responses import StreamingResponse

    from daari.gateway import speech

    class _FakeUpstream:
        status_code = 200
        headers = httpx.Headers(
            {"content-type": "audio/mpeg", "transfer-encoding": "chunked"}
        )

        async def aiter_bytes(self, chunk_size: int = 65536):
            yield b"AA"
            yield b"BB"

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
    settings.tts.base_url = "http://tts.local/v1"
    settings.tts.model = "kokoro"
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
    # Auth claims normally set by middleware; bind spend via app state VK.
    request.state.auth_claims = type(
        "Claims",
        (),
        {
            "key_id": key.key.key_id,
            "client_id": key.key.client_id,
            "team_id": key.key.team_id,
            "virtual_key": key.key,
        },
    )()
    response = await speech.handle_speech(
        request,
        model="tts-1",
        input_text="stream charge me",
        voice="alloy",
        response_format="mp3",
    )
    assert isinstance(response, StreamingResponse)
    collected = b""
    async for chunk in response.body_iterator:
        collected += chunk
    assert collected == b"AABB"
    # StreamingResponse background/finalize runs when iterator exhausts.
    await asyncio.sleep(0)
    rows = _spend_rows(app)
    assert len(rows) == 1
    assert rows[0]["tier"] == "tts"
    assert rows[0]["model"] == "kokoro"
    await speech.aclose_http()


@pytest.mark.asyncio
async def test_tts_finalize_increments_prometheus_volume_counters(settings, monkeypatch):
    """Successful speech finalize exposes voice+format TTS volume series (#1955)."""
    from daari.observability.prometheus import render_prometheus

    seen: list[httpx.Request] = []
    _patch_upstream(monkeypatch, _ok_handler(seen))
    settings.tts.base_url = "http://tts.local/v1"
    app = _app(settings)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/v1/audio/speech",
            json={
                "model": "tts-1",
                "input": "metric me",
                "voice": "alloy",
                "response_format": "mp3",
            },
        )
    assert response.status_code == 200, response.text
    assert response.content == AUDIO

    metrics = app.state.ctx.metrics
    assert metrics.tts_requests.get("alloy:mp3") == 1
    assert metrics.tts_audio_bytes.get("alloy:mp3") == len(AUDIO)

    prom = render_prometheus(metrics)
    assert "daari_tts_requests_total" in prom
    assert "daari_tts_audio_bytes_total" in prom
    assert 'voice="alloy"' in prom
    assert 'format="mp3"' in prom
    assert f"daari_tts_audio_bytes_total" in prom
    assert str(len(AUDIO)) in prom


def test_map_phonon_voice_openai_aliases():
    from daari.gateway.speech import map_phonon_voice

    mapped, err = map_phonon_voice("alloy")
    assert err is None
    assert mapped == "Zoey"
    mapped, err = map_phonon_voice("ECHO")
    assert err is None
    assert mapped == "Easton"
    mapped, err = map_phonon_voice("Freya")
    assert err is None
    assert mapped == "Freya"
    mapped, err = map_phonon_voice("not-a-voice")
    assert mapped is None
    assert err is not None
    assert "Unknown voice" in err
    assert "alloy" in err


def test_is_phonon_tts_detection(settings):
    from daari.gateway.speech import TtsTarget, is_phonon_tts

    ollama = TtsTarget(
        base_url="http://127.0.0.1:11434/v1", model="", voice="", timeout=30.0
    )
    assert is_phonon_tts(ollama, "tts-1")
    phonon = TtsTarget(
        base_url="http://tts.local/v1", model="phonon", voice="", timeout=30.0
    )
    assert is_phonon_tts(phonon, "tts-1")
    other = TtsTarget(
        base_url="http://tts.local/v1", model="kokoro", voice="", timeout=30.0
    )
    assert not is_phonon_tts(other, "tts-1")


@pytest.mark.asyncio
async def test_list_voices_unconfigured_is_501(settings):
    app = _app(settings)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get("/v1/audio/voices")
    assert response.status_code == 501
    assert response.json()["error"]["type"] == "tts_unavailable"


@pytest.mark.asyncio
async def test_list_voices_phonon_fallback_catalog(settings, monkeypatch):
    from daari.gateway import speech

    async def _boom(*_a, **_k):
        raise httpx.ConnectError("down")

    monkeypatch.setattr(speech, "fetch_phonon_voice_names", lambda *a, **k: _boom())
    # Bypass network: patch to return fallback synchronously via async wrapper
    async def _fallback(target, model_name="", client=None):
        return speech.phonon_fallback_voices()

    monkeypatch.setattr(speech, "fetch_phonon_voice_names", _fallback)
    settings.tts.base_url = "http://127.0.0.1:11434/v1"
    settings.tts.model = "phonon"
    app = _app(settings)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get("/v1/audio/voices")
    assert response.status_code == 200
    body = response.json()
    assert body["object"] == "list"
    ids = {row["id"] for row in body["data"]}
    assert "Zoey" in ids
    assert "alloy" in ids


def test_coerce_phonon_response_format():
    from daari.gateway.speech import coerce_phonon_response_format

    assert coerce_phonon_response_format("mp3") == "wav"
    assert coerce_phonon_response_format("opus") == "wav"
    assert coerce_phonon_response_format("wav") == "wav"
    assert coerce_phonon_response_format("pcm") == "pcm"
    assert coerce_phonon_response_format("PCM") == "pcm"


@pytest.mark.asyncio
async def test_phonon_maps_openai_voice_on_speech(settings, monkeypatch):
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/api/show"):
            return httpx.Response(200, json={"voices": ["default", "Zoey", "Easton", "Freya"]})
        seen.append(request)
        return httpx.Response(200, content=AUDIO, headers={"content-type": "audio/wav"})

    _patch_upstream(monkeypatch, handler)
    settings.tts.base_url = "http://127.0.0.1:11434/v1"
    settings.tts.model = "phonon"
    app = _app(settings)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/v1/audio/speech",
            json={"model": "ignored", "input": "hi", "voice": "alloy"},
        )
    assert response.status_code == 200, response.text
    import json

    payload = json.loads(seen[0].read())
    assert payload["voice"] == "Zoey"
    assert payload["model"] == "phonon"
    # Omitted/default OpenAI mp3 must become Phonon-supported wav (#1952).
    assert payload["response_format"] == "wav"
    warning = response.headers.get("x-daari-warning") or response.headers.get(
        "X-Daari-Warning"
    )
    assert warning is not None
    assert "mp3" in warning
    assert "wav" in warning
    assert "phonon" in warning.lower()
    assert app.state.ctx.metrics.tts_phonon_format_coerced.get("mp3:wav") == 1
    from daari.observability.prometheus import render_prometheus

    prom = render_prometheus(app.state.ctx.metrics)
    assert "daari_tts_phonon_format_coerced_total" in prom
    assert 'requested="mp3"' in prom
    assert 'served="wav"' in prom


@pytest.mark.asyncio
async def test_phonon_stream_warns_on_format_coerce(settings, monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/api/show"):
            return httpx.Response(200, json={"voices": ["Zoey"]})
        return httpx.Response(
            200,
            content=AUDIO,
            headers={
                "content-type": "audio/wav",
                "transfer-encoding": "chunked",
            },
        )

    _patch_upstream(monkeypatch, handler)
    settings.tts.base_url = "http://127.0.0.1:11434/v1"
    settings.tts.model = "phonon"
    app = _app(settings)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/v1/audio/speech",
            json={
                "model": "phonon",
                "input": "hi",
                "voice": "Zoey",
                "response_format": "opus",
            },
        )
    assert response.status_code == 200, response.text
    warning = response.headers.get("x-daari-warning") or response.headers.get(
        "X-Daari-Warning"
    )
    assert warning is not None
    assert "opus" in warning
    assert app.state.ctx.metrics.tts_phonon_format_coerced.get("opus:wav") == 1


@pytest.mark.asyncio
async def test_phonon_keeps_explicit_pcm(settings, monkeypatch):
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/api/show"):
            return httpx.Response(200, json={"voices": ["default", "Zoey"]})
        seen.append(request)
        return httpx.Response(200, content=AUDIO, headers={"content-type": "audio/pcm"})

    _patch_upstream(monkeypatch, handler)
    settings.tts.base_url = "http://127.0.0.1:11434/v1"
    settings.tts.model = "phonon"
    app = _app(settings)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/v1/audio/speech",
            json={
                "model": "phonon",
                "input": "hi",
                "voice": "Zoey",
                "response_format": "pcm",
            },
        )
    assert response.status_code == 200, response.text
    import json

    payload = json.loads(seen[0].read())
    assert payload["response_format"] == "pcm"
    assert not (
        response.headers.get("x-daari-warning")
        or response.headers.get("X-Daari-Warning")
    )
    assert not app.state.ctx.metrics.tts_phonon_format_coerced


@pytest.mark.asyncio
async def test_non_phonon_keeps_mp3_default(settings, monkeypatch):
    seen: list[httpx.Request] = []
    _patch_upstream(monkeypatch, _ok_handler(seen))
    settings.tts.base_url = "http://tts.local/v1"
    settings.tts.model = "kokoro"
    app = _app(settings)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/v1/audio/speech",
            json={"model": "tts-1", "input": "hi", "voice": "alloy"},
        )
    assert response.status_code == 200, response.text
    import json

    payload = json.loads(seen[0].read())
    assert payload["response_format"] == "mp3"
    assert not (
        response.headers.get("x-daari-warning")
        or response.headers.get("X-Daari-Warning")
    )
    assert not app.state.ctx.metrics.tts_phonon_format_coerced


@pytest.mark.asyncio
async def test_phonon_unknown_voice_is_400(settings, monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/api/show"):
            return httpx.Response(200, json={"voices": ["Zoey", "Easton"]})
        raise AssertionError(f"unexpected {request.url}")

    _patch_upstream(monkeypatch, handler)
    settings.tts.base_url = "http://127.0.0.1:11434/v1"
    settings.tts.model = "phonon"
    app = _app(settings)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/v1/audio/speech",
            json={"model": "phonon", "input": "hi", "voice": "definitely-not-real"},
        )
    assert response.status_code == 400
    err = response.json()["error"]
    assert err["type"] == "invalid_request_error"
    assert "Unknown voice" in err["message"]


@pytest.mark.asyncio
async def test_input_references_refused_when_cloning_unsupported(settings, monkeypatch):
    """Reference clips are not silently dropped when the backend cannot clone."""

    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError(f"must not call upstream for {request.url}")

    _patch_upstream(monkeypatch, handler)
    settings.tts.base_url = "http://tts.local/v1"
    settings.tts.model = "kokoro"
    app = _app(settings)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/v1/audio/speech",
            json={
                "model": "kokoro",
                "input": "hello from a cloned voice",
                "voice": "alloy",
                "input_references": [
                    {
                        "type": "input_audio",
                        "input_audio": {"data": "UklGRg=="},
                    }
                ],
            },
        )
    assert response.status_code == 400
    err = response.json()["error"]
    assert err["type"] == "invalid_request_error"
    assert "input_references" in err["message"]
    assert "supports_voice_cloning" in err["message"]


def test_parse_input_references_accepts_audio_text_and_image():
    from daari.gateway.speech import parse_input_references

    image = "data:image/png;base64," + base64.b64encode(b"png-bytes").decode()
    parts = parse_input_references(
        [
            _audio_part(data=f"data:audio/wav;base64,{TINY_B64}", fmt="wav"),
            {"type": "text", "text": "reference transcript"},
            {"type": "image_url", "image_url": {"url": image}},
        ]
    )
    assert parts is not None
    assert [part["type"] for part in parts] == ["input_audio", "text", "image_url"]
    assert parts[0]["input_audio"]["format"] == "wav"
    assert parts[1]["text"] == "reference transcript"
    assert parts[2]["image_url"]["url"] == image


def test_parse_input_references_empty_array_is_absent():
    from daari.gateway.speech import parse_input_references

    assert parse_input_references(None) is None
    assert parse_input_references([]) is None


def test_parse_input_references_rejects_bad_shape():
    from daari.gateway.speech import SpeechRequestError, parse_input_references

    image = {"type": "image_url", "image_url": {"url": "https://cdn.example/a.png"}}
    four_clips = [_audio_part(data=TINY_B64) for _ in range(4)]
    two_images = [image, {"type": "image_url", "image_url": {"url": "https://cdn.example/b.png"}}]
    cases = [
        ("not-a-list", "array"),
        ([{"type": "video"}], "input_audio"),
        (four_clips, "three"),
        (two_images, "one image_url"),
        ([{"type": "text", "text": "orphan"}], "input_audio"),
        ([_audio_part(data=TINY_B64, url=SAMPLE_URL)], "exactly one"),
        ([_audio_part(url="file:///tmp/clip.wav")], "http(s)"),
        ([_audio_part(url="https://voice.example/" + ("a" * 2100))], "2048"),
        ([_audio_part(data="!!!!")], "base64"),
        (
            [_audio_part(data=TINY_B64), {"type": "text", "text": "one"}, {"type": "text", "text": "two"}],
            "at most one",
        ),
        (
            [
                {"type": "text", "text": "too early"},
                _audio_part(data=TINY_B64),
                _audio_part(data=TINY_B64),
            ],
            "immediately follow",
        ),
    ]
    for raw, needle in cases:
        with pytest.raises(SpeechRequestError) as exc:
            parse_input_references(raw)
        assert exc.value.status == 400
        assert needle in exc.value.message


def test_parse_input_references_allows_transcript_around_one_clip():
    from daari.gateway.speech import parse_input_references

    before = parse_input_references(
        [{"type": "text", "text": "said first"}, _audio_part(data=TINY_B64)]
    )
    after = parse_input_references(
        [_audio_part(url=SAMPLE_URL), {"type": "text", "text": "said after"}]
    )
    three = parse_input_references([_audio_part(data=TINY_B64) for _ in range(3)])
    assert before is not None and before[0]["type"] == "text"
    assert after is not None and after[1]["text"] == "said after"
    assert three is not None and len(three) == 3


def test_parse_input_references_rejects_oversized_inline_audio(monkeypatch):
    from daari.gateway import speech

    monkeypatch.setattr(speech, "MAX_REFERENCE_BYTES", 4)
    with pytest.raises(speech.SpeechRequestError) as exc:
        speech.parse_input_references([_audio_part(data=TINY_B64)])
    assert exc.value.status == 400
    assert "15 MiB" in exc.value.message


@pytest.mark.asyncio
async def test_inline_reference_download_blocks_loopback():
    from daari.gateway.speech import SpeechRequestError, materialize_input_references

    with pytest.raises(SpeechRequestError) as exc:
        await materialize_input_references(
            [_audio_part(url="http://127.0.0.1/clip.wav")],
            forward="inline",
            timeout=5.0,
        )
    assert exc.value.status == 400
    assert "public" in exc.value.message


@pytest.mark.asyncio
async def test_input_references_inline_base64_is_forwarded(settings, monkeypatch):
    seen: list[httpx.Request] = []
    _patch_upstream(monkeypatch, _ok_handler(seen))
    settings.tts.base_url = "http://tts.local/v1"
    settings.tts.model = "clone-local"
    settings.tts.supports_voice_cloning = True
    app = _app(settings)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/v1/audio/speech",
            json={
                "model": "clone-local",
                "input": "hello from my cloned voice",
                "voice": "alloy",
                "input_references": [
                    _audio_part(data=TINY_B64, fmt="wav"),
                    {"type": "text", "text": "reference transcript"},
                ],
            },
        )
    assert response.status_code == 200, response.text
    payload = json.loads(seen[0].content)
    assert payload["input_references"][0]["input_audio"]["data"] == TINY_B64
    assert payload["input_references"][0]["input_audio"]["format"] == "wav"
    assert "url" not in payload["input_references"][0]["input_audio"]
    assert payload["input_references"][1] == {"type": "text", "text": "reference transcript"}


@pytest.mark.asyncio
async def test_input_reference_url_is_inlined_without_leaking(settings, monkeypatch):
    seen: list[httpx.Request] = []
    _allow_reference_downloads(monkeypatch)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            assert request.url.host == "voice.example"
            return httpx.Response(
                200,
                content=b"RIFFtiny",
                headers={"content-type": "audio/wav"},
            )
        seen.append(request)
        return httpx.Response(200, content=AUDIO, headers={"content-type": "audio/mpeg"})

    _patch_upstream(monkeypatch, handler)
    settings.tts.base_url = "http://tts.local/v1"
    settings.tts.supports_voice_cloning = True
    settings.tts.reference_forward = "inline"
    app = _app(settings)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/v1/audio/speech",
            json={
                "model": "clone-local",
                "input": "speak in this voice",
                "input_references": [_audio_part(url=SAMPLE_URL)],
            },
        )
    assert response.status_code == 200, response.text
    raw = seen[0].content.decode()
    payload = json.loads(raw)
    data = payload["input_references"][0]["input_audio"]["data"]
    assert data == f"data:audio/wav;base64,{TINY_B64}"
    assert SAMPLE_URL not in raw
    assert "voice.example" not in raw


@pytest.mark.asyncio
async def test_input_reference_url_forwarded_when_backend_accepts_urls(settings, monkeypatch):
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            raise AssertionError("url forward must not download the client URL")
        seen.append(request)
        return httpx.Response(200, content=AUDIO, headers={"content-type": "audio/mpeg"})

    _patch_upstream(monkeypatch, handler)
    settings.tts.base_url = "http://tts.local/v1"
    settings.tts.supports_voice_cloning = True
    settings.tts.reference_forward = "url"
    app = _app(settings)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/v1/audio/speech",
            json={
                "model": "clone-local",
                "input": "speak in this voice",
                "input_references": [_audio_part(url="http://10.1.2.3/clip.wav")],
            },
        )
    assert response.status_code == 200, response.text
    payload = json.loads(seen[0].content)
    assert payload["input_references"] == [_audio_part(url="http://10.1.2.3/clip.wav")]


@pytest.mark.asyncio
async def test_openrouter_twin_inlines_references_without_explicit_flags(settings, monkeypatch):
    seen: list[httpx.Request] = []
    _allow_reference_downloads(monkeypatch)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(
                200,
                content=b"RIFFtiny",
                headers={"content-type": "audio/wav"},
            )
        seen.append(request)
        return httpx.Response(200, content=AUDIO, headers={"content-type": "audio/mpeg"})

    _patch_upstream(monkeypatch, handler)
    settings.tts.base_url = "https://openrouter.ai/api/v1"
    settings.tts.reference_forward = "url"
    app = _app(settings)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/v1/audio/speech",
            json={
                "model": "fish-audio/s2.1-pro",
                "input": "hello from openrouter",
                "input_references": [_audio_part(url=SAMPLE_URL)],
            },
        )
    assert response.status_code == 200, response.text
    raw = seen[0].content.decode()
    assert f"data:audio/wav;base64,{TINY_B64}" in raw
    assert "voice.example" not in raw
    assert seen[0].url.host == "openrouter.ai"


@pytest.mark.asyncio
async def test_multiple_audio_references_require_the_flag(settings, monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError(f"must not call upstream for {request.url}")

    _patch_upstream(monkeypatch, handler)
    settings.tts.base_url = "http://tts.local/v1"
    settings.tts.supports_voice_cloning = True
    app = _app(settings)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/v1/audio/speech",
            json={
                "model": "clone-local",
                "input": "@Audio1 hi. @Audio2 there.",
                "input_references": [_audio_part(data=TINY_B64), _audio_part(data=TINY_B64)],
            },
        )
    assert response.status_code == 400
    message = response.json()["error"]["message"]
    assert "supports_multiple_audio_references" in message


@pytest.mark.asyncio
async def test_three_audio_references_forward_when_enabled(settings, monkeypatch):
    seen: list[httpx.Request] = []
    _patch_upstream(monkeypatch, _ok_handler(seen))
    settings.tts.base_url = "http://tts.local/v1"
    settings.tts.supports_voice_cloning = True
    settings.tts.supports_multiple_audio_references = True
    app = _app(settings)
    clips = [_audio_part(data=TINY_B64) for _ in range(3)]
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/v1/audio/speech",
            json={"model": "clone-local", "input": "three voices", "input_references": clips},
        )
    assert response.status_code == 200, response.text
    payload = json.loads(seen[0].content)
    assert payload["input_references"] == clips


@pytest.mark.asyncio
async def test_image_reference_refused_without_flag(settings, monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError(f"must not call upstream for {request.url}")

    _patch_upstream(monkeypatch, handler)
    settings.tts.base_url = "http://tts.local/v1"
    settings.tts.supports_voice_cloning = True
    app = _app(settings)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/v1/audio/speech",
            json={
                "model": "clone-local",
                "input": "design a voice",
                "input_references": [
                    {"type": "image_url", "image_url": {"url": "https://cdn.example/face.png"}}
                ],
            },
        )
    assert response.status_code == 400
    assert "supports_image_reference" in response.json()["error"]["message"]


@pytest.mark.asyncio
async def test_image_reference_url_is_inlined(settings, monkeypatch):
    seen: list[httpx.Request] = []
    _allow_reference_downloads(monkeypatch)
    image_url = "https://cdn.example/portraits/guide.png"

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(
                200,
                content=b"png-bytes",
                headers={"content-type": "image/png"},
            )
        seen.append(request)
        return httpx.Response(200, content=AUDIO, headers={"content-type": "audio/mpeg"})

    _patch_upstream(monkeypatch, handler)
    settings.tts.base_url = "http://tts.local/v1"
    settings.tts.supports_image_reference = True
    app = _app(settings)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/v1/audio/speech",
            json={
                "model": "clone-local",
                "input": "guide voice",
                "input_references": [{"type": "image_url", "image_url": {"url": image_url}}],
            },
        )
    assert response.status_code == 200, response.text
    raw = seen[0].content.decode()
    encoded = base64.b64encode(b"png-bytes").decode()
    assert f"data:image/png;base64,{encoded}" in raw
    assert image_url not in raw
    assert "cdn.example" not in raw


@pytest.mark.asyncio
async def test_empty_input_references_are_omitted(settings, monkeypatch):
    seen: list[httpx.Request] = []
    _patch_upstream(monkeypatch, _ok_handler(seen))
    settings.tts.base_url = "http://tts.local/v1"
    app = _app(settings)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/v1/audio/speech",
            json={"model": "tts-1", "input": "hi", "voice": "alloy", "input_references": []},
        )
    assert response.status_code == 200, response.text
    payload = json.loads(seen[0].content)
    assert "input_references" not in payload


@pytest.mark.asyncio
async def test_input_reference_download_over_cap_is_413(settings, monkeypatch):
    from daari.gateway import speech

    _allow_reference_downloads(monkeypatch)
    monkeypatch.setattr(speech, "MAX_REFERENCE_BYTES", 4)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(
                200,
                content=b"RIFFtiny",
                headers={"content-type": "audio/wav"},
            )
        raise AssertionError("oversized reference must not call speech")

    _patch_upstream(monkeypatch, handler)
    settings.tts.base_url = "http://tts.local/v1"
    settings.tts.supports_voice_cloning = True
    app = _app(settings)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/v1/audio/speech",
            json={
                "model": "clone-local",
                "input": "too big",
                "input_references": [_audio_part(url=SAMPLE_URL)],
            },
        )
    assert response.status_code == 413
    assert "15 MiB" in response.json()["error"]["message"]


@pytest.mark.asyncio
async def test_voices_advertise_clone_capabilities(settings, monkeypatch):
    from daari.gateway import speech

    async def _fallback(target, model_name="", client=None):
        return speech.phonon_fallback_voices()

    monkeypatch.setattr(speech, "fetch_phonon_voice_names", _fallback)
    settings.tts.base_url = "http://127.0.0.1:11434/v1"
    settings.tts.model = "phonon"
    app = _app(settings)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        plain = await client.get("/v1/audio/voices")
    assert plain.status_code == 200
    caps = plain.json()["capabilities"]
    assert caps["supports_voice_cloning"] is False
    assert caps["supports_multiple_audio_references"] is False
    assert caps["supports_image_reference"] is False
    assert caps["reference_forward"] == "inline"

    settings.tts.base_url = "https://openrouter.ai/api/v1"
    settings.tts.model = "fish-audio/s2.1-pro"
    settings.tts.reference_forward = "url"
    app = _app(settings)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        routed = await client.get("/v1/audio/voices")
    advertised = routed.json()["capabilities"]
    assert advertised["supports_voice_cloning"] is True
    assert advertised["supports_multiple_audio_references"] is True
    assert advertised["supports_image_reference"] is True
    assert advertised["reference_forward"] == "inline"


@pytest.mark.asyncio
async def test_output_delivery_stream_default_unchanged(settings, tmp_path, monkeypatch):
    """Omitted / stream output_delivery keeps raw audio bytes (#2470)."""
    seen: list[httpx.Request] = []
    _patch_upstream(monkeypatch, _ok_handler(seen))
    settings.tts.base_url = "http://tts.local/v1"
    settings.files.enabled = True
    settings.files.path = str(tmp_path / "files")
    app = _app(settings)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        omitted = await client.post(
            "/v1/audio/speech",
            json={"model": "tts-1", "input": "hello", "voice": "alloy"},
        )
        streamed = await client.post(
            "/v1/audio/speech",
            json={
                "model": "tts-1",
                "input": "hello",
                "voice": "alloy",
                "output_delivery": "stream",
            },
        )
    assert omitted.status_code == 200
    assert omitted.content == AUDIO
    assert omitted.headers["content-type"].startswith("audio/mpeg")
    assert streamed.status_code == 200
    assert streamed.content == AUDIO
    assert streamed.headers["content-type"].startswith("audio/mpeg")


@pytest.mark.asyncio
async def test_output_delivery_url_stores_in_filestore(settings, tmp_path, monkeypatch):
    """url delivery parks audio in FileStore and returns OpenRouter-shaped JSON (#2470)."""
    import time

    from daari.gateway.files import FileStore

    seen: list[httpx.Request] = []
    _patch_upstream(monkeypatch, _ok_handler(seen))
    settings.tts.base_url = "http://tts.local/v1"
    settings.files.enabled = True
    settings.files.path = str(tmp_path / "files")
    app = _app(settings)
    before = int(time.time())

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/v1/audio/speech",
            json={
                "model": "tts-1",
                "input": "park me",
                "voice": "alloy",
                "output_delivery": "url",
            },
        )
        assert response.status_code == 200, response.text
        assert response.headers["content-type"].startswith("application/json")
        payload = response.json()
        assert set(payload) >= {"url", "expires_at", "media_type"}
        assert payload["media_type"] == "audio/mpeg"
        assert isinstance(payload["expires_at"], int)
        after = int(time.time())
        assert before <= payload["expires_at"] <= after + 86400
        assert payload["url"].startswith("/v1/files/")
        assert payload["url"].endswith("/content")
        downloaded = await client.get(payload["url"])
    assert downloaded.status_code == 200
    assert downloaded.content == AUDIO
    store = FileStore(settings.files_store_path)
    file_id = payload["url"].split("/")[3]
    stored = store.get(file_id)
    assert stored is not None
    assert stored.expires_at is not None
    assert stored.expires_at == stored.created_at + 86400


@pytest.mark.asyncio
async def test_output_delivery_url_expires_at_survives_handler_clock_tick(
    settings, tmp_path, monkeypatch
):
    """Handler clock ticks after the test captures `before` (#2639)."""
    import time

    clock = {"now": 1_800_000_000.0}

    def fake_time() -> float:
        return clock["now"]

    monkeypatch.setattr(time, "time", fake_time)
    monkeypatch.setattr("daari.gateway.files.time.time", fake_time)
    monkeypatch.setattr("daari.gateway.speech.time.time", fake_time)

    seen: list[httpx.Request] = []
    _patch_upstream(monkeypatch, _ok_handler(seen))
    settings.tts.base_url = "http://tts.local/v1"
    settings.files.enabled = True
    settings.files.path = str(tmp_path / "files")
    app = _app(settings)
    before = int(time.time())
    clock["now"] = before + 1.0

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/v1/audio/speech",
            json={
                "model": "tts-1",
                "input": "park me",
                "voice": "alloy",
                "output_delivery": "url",
            },
        )
        assert response.status_code == 200, response.text
        payload = response.json()
        assert isinstance(payload["expires_at"], int)
        after = int(time.time())
        assert before <= payload["expires_at"] <= after + 86400
        assert payload["expires_at"] == before + 1 + 86400


@pytest.mark.asyncio
async def test_output_delivery_url_falls_back_when_files_disabled(
    settings, tmp_path, monkeypatch
):
    """No FileStore → url falls back to stream without 500 (#2470)."""
    seen: list[httpx.Request] = []
    _patch_upstream(monkeypatch, _ok_handler(seen))
    settings.tts.base_url = "http://tts.local/v1"
    settings.files.enabled = False
    settings.files.path = str(tmp_path / "files")
    app = _app(settings)
    app.state.ctx.file_store = None

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/v1/audio/speech",
            json={
                "model": "tts-1",
                "input": "fallback",
                "voice": "alloy",
                "output_delivery": "url",
            },
        )
    assert response.status_code == 200
    assert response.content == AUDIO
    assert response.headers["content-type"].startswith("audio/mpeg")


@pytest.mark.asyncio
async def test_output_delivery_url_falls_back_under_zero_retention(
    settings, tmp_path, monkeypatch
):
    """ZDR / zero_retention never writes speech bytes; falls back to stream (#2470)."""
    seen: list[httpx.Request] = []
    _patch_upstream(monkeypatch, _ok_handler(seen))
    settings.server.api_key = "master"
    settings.server.virtual_keys.path = str(tmp_path / "vk.sqlite3")
    settings.tts.base_url = "http://tts.local/v1"
    settings.files.enabled = True
    settings.files.path = str(tmp_path / "files")
    store = VirtualKeyStore(settings.virtual_keys_path)
    key = store.create("zdr", client_id="zdr", metadata={"zero_retention": True})
    app = _app(settings)
    app.state.virtual_key_store = store
    app.state.ctx.virtual_key_store = store

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/v1/audio/speech",
            json={
                "model": "tts-1",
                "input": "secret voice",
                "voice": "alloy",
                "output_delivery": "url",
            },
            headers={"Authorization": f"Bearer {key.plaintext}"},
        )
    assert response.status_code == 200
    assert response.content == AUDIO
    assert response.headers["content-type"].startswith("audio/mpeg")
    from daari.gateway.files import FileStore

    files = FileStore(settings.files_store_path)
    assert files.list_files() == []


@pytest.mark.asyncio
async def test_output_delivery_unknown_is_400(settings, monkeypatch):
    """Unknown output_delivery values reject with a clear 400 (#2470)."""

    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("must not call upstream")

    _patch_upstream(monkeypatch, handler)
    settings.tts.base_url = "http://tts.local/v1"
    app = _app(settings)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/v1/audio/speech",
            json={
                "model": "tts-1",
                "input": "nope",
                "voice": "alloy",
                "output_delivery": "b64",
            },
        )
    assert response.status_code == 400
    error = response.json()["error"]
    assert error["type"] == "invalid_request_error"
    assert "output_delivery" in error["message"]
    assert "stream" in error["message"] and "url" in error["message"]
