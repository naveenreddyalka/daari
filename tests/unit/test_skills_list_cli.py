"""CLI inventory of on-box skills (#1954)."""

from __future__ import annotations

from pathlib import Path

from typer.testing import CliRunner

from daari.cli.app import app as cli_app

ROOT = Path(__file__).resolve().parents[2]
CLI_MD = ROOT / "docs/developer/reference/cli.md"
CONFIG_MD = ROOT / "docs/developer/reference/config.md"


def _seed_skills(home: Path) -> Path:
    skills = home / ".daari" / "skills"
    skills.mkdir(parents=True)
    (skills / "flat-policy.md").write_text("Flat skill body.", encoding="utf-8")
    pack = skills / "aaif-pack"
    pack.mkdir()
    (pack / "SKILL.md").write_text("AAIF package body.", encoding="utf-8")
    nested = pack / "nested"
    nested.mkdir()
    (nested / "SKILL.md").write_text("Deep skill ignored.", encoding="utf-8")
    (skills / "empty-pack").mkdir()
    (skills / "empty-pack" / "SKILL.md").write_text("  \n", encoding="utf-8")
    unreadable = skills / "secret.md"
    unreadable.write_text("should skip", encoding="utf-8")
    unreadable.chmod(0)
    return skills


def test_skills_list_prints_flat_and_package_skips_nested(tmp_path, monkeypatch) -> None:
    skills = _seed_skills(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))
    result = CliRunner().invoke(cli_app, ["skills", "list"])
    try:
        assert result.exit_code == 0, result.output
        out = result.output
        assert "flat-policy" in out
        assert "flat" in out
        assert str(skills / "flat-policy.md") in out
        assert "aaif-pack" in out
        assert "package" in out
        assert str(skills / "aaif-pack") in out or str(skills / "aaif-pack" / "SKILL.md") in out
        assert "nested" not in out
        assert "Deep skill ignored" not in out
        assert "empty-pack" not in out
        assert "secret" not in out
    finally:
        (skills / "secret.md").chmod(0o644)


def test_skills_ls_alias_matches_list(tmp_path, monkeypatch) -> None:
    _seed_skills(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))
    try:
        listed = CliRunner().invoke(cli_app, ["skills", "list"])
        aliased = CliRunner().invoke(cli_app, ["skills", "ls"])
        assert listed.exit_code == 0
        assert aliased.exit_code == 0
        assert listed.output == aliased.output
    finally:
        (tmp_path / ".daari" / "skills" / "secret.md").chmod(0o644)


def test_skills_list_empty_dir_prints_helpful_one_liner(tmp_path, monkeypatch) -> None:
    (tmp_path / ".daari" / "skills").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(tmp_path))
    result = CliRunner().invoke(cli_app, ["skills", "list"])
    assert result.exit_code == 0, result.output
    lines = [line for line in result.output.splitlines() if line.strip()]
    assert len(lines) == 1
    assert "skill" in lines[0].lower()
    assert "~/.daari/skills" in lines[0] or "skills" in lines[0]


def test_daari_help_mentions_skills_command() -> None:
    result = CliRunner().invoke(cli_app, ["--help"])
    assert result.exit_code == 0
    assert "skills" in result.output


def test_skills_docs_mention_list_command() -> None:
    cli = CLI_MD.read_text(encoding="utf-8")
    config = CONFIG_MD.read_text(encoding="utf-8")
    assert "`skills`" in cli or "skills list" in cli
    assert "daari skills list" in cli or "daari skills list" in config
    assert "skills list" in config or "daari skills" in config
