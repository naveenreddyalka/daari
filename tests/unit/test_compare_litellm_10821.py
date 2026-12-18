"""Hermetic pin: LiteLLM LTS 1.108.21 and GA patch 1.111.1 (#2565)."""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
COMPARE = ROOT / "docs/developer/resources/compare-litellm.md"
COMPARE_SHORT = ROOT / "docs/developer/resources/compare.md"


def _markdown_section(text: str, heading_prefix: str) -> str:
    start = text.find(heading_prefix)
    assert start >= 0, heading_prefix
    rest = text[start + len(heading_prefix) :]
    nxt = rest.find("\n## ")
    return text[start:] if nxt < 0 else text[start : start + len(heading_prefix) + nxt]


def test_compare_litellm_promotes_lts_floor_to_10821() -> None:
    text = COMPARE.read_text(encoding="utf-8")
    section = _markdown_section(text, "## LiteLLM 1.108")
    lower = section.lower()
    assert "1.108.21" in section
    assert "releases/tag/v1.108.21" in text
    assert "2026-11-28" in section
    assert "live" in lower and ("lts patch" in lower or "lts" in lower)
    # Live floor is 1.108.21; 1.108.20 / 1.108.17 stay history.
    assert "1.108.20" in section
    assert "1.108.17" in section
    assert "history" in lower
    # Pre-auth / zero-cost spend-row silence highlight.
    assert "spend" in lower
    assert (
        "pre-auth" in lower
        or "preauth" in lower
        or "pre-authentication" in lower
        or "zero-cost" in lower
        or "$0" in section
    )
    # daari already skips pre-auth usage/spend rows.
    assert "test_preauth_spend_skip" in section or "preauth_spend" in section
    assert "does **not** write" in lower or "no `$0`" in section or "skip" in lower


def test_compare_notes_1111_patch_and_keeps_ga_floor() -> None:
    text = COMPARE.read_text(encoding="utf-8")
    section = _markdown_section(text, "## LiteLLM 1.111")
    lower = section.lower()
    assert "1.111.0" in section
    assert "stable comparison floor" in lower
    assert "1.111.1" in section
    assert "releases/tag/v1.111.1" in text
    assert "2026-11-29" in section
    assert "1.108.21" in section
    assert "1.112" in section and "1.113" in section
    assert "pre-release" in lower or "prerelease" in lower or "hold" in lower


def test_compare_short_promotes_lts_10821() -> None:
    short = COMPARE_SHORT.read_text(encoding="utf-8")
    assert "1.108.21" in short
    assert "1.111.0" in short
    assert "1.111.1" in short or "LTS **1.108.21**" in short
