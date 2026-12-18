"""Doctor tip when observability.team_metrics is on but teams store is empty (#2022)."""

from __future__ import annotations

from pathlib import Path

from daari.auth.virtual_keys import VirtualKeyStore
from daari.setup.doctor import _check_team_metrics, run_doctor

DOCTOR_HEALTH = Path("docs/developer/guides/operations/doctor-health.md")


def test_tip_when_team_metrics_on_and_no_teams(settings, tmp_path):
    settings.observability.team_metrics = True
    settings.server.virtual_keys.path = str(tmp_path / "vk.sqlite3")
    VirtualKeyStore(settings.virtual_keys_path)  # empty teams store
    row = _check_team_metrics(settings)
    assert row is not None
    assert row.name == "team_metrics"
    assert row.optional is True
    assert row.ok is True
    detail = row.detail.lower()
    assert "team_metrics" in detail
    assert 'team="-"' in row.detail or "team='-'" in row.detail or 'team="-"' in detail
    assert "team" in detail
    assert "key" in detail or "attach" in detail or "create" in detail


def test_tip_absent_when_team_metrics_off(settings, tmp_path):
    settings.observability.team_metrics = False
    settings.server.virtual_keys.path = str(tmp_path / "vk.sqlite3")
    assert _check_team_metrics(settings) is None
    rows = run_doctor(settings, httpx_client=None)
    assert not any(r.name == "team_metrics" for r in rows)


def test_tip_absent_when_at_least_one_team(settings, tmp_path):
    settings.observability.team_metrics = True
    settings.server.virtual_keys.path = str(tmp_path / "vk.sqlite3")
    store = VirtualKeyStore(settings.virtual_keys_path)
    store.create_team("acme")
    assert _check_team_metrics(settings) is None


def test_doctor_health_docs_mention_team_metrics_tip():
    text = DOCTOR_HEALTH.read_text(encoding="utf-8")
    assert "team_metrics" in text
    row = next(
        line
        for line in text.splitlines()
        if "team_metrics" in line and line.startswith("|")
    )
    assert 'team="-"' in row or "team=-" in row or "collapse" in row.lower()
    assert "team" in row.lower()
