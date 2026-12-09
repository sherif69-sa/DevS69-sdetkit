"""The `test_integrity` lane: an uncommitted change, as `sdetkit verify change` reads it.

It adds no checks of its own (plan 2.2): it applies when the project has an uncommitted change,
runs `verify change --working-tree` on it, and reads the report. FAILED is `failed` with its
blocking findings as blockers, REVIEW `review` with its findings major, VERIFIED `passed` with
its notes kept as minor findings, and NOT_RUN `not_run` with the reason.
"""

from __future__ import annotations

import json
import subprocess
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from .. import lanes
from ..repo_model import RepoModel
from . import common

LANE_ID = "test_integrity"
VERIFY = "python -m sdetkit verify change --working-tree"
_STATUS = {"VERIFIED": lanes.PASSED, "REVIEW": lanes.LANE_REVIEW, "FAILED": lanes.FAILED}


def applies(model: RepoModel) -> bool:
    """The project is a git checkout with an uncommitted change (plan 2.2)."""

    try:
        status = subprocess.run(
            ["git", "status", "--porcelain"],
            cwd=model.root,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return status.returncode == 0 and bool(status.stdout.strip())


def _finding(item: Mapping[str, Any], *, status: str, next_action: str) -> dict[str, Any]:
    if item.get("blocking"):
        severity = "blocker"
    elif status == lanes.LANE_REVIEW:
        severity = "major"
    else:
        severity = "minor"
    message = str(item.get("message") or item.get("code") or "verify change finding")
    items = [str(i) for i in item.get("items") or []]
    return lanes.build_finding(
        severity=severity,
        location={"command": VERIFY},
        message=message,
        evidence="; ".join(items) or message,
        fix=next_action or "Read the finding, fix the change or its tests, then verify again.",
        verify=VERIFY,
        rule_id=f"verify_change.{item.get('code') or 'finding'}",
    )


def run(model: RepoModel, ctx: lanes.LaneContext) -> dict[str, Any]:
    engine = common.engine("sdetkit verify change")
    python = lanes.find_tool(sys.executable)
    if python is None:
        return common.not_run(LANE_ID, ctx, engine, "No Python interpreter to run verify change.")
    command = [
        python,
        "-m",
        "sdetkit",
        "verify",
        "change",
        "--working-tree",
        "--format",
        "json",
        "--out-dir",
        str(ctx.evidence_dir / "verify-change"),
    ]
    tool_run = lanes.run_tool(
        command, cwd=ctx.root, evidence_dir=ctx.evidence_dir, name="verify-change",
        interpreter=python,
    )  # fmt: skip
    try:
        report = json.loads(Path(tool_run["stdout"]).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        report = None
    if not isinstance(report, Mapping):
        return common.not_run(
            LANE_ID,
            ctx,
            engine,
            f"sdetkit verify change printed no report (exit code {tool_run['rc']}); "
            "see its output.",
            runs=[tool_run],
        )
    next_action = str(report.get("next_action") or "")
    status = _STATUS.get(str(report.get("status")))
    if status is None:
        reasons = "; ".join(str(r) for r in report.get("reasons") or []) or "no reason given"
        return common.not_run(
            LANE_ID,
            ctx,
            engine,
            f"verify change read {report.get('status') or 'no status'}: {reasons}",
            setup=next_action or common.INSTALL,
            runs=[tool_run],
        )
    raw = report.get("findings")
    items = [item for item in raw if isinstance(item, Mapping)] if isinstance(raw, list) else []
    findings = [_finding(item, status=status, next_action=next_action) for item in items]
    if status == lanes.FAILED and not any(f["severity"] == "blocker" for f in findings):
        # A failing report whose reason is not a finding still names what failed.
        reasons = "; ".join(str(r) for r in report.get("reasons") or []) or "verify change failed"
        findings.append(
            lanes.build_finding(
                severity="blocker",
                location={"command": VERIFY},
                message=reasons,
                evidence=reasons,
                fix=next_action or "Fix the change or its tests, then verify again.",
                verify=VERIFY,
                rule_id="verify_change.failed",
            )
        )
    return lanes.build_lane(
        lane=LANE_ID,
        status=status,
        engine=engine,
        evidence_dir=ctx.evidence_dir,
        tool_runs=[tool_run],
        findings=findings,
    )


LANE = lanes.Lane(id=LANE_ID, applies=applies, run=run)
