"""The tests run with the environment the project's own test script sets (plan 1.12, #19).

typer's `scripts/test.sh` exports `TERMINAL_WIDTH=3000` and `_TYPER_FORCE_DISABLE_TERMINAL=1`
before pytest. sdetkit ran a bare `pytest -q`, so on CI 171 tests failed that pass under the
project's own script: a failure that comes from how sdetkit ran the tests, not from the code.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from sdetkit.doctor_tools import run_tools
from sdetkit.gates.gate_config import (
    StepPlan,
    load_gate_config,
    plan_pytest,
    project_pytest,
    project_test_env,
)

SRC = Path(__file__).resolve().parents[1] / "src"

SCRIPT = """#!/usr/bin/env bash
set -e
# For tests, a large terminal width
export TERMINAL_WIDTH=3000
export _APP_FORCE_PLAIN=1  # takes precedence over GITHUB_ACTIONS
export QUOTED="two words"
export SINGLE='x y'
export FROM_ELSEWHERE=$HOME/x
export COMPUTED=`date`
export lower=1
pytest --cov ${@}
"""


def _project(root: Path, script: str | None = SCRIPT) -> Path:
    (root / "tests").mkdir(parents=True)
    (root / "tests" / "test_env.py").write_text(
        "import os\n\n\ndef test_width():\n    assert os.environ.get('TERMINAL_WIDTH') == '3000'\n",
        encoding="utf-8",
    )
    if script is not None:
        (root / "scripts").mkdir()
        (root / "scripts" / "test.sh").write_text(script, encoding="utf-8")
    return root


def test_the_static_exports_of_the_test_script_are_read(tmp_path: Path) -> None:
    env, source = project_test_env(_project(tmp_path))

    assert source == "scripts/test.sh"
    # Values that need a shell to compute ($HOME, `date`) are left out, never guessed.
    assert env == {
        "TERMINAL_WIDTH": "3000",
        "_APP_FORCE_PLAIN": "1",
        "QUOTED": "two words",
        "SINGLE": "x y",
    }


def test_no_test_script_means_no_extra_environment(tmp_path: Path) -> None:
    assert project_test_env(_project(tmp_path, None)) == ({}, "")


def test_a_script_that_does_not_run_pytest_is_not_read(tmp_path: Path) -> None:
    root = _project(tmp_path, "#!/bin/sh\nexport TERMINAL_WIDTH=3000\nnpm test\n")

    assert project_test_env(root) == ({}, "")


def test_an_export_inside_a_block_is_not_read(tmp_path: Path) -> None:
    script = (
        "#!/bin/sh -e\n"
        'export PREFIX=""\n'
        "if [ -d 'venv' ] ; then\n"
        '    export PREFIX="venv/bin/"\n'
        "fi\n"
        '${PREFIX}coverage run -m pytest "$@"\n'
    )

    assert project_test_env(_project(tmp_path, script)) == ({"PREFIX": ""}, "scripts/test.sh")


def test_one_helper_builds_the_projects_pytest_run(tmp_path: Path) -> None:
    # gate fast's pytest step and flake-hunter's runs start from it: the interpreter, the gate's
    # arguments, the test script's environment, and the same run past a collection error.
    root = _project(tmp_path)
    (root / "pyproject.toml").write_text(
        '[tool.sdetkit.gate]\npytest_args = ["-q", "tests"]\n', encoding="utf-8"
    )

    run = project_pytest(
        root, "/venv/bin/python", plan_pytest(root, load_gate_config(root), None, False)
    )

    assert run.command("--tb=short") == [
        "/venv/bin/python",
        "-m",
        "pytest",
        "-q",
        "tests",
        "--tb=short",
    ]
    assert (run.env_from, run.env["TERMINAL_WIDTH"]) == ("scripts/test.sh", "3000")
    assert run.past_collection_errors("1 passed in 0.01s") is None
    rerun = run.past_collection_errors("Interrupted: 1 error during collection")
    assert rerun is not None and rerun.args == ("-q", "tests", "--continue-on-collection-errors")
    assert rerun.env == run.env


def test_a_project_without_a_test_script_runs_pytest_in_its_own_environment(tmp_path: Path) -> None:
    run = project_pytest(_project(tmp_path, None), "python", StepPlan(("-q",)))

    assert (run.command(), run.env, run.env_from) == (["python", "-m", "pytest", "-q"], {}, "")


def test_gate_fast_runs_pytest_with_the_scripts_environment(tmp_path: Path) -> None:
    root = _project(tmp_path / "app")
    env = {**os.environ, "PYTHONPATH": str(SRC)}
    env.pop("TERMINAL_WIDTH", None)
    env.pop("SDETKIT_DOCTOR_NO_TOOLS", None)

    completed = subprocess.run(
        [sys.executable, "-m", "sdetkit", "gate", "fast", "--only", "pytest", "--format", "json"],
        cwd=root,
        capture_output=True,
        text=True,
        env=env,
        check=False,
        timeout=300,
    )

    report = json.loads(completed.stdout)
    [step] = [step for step in report["steps"] if step["id"] == "pytest"]
    assert report["verdict"]["decision"] == "SHIP", step
    assert step["env_from"] == "scripts/test.sh"
    assert step["env"]["TERMINAL_WIDTH"] == "3000"


def test_doctor_runs_pytest_with_the_scripts_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("TERMINAL_WIDTH", raising=False)

    report = run_tools(_project(tmp_path / "app"))

    [pytest_run] = [run for run in report.runs if run.tool == "pytest"]
    assert pytest_run.status == "passed", pytest_run
    assert pytest_run.as_dict()["env_from"] == "scripts/test.sh"
