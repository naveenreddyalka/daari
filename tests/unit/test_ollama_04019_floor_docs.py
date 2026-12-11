"""Hermetic pin: Ollama 0.40.19 GA floor in setup/backend/compare docs (#2533)."""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
COMPARE_OLLAMA = ROOT / "docs/developer/resources/compare-ollama.md"
BACKEND_OLLAMA = ROOT / "docs/developer/guides/backends/ollama.md"
SETUP_OLLAMA = ROOT / "docs/setup/ollama.md"


def test_ollama_04019_floor_in_compare_and_setup_docs() -> None:
    for path in (COMPARE_OLLAMA, BACKEND_OLLAMA, SETUP_OLLAMA):
        text = path.read_text(encoding="utf-8")
        lower = text.lower()
        assert "0.40.19" in text, f"{path.name} missing 0.40.19 floor"
        assert "releases/tag/v0.40.19" in text, f"{path.name} missing v0.40.19 release link"
        assert "inkling" in lower and "short" in lower, f"{path.name} missing Inkling 2 short-history note"
        assert "engram" in lower and "mlx" in lower, f"{path.name} missing MLX Engram note"
        assert "metal" in lower and ("unchanged" in lower or "other backends" in lower), (
            f"{path.name} missing Metal-only short-history caveat"
        )
