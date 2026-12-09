"""The `project_checks` lane: the project's own checks, as `sdetkit gate fast` runs them.

It adds no checks of its own (plan 2.2): it runs `gate fast` on the project, the way a person
would, and reads the report it writes. SHIP is `passed`, NO_SHIP `failed` with one finding per
failed step, REVIEW `review`, and NOT_RUN, or no report at all, `not_run` with the reason.
"""

from __future__ import annotations

import json
import sys
from collections.abc import Mapping
from importlib import metadata
from pathlib import Path
from typing import Any

from .. import lanes
from ..repo_model import RepoModel

LANE_ID = "project_checks"
_INSTALL = "python -m pip install sdetkit"
# How much of a failed step's output a finding keeps as evidence (the rest is in the report).
_EVIDENCE_CHARS = 2000
_STATUS_FOR_DECISION = {
    "SHIP": lanes.PASSED,
    "NO_SHIP": lanes.FAILED,
    "REVIEW": lanes.LANE_REVIEW,
}


def _engine() -> dict[str, Any]:
    try:
        version: str | None = metadata.version("sdetkit")
    except metadata.PackageNotFoundError:
        version = None
    return {
        "name": "sdetkit gate fast",
        "version": version,
        "installed": True,
        "install_command": _INSTALL,
    }


def applies(model: RepoModel) -> bool:
    """`gate fast` has something to check: any file (it also runs doctor and the secrets scan,
    and finds a test suite the model does not, such as `tests/` without a `pyproject.toml`)."""

    return model.file_count > 0 or bool(model.languages or model.test_suites)


# Where a test runner's report of what failed starts (pytest's sections).
_FAILURE_MARKERS = ("= FAILURES =", "= ERRORS =")


def _evidence(step: Mapping[str, Any]) -> str:
    """What the step printed about its failure.

    Its stdout first: warnings a tool writes to stderr (a deprecation notice) must not push the
    failure out. From a pytest report, the start of its FAILURES section and its last lines;
    from anything else, the last lines.
    """

    stdout = str(step.get("stdout") or "").strip()
    text = stdout or str(step.get("stderr") or "").strip()
    if not text:
        return f"exit code {step.get('rc')}"
    for marker in _FAILURE_MARKERS:
        start = text.find(marker)
        if start >= 0:
            head = text[start : start + _EVIDENCE_CHARS * 3 // 4]
            tail = text[-_EVIDENCE_CHARS // 4 :]
            return head if text.endswith(head) else f"{head}\n...\n{tail}"
    return text[-_EVIDENCE_CHARS:]


def _command(step: Mapping[str, Any]) -> str:
    cmd = step.get("cmd")
    return " ".join(str(part) for part in cmd) if isinstance(cmd, list) else str(cmd or "")


def _verdict(report: Mapping[str, Any]) -> Mapping[str, Any]:
    verdict = report.get("verdict")
    return verdict if isinstance(verdict, Mapping) else {}


def _findings(report: Mapping[str, Any]) -> list[dict[str, Any]]:
    verdict = _verdict(report)
    next_action = str(verdict.get("next_action") or "")
    findings = []
    for step in report.get("steps") or []:
        if not isinstance(step, Mapping) or step.get("ok") is not False:
            continue
        step_id = str(step.get("id") or "step")
        command = _command(step)
        # gate fast's next action is the exact command that reproduces its first failure.
        verify = next_action if next_action and step_id in next_action else command
        findings.append(
            lanes.build_finding(
                severity="blocker",
                location={"command": command or step_id},
                message=f"{step_id} failed (exit code {step.get('rc')})",
                evidence=_evidence(step),
                fix=f"Fix what `{step_id}` reports, then run the verify command.",
                verify=verify,
                rule_id=f"gate_fast.{step_id}",
            )
        )
    return findings


def run(model: RepoModel, ctx: lanes.LaneContext) -> dict[str, Any]:
    engine = _engine()

    def not_run(
        reason: str, setup: str = _INSTALL, runs: list[dict[str, Any]] | None = None
    ) -> dict[str, Any]:
        return lanes.build_lane(
            lane=LANE_ID,
            status=lanes.LANE_NOT_RUN,
            engine=engine,
            evidence_dir=ctx.evidence_dir,
            tool_runs=runs or [],
            not_run_reason=reason,
            setup_command=setup,
        )

    python = lanes.find_tool(sys.executable)
    if python is None:
        return not_run("No Python interpreter to run sdetkit gate fast with.")
    report_path = ctx.evidence_dir / "gate-fast.json"
    command = [
        python,
        "-m",
        "sdetkit",
        "gate",
        "fast",
        "--format",
        "json",
        "--out",
        str(report_path),
    ]
    tool_run = lanes.run_tool(
        command, cwd=ctx.root, evidence_dir=ctx.evidence_dir, name="gate-fast", interpreter=python
    )
    try:
        loaded = json.loads(Path(report_path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return not_run(
            f"sdetkit gate fast wrote no report (exit code {tool_run['rc']}); see its output.",
            runs=[tool_run],
        )
    report: Mapping[str, Any] = loaded if isinstance(loaded, Mapping) else {}
    verdict = _verdict(report)
    decision = str(verdict.get("decision") or "")
    status = _STATUS_FOR_DECISION.get(decision)
    if status is None:
        reasons = "; ".join(str(r) for r in verdict.get("reasons") or []) or "no reason given"
        return not_run(
            f"sdetkit gate fast read {decision or 'no verdict'}: {reasons}",
            setup=str(verdict.get("next_action") or _INSTALL),
            runs=[tool_run],
        )
    findings = _findings(report) if status != lanes.PASSED else []
    if status != lanes.PASSED and not findings:
        # A failing verdict whose failed step is not in the report still needs a finding.
        findings = [
            lanes.build_finding(
                severity="blocker",
                location={"command": " ".join(command)},
                message=f"sdetkit gate fast read {decision}",
                evidence="; ".join(str(r) for r in verdict.get("reasons") or []) or decision,
                fix="Read the gate fast report, then run the verify command.",
                verify=str(verdict.get("next_action") or " ".join(command)),
                rule_id="gate_fast.verdict",
            )
        ]
    return lanes.build_lane(
        lane=LANE_ID,
        status=status,
        engine=engine,
        evidence_dir=ctx.evidence_dir,
        tool_runs=[tool_run],
        findings=findings,
    )


LANE = lanes.Lane(id=LANE_ID, applies=applies, run=run)
