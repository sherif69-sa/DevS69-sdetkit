"""A failing test behind another file's loading error is run and reported (plan 1.1, finding #6).

pytest stops at a collection error ("Interrupted: 1 error during collection"), so no test ran,
and the missing module made gate fast and doctor read NOT_RUN "environment": the planted
`assert 2 + 2 == 5` in another file was never run and never named.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from sdetkit.doctor_tools import run_tools
from sdetkit.gates.gate_config import rerun_past_collection_errors
from tests.installed_project import installed_project_env

SRC = Path(__file__).resolve().parents[1] / "src"


def _planted(root: Path, *, failing: bool = True) -> Path:
    (root / "tests").mkdir(parents=True)
    (root / "tests" / "test_broken_import.py").write_text(
        "import does_not_exist\n\n\ndef test_a():\n    assert True\n", encoding="utf-8"
    )
    expected = "5" if failing else "4"
    (root / "tests" / "test_math.py").write_text(
        f"def test_math():\n    assert 2 + 2 == {expected}\n\n\n"
        "def test_ok():\n    assert 1 == 1\n",
        encoding="utf-8",
    )
    return root


def _gate_fast(root: Path) -> tuple[int, dict[str, object]]:
    # This fixture has no project environment. The outer pytest session's
    # interpreter and xdist options would change the collection diagnosis.
    env = {**installed_project_env(), "PYTHONPATH": str(SRC)}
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
    return completed.returncode, json.loads(completed.stdout)


def test_gate_fast_runs_and_names_the_failing_test(tmp_path: Path) -> None:
    rc, report = _gate_fast(_planted(tmp_path / "planted"))

    verdict = report["verdict"]
    assert isinstance(verdict, dict)
    assert verdict["decision"] == "NO_SHIP"
    assert rc == 2
    [step] = [step for step in report["steps"] if step["id"] == "pytest"]  # type: ignore[union-attr]
    assert "--continue-on-collection-errors" in step["cmd"]
    assert "environment_problem" not in step
    assert "FAILED tests/test_math.py::test_math" in step["stdout"]
    # A code failure: the next action reruns pytest, not "set up the environment".
    assert "-m pytest" in str(verdict["next_action"])


def test_a_loading_error_alone_still_reads_not_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("VIRTUAL_ENV", sys.prefix)
    rc, report = _gate_fast(_planted(tmp_path / "loading", failing=False))

    verdict = report["verdict"]
    assert isinstance(verdict, dict)
    # The other tests ran and passed; the missing module is the environment's, so nothing is proven.
    assert verdict["decision"] == "NOT_RUN"
    assert rc == 2
    [step] = [step for step in report["steps"] if step["id"] == "pytest"]  # type: ignore[union-attr]
    assert "2 passed" in step["stdout"]
    assert "no environment of the project's own" in step["environment_problem"]


def test_doctor_reports_the_failing_test_and_the_loading_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("PYTEST_ADDOPTS", raising=False)
    report = run_tools(_planted(tmp_path / "planted"))

    [pytest_run] = [run for run in report.runs if run.tool == "pytest"]
    assert pytest_run.status == "failed"
    failing = [item for item in report.findings if item.tool == "pytest"]
    assert any("test_math" in item.id for item in failing), [item.id for item in failing]
    assert any("test_broken_import" in (item.file or "") for item in failing)


@pytest.mark.parametrize(
    ("args", "output", "expected"),
    [
        (["-q"], "ERROR tests/a.py\nInterrupted: 1 error during collection\n", True),
        (["-q"], "Interrupted: 2 errors during collection\n", True),
        (
            ["-q", "--continue-on-collection-errors"],
            "Interrupted: 1 error during collection",
            False,
        ),
        (["-q"], "1 failed, 1 passed in 0.1s\n", False),
    ],
)
def test_the_rerun_is_only_for_an_interrupted_collection(
    args: list[str], output: str, expected: bool
) -> None:
    rerun = rerun_past_collection_errors(args, output)

    assert (rerun == [*args, "--continue-on-collection-errors"]) if expected else rerun is None
