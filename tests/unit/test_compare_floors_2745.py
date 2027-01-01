"""Hermetic pin: LiteLLM 1.115.1 / 1.108.35 history, Ollama 0.40.26, vLLM 0.36.0 (#2745, #2819)."""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
COMPARE = ROOT / "docs/developer/resources/compare-litellm.md"
COMPARE_SHORT = ROOT / "docs/developer/resources/compare.md"
COMPARE_OLLAMA = ROOT / "docs/developer/resources/compare-ollama.md"
SETUP_OLLAMA = ROOT / "docs/setup/ollama.md"
VLLM = ROOT / "docs/developer/guides/configuration/vllm-local-tier.md"
LLAMACPP = ROOT / "docs/developer/guides/configuration/llamacpp-local-tier.md"


def _markdown_section(text: str, heading_prefix: str) -> str:
    start = text.find(heading_prefix)
    assert start >= 0, heading_prefix
    rest = text[start + len(heading_prefix) :]
    nxt = rest.find("\n## ")
    return text[start:] if nxt < 0 else text[start : start + len(heading_prefix) + nxt]


def test_compare_litellm_keeps_1151_as_history() -> None:
    text = COMPARE.read_text(encoding="utf-8")
    section = _markdown_section(text, "## LiteLLM 1.115.1")
    lower = section.lower()
    assert "1.115.1" in section
    assert "releases/tag/v1.115.1" in text
    assert "2026-12-25" in section
    assert "history" in lower
    assert "1.116.0" in section
    assert "stable comparison floor" in lower
    assert "thinking block" in lower or "invalid signature" in lower
    assert "/ui" in section and "404" in section
    assert "pgbouncer" in lower and ("empty" in lower or "password" in lower)
    assert "scim" in lower or "username" in lower or "userName" in section
    assert "1.116" in section
    assert "prerelease" in lower or "pre-release" in lower or "hold" in lower
    older = _markdown_section(text, "## LiteLLM 1.115.0")
    assert "history" in older.lower()
    assert "1.115.1" in older


def test_compare_litellm_keeps_lts_10835_as_history() -> None:
    text = COMPARE.read_text(encoding="utf-8")
    section = _markdown_section(text, "## LiteLLM 1.108")
    lower = section.lower()
    assert "1.108.35" in section
    assert "releases/tag/v1.108.35" in text
    assert "2026-12-23" in section
    assert "live" in lower and ("lts patch" in lower or "lts" in lower)
    assert "1.108.34" in section
    assert "/v1/messages" in section and "claude code" in lower
    assert "400" in section
    assert "pass-through" in lower or "passthrough" in lower or "pass through" in lower
    assert "spend" in lower
    assert "pgbouncer" in lower and ("empty" in lower or "password" in lower)
    short = COMPARE_SHORT.read_text(encoding="utf-8")
    assert "1.108.35" in short
    assert "1.115.1" in short
    assert "1.108.34" in short
    assert "1.115.0" in short


def test_compare_and_setup_promote_ollama_04026() -> None:
    short = COMPARE_SHORT.read_text(encoding="utf-8")
    assert "0.40.26" in short
    assert "0.40.25" in short
    for path in (COMPARE_OLLAMA, SETUP_OLLAMA):
        text = path.read_text(encoding="utf-8")
        lower = text.lower()
        assert "0.40.26" in text, f"{path.name} missing 0.40.26 floor"
        assert "releases/tag/v0.40.26" in text, f"{path.name} missing v0.40.26 release link"
        assert "0.40.25" in text, f"{path.name} dropped 0.40.25 history"
        assert "muse glimmer" in lower, f"{path.name} missing Muse Glimmer tool-calling note"
        assert "prompt cache" in lower, f"{path.name} missing MLX prompt-cache note"
        assert "/v1/chat/completions" in text, f"{path.name} missing empty-args tool-call note"
        assert "ollama agent" not in lower, f"{path.name} claimed the unshipped agent runtime"
        assert "agent runtime" not in lower, f"{path.name} claimed the unshipped agent runtime"


def test_vllm_guide_promotes_0360_ga_floor() -> None:
    text = VLLM.read_text(encoding="utf-8")
    lower = text.lower()
    assert "0.36.0" in text
    assert "releases/tag/v0.36.0" in text
    assert "/v1/messages" in text
    assert "tool_addition" in text
    assert "/v1/responses/render" in text or "responses/render" in lower
    assert "tool search" in lower
    assert "cp311-abi3" in text or "abi3" in lower
    assert "0.35.0" in text
    assert "releases/tag/v0.35.0" in text
    assert "≥0.32.0" in text or ">=0.32.0" in text
    assert "do not promote it as the floor" not in lower
    assert "hold **v0.36.0rc1**" not in text


def test_compare_short_keeps_llamacpp_v130() -> None:
    short = COMPARE_SHORT.read_text(encoding="utf-8")
    setup = SETUP_OLLAMA.read_text(encoding="utf-8")
    guide = LLAMACPP.read_text(encoding="utf-8")
    assert "v1.3.0" in short
    assert "v1.3.0" in setup
    assert "v1.3.0" in guide
