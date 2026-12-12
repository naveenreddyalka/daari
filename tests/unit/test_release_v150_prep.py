"""Release prep for v1.5.0. Maintainer directed the tag and GitHub release."""

from __future__ import annotations

import re
from pathlib import Path

import daari

REPO_ROOT = Path(__file__).resolve().parents[2]
VERSION = "1.5.0"


def _pyproject_version() -> str:
    text = (REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    match = re.search(r'^version\s*=\s*"([^"]+)"', text, re.MULTILINE)
    assert match, "pyproject.toml must declare version"
    return match.group(1)


def test_package_version_is_150():
    assert _pyproject_version() == VERSION
    assert daari.__version__ == VERSION


def test_readme_status_points_at_150():
    readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    assert f"v{VERSION}" in readme
    assert f"RELEASE-v{VERSION}.md" in readme


def test_release_notes_name_the_customer_install():
    notes = (REPO_ROOT / f"docs/RELEASE-v{VERSION}.md").read_text(encoding="utf-8")
    assert "pip install" in notes
    assert "publish.yml" in notes
    assert "docker.yml" in notes
    assert "git tag" in notes
    assert "gh release create" in notes
    assert "## Upgrade notes" in notes
    assert "developer/guides/operations/upgrade.md" in notes


def test_changelog_has_150_section():
    changelog = (REPO_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    assert f"## [{VERSION}]" in changelog
    assert "docs/RELEASE-v1.5.0.md" in changelog
    assert changelog.index("## [1.5.0]") < changelog.index("## [1.4.0]")
