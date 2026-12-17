"""The `repo_health` lane: the repository's health, as `sdetkit doctor`'s checkup reads it.

It adds no checks of its own (plan 2.2): it runs `doctor --checkup --ci --deps --clean-tree
--release` and reads the report. Each failed check is a finding at doctor's own severity (high a
blocker, medium major, low minor), with caps for checks that point at no defect in the change:
- an uncommitted working tree is major at most: the front door often runs mid-change;
- a CI that runs no linter or security scanner doctor knows, and missing governance files
  (SECURITY.md and the like), are minor at most: a healthy project whose CI runs its tests is
  no reason to hold a change back (Q5);
- no CI at all is major at most: nothing tests a change before it merges, so a person should
  look, but the change itself is not broken.
By plan 3.3 a blocker fails the lane and a major finding makes it `review`.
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
_RANK = {"minor": 0, "major": 1, "blocker": 2}
# The most a check's finding can weigh. `ci_workflows` is capped by what is missing.
_CAP = {"clean_tree": "major", "security_files": "minor"}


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


def _cap(check_id: str, report: Mapping[str, Any]) -> str | None:
    if check_id != "ci_workflows":
        return _CAP.get(check_id)
    missing = report.get("ci_missing")
    # No CI at all, or a report that does not say which groups are missing: major.
    if not isinstance(missing, list) or "ci" in missing:
        return "major"
    return "minor"


def _finding(check_id: str, check: Mapping[str, Any], report: Mapping[str, Any]) -> dict[str, Any]:
    severity = _SEVERITY.get(str(check.get("severity")), "major")
    cap = _cap(check_id, report)
    if cap is not None and _RANK[severity] > _RANK[cap]:
        severity = cap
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
    findings = [
        _finding(cid, check, report) for cid, check in ran.items() if check["status"] == "fail"
    ]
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
