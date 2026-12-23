"""Hermetic pin: LiteLLM 1.115.0 GA / 1.108.34 LTS and engine floors (#2727)."""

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


def test_compare_litellm_promotes_11500_stable_floor() -> None:
    text = COMPARE.read_text(encoding="utf-8")
    section = _markdown_section(text, "## LiteLLM 1.115")
    lower = section.lower()
    assert "1.115.0" in section
    assert "releases/tag/v1.115.0" in text
    assert "2026-12-22" in section
    assert "ga" in lower or "stable" in lower
    assert "stable comparison floor" in lower
    assert "gateway chat" in lower
    assert "mcp" in lower and "artifact" in lower
    assert "allowed ip" in lower or "allowed_ips" in lower
    assert "2144" in section
    assert "jwt" in lower or "identity-aware" in lower
    assert "user_url_allowed_hosts" in section
    assert "redirect" in lower
    assert "1.116" in section
    assert "prerelease" in lower or "pre-release" in lower or "hold" in lower
    older = _markdown_section(text, "## LiteLLM 1.111")
    assert "history" in older.lower()
    assert "stable comparison floor" in older.lower()
    assert "1.115.0" in older


def test_compare_litellm_promotes_lts_floor_to_10834() -> None:
    text = COMPARE.read_text(encoding="utf-8")
    section = _markdown_section(text, "## LiteLLM 1.108")
    lower = section.lower()
    assert "1.108.34" in section
    assert "releases/tag/v1.108.34" in text
    assert "2026-12-23" in section
    assert "live" in lower and ("lts patch" in lower or "lts" in lower)
    assert "exact email" in lower or "exact-email" in lower
    assert "/v1/messages" in section and "guardrail" in lower
    assert "1.108.21" in section
    assert "history" in lower
    short = COMPARE_SHORT.read_text(encoding="utf-8")
    assert "1.108.34" in short
    assert "1.115.0" in short
    assert "1.108.21" in short
    assert "1.111.0" in short


def test_compare_and_setup_promote_ollama_04025() -> None:
    short = COMPARE_SHORT.read_text(encoding="utf-8")
    assert "0.40.25" in short
    for path in (COMPARE_OLLAMA, SETUP_OLLAMA):
        text = path.read_text(encoding="utf-8")
        assert "0.40.25" in text, f"{path.name} missing 0.40.25 floor"
        assert "releases/tag/v0.40.25" in text, f"{path.name} missing v0.40.25 release link"
        assert "0.40.19" in text, f"{path.name} dropped 0.40.19 history"


def test_vllm_guide_pins_0350_ga_and_holds_036_rc() -> None:
    text = VLLM.read_text(encoding="utf-8")
    lower = text.lower()
    assert "0.35.0" in text
    assert "releases/tag/v0.35.0" in text
    assert "health_generate" in lower
    assert "0.36.0rc1" in text or "v0.36.0rc1" in text
    assert "prerelease" in lower or "pre-release" in lower or "hold" in lower
    assert "0.34.0" in text


def test_llamacpp_and_setup_pin_v120() -> None:
    guide = LLAMACPP.read_text(encoding="utf-8")
    setup = SETUP_OLLAMA.read_text(encoding="utf-8")
    short = COMPARE_SHORT.read_text(encoding="utf-8")
    assert "v1.2.0" in guide
    assert "releases/tag/v1.2.0" in guide
    assert "v1.0.0" in guide
    assert "v1.2.0" in setup
    assert "v1.2.0" in short
    lower = guide.lower()
    assert "anthropic" in lower and ("named tool" in lower or "named-tool" in lower)
    assert "prompt-cache" in lower or "prompt cache" in lower
    assert "/v1/responses" in guide and "incomplete" in lower
    assert "nemotron" in lower and "systemone" in lower
