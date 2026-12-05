"""Image modality doors honor OpenRouter provider.zdr / data_collection (#2429)."""

from __future__ import annotations

import json

import httpx
import pytest
from httpx import ASGITransport, AsyncClient

from daari.config.settings import FrontierProviderConfig
from daari.gateway.provider_prefs import (
    ProviderPreferences,
    as_openrouter_payload,
    apply_modality_provider,
    parse_provider,
)
from daari.router.router import AppContext
from daari.server.app import create_app


def _patch_upstream(monkeypatch, handler):
    from daari.gateway import images

    images._http = None
    real = httpx.AsyncClient

    class Patched(real):
        def __init__(self, *args, **kwargs):
            if kwargs.get("transport") is None:
                kwargs["transport"] = httpx.MockTransport(handler)
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", Patched)
    monkeypatch.setattr("daari.gateway.images.httpx.AsyncClient", Patched)


def _app(settings):
    app = create_app(settings)
    app.state.ctx = AppContext.from_settings(settings)
    return app


_IMAGE_OK = {
    "created": 1_700_000_000,
    "data": [{"url": "https://cdn.example/generated.png"}],
}

_PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 24

_EDIT_OK = {
    "created": 1_700_000_000,
    "data": [{"url": "https://cdn.example/edited.png"}],
}


def _enable_openrouter(settings, *, zdr: bool = True):
    settings.frontier.enabled = True
    settings.frontier.providers = [
        FrontierProviderConfig(
            id="openrouter",
            base_url="https://openrouter.ai/api/v1",
            model="openai/dall-e-3",
            keys=["sk-or-test"],
            zdr=zdr,
        )
    ]


def _enable_openai(settings):
    settings.frontier.enabled = True
    settings.frontier.providers = [
        FrontierProviderConfig(
            id="openai",
            base_url="https://api.openai.com/v1",
            model="dall-e-3",
            keys=["sk-test"],
            zdr=False,
        )
    ]


def test_apply_modality_provider_reuses_helpers():
    prefs = parse_provider({"zdr": True, "data_collection": "deny"})
    assert prefs is not None
    applied, dropped = apply_modality_provider(
        prefs, base_url="https://openrouter.ai/api/v1"
    )
    assert applied == as_openrouter_payload(prefs)
    assert dropped == []

    applied2, dropped2 = apply_modality_provider(
        prefs, base_url="https://api.openai.com/v1"
    )
    assert applied2 is None
    assert "provider" in dropped2


@pytest.mark.asyncio
async def test_images_generations_forwards_provider_on_openrouter(settings, monkeypatch):
    seen: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content.decode()))
        return httpx.Response(200, json=_IMAGE_OK)

    _patch_upstream(monkeypatch, handler)
    _enable_openrouter(settings)
    app = _app(settings)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/v1/images/generations",
            json={
                "prompt": "a red cube",
                "model": "openai/dall-e-3",
                "provider": {"zdr": True, "data_collection": "deny"},
            },
        )

    assert response.status_code == 200, response.text
    assert len(seen) == 1
    assert seen[0]["provider"] == {"zdr": True, "data_collection": "deny"}
    assert "x-daari-dropped-params" not in {
        k.lower(): v for k, v in response.headers.items()
    } or "provider" not in (response.headers.get("x-daari-dropped-params") or "")


@pytest.mark.asyncio
async def test_images_generations_strips_provider_on_non_marketplace(
    settings, monkeypatch
):
    seen: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content.decode()))
        return httpx.Response(200, json=_IMAGE_OK)

    _patch_upstream(monkeypatch, handler)
    _enable_openai(settings)
    app = _app(settings)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/v1/images/generations",
            json={
                "prompt": "a red cube",
                "model": "dall-e-3",
                "provider": {"zdr": True, "data_collection": "deny"},
            },
        )

    assert response.status_code == 200, response.text
    assert len(seen) == 1
    assert "provider" not in seen[0]
    dropped = response.headers.get("x-daari-dropped-params") or ""
    assert "provider" in dropped


@pytest.mark.asyncio
async def test_images_generations_invalid_provider_400(settings, monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("must not call upstream")

    _patch_upstream(monkeypatch, handler)
    _enable_openrouter(settings)
    app = _app(settings)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/v1/images/generations",
            json={
                "prompt": "a red cube",
                "provider": {"data_collection": "sometimes", "zdr": True},
            },
        )

    assert response.status_code == 400
    assert response.json()["error"]["type"] == "invalid_request_error"


@pytest.mark.asyncio
async def test_images_generations_zdr_fails_closed_without_slot(settings, monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("must not call upstream")

    _patch_upstream(monkeypatch, handler)
    _enable_openrouter(settings, zdr=False)
    app = _app(settings)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/v1/images/generations",
            json={
                "prompt": "a red cube",
                "provider": {"zdr": True},
            },
        )

    assert response.status_code == 400
    detail = response.json()["error"]
    assert "zdr" in str(detail).lower()


@pytest.mark.asyncio
async def test_images_edits_forwards_provider_on_openrouter(settings, monkeypatch):
    seen_forms: list[dict[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        form = dict(httpx.QueryParams(request.content.decode(errors="ignore")))
        # Multipart: parse provider field from raw body if present
        body = request.content
        if b'name="provider"' in body:
            # extract JSON after the provider field header
            marker = b'name="provider"'
            idx = body.find(marker)
            chunk = body[idx:]
            # skip headers until blank line
            sep = chunk.find(b"\r\n\r\n")
            end = chunk.find(b"\r\n--", sep)
            raw = chunk[sep + 4 : end].decode()
            seen_forms.append({"provider": raw})
        else:
            seen_forms.append({})
        return httpx.Response(200, json=_EDIT_OK)

    _patch_upstream(monkeypatch, handler)
    _enable_openrouter(settings)
    app = _app(settings)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/v1/images/edits",
            data={
                "prompt": "make it blue",
                "provider": json.dumps({"zdr": True, "data_collection": "deny"}),
            },
            files={"image": ("src.png", _PNG, "image/png")},
        )

    assert response.status_code == 200, response.text
    assert seen_forms
    prefs = json.loads(seen_forms[0]["provider"])
    assert prefs == {"zdr": True, "data_collection": "deny"}


def test_provider_preferences_model_reusable():
    """Chat helpers stay the source of truth — no forked prefs model."""
    prefs = ProviderPreferences(zdr=True, data_collection="deny")
    assert as_openrouter_payload(prefs) == {"zdr": True, "data_collection": "deny"}
