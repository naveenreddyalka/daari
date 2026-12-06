"""Doctor + docs honesty for OpenAI healthcare PHI/BAA (#2454)."""

from __future__ import annotations

from pathlib import Path

from daari.auth.virtual_keys import VirtualKeyStore
from daari.config.settings import Settings
from daari.setup.doctor import _check_healthcare_phi_baa

BUDGETS = Path("docs/developer/guides/configuration/budgets-frontier.md")


def test_doctor_tips_when_frontier_pins_healthcare_model():
    settings = Settings.model_validate(
        {
            "frontier": {
                "enabled": True,
                "providers": [
                    {
                        "id": "openai",
                        "model": "gpt-6.2-astra-healthcare",
                        "base_url": "https://api.openai.com/v1",
                    }
                ],
            }
        }
    )
    tip = _check_healthcare_phi_baa(settings)
    assert tip is not None
    assert tip.ok is False
    assert tip.optional is True
    assert tip.name == "healthcare_phi_baa"
    detail = tip.detail.lower()
    assert "baa" in detail or "business associate" in detail
    assert "phi" in detail
    assert "web search" in detail or "web_search" in detail
    assert "medical" in detail or "healthcare" in detail


def test_doctor_quiet_when_no_healthcare_pin():
    settings = Settings()
    # Builtin pricing catalog alone must not tip.
    assert "gpt-6.2-astra-healthcare" in settings.pricing.models
    assert _check_healthcare_phi_baa(settings) is None


def test_doctor_tips_on_vk_allowlist_healthcare_pattern(tmp_path):
    settings = Settings.model_validate(
        {
            "server": {
                "api_key": "master",
                "virtual_keys": {
                    "enabled": True,
                    "path": str(tmp_path / "vk.sqlite3"),
                },
            }
        }
    )
    VirtualKeyStore(settings.virtual_keys_path).create(
        "hc", allowed_models=["gpt-6.2-sol-healthcare"]
    )
    tip = _check_healthcare_phi_baa(settings)
    assert tip is not None
    assert tip.ok is False
    assert "baa" in tip.detail.lower() or "phi" in tip.detail.lower()


def test_docs_name_healthcare_phi_baa_and_medical_index():
    budgets = BUDGETS.read_text(encoding="utf-8")
    lower = budgets.lower()
    assert "healthcare" in lower
    assert "phi" in lower or "protected health" in lower
    assert "baa" in lower or "business associate" in lower
    assert "web search" in lower or "web_search" in lower
    assert "hipaa" in lower or "baa" in lower
    assert "help.openai.com" in budgets or "business-associate" in budgets
