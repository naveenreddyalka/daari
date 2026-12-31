"""Hermetic pin: LiteLLM 1.116.0 / 1.108.36 and setup vLLM 0.36.0 (#2819)."""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
COMPARE = ROOT / "docs/developer/resources/compare-litellm.md"
COMPARE_SHORT = ROOT / "docs/developer/resources/compare.md"
SETUP_OLLAMA = ROOT / "docs/setup/ollama.md"


def _markdown_section(text: str, heading_prefix: str) -> str:
    start = text.find(heading_prefix)
    assert start >= 0, heading_prefix
    rest = text[start + len(heading_prefix) :]
    nxt = rest.find("\n## ")
    return text[start:] if nxt < 0 else text[start : start + len(heading_prefix) + nxt]


def test_compare_litellm_promotes_1116_stable_floor() -> None:
    text = COMPARE.read_text(encoding="utf-8")
    section = _markdown_section(text, "## LiteLLM 1.116.0 GA (stable comparison floor)")
    lower = section.lower()
    assert "releases/tag/v1.116.0" in section
    assert "2026-12-29" in section
    assert "stable comparison floor" in lower
    assert "1.115.1" in section and "history" in lower
    assert "supported_endpoints" in section and "/v1/models" in section
    assert "/v1/systemone" in section and "/v1/decisions" in section
    assert "guardrail" in lower
    assert "/key/regenerate" in section and "grace" in lower
    assert "refusal" in lower
    assert "ollama" in lower and "error" in lower
    assert "LITELLM_SALT_KEY" in section
    assert "spend" in lower and "queue" in lower
    for issue in ("2144", "377", "1476"):
        assert f"issues/{issue})" in section
    assert "allowed_ips" in section
    assert "is now **1.115.1**" not in text
    assert "Stay on LiteLLM **1.116.0** GA or **1.108.36** LTS" in text


def test_compare_litellm_holds_1117_rc_only() -> None:
    text = COMPARE.read_text(encoding="utf-8")
    section = _markdown_section(text, "## LiteLLM 1.116.0")
    assert "1.117.0-rc.1" in section
    assert "prerelease hold" in section.lower()
    assert "## LiteLLM 1.117" not in text
    assert "releases/tag/v1.117" not in text
    assert "1.116.0-rc.1** stays" not in text
    assert "1.116.0-rc.1** is a" not in text


def test_compare_litellm_promotes_lts_floor_to_10836() -> None:
    text = COMPARE.read_text(encoding="utf-8")
    section = _markdown_section(text, "## LiteLLM 1.108")
    lower = section.lower()
    assert "**live LTS patch** is now\n**[v1.108.36]" in section
    assert "releases/tag/v1.108.36" in section
    assert "2026-12-30" in section
    assert "**1.108.36 LTS highlights:**" in section
    assert "**1.108.35 LTS highlights (history):**" in section
    assert "lite login" in lower and "pgbouncer" in lower
    assert "Keep **1.108.36** for" in section
    assert "releases/tag/v1.108.35" in section
    short = COMPARE_SHORT.read_text(encoding="utf-8")
    assert "stable floor **1.116.0**" in short
    assert "LTS **1.108.36**" in short
    for prior in ("1.115.1", "1.108.35", "1.115.0", "1.108.34"):
        assert prior in short


def test_setup_ollama_vllm_floor_is_0360() -> None:
    text = SETUP_OLLAMA.read_text(encoding="utf-8")
    assert "vLLM ≥ 0.36.0" in text
    assert "vLLM ≥ 0.35.0" not in text
