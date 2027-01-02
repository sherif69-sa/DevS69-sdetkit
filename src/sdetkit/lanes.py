"""The records every lane returns, and the checks that keep a lane honest (plan 3.4, 3.5).

A lane is one direction sdetkit checks a project from (its own checks, test strength,
dependencies, ...). Every lane returns a `sdetkit.lane.v1` record holding its status, the
tools it ran and the `sdetkit.finding.v1` findings they produced. `validate_lane` lists every
way a record breaks the contract; a lane enters `LANES` only through `register_lane`, and
`tests/test_lanes_contract.py` runs every registered lane on a clean project, one with a
planted failure and one with its tool missing.

A lane says whether it applies to a project (`applies(repo_model)`) and runs from that model
(`run(repo_model, ctx)`, plan 2.1). `run_lanes` builds the model once, runs every registered
lane that applies, in the order of `LANE_IDS`, and lists the ones that do not apply. A lane that
crashes, or returns a record that breaks the contract, reads `not_run` with the reason.

Lanes resolve their tools through `find_tool`, so the conformance test can take a tool away.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .verdict import NO_SHIP, NOT_RUN, REVIEW, SHIP, build_verdict, combine_verdicts

if TYPE_CHECKING:
    from .repo_model import RepoModel

LANE_SCHEMA = "sdetkit.lane.v1"
FINDING_SCHEMA = "sdetkit.finding.v1"

# The eleven lanes that run (plan 3.1). `fix` is not one: it is each finding's fix and verify.
LANE_IDS = (
    "project_checks",
    "test_strength",
    "test_integrity",
    "flakiness",
    "code_security",
    "dependencies",
    "install",
    "ci_failure",
    "repo_health",
    "running_app",
    "database",
)

PASSED = "passed"
FAILED = "failed"
LANE_REVIEW = "review"
LANE_NOT_RUN = "not_run"
STATUSES = (PASSED, FAILED, LANE_REVIEW, LANE_NOT_RUN)

SEVERITIES = ("blocker", "major", "minor")

_DECISION_FOR_STATUS = {PASSED: SHIP, FAILED: NO_SHIP, LANE_REVIEW: REVIEW, LANE_NOT_RUN: NOT_RUN}

_LOCATION_SHAPES = (("file", "line"), ("package", "version"), ("command",))
_TOOL_RUN_FIELDS = ("command", "cwd", "rc", "duration", "stdout", "stderr", "interpreter")
_ENGINE_FIELDS = ("name", "version", "installed", "install_command")


@dataclass(frozen=True)
class LaneContext:
    """What a lane runs with besides the repository model."""

    root: Path
    """The project root (resolved)."""
    evidence_dir: Path
    """Where the lane keeps its tools' output: outside the project."""
    profile: str = "default"
    """The `sdetkit attack` profile, `default` or `release` (plan 3.9, rule 2). A lane that
    checked only part of what it covers reads `not_run` in the release profile."""
    online_advisories: bool = False
    online_licenses: bool = False


@dataclass(frozen=True)
class Lane:
    """One lane of the front door (plan 2.1)."""

    id: str
    applies: Callable[[RepoModel], bool]
    """Whether the lane has anything to check in this project."""
    run: Callable[[RepoModel, LaneContext], Mapping[str, Any]]
    """Run the lane and return its `sdetkit.lane.v1` record."""


@dataclass
class LaneRun:
    """The records of the lanes that applied, and the ids of those that did not."""

    records: list[dict[str, Any]] = field(default_factory=list)
    not_applicable: list[str] = field(default_factory=list)


LANES: dict[str, Lane] = {}


def find_tool(name: str) -> str | None:
    """The path of a tool a lane runs, or None when it is not installed."""

    return shutil.which(name)


def register_lane(lane: Lane) -> None:
    """Add a lane to the front door. It must pass `tests/test_lanes_contract.py` first."""

    if lane.id not in LANE_IDS:
        raise ValueError(f"unknown lane id {lane.id!r}; choose from: {', '.join(LANE_IDS)}")
    LANES[lane.id] = lane


