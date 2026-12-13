"""Seed-TTS 3.0 catalog rates, Han×2 billing, and speech discovery (#2543)."""

from __future__ import annotations

from pathlib import Path

import pytest

from daari.config.settings import Settings, _DEFAULT_MODEL_PRICES
from daari.gateway.speech import price_speech
from daari.pricing import matching_model_key
from daari.router.capabilities import known_model_capabilities, openai_model_cards

COMPARE = Path("docs/developer/resources/compare-openrouter.md")
BUDGETS = Path("docs/developer/guides/configuration/budgets-frontier.md")

SEED_TTS = "bytedance-seed/seed-tts-3-0"
SEED_TTS_ALIAS = "seed-tts-3-0"


def _silent_wav() -> bytes:
    # Minimal valid WAV header + 1s of silence @ 24 kHz mono 16-bit.
    import struct

    sample_rate = 24_000
    n_frames = sample_rate
    data_size = n_frames * 2
    header = struct.pack(
        "<4sI4s4sIHHIIHH4sI",
        b"RIFF",
        36 + data_size,
        b"WAVE",
        b"fmt ",
        16,
        1,
        1,
        sample_rate,
        sample_rate * 2,
        2,
        16,
        b"data",
        data_size,
    )
    return header + (b"\x00" * data_size)


def test_catalog_ships_seed_tts_per_character_rates():
    raw = _DEFAULT_MODEL_PRICES[SEED_TTS]
    assert raw["billing_unit"] == "per_character"
    assert raw["input_per_1m"] == pytest.approx(20.0)
    assert raw["output_per_1m"] == pytest.approx(0.0)
    assert raw["han_character_weight"] == pytest.approx(2.0)

    settings = Settings()
    entry = settings.pricing.models[SEED_TTS]
    assert entry.billing_unit == "per_character"
    assert entry.input_per_1m == pytest.approx(20.0)
    assert entry.han_character_weight == pytest.approx(2.0)


def test_seed_tts_alias_resolves_to_catalog_key():
    settings = Settings()
    table = settings.pricing.models
    assert matching_model_key(SEED_TTS, table) == SEED_TTS
    assert matching_model_key(f"openrouter/{SEED_TTS}", table) == SEED_TTS
    assert SEED_TTS_ALIAS in table
    alias = table[SEED_TTS_ALIAS]
    assert (alias.alias_of or alias.pricing_provider) == SEED_TTS


def test_price_speech_bills_ascii_characters_at_20_per_million():
    settings = Settings()
    text = "a" * 1000
    charge = price_speech(
        SEED_TTS,
        text,
        audio=_silent_wav(),
        response_format="wav",
        pricing=settings.pricing,
        frontier=True,
    )
    assert charge.cost_usd == pytest.approx(1000 / 1e6 * 20.0)
    assert charge.input_tokens == 1000


def test_price_speech_counts_han_characters_as_two():
    """Hermetic pin: two Han chars → four billable units at $20/M (#2543)."""
    settings = Settings()
    text = "你好"  # two Han characters
    charge = price_speech(
        SEED_TTS,
        text,
        audio=_silent_wav(),
        response_format="wav",
        pricing=settings.pricing,
        frontier=True,
    )
    assert charge.input_tokens == 4
    assert charge.cost_usd == pytest.approx(4 / 1e6 * 20.0)


def test_price_speech_mixed_ascii_and_han():
    settings = Settings()
    # "Hi" (2) + "世" (2) + "!" (1) = 5 billable
    text = "Hi世!"
    charge = price_speech(
        SEED_TTS_ALIAS,
        text,
        audio=_silent_wav(),
        response_format="wav",
        pricing=settings.pricing,
        frontier=True,
    )
    assert charge.input_tokens == 5
    assert charge.cost_usd == pytest.approx(5 / 1e6 * 20.0)


def test_price_speech_does_not_use_audio_byte_token_math_for_seed():
    settings = Settings()
    text = "hello"
    charge = price_speech(
        SEED_TTS,
        text,
        audio=_silent_wav(),
        response_format="wav",
        pricing=settings.pricing,
        frontier=True,
    )
    # Character path: 5 chars × $20/M — not len(audio)//4 style token fantasy.
    assert charge.cost_usd == pytest.approx(5 / 1e6 * 20.0)
    assert charge.input_tokens == 5


@pytest.mark.parametrize("model", (SEED_TTS, SEED_TTS_ALIAS))
def test_seed_tts_capabilities_mark_speech_streaming(model: str):
    caps = known_model_capabilities(model)
    assert "audio" in caps
    assert "speech" in caps
    assert "streaming_tts" in caps


@pytest.mark.parametrize("model", (SEED_TTS, SEED_TTS_ALIAS))
def test_seed_tts_model_cards_advertise_formats_and_voices(model: str):
    settings = Settings()
    cards = {c["id"]: c for c in openai_model_cards(settings)}
    card = cards[model]
    assert "audio" in card["capabilities"]
    assert "speech" in card["capabilities"]
    assert card["modalities"]["input"] == ["text"]
    assert card["modalities"]["output"] == ["audio"]
    assert card.get("streaming") is True
    formats = {f.lower() for f in card["response_formats"]}
    assert formats >= {"mp3", "pcm", "wav"}
    voices = card["voices"]
    assert int(voices["count"]) >= 502


def test_compare_openrouter_notes_seed_tts_day_one_rates():
    text = COMPARE.read_text(encoding="utf-8")
    assert "seed-tts-3-0" in text.lower() or "Seed-TTS" in text
    assert "20" in text
    assert "Han" in text or "han" in text.lower()
    budgets = BUDGETS.read_text(encoding="utf-8")
    assert "seed-tts" in budgets.lower() or "Seed-TTS" in budgets
