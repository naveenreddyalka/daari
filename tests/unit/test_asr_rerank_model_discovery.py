"""Model discovery for transcriptions and rerank (#2780)."""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient

from daari.auth.virtual_keys import VirtualKeyStore
from daari.config.settings import Settings
from daari.router.capabilities import (
    anthropic_models_payload,
    modality_models_payload,
    openai_models_payload,
)
from daari.router.router import AppContext
from daari.server.app import create_app

ASR = "/v1/audio/transcriptions/models"
RERANK = "/v1/rerank/models"


def _settings(**overrides) -> Settings:
    data = {
        "models": {"l3": "whisper-large-v3", "l4": "bge-reranker-v2-m3", "l5": "llama3.1:70b"},
        "asr": {"base_url": "http://127.0.0.1:8080/v1", "model": "my-local-asr"},
        "frontier": {
            "enabled": True,
            "providers": [
                {"id": "openai", "model": "gpt-4o-transcribe"},
                {"id": "cohere", "model": "rerank-v3.5", "base_url": "https://api.cohere.com/v2"},
                {"id": "chat", "model": "gpt-6-astra"},
                {"id": "mystery", "model": "mystery-1"},
            ],
        },
    }
    data.update(overrides)
    return Settings.model_validate(data)


def _app(settings):
    app = create_app(settings)
    app.state.ctx = AppContext.from_settings(settings)
    return app


async def _get(app, path, **kwargs):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        return await client.get(path, **kwargs)


def _ids(payload) -> set[str]:
    return {card["id"] for card in payload["data"]}


@pytest.mark.asyncio
async def test_transcription_models_lists_local_and_frontier():
    response = await _get(_app(_settings()), ASR)
    assert response.status_code == 200
    body = response.json()
    assert body["object"] == "list"
    cards = {card["id"]: card for card in body["data"]}
    assert set(cards) == {"my-local-asr", "whisper-large-v3", "gpt-4o-transcribe"}
    assert cards["my-local-asr"]["via"] == "local"
    assert cards["whisper-large-v3"]["via"] == "local"
    assert cards["gpt-4o-transcribe"]["via"] == "frontier"
    assert cards["gpt-4o-transcribe"]["owned_by"] == "openai"
    for card in cards.values():
        assert card["object"] == "model"
        assert card["modality"] == "transcriptions"
        assert card["modalities"] == {"input": ["audio"], "output": ["text"]}
        assert "transcriptions" in card["capabilities"]
        assert "file" in card["accepted_parameters"]


@pytest.mark.asyncio
async def test_rerank_models_lists_local_and_frontier():
    response = await _get(_app(_settings()), RERANK)
    assert response.status_code == 200
    cards = {card["id"]: card for card in response.json()["data"]}
    assert set(cards) == {"bge-reranker-v2-m3", "rerank-v3.5"}
    assert cards["bge-reranker-v2-m3"]["via"] == "local"
    assert cards["rerank-v3.5"]["via"] == "frontier"
    for card in cards.values():
        assert card["modality"] == "rerank"
        assert card["modalities"] == {"input": ["text"], "output": ["scores"]}
        assert "rerank" in card["capabilities"]
        assert {"query", "documents"} <= set(card["accepted_parameters"])


@pytest.mark.parametrize("modality", ["transcriptions", "rerank"])
def test_default_settings_list_nothing(modality):
    assert modality_models_payload(Settings(), modality)["data"] == []


def test_disabled_frontier_is_not_listed():
    settings = _settings()
    settings.frontier.enabled = False
    assert _ids(modality_models_payload(settings, "transcriptions")) == {
        "my-local-asr",
        "whisper-large-v3",
    }
    assert _ids(modality_models_payload(settings, "rerank")) == {"bge-reranker-v2-m3"}


def test_frontier_asr_fallback_model_is_listed():
    settings = Settings.model_validate(
        {
            "asr": {"frontier_fallback": True, "model": "custom-asr"},
            "frontier": {"enabled": True, "provider": "openai"},
        }
    )
    (card,) = modality_models_payload(settings, "transcriptions")["data"]
    assert card["id"] == "custom-asr"
    assert card["via"] == "frontier"
    assert card["owned_by"] == "openai"


def test_declared_capabilities_are_listed():
    settings = Settings.model_validate(
        {
            "models": {
                "capabilities": {
                    "llama3.2:3b": ["tools", "transcriptions"],
                    "house-ranker": ["rerank"],
                    "mystery-1": ["rerank"],
                }
            },
            "frontier": {"enabled": True, "providers": [{"id": "x", "model": "mystery-1"}]},
        }
    )
    assert _ids(modality_models_payload(settings, "transcriptions")) == {"llama3.2:3b"}
    cards = {card["id"]: card for card in modality_models_payload(settings, "rerank")["data"]}
    assert set(cards) == {"house-ranker", "mystery-1"}
    assert cards["mystery-1"]["via"] == "frontier"
    assert cards["house-ranker"]["via"] == "frontier"


def test_models_catalog_mirrors_capabilities():
    settings = _settings()
    openai = {card["id"]: card for card in openai_models_payload(settings)["data"]}
    anthropic = {card["id"]: card for card in anthropic_models_payload(settings)["data"]}
    for modality in ("transcriptions", "rerank"):
        listed = _ids(modality_models_payload(settings, modality))
        for model_id in listed:
            assert modality in openai[model_id]["capabilities"]
            mirror = anthropic[model_id]["capabilities"][modality]
            assert mirror["supported"] is True
            assert mirror["modalities"] == openai[model_id]["modalities"]
        assert modality not in openai["gpt-6-astra"]["capabilities"]
        assert modality not in anthropic["gpt-6-astra"]["capabilities"]
        assert modality not in openai["daari"]["capabilities"]
        assert modality not in anthropic["daari"]["capabilities"]


@pytest.mark.parametrize("path", [ASR, RERANK])
@pytest.mark.asyncio
async def test_discovery_requires_auth(path):
    app = _app(_settings(server={"api_key": "master"}))
    assert (await _get(app, path)).status_code == 401
    ok = await _get(app, path, headers={"Authorization": "Bearer master"})
    assert ok.status_code == 200


@pytest.mark.parametrize(
    ("path", "allowed"),
    [(ASR, "whisper-large-v3"), (RERANK, "rerank-v3.5")],
)
@pytest.mark.asyncio
async def test_discovery_honors_key_and_team_allowlists(tmp_path, path, allowed):
    settings = _settings(server={"api_key": "master"})
    settings.server.virtual_keys.path = str(tmp_path / "vk.sqlite3")
    store = VirtualKeyStore(settings.virtual_keys_path)
    keyed = store.create("keyed", allowed_models=[allowed])
    store.create_team("team", allowed_models=[allowed])
    member = store.create("member", team="team")
    app = _app(settings)
    app.state.virtual_key_store = store
    app.state.ctx.virtual_key_store = store

    master = await _get(app, path, headers={"Authorization": "Bearer master"})
    assert len(master.json()["data"]) > 1
    for created in (keyed, member):
        scoped = await _get(app, path, headers={"Authorization": f"Bearer {created.plaintext}"})
        assert scoped.status_code == 200
        assert _ids(scoped.json()) == {allowed}


def test_discovery_hides_retired_models():
    settings = _settings()
    settings.models.lifecycle["rerank-v3.5"] = {"lifecycle": "retired"}
    assert "rerank-v3.5" not in _ids(modality_models_payload(settings, "rerank"))
    retired = modality_models_payload(settings, "rerank", lifecycle="retired")
    assert _ids(retired) == {"rerank-v3.5"}
