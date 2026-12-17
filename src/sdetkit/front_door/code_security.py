"""The `code_security` lane: the project's code, as `sdetkit security scan` reads it.

It adds no checks of its own (plan 2.2): it runs the scan and reads its findings. An error is a
blocker, a warning major, and info-level findings (debug prints and the like) are one minor
finding per rule, with a count, so hundreds of them do not bury the rest. Four warning rules are
code smells, not risks a change ships, and are minor the same way (Q5): an empty `except`, a
write to an absolute path, a path join with an input-like name and a high-entropy literal (the
scan's guess at a credential; a known credential shape is `SEC_SECRET_PATTERN`, an error).
A finding the scan lists and does not count (`counted: false`: a test fixture key, a made-up
credential in a test or docs file, a .py file that does not parse) is minor the same way,
whatever its level. By plan 3.3 a blocker fails the lane and a major finding makes it `review`.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from typing import Any

from .. import lanes
from ..repo_model import RepoModel
from . import common

LANE_ID = "code_security"
# `--history`: a key deleted from the files is still in every clone (plan 3.8).
SCAN = ["security", "scan", "--history", "--fail-on", "none"]
# `sdetkit attack --online` sets this: the scan then asks OSV about every pinned dependency.
ONLINE_ENV = "SDETKIT_ONLINE"
VERIFY = "python -m sdetkit security scan --history --fail-on high"
_SEVERITY = {"error": "blocker", "critical": "blocker", "high": "blocker", "warn": "major",
             "medium": "major"}  # fmt: skip
# Warning rules that point at a code smell, not at a risk: minor, one finding per rule (Q5).
_SMELLS = frozenset(
    {
        "SEC_EMPTY_EXCEPT",
        "SEC_POTENTIAL_UNSAFE_WRITE",
        "SEC_POTENTIAL_PATH_TRAVERSAL",
        "SEC_HIGH_ENTROPY_STRING",
    }
)
_SECRET_FIX = "Remove the credential from the file, rotate it, and load it from a secret store."


def applies(model: RepoModel) -> bool:
    """Any project has files to scan."""

    return model.file_count > 0


def _location(item: Mapping[str, Any]) -> dict[str, Any]:
    return {"file": str(item.get("path") or "."), "line": int(item.get("line") or 1)}


def _fix(item: Mapping[str, Any]) -> str:
    # A credential's own fix when the scan gives one (one in a test or docs file says how to
    # keep a value the tests made up); otherwise remove, rotate and load it.
    if str(item.get("rule_id")) == "SEC_SECRET_PATTERN":
        return str(item.get("suggestion") or _SECRET_FIX)
    return str(item.get("suggestion") or "Fix what the scan reports, then run the verify command.")


def _findings(items: list[Mapping[str, Any]]) -> list[dict[str, Any]]:
    findings: list[dict[str, Any]] = []
    minor: dict[str, list[Mapping[str, Any]]] = {}
    for item in items:
        severity = _SEVERITY.get(str(item.get("severity")).lower())
        listed = item.get("counted") is False  # listed by the scan, not counted
        if (
            severity is None
            or listed
            or (severity == "major" and str(item.get("rule_id")) in _SMELLS)
        ):
            minor.setdefault(str(item.get("rule_id") or "info"), []).append(item)
            continue
        location = _location(item)
        findings.append(
            lanes.build_finding(
                severity=severity,
                location=location,
                message=str(item.get("message") or item.get("rule_id")),
                evidence=f"{location['file']}:{location['line']}: {item.get('message')}",
                fix=_fix(item),
                verify=VERIFY,
                rule_id=f"security.{item.get('rule_id')}",
            )
        )
    for rule_id, group in sorted(minor.items()):
        first = group[0]
        level = str(first.get("severity") or "info").lower()
        noun = "finding" if len(group) == 1 else "findings"
        places = ", ".join(f"{i.get('path')}:{i.get('line')}" for i in group[:5])
        more = f" and {len(group) - 5} more" if len(group) > 5 else ""
        findings.append(
            lanes.build_finding(
                severity="minor",
                location=_location(first),
                message=f"{len(group)} {level}-level {noun}: {first.get('message')}",
                evidence=f"{places}{more}",
                fix=_fix(first),
                verify=VERIFY,
                rule_id=f"security.{rule_id}",
            )
        )
    return findings


def run(model: RepoModel, ctx: lanes.LaneContext) -> dict[str, Any]:
    engine = common.engine("sdetkit security scan")
    online = os.environ.get(ONLINE_ENV) == "1"
    scan = [*SCAN, "--online"] if online else SCAN
    tool_run, _command, report = common.run_report(ctx, scan, name="security-scan")
    if tool_run is None:
        return common.not_run(LANE_ID, ctx, engine, "No Python interpreter to run the scan with.")
    if report is None:
        return common.not_run(
            LANE_ID,
            ctx,
            engine,
            f"sdetkit security scan wrote no report (exit code {tool_run['rc']}); see its output.",
            runs=[tool_run],
        )
    raw = report.get("findings")
    items = [item for item in raw if isinstance(item, Mapping)] if isinstance(raw, list) else []
    findings = _findings(items)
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
