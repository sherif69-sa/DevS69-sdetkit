"""The `flakiness` lane: `sdetkit flake-hunter` as a lane (PRODUCT_PLAN.md 2.2, 3.8).

flake-hunter runs the pytest suite five times: as collected, reversed, then shuffled. A test
that fails in some runs is a major finding at its `def` line, and the lane reads `review`; a
suite that fails in every run is a blocker; a suite that does not finish in another order is a
major finding; a suite it cannot run, or that does not finish as collected, is `not_run`, never
a pass.
"""

from __future__ import annotations

import json
import subprocess
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import pytest

from sdetkit import lanes as lane
from sdetkit.front_door import attack, flakiness
from tests.planted_matrix import _ORDER_DEPENDENT, build

# Waits for an event only the other test sets: as collected it finishes at once; reversed, the
# waiting test runs first and blocks until the run is stopped.
_HANGS_REVERSED = (
    "import threading\n\nREADY = threading.Event()\n\n\n"
    "def test_sets_up() -> None:\n    READY.set()\n\n\n"
    "def test_waits_for_it() -> None:\n    assert READY.wait(timeout=300)\n"
)


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("SDETKIT_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setattr(lane, "LANES", {flakiness.LANE_ID: flakiness.LANE})
    return build(tmp_path / "project", None)


def _record(root: Path) -> dict[str, Any]:
    result = lane.run_lanes(root)
    assert result.records, result.not_applicable
    return dict(result.records[0])


def test_an_order_dependent_test_reads_review_at_its_def_line(project: Path) -> None:
    (project / "tests" / "test_state.py").write_text(_ORDER_DEPENDENT, encoding="utf-8")

    record = _record(project)

    assert record["status"] == "review"
    [finding] = record["findings"]
    assert finding["rule_id"] == "flakiness.flaky_test"
    assert finding["severity"] == "major"
    assert finding["location"] == {"file": "tests/test_state.py", "line": 8}
    assert finding["message"].startswith("tests/test_state.py::test_uses_setup failed in ")
    assert "run 2 (reversed)" in finding["evidence"]
    assert "fixture" in finding["fix"]


def test_a_suite_that_passes_in_every_order_passes(project: Path) -> None:
    record = _record(project)

    assert (record["status"], record["findings"]) == ("passed", [])
    report = json.loads(
        (Path(record["evidence_dir"]) / "flake-hunter.json").read_text(encoding="utf-8")
    )
    assert [run["order"] for run in report["runs"]][:2] == [None, "reversed"]


def test_a_suite_that_always_fails_is_a_blocker(project: Path) -> None:
    (project / "tests" / "test_add.py").write_text(
        "def test_add() -> None:\n    assert 1 == 2\n", encoding="utf-8"
    )

    record = _record(project)

    assert record["status"] == "failed"
    assert [f["rule_id"] for f in record["findings"]] == ["flakiness.always_fails"]


def test_a_suite_that_hangs_in_another_order_reads_review_never_ship(
    project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Before, the reversed run that did not finish was "not counted": the lane passed with a
    # minor finding that advised a longer --timeout, and attack read SHIP with exit 0.
    (project / "tests" / "test_wait.py").write_text(_HANGS_REVERSED, encoding="utf-8")
    monkeypatch.setattr(flakiness, "RUNS", 2)
    monkeypatch.setattr(flakiness, "RUN_TIMEOUT", 10)
    out = tmp_path / "attack.json"

    code = attack.main(["--root", str(project), "--lane", "flakiness", "--format", "json",
                        "--out", str(out)])  # fmt: skip

    report = json.loads(out.read_text(encoding="utf-8"))
    assert (code, report["decision"]) == (1, "REVIEW")
    [record] = report["lanes"]
    assert record["status"] == "review"
    [finding] = record["findings"]
    assert (finding["rule_id"], finding["severity"]) == ("flakiness.does_not_finish", "major")
    assert finding["message"].startswith(
        "The tests did not finish in 1 of 2 runs: run 2 (reversed); as collected they finished in "
    )
    assert finding["evidence"] == "run 2 (reversed): stopped at the 10-s limit"
    # The command that replays that order, and the whole check once it is fixed.
    assert finding["location"] == {
        "command": "python -m sdetkit flake-hunter --repo-root . --runs 2 --timeout 10"
    }
    assert finding["verify"] == "python -m sdetkit flake-hunter --repo-root . --runs 2 --timeout 10"
    assert "timeout" not in finding["fix"]


def test_a_suite_that_does_not_finish_as_collected_is_not_tested_with_a_command_to_run(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (project / "tests" / "test_slow.py").write_text(
        "import time\n\n\ndef test_slow() -> None:\n    time.sleep(60)\n", encoding="utf-8"
    )
    monkeypatch.setattr(flakiness, "RUN_TIMEOUT", 2)

    record = _record(project)

    assert record["status"] == "not_run"
    # The limit, not the measured seconds: the reason reads the same on every run.
    assert record["not_run_reason"] == (
        "The tests did not finish as collected within 2 s: run 1 was stopped at that limit, so "
        "no other order could be compared with them."
    )
    assert record["setup_command"] == (
        "python -m sdetkit flake-hunter --repo-root . --runs 5 --timeout 2"
    )
    report = json.loads(
        (Path(record["evidence_dir"]) / "flake-hunter.json").read_text(encoding="utf-8")
    )
    # Nothing to compare another order with, so no other order ran.
    assert [run["run"] for run in report["runs"]] == [1]


def _tool_result(command: Sequence[str], kwargs: Mapping[str, Any], rc: int) -> dict[str, Any]:
    return {
        "command": list(command),
        "cwd": str(kwargs["cwd"]),
        "rc": rc,
        "duration": 1.0,
        "stdout": "",
        "stderr": "",
        "interpreter": kwargs.get("interpreter"),
    }


def _hunt_report(
    monkeypatch: pytest.MonkeyPatch,
    verdict: str,
    runs: Sequence[Mapping[str, Any]],
    planned: int,
    *,
    rc: int = 0,
) -> None:
    """flake-hunter's run is replaced by one that writes this report."""

    def run_tool(command: Sequence[str], **kwargs: Any) -> dict[str, Any]:
        out = Path(command[list(command).index("--out") + 1])
        report = {
            "verdict": verdict,
            "ok": verdict == "deterministic",
            "runs": list(runs),
            "runs_planned": planned,
            "runs_completed": sum(not run.get("timed_out") for run in runs),
            "reasons": [verdict],
        }
        out.write_text(json.dumps(report), encoding="utf-8")
        return _tool_result(command, kwargs, rc)

    monkeypatch.setattr(lane, "run_tool", run_tool)


def _run(number: int, order: str | None, **extra: Any) -> dict[str, Any]:
    return {"run": number, "order": order, "duration": 1.5, "passed": True, **extra}


def _passing_runs() -> list[dict[str, Any]]:
    return [_run(1, None), _run(2, "reversed"), *(_run(n, f"shuffled:{n}") for n in (3, 4, 5))]


def test_a_report_that_calls_a_hang_deterministic_still_reads_review(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The lane reads the runs, not just the verdict word: this is the report that read SHIP.
    runs = [_run(1, None), _run(2, "reversed", passed=False, timed_out=True, duration=600.0),
            _run(3, "shuffled:1"), _run(4, "shuffled:2"), _run(5, "shuffled:3")]  # fmt: skip
    _hunt_report(monkeypatch, "deterministic", runs, 5)

    record = _record(project)

    assert record["status"] == "review"
    assert [f["rule_id"] for f in record["findings"]] == ["flakiness.does_not_finish"]


def test_a_hunt_that_ran_fewer_runs_than_planned_is_not_tested(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _hunt_report(monkeypatch, "deterministic", [_run(1, None), _run(2, "reversed")], 5)

    record = _record(project)

    assert record["status"] == "not_run"
    assert "2 of its 5 runs" in record["not_run_reason"]
    assert record["setup_command"].startswith("python -m sdetkit flake-hunter --repo-root . ")


def test_a_hunt_whose_every_planned_run_passed_passes(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runs = _passing_runs()
    _hunt_report(monkeypatch, "deterministic", runs, 5)

    record = _record(project)

    assert (record["status"], record["findings"]) == ("passed", [])


# The runs are the project's own pytest run: its options and its test script's environment, as
# gate fast (project_checks) runs it (Q13, planned PR 2).


def _set_addopts(root: Path, options: str, markers: str = "") -> None:
    pyproject = root / "pyproject.toml"
    pyproject.write_text(
        pyproject.read_text(encoding="utf-8").replace(
            'testpaths = ["tests"]\n',
            f'testpaths = ["tests"]\naddopts = {json.dumps(options)}\n{markers}',
        ),
        encoding="utf-8",
    )


def test_the_test_scripts_environment_reaches_every_run(project: Path) -> None:
    # typer: flake-hunter dropped the exports of scripts/test.sh that gate fast applies, its
    # tests failed in all 5 runs, and the lane read a false blocker.
    (project / "scripts").mkdir()
    (project / "scripts" / "test.sh").write_text(
        '#!/usr/bin/env bash\nset -e\nexport SYNTH_OUTPUT=plain\npytest "$@"\n', encoding="utf-8"
    )
    (project / "tests" / "test_output.py").write_text(
        "import os\n\n\ndef test_plain_output() -> None:\n"
        "    assert os.environ.get('SYNTH_OUTPUT') == 'plain'\n",
        encoding="utf-8",
    )

    record = _record(project)

    assert (record["status"], record["findings"]) == ("passed", [])
    [run] = record["tool_runs"]
    assert run["pytest"]["env_from"] == "scripts/test.sh"
    assert run["pytest"]["env"] == ["SYNTH_OUTPUT"]


def test_the_projects_addopts_keep_its_slow_tests_out_of_the_runs(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # click: `-o addopts=` brought back the stress tests its addopts deselect, and 3 runs timed
    # out at 600 s each.
    monkeypatch.setattr(flakiness, "RUNS", 2)
    monkeypatch.setattr(flakiness, "RUN_TIMEOUT", 10)
    _set_addopts(project, "-m 'not stress'", 'markers = ["stress: slow tests"]\n')
    (project / "tests" / "test_stress.py").write_text(
        "import time\n\nimport pytest\n\n\n@pytest.mark.stress\n"
        "def test_stress() -> None:\n    time.sleep(60)\n",
        encoding="utf-8",
    )

    record = _record(project)

    assert (record["status"], record["findings"]) == ("passed", [])
    [run] = record["tool_runs"]
    # Both test_add and test_login run. Only the stress test is deselected.
    assert [(r["selected"], r["deselected"]) for r in run["pytest"]["runs"]] == [(2, 1), (2, 1)]


def test_an_order_dependent_test_reads_review_when_the_project_runs_its_tests_in_parallel(
    project: Path,
) -> None:
    # Kept as written, `-n 2` would run the tests in worker processes, in no order the lane
    # names: the order-dependent test could pass in every run.
    _set_addopts(project, "-n 2")
    (project / "tests" / "test_state.py").write_text(_ORDER_DEPENDENT, encoding="utf-8")

    record = _record(project)

    assert record["status"] == "review"
    [finding] = record["findings"]
    assert finding["rule_id"] == "flakiness.flaky_test"
    assert "run 2 (reversed)" in finding["evidence"]


def test_a_failing_run_leaves_the_project_as_it_was(project: Path) -> None:
    # attrs: flake-hunter wrote its replay capsule into the clone (.sdetkit/capsules), and
    # attack --profile release then saw a changed tree.
    (project / "tests" / "test_add.py").write_text(
        "def test_add() -> None:\n    assert 1 == 2\n", encoding="utf-8"
    )
    git = ["git", "-c", "user.email=t@example.invalid", "-c", "user.name=t"]
    subprocess.run([*git, "commit", "-qam", "break it"], cwd=project, check=True)

    record = _record(project)

    assert record["status"] == "failed"
    assert not (project / ".sdetkit").exists()
    status = subprocess.run(
        ["git", "status", "--porcelain", "--ignored", "--untracked-files=all"],
        cwd=project, capture_output=True, text=True, check=True,
    ).stdout  # fmt: skip
    assert [line for line in status.splitlines() if "cache" not in line] == []
    evidence = Path(record["evidence_dir"])
    report = json.loads((evidence / "flake-hunter.json").read_text(encoding="utf-8"))
    capsule = Path(report["replay_capsule"])
    assert capsule.parent == evidence / "capsules" and capsule.is_file()


def test_a_suite_flake_hunter_cannot_run_is_not_tested(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SDETKIT_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setattr(lane, "LANES", {flakiness.LANE_ID: flakiness.LANE})
    root = tmp_path / "web"
    root.mkdir()
    (root / "package.json").write_text(
        json.dumps({"name": "web", "scripts": {"test": "vitest run"}}), encoding="utf-8"
    )
    (root / "index.test.js").write_text("test('x', () => {});\n", encoding="utf-8")

    record = _record(root)

    assert record["status"] == "not_run"
    assert "vitest is not installed" in record["not_run_reason"]


def test_a_project_without_tests_does_not_apply(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(lane, "LANES", {flakiness.LANE_ID: flakiness.LANE})
    root = tmp_path / "docs"
    root.mkdir()
    (root / "README.md").write_text("# docs\n", encoding="utf-8")

    assert lane.run_lanes(root).not_applicable == ["flakiness"]


@pytest.mark.parametrize("profile", ["default", "release"])
@pytest.mark.parametrize("rc", [0, 2])
def test_second_hunt_without_a_report_never_reuses_a_pass(
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
    profile: str,
    rc: int,
) -> None:
    runs = _passing_runs()
    _hunt_report(monkeypatch, "deterministic", runs, 5)
    first = attack.build_report(project, only=["flakiness"], profile=profile)
    assert first["decision"] == "SHIP"

    def no_report(command: Sequence[str], **kwargs: Any) -> dict[str, Any]:
        return _tool_result(command, kwargs, rc)

    monkeypatch.setattr(lane, "run_tool", no_report)
    second = attack.build_report(project, only=["flakiness"], profile=profile)
    [record] = second["lanes"]
    assert (second["decision"], record["status"]) == ("NOT_RUN", "not_run")
    assert "wrote no report" in record["not_run_reason"]
    assert record["tool_runs"][0]["rc"] == rc


@pytest.mark.parametrize("problem", ["failed_run", "duplicate_run", "tool_error", "short_plan"])
def test_a_deterministic_label_is_not_enough_to_pass(
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
    problem: str,
) -> None:
    runs = _passing_runs()
    if problem == "failed_run":
        runs[1]["passed"] = False
    if problem == "duplicate_run":
        runs[3] = runs[2]
    if problem == "short_plan":
        runs.pop()
    _hunt_report(
        monkeypatch, "deterministic", runs, len(runs), rc=1 if problem == "tool_error" else 0
    )

    record = _record(project)
    assert record["status"] == "not_run"
    assert record["setup_command"].startswith("python -m sdetkit flake-hunter")


def test_parallel_hunt_cannot_supply_the_current_report(
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runs = _passing_runs()
    _hunt_report(monkeypatch, "deterministic", runs, 5)
    other = lane.run_tool

    def interrupted(command: Sequence[str], **kwargs: Any) -> dict[str, Any]:
        # Another process finishes a good run in the same evidence directory.
        with monkeypatch.context() as nested:
            nested.setattr(lane, "run_tool", other)
            assert _record(project)["status"] == "passed"
        return _tool_result(command, kwargs, 0)

    monkeypatch.setattr(lane, "run_tool", interrupted)
    assert _record(project)["status"] == "not_run"
