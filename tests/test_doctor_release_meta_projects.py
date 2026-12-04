"""doctor's release metadata check reads each project's own version and changelog.

The shapes are those of the field test's repositories: click, attrs, requests and typer
(Python), google/uuid (Go), dtolnay/semver (Rust) and commander.js (JavaScript).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from sdetkit import doctor


def _write(root: Path, files: dict[str, str]) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    for rel, text in files.items():
        (root / rel).write_text(text, encoding="utf-8")
    return root


@pytest.mark.parametrize(
    ("files", "version", "changelog", "summary"),
    [
        pytest.param(
            {
                "pyproject.toml": '[project]\nname = "click"\nversion = "8.6.0.dev"\n',
                "CHANGES.md": "# Changelog\n\n## Version 8.6.0\n\nUnreleased\n\n## Version 8.5.1\n",
            },
            "8.6.0.dev",
            "CHANGES.md",
            "release metadata present for v8.6.0.dev",
            id="click",
        ),
        pytest.param(
            {
                "pyproject.toml": '[project]\nname = "attrs"\ndynamic = ["version", "readme"]\n',
                "CHANGELOG.md": "# Changelog\n\n## [25.4.0](https://example.test) - 2025-10-06\n",
            },
            None,
            "CHANGELOG.md",
            "release metadata present; no fixed version to look up in CHANGELOG.md",
            id="attrs",
        ),
        pytest.param(
            {
                "pyproject.toml": (
                    '[project]\nname = "requests"\ndynamic = ["version"]\n\n'
                    '[tool.setuptools.dynamic]\nversion = {attr = "requests.__version__"}\n'
                ),
                "setup.py": "from setuptools import setup\nsetup()\n",
                "HISTORY.md": "Release History\n===============\n\n2.32.5 (2025-08-18)\n",
            },
            None,
            "HISTORY.md",
            "release metadata present; no fixed version to look up in HISTORY.md",
            id="requests",
        ),
        pytest.param(
            {"pyproject.toml": '[project]\nname = "typer"\ndynamic = ["version"]\n'},
            None,
            "",
            "release metadata present; no fixed version and no changelog file",
            id="typer",
        ),
        pytest.param(
            {
                "go.mod": "module github.com/google/uuid\n\ngo 1.21\n",
                "CHANGELOG.md": "# Changelog\n\n## [1.6.0](https://example.test) (2024-01-23)\n",
            },
            None,
            "CHANGELOG.md",
            "release metadata present; no fixed version to look up in CHANGELOG.md",
            id="uuid",
        ),
        pytest.param(
            {"Cargo.toml": '[package]\nname = "semver"\nversion = "1.0.26"\nedition = "2018"\n'},
            "1.0.26",
            "",
            "release metadata present for v1.0.26; no changelog file",
            id="semver",
        ),
        pytest.param(
            {
                "package.json": json.dumps({"name": "commander", "version": "14.0.0"}),
                "CHANGELOG.md": "# Changelog\n\n## [14.0.0] (2025-05-18)\n",
            },
            "14.0.0",
            "CHANGELOG.md",
            "release metadata present for v14.0.0",
            id="commander",
        ),
        pytest.param(
            {
                "pyproject.toml": '[project]\nname = "shop"\nversion = "3.1.0"\n',
                "CHANGES.rst": "Changes\n=======\n\nVersion 3.1.0\n-------------\n\n- ok\n",
            },
            "3.1.0",
            "CHANGES.rst",
            "release metadata present for v3.1.0",
            id="rst-changelog",
        ),
        pytest.param(
            {
                "Cargo.toml": '[workspace]\nmembers = ["core"]\n\n[workspace.package]\nversion = "0.5.0"\n',
                "CHANGELOG.md": "## v0.5.0\n",
            },
            "0.5.0",
            "CHANGELOG.md",
            "release metadata present for v0.5.0",
            id="cargo-workspace",
        ),
    ],
)
def test_each_project_s_own_release_metadata_passes(
    tmp_path: Path,
    files: dict[str, str],
    version: str | None,
    changelog: str,
    summary: str,
) -> None:
    ok, got_summary, evidence, fix, meta = doctor._check_release_meta(_write(tmp_path, files))

    assert (ok, evidence, fix) == (True, [], [])
    assert got_summary == summary
    assert meta.get("version") == version
    assert meta["changelog"] == changelog
    assert meta["checked"] is True


@pytest.mark.parametrize(
    ("files", "path", "version"),
    [
        pytest.param(
            {
                "Cargo.toml": '[package]\nname = "semver"\nversion = "1.0.26"\n',
                "CHANGELOG.md": "## 1.0.25\n",
            },
            "CHANGELOG.md",
            "1.0.26",
            id="cargo",
        ),
        pytest.param(
            {"package.json": json.dumps({"version": "2.0.0"}), "CHANGES.md": "## 1.9.0\n"},
            "CHANGES.md",
            "2.0.0",
            id="package-json",
        ),
        pytest.param(
            {
                "pyproject.toml": '[project]\nname = "click"\nversion = "8.6.0.dev"\n',
                "CHANGES.md": "## Version 8.5.1\n",
            },
            "CHANGES.md",
            "8.6.0.dev",
            id="dev-version-without-its-release",
        ),
    ],
)
def test_a_changelog_without_the_version_still_fails(
    tmp_path: Path, files: dict[str, str], path: str, version: str
) -> None:
    ok, summary, evidence, fix, _meta = doctor._check_release_meta(_write(tmp_path, files))

    assert ok is False
    assert summary == "release metadata missing or inconsistent"
    assert evidence == [
        {"type": "changelog", "message": f"missing changelog heading for {version}", "path": path}
    ]
    assert fix == [f"Add a {path} heading for {version} (e.g., ## [{version}] or ## v{version})."]


def test_a_project_table_with_no_version_at_all_still_fails(tmp_path: Path) -> None:
    root = _write(tmp_path, {"pyproject.toml": '[project]\nname = "shop"\n'})

    ok, _summary, evidence, fix, _meta = doctor._check_release_meta(root)

    assert ok is False
    assert evidence[0]["message"] == "[project].version is missing"
    assert fix == ["Set [project].version in pyproject.toml, or list it in [project].dynamic."]


def test_a_go_module_with_nothing_to_check_skips_the_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _write(tmp_path / "svc", {"go.mod": "module example.com/svc\n\ngo 1.21\n"})
    monkeypatch.setattr(doctor, "_run", lambda cmd, *, cwd=None: (0, "", ""))
    monkeypatch.chdir(root)

    rc = doctor.main(["--checkup", "--release", "--format", "json"])

    check = json.loads(capsys.readouterr().out)["checks"]["release_meta"]
    assert rc == 0
    assert (check["ok"], check["status"], check["skipped"]) == (None, "not_run", True)
    assert check["summary"] == "no version, changelog or release script to check"
