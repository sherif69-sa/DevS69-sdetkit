"""The `code_security` lane: the project's code, as `sdetkit security scan` reads it.

The lane reads the scan's findings. An error normally blocks and a warning needs review.
Call-specific Python evidence can explain a warning or make a generated method or test
fixture minor. Partial evidence for those errors still requires review. Each contextual
finding keeps its location and explanation. The original scan counts and thresholds stand.

Info, listed-only findings and four code smells are grouped into one minor finding per rule.
By plan 3.3 a blocker fails the lane and a major finding makes it `review`.

The scan also reads the git history, and says what it read. A history it could not read in
full (a shallow clone, a git that fails, no git) is one minor finding, with what makes it
readable, and never reads as "no secrets in history". The release profile needs the
history read: there a lane that would pass or read `review` reads `not_run` (plan 3.9,
rule 2); a blocker still fails it.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from typing import Any

from .. import lanes, osv
from ..gates import python_http, python_review
from ..repo_model import RepoModel
from . import common

LANE_ID = "code_security"
# `--history`: a key deleted from the files is still in every clone (plan 3.8).
SCAN = ["security", "scan", "--history", "--fail-on", "none"]
# Legacy explicit opt-in for callers using the lane API.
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
_MINOR_CONTEXT = {**python_http.MINOR, **python_review.MINOR}
_SECRET_FIX = "Remove the credential from the file, rotate it, and load it from a secret store."
# The scan's account of the git history: read in full, or no repository to read. Anything else,
# a missing account included, is a history the lane did not read.
_HISTORY_READ = frozenset({"read", "no_repository"})
HISTORY_RULE = "security.history_not_read"
_UPGRADE = "python -m pip install --upgrade sdetkit"
_NO_ACCOUNT: Mapping[str, Any] = {
    "reason": "history not read: the scan's report does not say what it read",
    "evidence": "the scan ran with --history, and its report has no history field",
    "command": "python -m sdetkit " + " ".join(SCAN),
    "setup_command": _UPGRADE,
}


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


def _verify(rule: object, online: bool) -> str:
    if online and rule == "SEC_DEP_VULN":
        return "python -m sdetkit security scan --history --online --fail-on low"
    return VERIFY


def _findings(items: list[Mapping[str, Any]], *, online: bool = False) -> list[dict[str, Any]]:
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
        evidence = f"{location['file']}:{location['line']}: {item.get('message')}"
        key = str(item.get("rule_id")), str(item.get("severity"))
        reason = item.get("review_reason")
        if location["file"].endswith(".py") and reason in _MINOR_CONTEXT.get(key, ()):
            severity = "minor"
            evidence += f" {reason}"
        elif (
            item.get("severity") == "error"
            and location["file"].endswith(".py")
            and item.get("review_reason") in python_review.REASONS.get(str(item.get("rule_id")), ())
        ):
            severity = "major"
            evidence += f" {item['review_reason']}"
        findings.append(
            lanes.build_finding(
                severity=severity,
                location=location,
                message=str(item.get("message") or item.get("rule_id")),
                evidence=evidence,
                fix=_fix(item),
                verify=_verify(item.get("rule_id"), online),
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
                verify=_verify(rule_id, online),
                rule_id=f"security.{rule_id}",
            )
        )
    return findings


def _unread_history(report: Mapping[str, Any]) -> Mapping[str, Any] | None:
    """The scan's account of a git history it did not read in full; None when it read all of it,
    or when there is no repository to read."""

    history = report.get("history")
    if not isinstance(history, Mapping):
        return _NO_ACCOUNT
    return None if history.get("status") in _HISTORY_READ else history


def _history_finding(history: Mapping[str, Any]) -> dict[str, Any]:
    reason = str(history.get("reason") or "history not read")
    return lanes.build_finding(
        severity="minor",
        location={"command": str(history.get("command") or "git log --all -p")},
        message=reason,
        evidence=str(history.get("evidence") or reason),
        fix=str(history.get("setup_command") or _UPGRADE),
        verify=VERIFY,
        rule_id=HISTORY_RULE,
    )


def run(model: RepoModel, ctx: lanes.LaneContext) -> dict[str, Any]:
    engine = common.engine("sdetkit security scan")
    online = ctx.online_advisories or os.environ.get(ONLINE_ENV) == "1"
    scan = [*SCAN, "--online"] if online else SCAN
    tool_run, _command, report = common.run_report(ctx, scan, name="security-scan")
    if tool_run is None:
        return common.not_run(LANE_ID, ctx, engine, "No Python interpreter to run the scan with.")
    # An unavailable advisory service must not erase independently detectable blockers.
    if online and ctx.profile == "release" and report is None:
        local_run, _, local = common.run_report(ctx, SCAN, name="security-scan-offline")
        if local_run is not None and local is not None:
            findings = _findings(
                [item for item in local.get("findings", []) if isinstance(item, Mapping)]
            )
            return lanes.build_lane(
                lane=LANE_ID,
                status=lanes.FAILED
                if any(f["severity"] == "blocker" for f in findings)
                else lanes.LANE_NOT_RUN,
                engine=engine,
                evidence_dir=ctx.evidence_dir,
                tool_runs=[tool_run, local_run],
                findings=findings,
                not_run_reason="Online security scan did not complete. Only offline findings are available.",
                setup_command="python -m sdetkit attack --profile release --online-advisories",
            )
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
    complete = (
        isinstance(raw, list)
        and len(items) == len(raw)
        and all(
            item.get("rule_id") and str(item.get("severity")).lower() in {*_SEVERITY, "info", "low"}
            for item in items
        )
    )
    if online and tool_run.get("rc") == 0 and complete:
        sbom = report.get("sbom")
        metadata = sbom.get("metadata") if isinstance(sbom, Mapping) else None
        properties = metadata.get("properties") if isinstance(metadata, Mapping) else None
        if isinstance(properties, list):
            receipts = [
                p.get("value")
                for p in properties
                if isinstance(p, Mapping) and p.get("name") == osv.INVENTORY_PROPERTY
            ]
            if len(receipts) == 1:
                tool_run["osv_inventory_sha256"] = receipts[0]
    findings = _findings(items, online=online)
    unread = _unread_history(report)
    note = None if unread is None else _history_finding(unread)
    if note is not None:
        findings.append(note)
    severities = {finding["severity"] for finding in findings}
    if "blocker" in severities:
        status = lanes.FAILED
    elif "major" in severities:
        status = lanes.LANE_REVIEW
    else:
        status = lanes.PASSED
    not_run_reason = setup = None
    if not complete and ctx.profile == "release" and status != lanes.FAILED:
        status = lanes.LANE_NOT_RUN
        not_run_reason = "The security scan did not return a complete list of findings."
        setup = VERIFY
    elif note is not None and ctx.profile == "release" and status != lanes.FAILED:
        # A release needs the history read (plan 3.9, rule 2). A blocker still fails the lane:
        # NO_SHIP outranks NOT_RUN, so there the unread history is listed and softens nothing.
        status = lanes.LANE_NOT_RUN
        not_run_reason = (
            f"{note['message']}. The files were scanned; a release needs the git history read too."
        )
        setup = str(note["fix"])
    return lanes.build_lane(
        lane=LANE_ID,
        status=status,
        engine=engine,
        evidence_dir=ctx.evidence_dir,
        tool_runs=[tool_run],
        findings=findings,
        not_run_reason=not_run_reason,
        setup_command=setup,
    )


LANE = lanes.Lane(id=LANE_ID, applies=applies, run=run)
