"""Hermetic fence for the 2026-11-25 evening promo + wire-shape wave (#2472).

Pins Sol/gpt-5.6 promo→baseline flip, Gemini 4 Carbon/Argon intro→list flip,
speech ``output_delivery=url`` JSON (and ZDR stream fallback), and
``GET /v1/batches/{id}/results``. Same convention as other non-@integration
modules under ``tests/integration/``.
"""

from __future__ import annotations

from datetime import date

import httpx
import pytest
from httpx import ASGITransport, AsyncClient

from daari.auth.virtual_keys import VirtualKeyStore
from daari.gateway.batches import STATUS_COMPLETED, BatchStore
from daari.gateway.files import FileStore
from daari.pricing import resolve_price
from daari.router.router import AppContext
from daari.server.app import create_app

AUDIO = b"ID3fake-mp3-bytes"


def _app(settings, *, files: FileStore | None = None, batches: BatchStore | None = None):
    application = create_app(settings)
    application.state.ctx = AppContext.from_settings(settings)
    if files is not None:
        application.state.ctx.file_store = files
        if application.state.ctx.batch_store is not None:
            application.state.ctx.batch_store.file_store = files
    if batches is not None:
        application.state.ctx.batch_store = batches
    return application


def _patch_tts(monkeypatch, handler):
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


def _tts_ok(seen: list[httpx.Request]):
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, content=AUDIO, headers={"content-type": "audio/mpeg"})

    return handler


@pytest.mark.parametrize("model", ["gpt-5.6", "gpt-5.6-sol"])
def test_sol_promo_rates_on_nov29_baseline_on_nov30(settings, model):
    """Sol / gpt-5.6 stay on promo through 2026-11-29; baseline on 2026-11-30 (#2468)."""
    promo = resolve_price(
        model, settings.pricing, fallback_per_1k=0.002, now=date(2026, 11, 29)
    )
    baseline = resolve_price(
        model, settings.pricing, fallback_per_1k=0.002, now=date(2026, 11, 30)
    )
    assert promo.input_per_1m == pytest.approx(4.0)
    assert promo.output_per_1m == pytest.approx(20.0)
    assert promo.cached_input_per_1m == pytest.approx(0.40)
    assert baseline.input_per_1m == pytest.approx(5.0)
    assert baseline.output_per_1m == pytest.approx(30.0)
    assert baseline.cached_input_per_1m == pytest.approx(0.50)


@pytest.mark.parametrize(
    "model",
    [
        "gemini-4-carbon",
        "gemini-4-argon",
        "models/gemini-4-carbon",
        "models/gemini-4-argon",
    ],
)
def test_carbon_argon_intro_on_nov25_list_on_dec01(settings, model):
    """Carbon/Argon intro rates on 2026-11-25; list rates on 2026-12-01 (#2469)."""
    intro = resolve_price(
        model, settings.pricing, fallback_per_1k=0.002, now=date(2026, 11, 25)
    )
    listed = resolve_price(
        model, settings.pricing, fallback_per_1k=0.002, now=date(2026, 12, 1)
    )
    assert intro.is_fallback is False
    assert intro.input_per_1m == pytest.approx(2.0)
    assert intro.output_per_1m == pytest.approx(10.0)
    assert intro.cached_input_per_1m == pytest.approx(0.10)
    assert listed.input_per_1m == pytest.approx(4.0)
    assert listed.output_per_1m == pytest.approx(20.0)
    assert listed.cached_input_per_1m == pytest.approx(0.20)


@pytest.mark.asyncio
async def test_speech_output_delivery_url_json_shape(settings, tmp_path, monkeypatch):
    """url delivery returns OpenRouter-shaped JSON parked in FileStore (#2470)."""
    seen: list[httpx.Request] = []
    _patch_tts(monkeypatch, _tts_ok(seen))
    settings.tts.base_url = "http://tts.local/v1"
    settings.files.enabled = True
    settings.files.path = str(tmp_path / "files")
    app = _app(settings)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/v1/audio/speech",
            json={
                "model": "tts-1",
                "input": "wave fence",
                "voice": "alloy",
                "output_delivery": "url",
            },
        )
        assert response.status_code == 200, response.text
        assert response.headers["content-type"].startswith("application/json")
        payload = response.json()
        assert set(payload) >= {"url", "expires_at", "media_type"}
        assert payload["media_type"] == "audio/mpeg"
        assert payload["url"].startswith("/v1/files/") and payload["url"].endswith("/content")
        downloaded = await client.get(payload["url"])
    assert downloaded.status_code == 200
    assert downloaded.content == AUDIO
    assert seen, "upstream TTS must be called"


@pytest.mark.asyncio
async def test_speech_output_delivery_url_zdr_falls_back_to_stream(
    settings, tmp_path, monkeypatch
):
    """ZDR keys never park speech bytes; url falls back to raw audio (#2470)."""
    seen: list[httpx.Request] = []
    _patch_tts(monkeypatch, _tts_ok(seen))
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
                "input": "secret",
                "voice": "alloy",
                "output_delivery": "url",
            },
            headers={"Authorization": f"Bearer {key.plaintext}"},
        )
    assert response.status_code == 200
    assert response.content == AUDIO
    assert response.headers["content-type"].startswith("audio/mpeg")
    assert FileStore(settings.files_store_path).list_files() == []


@pytest.mark.asyncio
async def test_batch_results_happy_path_jsonl(settings, tmp_path):
    """GET /v1/batches/{id}/results returns completed output JSONL (#2471)."""
    files = FileStore(tmp_path / "files")
    batches = BatchStore(file_store=files)
    job = batches.create(
        requests=[{"model": "m", "messages": [{"role": "user", "content": "wave"}]}],
    )

    async def execute_one(body: dict) -> dict:
        return {"ok": True, "echo": body["messages"][0]["content"]}

    await batches.run_job(job.id, execute_one)
    refreshed = batches.get(job.id)
    assert refreshed is not None
    assert refreshed.status == STATUS_COMPLETED
    assert refreshed.output_file_id
    expected = files.read_bytes(refreshed.output_file_id)

    settings.files.path = str(tmp_path / "files")
    app = _app(settings, files=files, batches=batches)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get(f"/v1/batches/{job.id}/results")
    assert response.status_code == 200, response.text
    ctype = response.headers["content-type"]
    assert ctype.startswith("application/jsonl") or ctype.startswith("application/x-ndjson")
    assert response.content == expected
