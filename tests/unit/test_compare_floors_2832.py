"""llama.cpp local-engine floor → v1.3.0 GA (#2832)."""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
GUIDE = ROOT / "docs/developer/guides/configuration/llamacpp-local-tier.md"
COMPARE_SHORT = ROOT / "docs/developer/resources/compare.md"
COMPARE_LITELLM = ROOT / "docs/developer/resources/compare-litellm.md"
SETUP_OLLAMA = ROOT / "docs/setup/ollama.md"
VLLM = ROOT / "docs/developer/guides/configuration/vllm-local-tier.md"


def test_llamacpp_floor_docs_pin_v130() -> None:
    guide = GUIDE.read_text(encoding="utf-8")
    short = COMPARE_SHORT.read_text(encoding="utf-8")
    litellm = COMPARE_LITELLM.read_text(encoding="utf-8")
    setup = SETUP_OLLAMA.read_text(encoding="utf-8")
    vllm = VLLM.read_text(encoding="utf-8")
    for text in (guide, short, litellm, setup, vllm):
        assert "v1.3.0" in text
        assert "releases/tag/v1.3.0" in text or "v1.3.0+" in text or "≥ v1.3.0" in text
    assert "v1.0.0" in guide
    assert "releases/tag/v1.0.0" in guide
    assert "releases/tag/v1.3.0" in guide
    lower = guide.lower()
    assert "persistent" in lower and "prompt cache" in lower
    assert "0600" in guide
    assert "llama serve" in lower
    assert "check_router_options" in guide
    assert "context_length" in guide


def test_llamacpp_floor_refs_are_not_v120() -> None:
    """Current floor strings must not keep pinning llama.cpp v1.2.0."""
    paths = (GUIDE, COMPARE_SHORT, COMPARE_LITELLM, SETUP_OLLAMA, VLLM)
    for path in paths:
        text = path.read_text(encoding="utf-8")
        assert "llama.cpp v1.2.0" not in text
        assert "llama.cpp ≥ v1.2.0" not in text
        assert "llama.cpp **v1.2.0+" not in text
        assert "releases/tag/v1.2.0" not in text