# The engine a lane that could not run names: sdetkit itself.
_SDETKIT_ENGINE = {
    "name": "sdetkit",
    "version": None,
    "installed": True,
    "install_command": "python -m pip install --upgrade sdetkit",
}


def _not_run(lane_id: str, evidence_dir: Path, reason: str) -> dict[str, Any]:
    return build_lane(
        lane=lane_id,
        status=LANE_NOT_RUN,
        engine=_SDETKIT_ENGINE,
        evidence_dir=evidence_dir,
        not_run_reason=reason,
        # The lane's own fault, not the project's: a newer sdetkit may hold the fix.
        setup_command=str(_SDETKIT_ENGINE["install_command"]),
    )


def run_lanes(
    root: Path,
    *,
    evidence_root: Path | None = None,
    only: Iterable[str] | None = None,
    profile: str = "default",
    online_advisories: bool = False,
    online_licenses: bool = False,
) -> LaneRun:
    """Run every registered lane that applies to the project at ``root``.

    Evidence goes to ``evidence_root/<lane>``, by default the project's folder in the user's
    cache (`sdetkit.state_dir`), never into the checkout. With ``only``, just those
    lanes run. Each lane is told the ``profile`` it runs in.
    """

    from .repo_model import build_repo_model
    from .state_dir import project_state_dir

    resolved = root.resolve()
    base = evidence_root if evidence_root is not None else project_state_dir(resolved) / "lanes"
    model = build_repo_model(resolved)
    result = LaneRun()
    wanted = set(only) if only is not None else None
    for lane_id in LANE_IDS:
        lane = LANES.get(lane_id)
        if lane is None or (wanted is not None and lane_id not in wanted):
            continue
        evidence_dir = base / lane_id
        try:
            applies = bool(lane.applies(model))
        except Exception as exc:  # a broken lane must not stop the others, or read as passed
            result.records.append(
                _not_run(lane_id, evidence_dir, f"the lane could not tell if it applies: {exc!r}")
            )
            continue
        if not applies:
            result.not_applicable.append(lane_id)
            continue
        evidence_dir.mkdir(parents=True, exist_ok=True)
        context = LaneContext(
            root=resolved,
            evidence_dir=evidence_dir,
            profile=profile,
            online_advisories=online_advisories,
            online_licenses=online_licenses,
        )
        try:
            record = dict(lane.run(model, context))
        except Exception as exc:
            result.records.append(_not_run(lane_id, evidence_dir, f"the lane crashed: {exc!r}"))
            continue
        problems = validate_lane(record, project_root=resolved)
        if record.get("lane") != lane_id:
            problems.append(f"the record names lane {record.get('lane')!r}, not {lane_id!r}")
        if problems:
            reason = "the lane's record broke the contract: " + "; ".join(problems)
            result.records.append(_not_run(lane_id, evidence_dir, reason))
            continue
        result.records.append(record)
    return result


def build_finding(
    *,
    severity: str,
    location: Mapping[str, Any],
    message: str,
    evidence: Any,
    rule_id: str,
    fix: str | None = None,
    verify: str | None = None,
) -> dict[str, Any]:
    return {
        "schema_version": FINDING_SCHEMA,
        "severity": severity,
        "location": dict(location),
        "message": message,
        "evidence": evidence,
        "fix": fix,
        "verify": verify,
        "rule_id": rule_id,
    }


