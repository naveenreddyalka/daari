"""Console surfaces GET /v1/audio/voices (#1953)."""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
APP_JS = ROOT / "packages/web-ui/app.js"
INDEX = ROOT / "packages/web-ui/index.html"
TTS_GUIDE = ROOT / "docs/developer/guides/backends/tts.md"
WEB_UI_README = ROOT / "packages/web-ui/README.md"


def test_web_ui_app_fetches_audio_voices() -> None:
    text = APP_JS.read_text(encoding="utf-8")
    assert "/v1/audio/voices" in text
    assert "data" in text
    assert "owned_by" in text or ".id" in text


def test_web_ui_index_has_voices_panel() -> None:
    html = INDEX.read_text(encoding="utf-8")
    assert 'id="audio-voices-table"' in html
    assert "/v1/audio/voices" in html


def test_tts_or_web_ui_docs_mention_console_voices() -> None:
    tts = TTS_GUIDE.read_text(encoding="utf-8")
    readme = WEB_UI_README.read_text(encoding="utf-8")
    combined = tts + "\n" + readme
    assert "/v1/audio/voices" in combined
    assert "web-ui" in combined.lower() or "console" in combined.lower() or "dashboard" in combined.lower()
    assert "GET /v1/audio/voices" in tts or "GET /v1/audio/voices" in readme
    # Issue #1953: operators can see accepted voices without curling.
    assert (
        "web-ui" in tts.lower()
        or "console" in tts.lower()
        or "dashboard" in tts.lower()
        or "/v1/audio/voices" in readme
    )
