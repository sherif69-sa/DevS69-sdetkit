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
from sdetkit.security import safe_path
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


def _private_report_path(evidence: Path, filename: str) -> Path:
    report = safe_path(evidence, filename)
    assert str(report) == filename
    assert report.name == "gate-fast.json"
    assert report.parent.parent == evidence
    return report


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
    out_flag, filename = record["tool_runs"][0]["command"][-2:]
    assert out_flag == "--out"
    report_path = _private_report_path(tmp_path / "evidence", filename)
    assert not report_path.parent.exists()
    assert (tmp_path / "evidence" / "gate-fast.json").is_file()


def test_a_passing_project_reads_passed_with_the_run_that_proved_it(tmp_path: Path) -> None:
    root = _project(tmp_path / "project", "assert 1 + 1 == 2")

    record = _run(root, tmp_path)

    assert lane.validate_lane(record, project_root=root) == []
    assert record["status"] == lane.PASSED
    assert record["findings"] == []
    assert record["tool_runs"][0]["command"][2:5] == ["sdetkit", "gate", "fast"]


@pytest.mark.parametrize("profile", ["default", "release"])
@pytest.mark.parametrize("failure", ["interrupted", "concurrent", "bad_exit"])
def test_gate_fast_must_supply_its_own_passing_report(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, profile: str, failure: str
) -> None:
    root = _project(tmp_path / "project", "assert 1 + 1 == 2")
    evidence = tmp_path / "evidence"

    def check() -> dict:
        return attack.build_report(
            root, only=["project_checks"], profile=profile, evidence_dir=evidence
        )

    assert check()["decision"] == "SHIP"
    public = evidence / "project_checks" / "gate-fast.json"
    old = public.read_bytes()
    real = lane.run_tool

    def interrupted(command, **kwargs):
        if failure == "concurrent":
            # Another invocation finishes successfully while this one is running.
            public.write_bytes(old)
            return real(["git", "--version"], **kwargs)
        if failure == "bad_exit":
            filename = command[command.index("--out") + 1]
            _private_report_path(public.parent, filename).write_bytes(old)
        return real([command[0], "-c", "raise SystemExit(2)"], **kwargs)

    monkeypatch.setattr(lane, "run_tool", interrupted)
    report = check()
    [record] = report["lanes"]
    assert (report["decision"], record["status"]) == ("NOT_RUN", "not_run")
    assert record["not_run_reason"] and record["setup_command"]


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


# What `gate fast` reports when ruff fails and mypy could not run (it is not installed).
MYPY_SETUP = "uv sync --group mypy && python -m sdetkit gate fast"
MYPY_PROBLEM = (
    "mypy is not installed in the project's environment (/r/.venv/bin/python), which ran it; "
    "install mypy in the project's environment: uv sync --group mypy"
)
_MYPY_NOT_RUN = {
    "id": "mypy",
    "ok": False,
    "rc": None,
    "cmd": ["python", "-m", "mypy", "src"],
    "stdout": "",
    "stderr": MYPY_PROBLEM,
    "environment_problem": MYPY_PROBLEM,
    "next_command": MYPY_SETUP,
}
_RUFF_FAILS_AND_MYPY_DID_NOT_RUN = {
    "verdict": {
        "decision": "NO_SHIP",
        "next_action": "cd /r && python -m ruff check .",
        "reasons": [
            "step failed: ruff",
            f"mypy did not run against this repository: {MYPY_PROBLEM}",
        ],
    },
    "steps": [
        {
            "id": "ruff",
            "ok": False,
            "rc": 1,
            "cmd": ["python", "-m", "ruff", "check", "."],
            "stdout": "src/app.py:1:8: F401 [*] `os` imported but unused",
        },
        _MYPY_NOT_RUN,
    ],
}


def _lane_on_report(
    report: dict, root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> dict:
    """The lane's record for a `gate fast` report, as if gate fast had written it."""

    from sdetkit.front_door import common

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
        common, "run_report", lambda ctx, args, name: (tool_run, tool_run["command"], report)
    )
    ctx = lane.LaneContext(root=root, evidence_dir=evidence)
    return dict(project_checks.LANE.run(build_repo_model(root), ctx))