def run_tool(
    command: Sequence[str],
    *,
    cwd: Path,
    evidence_dir: Path,
    name: str,
    interpreter: str | None = None,
    timeout: float | None = None,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Run one tool and keep its output under ``evidence_dir``; return its tool run record."""

    evidence_dir.mkdir(parents=True, exist_ok=True)
    stdout_path = evidence_dir / f"{name}.stdout.txt"
    stderr_path = evidence_dir / f"{name}.stderr.txt"
    started = time.monotonic()
    try:
        completed = subprocess.run(
            list(command),
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
            env=None if env is None else {**os.environ, **env},
        )
        rc: int | None = completed.returncode
        stdout, stderr = completed.stdout, completed.stderr
    except subprocess.TimeoutExpired as exc:
        rc = None
        stdout = exc.stdout if isinstance(exc.stdout, str) else ""
        stderr = f"timed out after {timeout} seconds"
    stdout_path.write_text(stdout or "", encoding="utf-8")
    stderr_path.write_text(stderr or "", encoding="utf-8")
    return {
        "command": list(command),
        "cwd": str(cwd),
        "rc": rc,
        "duration": round(time.monotonic() - started, 3),
        "stdout": str(stdout_path),
        "stderr": str(stderr_path),
        "interpreter": interpreter,
    }


def build_lane(
    *,
    lane: str,
    status: str,
    engine: Mapping[str, Any],
    evidence_dir: Path | str,
    tool_runs: Iterable[Mapping[str, Any]] = (),
    findings: Iterable[Mapping[str, Any]] = (),
    not_run_reason: str | None = None,
    setup_command: str | None = None,
) -> dict[str, Any]:
    return {
        "schema_version": LANE_SCHEMA,
        "lane": lane,
        "status": status,
        "not_run_reason": not_run_reason,
        "setup_command": setup_command,
        "tool_runs": [dict(run) for run in tool_runs],
        "findings": [dict(finding) for finding in findings],
        "evidence_dir": str(evidence_dir),
        "engine": dict(engine),
    }


def _text(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def validate_finding(finding: Mapping[str, Any]) -> list[str]:
    """Every way ``finding`` breaks `sdetkit.finding.v1`; empty when it conforms."""

    problems: list[str] = []
    if finding.get("schema_version") != FINDING_SCHEMA:
        problems.append(f"schema_version is not {FINDING_SCHEMA}")
    severity = finding.get("severity")
    if severity not in SEVERITIES:
        problems.append(f"severity {severity!r} is not one of {', '.join(SEVERITIES)}")
    location = finding.get("location")
    if not isinstance(location, Mapping) or not any(
        all(location.get(key) not in (None, "") for key in shape) for shape in _LOCATION_SHAPES
    ):
        problems.append("location is empty: give {file, line}, {package, version} or {command}")
    if not _text(finding.get("message")):
        problems.append("message is empty")
    if finding.get("evidence") in (None, "", [], {}):
        problems.append("evidence is empty")
    if not _text(finding.get("rule_id")):
        problems.append("rule_id is empty")
    fix = finding.get("fix")
    if fix is None:
        if severity != "minor":
            problems.append(f"fix is missing; only a minor finding may leave it out ({severity})")
    elif not _text(fix):
        problems.append("fix is empty")
    elif not _text(finding.get("verify")):
        problems.append("fix is set but verify is missing")
    return problems


def _inside(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
    except ValueError:
        return False
    return True


def validate_lane(record: Mapping[str, Any], *, project_root: Path | None = None) -> list[str]:
    """Every way ``record`` breaks `sdetkit.lane.v1`; empty when it conforms.

    With ``project_root``, the evidence directory must lie outside the project tree.
    """

    problems: list[str] = []
    if record.get("schema_version") != LANE_SCHEMA:
        problems.append(f"schema_version is not {LANE_SCHEMA}")
    if record.get("lane") not in LANE_IDS:
        problems.append(f"lane {record.get('lane')!r} is not a lane id")
    status = record.get("status")
    if status not in STATUSES:
        problems.append(f"status {status!r} is not one of {', '.join(STATUSES)}")
    if status == LANE_NOT_RUN:
        if not _text(record.get("not_run_reason")):
            problems.append("a not_run lane has no not_run_reason")
        if not _text(record.get("setup_command")):
            problems.append("a not_run lane has no setup_command")
    elif _text(record.get("not_run_reason")) and not _text(record.get("setup_command")):
        # A lane that ran can still name a part of it that did not (a tool that is not
        # installed): that part is listed as not tested, with the command that sets it up.
        problems.append("a lane that names what did not run has no setup_command")

    tool_runs = record.get("tool_runs")
    if not isinstance(tool_runs, list):
        problems.append("tool_runs is not a list")
        tool_runs = []
    if status == PASSED and not tool_runs:
        problems.append("a passed lane ran no tool")
    for index, run in enumerate(tool_runs):
        missing = [
            key for key in _TOOL_RUN_FIELDS if not isinstance(run, Mapping) or key not in run
        ]
        if missing:
            problems.append(f"tool_runs[{index}] lacks {', '.join(missing)}")

    findings = record.get("findings")
    if not isinstance(findings, list):
        problems.append("findings is not a list")
        findings = []
    for index, finding in enumerate(findings):
        if not isinstance(finding, Mapping):
            problems.append(f"findings[{index}] is not a record")
            continue
        problems.extend(f"findings[{index}]: {problem}" for problem in validate_finding(finding))

    evidence_dir = record.get("evidence_dir")
    if not _text(evidence_dir):
        problems.append("evidence_dir is empty")
    elif project_root is not None and _inside(Path(str(evidence_dir)), project_root):
        problems.append("evidence_dir is inside the project tree")

    engine = record.get("engine")
    if not isinstance(engine, Mapping):
        problems.append("engine is not a record")
    else:
        missing = [key for key in _ENGINE_FIELDS if key not in engine]
        if missing:
            problems.append(f"engine lacks {', '.join(missing)}")
        elif not isinstance(engine.get("installed"), bool):
            problems.append("engine.installed is not a bool")
    return problems


def lane_verdict(record: Mapping[str, Any]) -> dict[str, Any]:
    """The shared verdict one lane record stands for."""

    status = str(record.get("status"))
    lane = str(record.get("lane"))
    decision = _DECISION_FOR_STATUS.get(status, NOT_RUN)
    if status == LANE_NOT_RUN:
        reasons = [f"{lane} did not run: {record.get('not_run_reason') or 'no reason given'}"]
        next_action = str(record.get("setup_command") or "")
    else:
        findings = record.get("findings") or []
        reasons = [
            f"{lane}: {item.get('message')}" for item in findings if isinstance(item, Mapping)
        ]
        next_action = next(
            (
                str(item.get("fix"))
                for item in findings
                if isinstance(item, Mapping) and item.get("fix")
            ),
            "",
        )
    return build_verdict(
        source=f"lane:{lane}", decision=decision, reasons=reasons, next_action=next_action
    )


def extend_verdict(
    verdict: Mapping[str, Any],
    lanes: Sequence[Mapping[str, Any]],
    surviving_mutants: Iterable[Mapping[str, Any]] = (),
) -> dict[str, Any]:
    """Add the lane records to a verdict; it stays `sdetkit.verdict.v1`.

    The decision becomes the most severe of the verdict's own and every lane's, so a lane that
    did not run turns a SHIP into NOT_RUN, never the other way round. ``not_tested`` lists
    every lane that did not run, and every lane that ran but names a part of it that did not
    (``project_checks`` when ruff failed and mypy is not installed): a failure outranks a
    missing tool, and the report must still say the tool never ran.
    """

    combined = combine_verdicts(
        str(verdict.get("source") or "lanes"), [verdict, *(lane_verdict(lane) for lane in lanes)]
    )
    extended = dict(verdict)
    if combined["decision"] != verdict.get("decision"):
        extended["decision"] = combined["decision"]
        extended["reasons"] = [*verdict.get("reasons", []), *combined["reasons"][1:]]
        extended["next_action"] = combined["next_action"]
    extended["lanes"] = [dict(lane) for lane in lanes]
    extended["not_tested"] = [
        {
            "lane": lane.get("lane"),
            "reason": lane.get("not_run_reason"),
            "setup_command": lane.get("setup_command"),
        }
        for lane in lanes
        if lane.get("status") == LANE_NOT_RUN or _text(lane.get("not_run_reason"))
    ]
    extended["surviving_mutants"] = [dict(mutant) for mutant in surviving_mutants]
    return extended
