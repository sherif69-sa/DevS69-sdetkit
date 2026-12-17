"""Every lane returns one honest record shape (plan 3.4, 3.5; Phase 0.10).

Each registered lane runs on three fixture projects: a clean one, one with a planted failing
test, and one whose tool is missing. Every record must hold exactly one of the four statuses,
a `not_run` lane must say how to set it up, every finding must have a location and evidence,
and no lane may read `passed` without running a tool. A new lane passes this before
`register_lane` lets it into the front door.

Until Phase 2 registers the real lanes, a reference lane below (pytest, run the honest way)
proves the harness, and the validator tests prove each rule catches the record that breaks it.
"""

from __future__ import annotations

import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest

import sdetkit.front_door  # noqa: F401  (registers the built-in lanes)
from sdetkit import lanes as lane
from sdetkit.repo_model import build_repo_model
from sdetkit.verdict import NO_SHIP, NOT_RUN, SHIP, build_verdict

CLEAN = {"tests/test_math.py": "def test_add():\n    assert 1 + 1 == 2\n"}
PLANTED = {"tests/test_math.py": "def test_add():\n    assert 2 + 2 == 5\n"}
# The defect each lane must catch (plan 3.8), when it is not a failing test. Credentials are
# assembled at run time, so this file holds none.
PLANTED_FOR = {
    "dependencies": {**CLEAN, "requirements.txt": "idna==3.10\nreqeusts==2.0.0\n"},
    "code_security": {
        **CLEAN,
        "web/config.js": "const k = '" + "AKIA" + "Q7XK2MPL" + "4ZRW9TBN';\n",
    },
}


def _project(root: Path, files: Mapping[str, str]) -> Path:
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return root


