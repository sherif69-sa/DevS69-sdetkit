"""The `repo_health` lane: the repository's health, as `sdetkit doctor`'s checkup reads it.

It adds no checks of its own (plan 2.2): it runs `doctor --checkup --ci --deps --clean-tree
--release` and reads the report. Each failed check is a finding at doctor's own severity (high a
blocker, medium major, low minor), except an uncommitted working tree, which is major at most:
the front door often runs mid-change. By plan 3.3 a blocker fails the lane and a major finding
makes it `review`.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from .. import lanes
from ..repo_model import RepoModel
from . import common

LANE_ID = "repo_health"
CHECKUP = ["doctor", "--checkup", "--ci", "--deps", "--clean-tree", "--release"]
VERIFY = "python -m sdetkit doctor --checkup --ci --deps --clean-tree --release"
_SEVERITY = {"high": "blocker", "medium": "major", "low": "minor"}
# Checks that point at work in progress, not at a defect: major at most.
_AT_MOST_MAJOR = frozenset({"clean_tree"})


def applies(model: RepoModel) -> bool:
    """Any project has a repository to check."""

    return model.file_count > 0


def _evidence(check: Mapping[str, Any]) -> str:
    items = check.get("evidence") or []
    messages = [
        str(item.get("message") or item) if isinstance(item, Mapping) else str(item)
        for item in items
    ]
    return "; ".join(m for m in messages if m) or str(check.get("summary") or "check failed")


def _finding(check_id: str, check: Mapping[str, Any]) -> dict[str, Any]:
    severity = _SEVERITY.get(str(check.get("severity")), "major")
    if check_id in _AT_MOST_MAJOR and severity == "blocker":
        severity = "major"
    fixes = [str(item) for item in check.get("fix") or [] if item]
    return lanes.build_finding(
        severity=severity,
        location={"command": VERIFY},
        message=f"{check_id}: {check.get('summary') or 'check failed'}",
        evidence=_evidence(check),
        fix=fixes[0] if fixes else "Fix what the check reports, then run the verify command.",
        verify=VERIFY,
        rule_id=f"doctor.{check_id}",
    )


def run(model: RepoModel, ctx: lanes.LaneContext) -> dict[str, Any]:
    engine = common.engine("sdetkit doctor --checkup")
    tool_run, _command, report = common.run_report(ctx, CHECKUP, name="doctor")
    if tool_run is None:
        return common.not_run(LANE_ID, ctx, engine, "No Python interpreter to run doctor with.")
    if report is None:
        return common.not_run(
            LANE_ID,
            ctx,
            engine,
            f"sdetkit doctor wrote no report (exit code {tool_run['rc']}); see its output.",
            runs=[tool_run],
        )
    raw = report.get("checks")
    checks: Mapping[str, Any] = raw if isinstance(raw, Mapping) else {}
    ran = {
        check_id: check
        for check_id, check in sorted(checks.items())
        if isinstance(check, Mapping) and check.get("status") in ("pass", "fail")
    }
    if not ran:
        return common.not_run(
            LANE_ID, ctx, engine, "sdetkit doctor ran no check here.", runs=[tool_run]
        )
    findings = [_finding(cid, check) for cid, check in ran.items() if check["status"] == "fail"]
    severities = {finding["severity"] for finding in findings}
    if "blocker" in severities:
        status = lanes.FAILED
    elif "major" in severities:
        status = lanes.LANE_REVIEW
    else:
        status = lanes.PASSED
    return lanes.build_lane(
        lane=LANE_ID,
        status=status,
        engine=engine,
        evidence_dir=ctx.evidence_dir,
        tool_runs=[tool_run],
        findings=findings,
    )


LANE = lanes.Lane(id=LANE_ID, applies=applies, run=run)
