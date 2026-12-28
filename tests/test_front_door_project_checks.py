"""The `project_checks` lane: `gate fast` wrapped as a lane (PRODUCT_PLAN.md 2.2).

The lane runs `sdetkit gate fast` on the project, the way a person would, and reads its report:
SHIP is `passed`, NO_SHIP `failed` with one finding per failed step (its output as evidence, its
own command to verify), REVIEW `review`, and NOT_RUN, or no report at all, `not_run` with the
reason. It adds no checks of its own.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

import sdetkit.front_door  # noqa: F401  (registers the built-in lanes)
from sdetkit import lanes as lane
from sdetkit.front_door import attack, project_checks
from sdetkit.repo_model import build_repo_model
from sdetkit.verdict import SHIP, build_verdict


def _project(root: Path, test_body: str) -> Path:
    (root / "tests").mkdir(parents=True)
    (root / "tests" / "test_math.py").write_text(
        f"def test_add():\n    {test_body}\n", encoding="utf-8"
    )
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    return root.resolve()


def _run(root: Path, tmp_path: Path) -> dict:
    evidence = tmp_path / "evidence"
    evidence.mkdir()
    ctx = lane.LaneContext(root=root, evidence_dir=evidence)
    return dict(project_checks.LANE.run(build_repo_model(root), ctx))


@pytest.fixture(autouse=True)
def own_cache(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("SDETKIT_CACHE_DIR", str(tmp_path / "cache"))


def test_it_is_registered_as_project_checks() -> None:
    assert lane.LANES["project_checks"] is project_checks.LANE


def test_it_applies_to_a_project_with_code_and_not_to_an_empty_folder(tmp_path: Path) -> None:
    code = _project(tmp_path / "code", "assert 1 + 1 == 2")
    empty = tmp_path / "empty"
    empty.mkdir()

    assert project_checks.LANE.applies(build_repo_model(code)) is True
    assert project_checks.LANE.applies(build_repo_model(empty.resolve())) is False


def test_a_failing_test_reads_failed_with_its_output_and_verify_command(tmp_path: Path) -> None:
    root = _project(tmp_path / "project", "assert 2 + 2 == 5")

    record = _run(root, tmp_path)

    assert lane.validate_lane(record, project_root=root) == []
    assert record["status"] == lane.FAILED
    [finding] = record["findings"]
    assert finding["rule_id"] == "gate_fast.pytest"
    assert finding["severity"] == "blocker"
    assert "assert 2 + 2 == 5" in finding["evidence"]
    assert "pytest" in finding["verify"] and "test_add" in finding["verify"]
    assert record["tool_runs"][0]["command"][-2:] == [
        "--out",
        str(tmp_path / "evidence" / "gate-fast.json"),
    ]


def test_a_passing_project_reads_passed_with_the_run_that_proved_it(tmp_path: Path) -> None:
    root = _project(tmp_path / "project", "assert 1 + 1 == 2")

    record = _run(root, tmp_path)

    assert lane.validate_lane(record, project_root=root) == []
    assert record["status"] == lane.PASSED
    assert record["findings"] == []
    assert record["tool_runs"][0]["command"][2:5] == ["sdetkit", "gate", "fast"]


def test_gate_fast_that_writes_no_report_reads_not_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _project(tmp_path / "project", "assert 1 + 1 == 2")
    real = lane.run_tool

    def no_report(command, **kwargs):
        return real(["git", "--version"], **kwargs)

    monkeypatch.setattr(lane, "run_tool", no_report)

    record = _run(root, tmp_path)

    assert record["status"] == lane.LANE_NOT_RUN
    assert "no report" in record["not_run_reason"]
    assert record["setup_command"]
    assert lane.validate_lane(record, project_root=root) == []


def test_run_lanes_reports_the_failure(tmp_path: Path) -> None:
    root = _project(tmp_path / "project", "assert 2 + 2 == 5")

    result = lane.run_lanes(root)

    record = next(r for r in result.records if r["lane"] == "project_checks")
    assert record["status"] == lane.FAILED


def test_the_evidence_keeps_the_failure_past_long_warnings() -> None:
    # CI's pytest wrote a long deprecation warning to stderr and a long warnings summary before
    # its short summary: the failure itself must still be in the evidence.
    stdout = (
        "F\n" + "=" * 30 + " FAILURES " + "=" * 30 + "\n"
        "    def test_add():\n>       assert 2 + 2 == 5\nE       assert 4 == 5\n"
        + "warnings summary: "
        + "x" * 5000
        + "\n"
        + "FAILED tests/test_math.py::test_add - assert 4 == 5\n1 failed in 0.01s"
    )
    step = {"id": "pytest", "rc": 1, "stdout": stdout, "stderr": "DeprecationWarning " * 500}

    evidence = project_checks._evidence(step)

    assert "assert 2 + 2 == 5" in evidence
    assert "1 failed" in evidence
    assert "DeprecationWarning" not in evidence
    assert len(evidence) <= 2100


# What `gate fast` reports when ruff fails: its next action is the command that shows it again.
_RUFF_FAILED = {
    "verdict": {"decision": "NO_SHIP", "next_action": "cd /repo && python -m ruff check ."},
    "steps": [
        {
            "id": "ruff",
            "ok": False,
            "rc": 1,
            "cmd": ["python", "-m", "ruff", "check", "."],
            "stdout": "E501 line too long",
        },
        {"id": "pytest", "ok": True, "rc": 0, "cmd": ["python", "-m", "pytest", "-q"]},
    ],
}


def test_the_fix_names_the_failed_step_in_plain_words() -> None:
    [finding] = project_checks._findings(_RUFF_FAILED)

    assert finding["fix"] == "Fix what ruff reports, then run the verify command."
    assert finding["verify"] == "cd /repo && python -m ruff check ."
    assert finding["location"] == {"command": "python -m ruff check ."}


def test_the_attack_report_reads_the_fix_as_a_sentence_and_the_commands_as_code() -> None:
    record = {
        "lane": "project_checks",
        "status": lane.FAILED,
        "findings": project_checks._findings(_RUFF_FAILED),
    }
    base = build_verdict(source="attack", decision=SHIP, reasons=[], next_action="")

    lines = attack.render_markdown(lane.extend_verdict(base, [record])).splitlines()

    assert "- next: Fix what ruff reports, then run the verify command." in lines
    assert "- **project_checks**: ruff failed (exit code 1) (`python -m ruff check .`)" in lines
    assert "  - fix: Fix what ruff reports, then run the verify command." in lines
    assert "  - verify: `cd /repo && python -m ruff check .`" in lines