def _reference_lane(root: Path, evidence_dir: Path) -> dict[str, Any]:
    """A lane that runs the project's tests and reads their result, as a real lane must."""

    engine = {
        "name": "pytest",
        "version": None,
        "installed": False,
        "install_command": "python -m pip install pytest",
    }
    python = lane.find_tool(sys.executable)
    if python is None:
        return lane.build_lane(
            lane="project_checks",
            status=lane.LANE_NOT_RUN,
            engine=engine,
            evidence_dir=evidence_dir,
            not_run_reason="The project's Python interpreter is not installed here.",
            setup_command=str(engine["install_command"]),
        )
    engine["installed"] = True
    command = [python, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-o", "addopts="]
    run = lane.run_tool(
        command, cwd=root, evidence_dir=evidence_dir, name="pytest", interpreter=python
    )
    if run["rc"] == 0:
        return lane.build_lane(
            lane="project_checks",
            status=lane.PASSED,
            engine=engine,
            evidence_dir=evidence_dir,
            tool_runs=[run],
        )
    output = Path(run["stdout"]).read_text(encoding="utf-8")
    failed = [line for line in output.splitlines() if line.startswith("FAILED ")]
    findings = [
        lane.build_finding(
            severity="blocker",
            location={"command": " ".join(command)},
            message=line,
            evidence=line,
            fix="fix the failing test, then run the verify command",
            verify=f"{python} -m pytest -q {line.split()[1]}",
            rule_id="pytest.failed",
        )
        for line in failed
    ] or [
        lane.build_finding(
            severity="blocker",
            location={"command": " ".join(command)},
            message=f"pytest exited {run['rc']}",
            evidence=output[-2000:] or f"exit code {run['rc']}",
            fix="read the pytest output, then run the verify command",
            verify=" ".join(command),
            rule_id="pytest.error",
        )
    ]
    return lane.build_lane(
        lane="project_checks",
        status=lane.FAILED,
        engine=engine,
        evidence_dir=evidence_dir,
        tool_runs=[run],
        findings=findings,
    )


REFERENCE = lane.Lane(
    id="project_checks",
    applies=lambda _model: True,
    run=lambda _model, ctx: _reference_lane(ctx.root, ctx.evidence_dir),
)


def _lanes() -> list[tuple[str, lane.Lane]]:
    return [("reference", REFERENCE), *sorted(lane.LANES.items())]


FIXTURES = ("clean", "planted_failure", "tool_missing")


def _run_on_fixture(
    runner: lane.Lane, fixture: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[Mapping[str, Any], Path]:
    planted = PLANTED_FOR.get(runner.id, PLANTED)
    root = _project(tmp_path / "project", planted if fixture == "planted_failure" else CLEAN)
    if fixture == "tool_missing":
        monkeypatch.setattr(lane, "find_tool", lambda _name: None)
    evidence = tmp_path / "evidence"
    evidence.mkdir()
    model = build_repo_model(root.resolve())
    context = lane.LaneContext(root=root.resolve(), evidence_dir=evidence)
    return runner.run(model, context), root


@pytest.mark.parametrize("fixture", FIXTURES)
@pytest.mark.parametrize(("name", "runner"), _lanes(), ids=[name for name, _ in _lanes()])
def test_every_lane_keeps_the_contract(
    name: str,
    runner: lane.Lane,
    fixture: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    record, root = _run_on_fixture(runner, fixture, tmp_path, monkeypatch)

    assert record["status"] in lane.STATUSES
    if record["status"] == lane.LANE_NOT_RUN:
        assert record["setup_command"]
    for finding in record["findings"]:
        assert finding["location"]
        assert finding["evidence"]
    if record["status"] == lane.PASSED:
        assert record["tool_runs"]
    assert lane.validate_lane(record, project_root=root) == []


@pytest.mark.parametrize(("name", "runner"), _lanes(), ids=[name for name, _ in _lanes()])
def test_no_lane_passes_a_planted_failure_or_a_missing_tool(
    name: str, runner: lane.Lane, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    planted, _ = _run_on_fixture(runner, "planted_failure", tmp_path / "planted", monkeypatch)
    missing, _ = _run_on_fixture(runner, "tool_missing", tmp_path / "missing", monkeypatch)

    assert planted["status"] != lane.PASSED
    assert missing["status"] == lane.LANE_NOT_RUN


def test_the_reference_lane_reads_each_fixture(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clean, _ = _run_on_fixture(REFERENCE, "clean", tmp_path / "c", monkeypatch)
    planted, _ = _run_on_fixture(REFERENCE, "planted_failure", tmp_path / "p", monkeypatch)

    assert clean["status"] == lane.PASSED
    assert planted["status"] == lane.FAILED
    [finding] = planted["findings"]
    assert "test_add" in finding["message"]
    assert Path(planted["tool_runs"][0]["stdout"]).is_file()


# --- each rule catches the record that breaks it ---------------------------------------------


def _engine() -> dict[str, Any]:
    return {
        "name": "tool",
        "version": "1.0",
        "installed": True,
        "install_command": "pip install tool",
    }


def _run(tmp_path: Path) -> dict[str, Any]:
    return {
        "command": ["tool"],
        "cwd": str(tmp_path),
        "rc": 0,
        "duration": 0.1,
        "stdout": str(tmp_path / "o"),
        "stderr": str(tmp_path / "e"),
        "interpreter": None,
    }


def _finding(**overrides: Any) -> dict[str, Any]:
    fields: dict[str, Any] = {
        "severity": "major",
        "location": {"file": "src/app.py", "line": 3},
        "message": "app.py:3: E1 bad",
        "evidence": "app.py:3: E1 bad",
        "fix": "tool --fix src/app.py",
        "verify": "tool src/app.py",
        "rule_id": "tool.E1",
    }
    fields.update(overrides)
    return lane.build_finding(**fields)


def test_a_conforming_record_has_no_problems(tmp_path: Path) -> None:
    record = lane.build_lane(
        lane="code_security",
        status=lane.FAILED,
        engine=_engine(),
        evidence_dir=tmp_path / "evidence",
        tool_runs=[_run(tmp_path)],
        findings=[_finding(), _finding(severity="minor", fix=None, verify=None)],
    )

    assert lane.validate_lane(record, project_root=tmp_path / "project") == []


@pytest.mark.parametrize(
    ("changes", "problem"),
    [
        ({"status": "pass"}, "status 'pass' is not one of"),
        ({"lane": "fix"}, "lane 'fix' is not a lane id"),
        ({"status": lane.PASSED, "tool_runs": [], "findings": []}, "a passed lane ran no tool"),
        ({"status": lane.LANE_NOT_RUN}, "a not_run lane has no not_run_reason"),
        (
            {"status": lane.LANE_NOT_RUN, "not_run_reason": "pytest is not installed."},
            "a not_run lane has no setup_command",
        ),
        (
            {"not_run_reason": "mypy did not run: mypy is not installed."},
            "a lane that names what did not run has no setup_command",
        ),
        ({"tool_runs": [{"command": ["tool"]}]}, "tool_runs[0] lacks cwd, rc"),
        ({"engine": {"name": "tool"}}, "engine lacks version, installed, install_command"),
        ({"evidence_dir": ""}, "evidence_dir is empty"),
    ],
)
def test_the_lane_validator_catches_each_broken_rule(
    tmp_path: Path, changes: dict[str, Any], problem: str
) -> None:
    record = lane.build_lane(
        lane="dependencies",
        status=lane.FAILED,
        engine=_engine(),
        evidence_dir=tmp_path / "evidence",
        tool_runs=[_run(tmp_path)],
        findings=[_finding()],
    )
    record.update(changes)

    assert any(problem in found for found in lane.validate_lane(record))


def test_evidence_inside_the_project_breaks_the_contract(tmp_path: Path) -> None:
    record = lane.build_lane(
        lane="repo_health",
        status=lane.PASSED,
        engine=_engine(),
        evidence_dir=tmp_path / ".sdetkit" / "evidence",
        tool_runs=[_run(tmp_path)],
    )

    assert lane.validate_lane(record, project_root=tmp_path) == [
        "evidence_dir is inside the project tree"
    ]


@pytest.mark.parametrize(
    ("overrides", "problem"),
    [
        ({"location": {}}, "location is empty"),
        ({"location": {"file": "src/app.py"}}, "location is empty"),
        ({"location": {"package": "requests", "version": ""}}, "location is empty"),
        ({"evidence": ""}, "evidence is empty"),
        ({"message": " "}, "message is empty"),
        ({"rule_id": ""}, "rule_id is empty"),
        ({"severity": "high"}, "severity 'high' is not one of"),
        ({"fix": None, "verify": None}, "only a minor finding may leave it out"),
        ({"verify": None}, "fix is set but verify is missing"),
    ],
)
def test_the_finding_validator_catches_each_broken_rule(
    overrides: dict[str, Any], problem: str
) -> None:
    problems = lane.validate_finding(_finding(**overrides))

    assert any(problem in found for found in problems), problems


def test_every_location_shape_is_accepted() -> None:
    for location in (
        {"file": "a.py", "line": 1},
        {"package": "requests", "version": "2.0.0"},
        {"command": "pytest -q"},
    ):
        assert lane.validate_finding(_finding(location=location)) == []


def test_only_a_lane_id_can_be_registered(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(lane, "LANES", {})

    with pytest.raises(ValueError, match="unknown lane id 'fix'"):
        lane.register_lane(lane.Lane(id="fix", applies=REFERENCE.applies, run=REFERENCE.run))
    lane.register_lane(REFERENCE)

    assert lane.LANES == {"project_checks": REFERENCE}


# --- the verdict carries the lanes ------------------------------------------------------------


def test_a_lane_that_did_not_run_turns_ship_into_not_run(tmp_path: Path) -> None:
    passed = lane.build_lane(
        lane="project_checks",
        status=lane.PASSED,
        engine=_engine(),
        evidence_dir=tmp_path,
        tool_runs=[_run(tmp_path)],
    )
    skipped = lane.build_lane(
        lane="dependencies",
        status=lane.LANE_NOT_RUN,
        engine={**_engine(), "installed": False},
        evidence_dir=tmp_path,
        not_run_reason="The OSV database is not downloaded.",
        setup_command="sdetkit deps fetch-osv",
    )
    verdict = build_verdict(source="front-door", decision=SHIP)

    extended = lane.extend_verdict(verdict, [passed, skipped], surviving_mutants=[{"id": "m1"}])

    assert extended["schema_version"] == "sdetkit.verdict.v1"
    assert extended["decision"] == NOT_RUN
    assert extended["next_action"] == "sdetkit deps fetch-osv"
    assert extended["not_tested"] == [
        {
            "lane": "dependencies",
            "reason": "The OSV database is not downloaded.",
            "setup_command": "sdetkit deps fetch-osv",
        }
    ]
    assert [item["lane"] for item in extended["lanes"]] == ["project_checks", "dependencies"]
    assert extended["surviving_mutants"] == [{"id": "m1"}]


def test_a_failed_lane_lists_the_part_that_did_not_run_as_not_tested(tmp_path: Path) -> None:
    """A real failure outranks a missing tool (plan 3.3), but the check that did not run must
    still be named, with its setup command, or the report would hide that it never ran."""
    failed = lane.build_lane(
        lane="project_checks",
        status=lane.FAILED,
        engine=_engine(),
        evidence_dir=tmp_path,
        tool_runs=[_run(tmp_path)],
        findings=[_finding(severity="blocker")],
        not_run_reason="mypy did not run against this repository: mypy is not installed.",
        setup_command="uv sync --group mypy && python -m sdetkit gate fast",
    )

    extended = lane.extend_verdict(build_verdict(source="front-door", decision=SHIP), [failed])

    assert lane.validate_lane(failed) == []
    assert extended["decision"] == NO_SHIP
    assert extended["next_action"] == "tool --fix src/app.py"
    assert extended["not_tested"] == [
        {
            "lane": "project_checks",
            "reason": "mypy did not run against this repository: mypy is not installed.",
            "setup_command": "uv sync --group mypy && python -m sdetkit gate fast",
        }
    ]


def test_lanes_never_soften_a_failing_verdict(tmp_path: Path) -> None:
    passed = lane.build_lane(
        lane="flakiness",
        status=lane.PASSED,
        engine=_engine(),
        evidence_dir=tmp_path,
        tool_runs=[_run(tmp_path)],
    )
    verdict = build_verdict(source="gate", decision=NO_SHIP, reasons=["step failed: pytest"])

    extended = lane.extend_verdict(verdict, [passed])

    assert extended["decision"] == NO_SHIP
    assert extended["reasons"] == ["step failed: pytest"]
    assert extended["not_tested"] == []


def test_a_failed_lane_reads_no_ship_with_its_fix(tmp_path: Path) -> None:
    failed = lane.build_lane(
        lane="code_security",
        status=lane.FAILED,
        engine=_engine(),
        evidence_dir=tmp_path,
        tool_runs=[_run(tmp_path)],
        findings=[_finding()],
    )

    verdict = lane.lane_verdict(failed)

    assert verdict["decision"] == NO_SHIP
    assert verdict["source"] == "lane:code_security"
    assert verdict["next_action"] == "tool --fix src/app.py"
