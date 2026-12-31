"""`supported_endpoints` on `/v1/models` cards (#2818)."""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient

from daari.config.settings import Settings
from daari.router.capabilities import (
    anthropic_model_cards,
    openai_model_cards,
    supported_endpoints_for,
)
from daari.router.router import AppContext
from daari.server.app import create_app

CHAT = ["/v1/chat/completions", "/v1/messages", "/v1/responses"]


def _settings(**overrides) -> Settings:
    data = {
        "models": {"l3": "llama3.2:3b", "l4": "bge-reranker-v2-m3", "l5": "llama3.1:70b"},
        "cache": {"l1": {"embedding_model": "nomic-embed-text"}},
        "asr": {"base_url": "http://127.0.0.1:8080/v1", "model": "my-local-asr"},
        "tts": {"base_url": "http://127.0.0.1:8880/v1", "model": "kokoro"},
        "frontier": {
            "enabled": True,
            "providers": [
                {"id": "chat", "model": "gpt-6-astra"},
                {"id": "judge", "model": "gpt-6-luna"},
                {"id": "judge2", "model": "gpt-6-luna-decisions"},
                {"id": "extract", "model": "cloudflare/clairic"},
                {"id": "image", "model": "gpt-image-2"},
            ],
        },
    }
    data.update(overrides)
    return Settings.model_validate(data)


def _cards(settings=None) -> dict[str, dict]:
    return {card["id"]: card for card in openai_model_cards(settings or _settings())}


@pytest.mark.parametrize(
    ("model", "expected"),
    [
        ("llama3.2:3b", CHAT),
        ("gpt-6-astra", CHAT),
        ("daari:floor", CHAT),
        ("llama3.2:3b:floor", CHAT),
        ("nomic-embed-text", ["/v1/embeddings"]),
        ("kokoro", ["/v1/audio/speech"]),
        ("seed-tts-3-0", ["/v1/audio/speech"]),
        ("my-local-asr", ["/v1/audio/transcriptions"]),
        ("bge-reranker-v2-m3", ["/v1/rerank"]),
        ("nimble", ["/v1/decisions", "/v1/extractions"]),
        ("clef-2", ["/v1/decisions", "/v1/extractions"]),
        ("gpt-6-luna", [*CHAT, "/v1/decisions"]),
        ("gpt-6-luna-decisions", ["/v1/decisions"]),
        ("cloudflare/clairic", ["/v1/extractions"]),
    ],
)
def test_each_model_class_lists_its_endpoints(model, expected):
    assert _cards()[model]["supported_endpoints"] == expected


def test_virtual_daari_serves_chat_and_embeddings():
    assert _cards()["daari"]["supported_endpoints"] == [*CHAT, "/v1/embeddings"]


def test_healthcare_variant_stays_a_chat_model():
    assert _cards()["gpt-6-luna-healthcare"]["supported_endpoints"] == CHAT


def test_configured_chat_tier_without_tags_still_lists_chat():
    settings = _settings(
        models={"l3": "custom-chat", "l4": "other", "capabilities": {"other": ["tools"]}}
    )
    card = _cards(settings)["custom-chat"]
    assert card["capabilities"] == []
    assert card["supported_endpoints"] == CHAT


@pytest.mark.parametrize("model", ["gpt-live-1", "gpt-image-2"])
def test_unserved_or_unrecognized_classes_omit_the_field(model):
    assert "supported_endpoints" not in _cards()[model]


def test_unknown_capabilities_yield_nothing():
    settings = _settings()
    assert supported_endpoints_for("mystery", [], settings) == []
    assert supported_endpoints_for("mystery", ["zdr"], settings) == []
    assert supported_endpoints_for("mystery", ["decision"], settings) == []


def test_disabled_local_decisions_are_not_advertised():
    settings = _settings(systemone={"enabled": False})
    assert supported_endpoints_for("nimble", ["decision"], settings) == []


def test_retired_model_omits_the_field(monkeypatch):
    import daari.router.capabilities as caps

    real = caps.openai_lifecycle_fields

    def fake(model_id, settings=None):
        if model_id == "gpt-6-astra":
            return {"lifecycle": "retired"}
        return real(model_id, settings)

    monkeypatch.setattr(caps, "openai_lifecycle_fields", fake)
    assert "supported_endpoints" not in _cards()["gpt-6-astra"]


def test_anthropic_cards_carry_the_same_field():
    settings = _settings()
    openai_cards = _cards(settings)
    for card in anthropic_model_cards(settings):
        assert card.get("supported_endpoints") == openai_cards[card["id"]].get(
            "supported_endpoints"
        )


@pytest.mark.asyncio
async def test_models_routes_expose_supported_endpoints(settings):
    app = create_app(settings)
    app.state.ctx = AppContext.from_settings(settings)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        listed = (await client.get("/v1/models")).json()["data"]
        one = (await client.get(f"/v1/models/{settings.models.l3}")).json()
        stub = (await client.get("/v1/models/never-heard-of-it")).json()
    by_id = {card["id"]: card for card in listed}
    assert by_id[settings.models.l3]["supported_endpoints"] == CHAT
    assert one["supported_endpoints"] == CHAT
    assert "supported_endpoints" not in stub
