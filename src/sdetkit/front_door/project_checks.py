"""The `project_checks` lane: the project's own checks, as `sdetkit gate fast` runs them.

It adds no checks of its own (plan 2.2): it runs `gate fast` on the project, the way a person
would, and reads the report it writes. SHIP is `passed`, NO_SHIP `failed` with one finding per
failed step. REVIEW gives `review` with a major finding for each step under review. NOT_RUN
or a missing report gives `not_run` with the reason. If a missing tool prevents a step from
running alongside a real failure, the lane records the setup command in ``not_run_reason``
and lists the step as untested.
"""

from __future__ import annotations

import shlex
from collections.abc import Mapping
from typing import Any

from .. import lanes
from ..gates.project_env import merge_setup_commands
from ..repo_model import RepoModel
from . import common

LANE_ID = "project_checks"
# How much of a failed step's output a finding keeps as evidence (the rest is in the report).
_EVIDENCE_CHARS = 2000
_STATUS_FOR_DECISION = {
    "SHIP": lanes.PASSED,
    "NO_SHIP": lanes.FAILED,
    "REVIEW": lanes.LANE_REVIEW,
}


def applies(model: RepoModel) -> bool:
    """`gate fast` has something to check: any file (it also runs doctor and the secrets scan,
    and finds a test suite the model does not, such as `tests/` without a `pyproject.toml`)."""

    return model.file_count > 0 or bool(model.languages or model.test_suites)


# Where a test runner's report of what failed starts (pytest's sections).
_FAILURE_MARKERS = ("= FAILURES =", "= ERRORS =", "--- FAIL:")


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
    """The step's command, with the variables it ran with (the CI's RUSTFLAGS): without them a
    warning the CI denies passes the verify command."""

    cmd = step.get("cmd")
    text = " ".join(str(part) for part in cmd) if isinstance(cmd, list) else str(cmd or "")
    env = step.get("env")
    if not text or not isinstance(env, Mapping) or not env:
        return text
    assignments = " ".join(shlex.quote(f"{name}={value}") for name, value in env.items())
    return f"env {assignments} {text}"


def _verdict(report: Mapping[str, Any]) -> Mapping[str, Any]:
    verdict = report.get("verdict")
    return verdict if isinstance(verdict, Mapping) else {}


def _review_findings(report: Mapping[str, Any]) -> list[dict[str, Any]]:
    """A major finding for each step under review, with the command that surfaced it."""

    findings = []
    for step in report.get("steps") or []:
        if not isinstance(step, Mapping) or step.get("ok") is not True or not step.get("review"):
            continue
        step_id = str(step.get("id") or "step")
        command = str(step.get("review_verify") or _command(step))
        findings.append(
            lanes.build_finding(
                severity="major",
                location={"command": command or step_id},
                message=f"{step_id}: {step['review']}",
                evidence=str(step.get("review_evidence") or _evidence(step))[:_EVIDENCE_CHARS],
                fix=str(
                    step.get("review_fix")
                    or "Run the verify command on the toolchain the CI runs it on; fix what it "
                    "reports there, or allow the lint in the code."
                ),
                verify=command,
                rule_id=f"gate_fast.{step_id}",
            )
        )
    return findings


def _findings(report: Mapping[str, Any]) -> list[dict[str, Any]]:
    verdict = _verdict(report)
    next_action = str(verdict.get("next_action") or "")
    findings = []
    for step in report.get("steps") or []:
        if not isinstance(step, Mapping) or step.get("ok") is not False:
            continue
        if step.get("environment_problem"):
            continue  # it checked nothing, so nothing in the code failed it: see `_not_run_steps`
        step_id = str(step.get("id") or "step")
        command = str(step.get("failure_verify") or _command(step))
        # gate fast's next action is the exact command that reproduces its first failure.
        verify = next_action if next_action and step_id in next_action else command
        findings.append(
            lanes.build_finding(
                severity="blocker",
                location={"command": command or step_id},
                message=str(
                    step.get("failure_reason") or f"{step_id} failed (exit code {step.get('rc')})"
                ),
                evidence=str(step.get("failure_evidence") or _evidence(step)),
                fix=str(
                    step.get("failure_fix")
                    or f"Fix what {step_id} reports, then run the verify command."
                ),
                verify=verify,
                rule_id=f"gate_fast.{step_id}",
            )
        )
    return findings


def _not_run_steps(report: Mapping[str, Any]) -> tuple[str | None, str | None]:
    """The steps of a failing report that could not run (a tool that is not installed), as the
    lane's ``not_run_reason`` and ``setup_command``; (None, None) when every step ran.

    A real failure outranks them, so the lane reads failed with the real failures only, and
    the merged report still lists these as not tested, with one command that sets them up.
    """

    steps = [
        step
        for step in report.get("steps") or []
        if isinstance(step, Mapping) and step.get("ok") is False and step.get("environment_problem")
    ]
    if not steps:
        return None, None
    reason = "; ".join(
        f"{step.get('id')} did not run against this repository: {step['environment_problem']}"
        for step in steps
    )
    setup = merge_setup_commands([str(step.get("next_command") or "") for step in steps])
    return reason, setup or common.INSTALL


def run(model: RepoModel, ctx: lanes.LaneContext) -> dict[str, Any]:
    engine = common.engine("sdetkit gate fast")

    def not_run(
        reason: str, setup: str = common.INSTALL, runs: list[dict[str, Any]] | None = None
    ) -> dict[str, Any]:
        return common.not_run(LANE_ID, ctx, engine, reason, setup=setup, runs=runs or [])

    tool_run, command, loaded = common.run_report(ctx, ["gate", "fast"], name="gate-fast")
    if tool_run is None:
        return not_run("No Python interpreter to run sdetkit gate fast with.")
    if loaded is None:
        return not_run(
            f"sdetkit gate fast wrote no report (exit code {tool_run['rc']}); see its output.",
            runs=[tool_run],
        )
    report: Mapping[str, Any] = loaded
    verdict = _verdict(report)
    decision = str(verdict.get("decision") or "")
    status = _STATUS_FOR_DECISION.get(decision)
    if status == lanes.PASSED and tool_run["rc"] != 0:
        return not_run(
            f"sdetkit gate fast reported SHIP but exited with code {tool_run['rc']}.",
            runs=[tool_run],
        )
    if status is None:
        reasons = "; ".join(str(r) for r in verdict.get("reasons") or []) or "no reason given"
        return not_run(
            f"sdetkit gate fast read {decision or 'no verdict'}: {reasons}",
            setup=str(verdict.get("next_action") or common.INSTALL),
            runs=[tool_run],
        )
    findings = [*_findings(report), *_review_findings(report)] if status != lanes.PASSED else []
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
    not_run_reason, setup_command = _not_run_steps(report) if findings else (None, None)
    return lanes.build_lane(
        lane=LANE_ID,
        status=status,
        engine=engine,
        evidence_dir=ctx.evidence_dir,
        tool_runs=[tool_run],
        findings=findings,
        not_run_reason=not_run_reason,
        setup_command=setup_command,
    )


LANE = lanes.Lane(id=LANE_ID, applies=applies, run=run)