def test_a_step_that_could_not_run_is_never_a_blocker_but_is_listed_as_not_tested(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sdetkit.verdict import NO_SHIP, SHIP, build_verdict

    root = _project(tmp_path / "project", "assert 1 + 1 == 2")

    record = _lane_on_report(_RUFF_FAILS_AND_MYPY_DID_NOT_RUN, root, tmp_path, monkeypatch)

    assert lane.validate_lane(record, project_root=root) == []
    assert record["status"] == lane.FAILED
    # mypy checked nothing, so nothing in the code failed it: it read "mypy failed (exit code
    # None)" as a second blocker.
    [finding] = record["findings"]
    assert (finding["rule_id"], finding["severity"]) == ("gate_fast.ruff", "blocker")
    assert record["not_run_reason"] == f"mypy did not run against this repository: {MYPY_PROBLEM}"
    assert record["setup_command"] == MYPY_SETUP
    # The merged report keeps NO_SHIP from the real failure and lists mypy as not tested.
    base = build_verdict(source="attack", decision=SHIP, reasons=[], next_action="")
    verdict = lane.extend_verdict(base, [record])
    assert verdict["decision"] == NO_SHIP
    assert verdict["not_tested"] == [
        {
            "lane": "project_checks",
            "reason": record["not_run_reason"],
            "setup_command": MYPY_SETUP,
        }
    ]


def test_a_report_whose_only_failures_could_not_run_reads_not_run_with_its_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _project(tmp_path / "project", "assert 1 + 1 == 2")
    report = {
        "verdict": {
            "decision": "NOT_RUN",
            "next_action": MYPY_SETUP,
            "reasons": [f"mypy did not run against this repository: {MYPY_PROBLEM}"],
        },
        "steps": [_MYPY_NOT_RUN],
    }

    record = _lane_on_report(report, root, tmp_path, monkeypatch)

    assert lane.validate_lane(record, project_root=root) == []
    assert (record["status"], record["findings"]) == (lane.LANE_NOT_RUN, [])
    assert record["setup_command"] == MYPY_SETUP
    assert MYPY_PROBLEM in record["not_run_reason"]


def test_a_planted_unused_import_with_mypy_missing_reads_failed_with_the_ruff_finding_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import json

    from sdetkit import gate
    from sdetkit.verdict import NO_SHIP

    root = _project(tmp_path / "project", "assert 1 + 1 == 2")
    (root / "pyproject.toml").write_text(
        '[project]\nname = "app"\nversion = "1.0"\n\n[tool.ruff]\n\n[tool.mypy]\n'
    )
    (root / "app.py").write_text("import os\n")
    monkeypatch.delenv("VIRTUAL_ENV", raising=False)
    monkeypatch.delenv("PRE_COMMIT", raising=False)
    real_run = gate._run

    def mypy_missing(cmd: list[str], cwd: Path, env: dict[str, str] | None = None) -> dict:
        if cmd[1:3] == ["-m", "mypy"]:
            return {
                "cmd": cmd,
                "rc": 1,
                "ok": False,
                "duration_ms": 1,
                "stdout": "",
                "stderr": f"{cmd[0]}: No module named mypy\n",
            }
        return real_run(cmd, cwd, env)

    monkeypatch.setattr(gate, "_run", mypy_missing)
    rc = gate.main(["fast", "--root", str(root), "--format", "json", "--only", "ruff,mypy"])
    report = json.loads(capsys.readouterr().out)
    assert (rc, report["verdict"]["decision"]) == (2, NO_SHIP)

    record = _lane_on_report(report, root, tmp_path, monkeypatch)

    assert record["status"] == lane.FAILED
    assert [finding["rule_id"] for finding in record["findings"]] == ["gate_fast.ruff"]
    assert "F401" in record["findings"][0]["evidence"]
    assert record["not_run_reason"].startswith("mypy did not run against this repository: ")
    assert record["setup_command"].endswith(
        ".venv/bin/python -m pip install mypy && python -m sdetkit gate fast"
    )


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
