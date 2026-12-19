"""Doctor tip when offline_mode is on but frontier L6 credentials stay live (#2079)."""

from __future__ import annotations

from pathlib import Path

from daari.setup.doctor import _check_offline_frontier_creds, run_doctor

DOCTOR_HEALTH = Path("docs/developer/guides/operations/doctor-health.md")
_FRONTIER_KEY_ENVS = (
    "DAARI_FRONTIER_API_KEY",
    "OPENAI_API_KEY",
    "OPENROUTER_API_KEY",
)


def _clear_frontier_keys(monkeypatch) -> None:
    for name in _FRONTIER_KEY_ENVS:
        monkeypatch.delenv(name, raising=False)


def _offline_with_live_l6(settings) -> None:
    settings.security.offline_mode = True
    settings.frontier.enabled = True
    settings.routing.max_tier_for_chat = None


def test_tip_when_offline_mode_and_live_frontier_creds(settings, monkeypatch):
    _clear_frontier_keys(monkeypatch)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    _offline_with_live_l6(settings)

    row = _check_offline_frontier_creds(settings)
    assert row is not None
    assert row.name == "offline_mode_frontier_creds"
    assert row.optional is True
    assert row.ok is False
    detail = row.detail.lower()
    assert "offline_mode" in detail
    assert "l6" in detail or "frontier" in detail
    assert "clear" in detail or "disable" in detail
    assert "no_frontier" in detail or "max_tier" in detail or "max tier" in detail
    assert "offline_allow_hosts" in detail

    rows = run_doctor(settings, httpx_client=None)
    assert any(r.name == "offline_mode_frontier_creds" for r in rows)


def test_tip_absent_when_offline_mode_off(settings, monkeypatch):
    _clear_frontier_keys(monkeypatch)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    settings.security.offline_mode = False
    settings.frontier.enabled = True
    settings.routing.max_tier_for_chat = None
    assert _check_offline_frontier_creds(settings) is None
    rows = run_doctor(settings, httpx_client=None)
    assert not any(r.name == "offline_mode_frontier_creds" for r in rows)


def test_tip_absent_when_no_frontier_creds(settings, monkeypatch):
    _clear_frontier_keys(monkeypatch)
    _offline_with_live_l6(settings)
    assert _check_offline_frontier_creds(settings) is None


def test_tip_absent_when_l6_unreachable_by_policy(settings, monkeypatch):
    _clear_frontier_keys(monkeypatch)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    settings.security.offline_mode = True
    settings.frontier.enabled = True
    settings.routing.max_tier_for_chat = "L5"
    assert _check_offline_frontier_creds(settings) is None

    settings.routing.max_tier_for_chat = None
    settings.frontier.enabled = False
    assert _check_offline_frontier_creds(settings) is None


def test_doctor_health_docs_mention_offline_frontier_creds_tip():
    text = DOCTOR_HEALTH.read_text(encoding="utf-8")
    row = next(
        line
        for line in text.splitlines()
        if line.startswith("| doctor `offline_mode_frontier_creds`")
    )
    assert "offline_mode" in row
    assert "L6" in row or "frontier" in row.lower()
    assert "offline_allow_hosts" in row
