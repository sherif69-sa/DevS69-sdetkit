"""Commands that judge a repository leave it as they found it (PRODUCT_PLAN.md 1.6, finding #8).

What they keep about a project (the latest gate run, doctor's history, trends, review evidence,
the code-scanning SARIF, verify change's reports) goes to the project's folder in the user's
cache (`sdetkit.state_dir`), never into the checkout. Only the caches of the project's own tools
(pytest, ruff, mypy, Python bytecode) may appear, as they do when a person runs those tools.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from sdetkit.state_dir import project_state_dir
from tests.planted_slice import clean_env

COMMANDS = {
    "gate fast": ["gate", "fast"],
    "gate release": ["gate", "release"],
    "doctor": ["doctor"],
    "doctor checkup": ["doctor", "--checkup"],
    "cockpit": ["cockpit"],
    "radar": ["radar"],
    "release-room": ["release-room"],
    "ship": ["ship"],
    "review": ["review", "."],
    "mission-control": ["mission-control", "run", "--execute"],
    # The commit itself as the change: its tests run in a clone, and the reports are written.
    "verify change": ["verify", "change", "--head", "HEAD"],
}
# Written by the project's own tools when they run, as when a person runs them.
_TOOL_CACHES = ("__pycache__", ".pytest_cache", ".ruff_cache", ".mypy_cache")


def _git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.email=t@example.invalid", "-c", "user.name=t", *args],
        cwd=root,
        check=True,
        capture_output=True,
        text=True,
    ).stdout


def _project(root: Path) -> Path:
    (root / "src" / "calc").mkdir(parents=True)
    (root / "tests").mkdir()
    (root / "src" / "calc" / "__init__.py").write_text(
        "def add(a: int, b: int) -> int:\n    return a + b\n", encoding="utf-8"
    )
    (root / "tests" / "conftest.py").write_text(
        "import sys\nfrom pathlib import Path\n\n"
        "sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))\n",
        encoding="utf-8",
    )
    (root / "tests" / "test_calc.py").write_text(
        "from calc import add\n\n\ndef test_add() -> None:\n    assert add(2, 3) == 5\n",
        encoding="utf-8",
    )
    (root / "pyproject.toml").write_text(
        '[tool.pytest.ini_options]\ntestpaths = ["tests"]\n', encoding="utf-8"
    )
    _git(root, "init", "-q", "-b", "main")
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "base")
    return root


def _left_behind(root: Path) -> list[str]:
    status = _git(root, "status", "--porcelain", "--ignored", "--untracked-files=all")
    paths = [line[3:] for line in status.splitlines() if line.strip()]
    return sorted(p for p in paths if not any(part in _TOOL_CACHES for part in p.split("/")))


@pytest.mark.parametrize("name", list(COMMANDS))
def test_the_command_leaves_the_checkout_as_committed(tmp_path: Path, name: str) -> None:
    root = _project(tmp_path / "project")
    env = {**clean_env(), "SDETKIT_CACHE_DIR": str(tmp_path / "cache")}

    proc = subprocess.run(
        [sys.executable, "-m", "sdetkit", *COMMANDS[name]],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        timeout=600,
    )

    assert _left_behind(root) == [], proc.stdout[-2000:] + proc.stderr[-2000:]


def test_ship_on_an_uncommitted_change_keeps_verify_changes_reports_out_of_the_checkout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # On a committed checkout ship has no change to verify. With one, it runs
    # `verify change --working-tree`, which names no folder for its reports.
    root = _project(tmp_path / "project")
    (root / "src" / "calc" / "__init__.py").write_text(
        "def add(a: int, b: int) -> int:\n    return b + a\n", encoding="utf-8"
    )
    env = {**clean_env(), "SDETKIT_CACHE_DIR": str(tmp_path / "cache")}
    monkeypatch.setenv("SDETKIT_CACHE_DIR", str(tmp_path / "cache"))

    proc = subprocess.run(
        [sys.executable, "-m", "sdetkit", "ship"],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        timeout=600,
    )

    assert _left_behind(root) == ["src/calc/__init__.py"], proc.stdout[-2000:] + proc.stderr[-2000:]
    reports = project_state_dir(root) / "change-verification"
    assert reports.is_relative_to(tmp_path / "cache")
    assert (reports / "change-verification.json").is_file(), proc.stdout[-2000:]


def test_the_latest_gate_run_is_kept_where_diagnose_reads_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _project(tmp_path / "project")
    env = {**clean_env(), "SDETKIT_CACHE_DIR": str(tmp_path / "cache")}
    monkeypatch.setenv("SDETKIT_CACHE_DIR", str(tmp_path / "cache"))

    subprocess.run(
        [sys.executable, "-m", "sdetkit", "gate", "fast"],
        cwd=root,
        env=env,
        capture_output=True,
        timeout=600,
    )

    state = project_state_dir(root)
    assert state.is_relative_to(tmp_path / "cache")
    latest = json.loads((state / "runs" / "gate-latest.json").read_text(encoding="utf-8"))
    assert latest["schema_version"] == "sdetkit.gate_run.v1"
    assert (state / "workspace" / "manifest.json").is_file()


def test_two_checkouts_with_one_name_keep_apart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SDETKIT_CACHE_DIR", str(tmp_path / "cache"))
    first, second = tmp_path / "a" / "app", tmp_path / "b" / "app"
    first.mkdir(parents=True)
    second.mkdir(parents=True)

    assert project_state_dir(first) != project_state_dir(second)
    assert project_state_dir(first) == project_state_dir(first / ".." / "app")
    assert project_state_dir(first).name.startswith("app-")


def test_flake_hunter_on_a_failing_suite_leaves_the_checkout_as_committed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A failing run writes a replay capsule. It went to `.sdetkit/capsules` in the checkout, so
    # the next `attack` saw a changed tree; it goes to the project's folder in the cache.
    root = _project(tmp_path / "project")
    (root / "tests" / "test_calc.py").write_text(
        "from calc import add\n\n\ndef test_add() -> None:\n    assert add(2, 3) == 6\n",
        encoding="utf-8",
    )
    _git(root, "commit", "-qam", "break it")
    env = {**clean_env(), "SDETKIT_CACHE_DIR": str(tmp_path / "cache")}
    monkeypatch.setenv("SDETKIT_CACHE_DIR", str(tmp_path / "cache"))

    proc = subprocess.run(
        [sys.executable, "-m", "sdetkit", "flake-hunter", "--runs", "2", "--format", "json"],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        timeout=600,
    )

    assert proc.returncode == 1, proc.stdout[-2000:] + proc.stderr[-2000:]
    assert _left_behind(root) == [], proc.stdout[-2000:] + proc.stderr[-2000:]
    [capsule] = (project_state_dir(root) / "capsules").glob("cap_*.json")
    assert json.loads(proc.stdout)["replay_capsule"] == str(capsule)
