"""A test failing on a clone's missing tags is traced to the clone, not the code (plan 1.3, #4).

attrs takes its version from git tags (hatch-vcs). A shallow clone has none, so the installed
version is the fallback `0.1.dev50`, and attrs' own version parser raises
`ValueError: invalid literal for int() with base 10: 'dev50'`. Doctor said "fix the ValueError
raised at src/attr/_version_info.py:48": the code is fine; the clone lacks its tags.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Any

import pytest

import sdetkit.front_door  # noqa: F401  (registers the built-in lanes)
from sdetkit import gate
from sdetkit import lanes as lane
from sdetkit.front_door import common, project_checks
from sdetkit.gates import project_env
from sdetkit.gates.project_env import (
    ProjectPython,
    reinstall_project_command,
    setup_command,
    vcs_version_problem,
)
from sdetkit.repo_model import build_repo_model

FAILURE = (
    "src/attr/_version_info.py:48: in _from_version_string\n"
    "E   ValueError: invalid literal for int() with base 10: 'dev50'\n"
    "FAILED tests/test_packaging.py::test_import_star[attrs-root] - ValueError: in...\n"
)
HATCH_VCS = (
    '[build-system]\nrequires = ["hatchling", "hatch-vcs"]\nbuild-backend = "hatchling.build"\n\n'
    '[project]\nname = "attrs"\ndynamic = ["version"]\n\n[tool.hatch.version]\nsource = "vcs"\n'
)


def _git(root: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.email=t@t", "-c", "user.name=t", *args],
        cwd=root,
        check=True,
        capture_output=True,
    )


def _repo(root: Path, pyproject: str = HATCH_VCS, *, tag: str | None = None) -> Path:
    root.mkdir()
    (root / "pyproject.toml").write_text(pyproject, encoding="utf-8")
    _git(root, "init", "-q")
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "init")
    if tag:
        _git(root, "tag", tag)
    return root


def test_a_tagless_clone_explains_the_fallback_version(tmp_path: Path) -> None:
    root = _repo(tmp_path / "attrs")

    problem = vcs_version_problem(FAILURE, root, "0.1.dev50")

    assert problem is not None
    reason, fix = problem
    assert "0.1.dev50" in reason
    assert "no tags" in reason
    assert fix.startswith("git fetch --tags")


@pytest.mark.parametrize(
    "pyproject",
    [
        '[tool.setuptools_scm]\n\n[project]\nname = "pkg"\ndynamic = ["version"]\n',
        '[tool.pdm.version]\nsource = "scm"\n\n[project]\nname = "pkg"\ndynamic = ["version"]\n',
    ],
    ids=["setuptools-scm", "pdm"],
)
def test_other_version_from_git_tools_are_read(tmp_path: Path, pyproject: str) -> None:
    root = _repo(tmp_path / "pkg", pyproject)

    assert vcs_version_problem(FAILURE, root, "0.1.dev50") is not None


def test_a_clone_with_its_tags_is_not_this_problem(tmp_path: Path) -> None:
    root = _repo(tmp_path / "attrs", tag="25.4.0")

    assert vcs_version_problem(FAILURE, root, "0.1.dev50") is None


def test_a_static_version_is_not_this_problem(tmp_path: Path) -> None:
    root = _repo(tmp_path / "pkg", '[project]\nname = "pkg"\nversion = "1.0"\n')

    assert vcs_version_problem(FAILURE, root, "0.1.dev50") is None


def test_a_real_version_is_not_this_problem(tmp_path: Path) -> None:
    root = _repo(tmp_path / "attrs")

    assert vcs_version_problem(FAILURE, root, "25.4.0") is None


def test_a_failure_that_does_not_quote_the_version_is_the_codes(tmp_path: Path) -> None:
    root = _repo(tmp_path / "attrs")
    other = "E   AssertionError: assert 2 == 3\nFAILED tests/test_x.py::test_x - assert 2 == 3\n"

    assert vcs_version_problem(other, root, "0.1.dev50") is None


# --- the command after the tags: fetch them, then rebuild the project -------------------------


def test_uv_rebuilds_the_project_after_the_tags_arrive(tmp_path: Path) -> None:
    """uv keeps an editable build until one of its cache keys changes. By default those are
    pyproject.toml, setup.py and setup.cfg, not the git tags, so a plain `uv sync` after the
    fetch keeps the 0.1.dev1 build and the tests fail on it again."""
    root = _repo(tmp_path / "attrs")
    (root / "uv.lock").write_text("version = 1\n", encoding="utf-8")

    assert reinstall_project_command(root) == "uv sync --reinstall-package attrs"


def test_pip_rebuilds_a_local_project_on_every_install(tmp_path: Path) -> None:
    root = _repo(tmp_path / "attrs")

    assert reinstall_project_command(root) == setup_command(root)


ATTRS_LIKE = (
    HATCH_VCS
    + '\n[dependency-groups]\ntests = ["pytest"]\n'
    + 'mypy = [{ include-group = "tests" }, "pytest-mypy-plugins"]\n'
    + 'dev = [{ include-group = "tests" }, "tox"]\n'
)
ATTRS_TOX = (
    "[testenv]\ndependency_groups =\n    tests: tests\n    mypy: mypy\n"
    "commands =\n    tests: pytest {posargs:-n auto}\n    mypy: mypy typing_tests\n"
)
DEV1_FAILURE = FAILURE.replace("dev50", "dev1")


def _attrs_gate_fast(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> dict[str, Any]:
    """`gate fast --only mypy,pytest` on a tagless attrs-shaped clone whose environment has
    no mypy and installed the project as 0.1.dev1."""

    env = ProjectPython(str(root / ".venv/bin/python"), ".venv", frozenset({"pytest"}))
    monkeypatch.setattr(gate, "resolve_project_python", lambda root, explicit=None: env)
    monkeypatch.setattr(project_env, "installed_version", lambda executable, name: "0.1.dev1")
    run_envs: list[dict[str, str]] = []

    def fake_run(cmd: list[str], cwd: Path, env: dict[str, str] | None = None) -> dict[str, Any]:
        run_envs.append({**os.environ, **(env or {})})
        if cmd[1:3] == ["-m", "mypy"]:
            stdout, stderr = "", f"{cmd[0]}: No module named mypy\n"
        else:
            stdout, stderr = DEV1_FAILURE, ""
        return {
            "cmd": cmd,
            "rc": 1,
            "ok": False,
            "duration_ms": 1,
            "stdout": stdout,
            "stderr": stderr,
        }

    monkeypatch.setattr(gate, "_run", fake_run)
    rc = gate.main(["fast", "--root", str(root), "--format", "json", "--only", "mypy,pytest"])
    assert rc == 2
    # Never a pretend version (SETUPTOOLS_SCM_PRETEND_VERSION and its kin): the version
    # tests would pass on a version git never had, and the clone's missing tags stay hidden.
    assert run_envs, "gate fast ran nothing"
    assert not [key for run in run_envs for key in run if "PRETEND_VERSION" in key]
    payload: dict[str, Any] = json.loads(capsys.readouterr().out)
    return payload


def test_a_tagless_clone_with_mypy_missing_names_the_tag_fetch_in_the_verdict_and_the_lane(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _repo(tmp_path / "attrs", ATTRS_LIKE)
    (root / "tox.ini").write_text(ATTRS_TOX, encoding="utf-8")
    (root / "uv.lock").write_text("version = 1\n", encoding="utf-8")

    payload = _attrs_gate_fast(root, monkeypatch, capsys)

    verdict = payload["verdict"]
    assert verdict["decision"] == "NOT_RUN"
    assert verdict["next_action"] == (
        "git fetch --tags && uv sync --group mypy --reinstall-package attrs"
        " && python -m sdetkit gate fast"
    )
    # Never a pretend version: the version tests would pass on a version git never had.
    assert "PRETEND_VERSION" not in json.dumps(payload)

    evidence = tmp_path / "evidence"
    evidence.mkdir()
    tool_run = {
        "command": ["python", "-m", "sdetkit", "gate", "fast"],
        "cwd": str(root),
        "rc": 2,
        "duration": 0.1,
        "stdout": str(evidence / "gate-fast.stdout.txt"),
        "stderr": str(evidence / "gate-fast.stderr.txt"),
        "interpreter": "python",
    }
    monkeypatch.setattr(
        common, "run_report", lambda ctx, args, name: (tool_run, tool_run["command"], payload)
    )
    record = project_checks.LANE.run(
        build_repo_model(root), lane.LaneContext(root=root, evidence_dir=evidence)
    )

    assert record["status"] == lane.LANE_NOT_RUN
    assert record["setup_command"] == verdict["next_action"]
    assert lane.validate_lane(record, project_root=root) == []
