"""uv.lock is a real lock of pyproject.toml and agrees with the CI pins.

CI runs `uv lock --check` (needs network); these checks run offline.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from sdetkit._toml import loads as toml_loads

ROOT = Path(__file__).resolve().parents[1]
# Tools CI installs that are not dependencies of the project.
NOT_LOCKED = frozenset({"uv"})


def _load(name: str) -> dict:
    return toml_loads((ROOT / name).read_text(encoding="utf-8"))


def _normalize(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _locked_versions() -> dict[str, set[str]]:
    versions: dict[str, set[str]] = {}
    for package in _load("uv.lock")["package"]:
        versions.setdefault(package["name"], set()).add(package["version"])
    return versions


def test_uv_lock_locks_this_project() -> None:
    project = _load("pyproject.toml")["project"]
    lock = _load("uv.lock")
    root = [p for p in lock["package"] if p.get("source") == {"editable": "."}]

    assert not (ROOT / "poetry.lock").exists()
    assert lock["requires-python"] == project["requires-python"]
    assert [(p["name"], p["version"]) for p in root] == [(project["name"], project["version"])]
    assert set(root[0]["optional-dependencies"]) == set(project["optional-dependencies"])
    assert len(lock["package"]) > len(project["dependencies"])


def test_ci_pins_match_the_lock() -> None:
    locked = _locked_versions()
    pins = re.findall(
        r"(?m)^([A-Za-z0-9_.-]+)(?:\[[^\]]*\])?==([^\s;#]+)",
        (ROOT / "constraints-ci.txt").read_text(encoding="utf-8"),
    )
    mismatched = [
        f"{name}=={version} (locked: {sorted(locked.get(_normalize(name), ())) or 'missing'})"
        for name, version in pins
        if _normalize(name) not in NOT_LOCKED and version not in locked.get(_normalize(name), ())
    ]

    assert pins
    assert mismatched == [], "constraints-ci.txt and uv.lock disagree; run `make lock`"


def test_make_lock_and_the_dependabot_job_share_one_refresh() -> None:
    makefile = (ROOT / "Makefile").read_text(encoding="utf-8")
    workflow = yaml.safe_load(
        (ROOT / ".github/workflows/dependency-auto-merge.yml").read_text(encoding="utf-8")
    )
    job = workflow["jobs"]["refresh-lock"]
    steps = {step.get("name", step.get("uses", "")): step for step in job["steps"]}

    make_lock = makefile.split("\nlock:", 1)[1].split("\n\n")[0]
    assert "bash scripts/refresh_uv_lock.sh" in make_lock
    assert "bash scripts/refresh_uv_lock.sh" in steps["Refresh uv.lock"]["run"]
    assert "python scripts/sync_pre_commit_revs.py" in make_lock
    assert "python scripts/sync_pre_commit_revs.py" in steps["Refresh uv.lock"]["run"]
    assert "github.event.pull_request.user.login == 'dependabot[bot]'" in job["if"]
    assert "github.actor == github.repository_owner" in job["if"]
    # A push with GITHUB_TOKEN would not start CI: push only with the secret.
    assert "HAS_LOCK_TOKEN == 'true'" in steps["Push the refreshed lock"]["if"]
    assert "-- uv.lock .pre-commit-config.yaml" in steps["Push the refreshed lock"]["run"]
    assert "HAS_LOCK_TOKEN != 'true'" in steps["Ask for a lock refresh"]["if"]


def test_requirements_pins_match_the_lock() -> None:
    """A package pinned in requirements*.txt and locked in uv.lock has one version in both.

    pymdown-extensions and filelock drifted: the requirements kept 12.2 and 4.1.0 while
    the lock moved to 12.3 (and to filelock 4.2.0 on Python 3.11 and newer), because only
    constraints-ci.txt held the lock. scripts/refresh_uv_lock.sh now holds these pins too.
    Packages the lock does not contain (audit and mutation tools) are not checked.
    """

    locked = _locked_versions()
    mismatched = [
        f"{path.name}: {name}=={version} (locked: {sorted(locked[_normalize(name)])})"
        for path in sorted(ROOT.glob("requirements*.txt"))
        for name, version in re.findall(
            r"(?m)^([A-Za-z0-9_.-]+)(?:\[[^\]]*\])?==([^\s;#]+)",
            path.read_text(encoding="utf-8"),
        )
        if _normalize(name) in locked and version not in locked[_normalize(name)]
    ]

    assert mismatched == [], "requirements*.txt and uv.lock disagree; run `make lock`"


FAKE_UV = """#!/usr/bin/env bash
printf '%s\\n' "$@" > "$UV_ARGS"
"""

needs_posix_bash = pytest.mark.skipif(
    os.name == "nt" or shutil.which("bash") is None, reason="runs the script with a POSIX bash"
)


@needs_posix_bash
def test_the_refresh_holds_requirements_pins_of_locked_packages(tmp_path: Path) -> None:
    """PyYAML is pinned only in requirements-test.txt.

    Dependabot moved that pin to 6.0.4 while the refresh held only constraints-ci.txt, so
    the lock kept 6.0.3 and test_requirements_pins_match_the_lock failed on the pull request.
    """

    (tmp_path / "scripts").mkdir()
    shutil.copy(ROOT / "scripts/refresh_uv_lock.sh", tmp_path / "scripts")
    (tmp_path / "uv.lock").write_text(
        "version = 1\n\n"
        '[[package]]\nname = "pyyaml"\nversion = "6.0.3"\n'
        'dependencies = [\n    { name = "mutmut" },\n]\n\n'
        '[[package]]\nname = "pytest-xdist"\nversion = "3.8.0"\n\n'
        '[[package]]\nname = "filelock"\nversion = "4.3.2"\n\n'
        '[[package]]\nname = "idna"\nversion = "3.20"\n',
        encoding="utf-8",
    )
    (tmp_path / "constraints-ci.txt").write_text(
        "# CI pins\n"
        "pytest-xdist==3.8.0\n"
        "filelock==4.2.0; python_version < '3.11'\n"
        "filelock==4.3.2; python_version >= '3.11'\n"
        "uv==0.13.9\n",
        encoding="utf-8",
    )
    (tmp_path / "requirements-test.txt").write_text(
        "PyYAML==6.0.4\n"
        "pytest-xdist[psutil]==3.9.0  # constraints-ci.txt wins\n"
        "filelock==4.3.2\n"
        "mutmut==3.9.0\n",
        encoding="utf-8",
    )
    (tmp_path / "requirements.txt").write_text(
        "pyyaml==6.0.4\nidna==3.21; python_version >= '3.10'\n", encoding="utf-8"
    )
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "uv").write_text(FAKE_UV, encoding="utf-8")
    (bin_dir / "uv").chmod(0o755)
    args_file = tmp_path / "uv-args.txt"
    env = {
        **os.environ,
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "UV_ARGS": str(args_file),
    }

    done = subprocess.run(
        ["bash", "scripts/refresh_uv_lock.sh"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert done.returncode == 0, done.stderr
    # mutmut is only a dependency name inside the lock, not a locked package; idna's
    # requirements pin carries a marker, so it is not held.
    assert args_file.read_text(encoding="utf-8").splitlines() == [
        "lock",
        "-P",
        "pytest-xdist==3.8.0",
        "-P",
        "filelock",
        "-P",
        "PyYAML==6.0.4",
    ]
