"""What `sdetkit doctor` adds to its report once it has run the project's tools.

The payload keeps every key the setup checkup writes and adds ``findings``, ``tool_runs`` and
``verdict``. The text report leads with the findings: each one names where the problem is,
what the tool said, a fix and the command that proves the fix worked.
"""

from __future__ import annotations

import shlex
import sys
from collections.abc import Sequence
from typing import Any, TextIO

from .doctor_tools import FAILED, NOT_RUN, PASSED, RERUN, ToolReport, ToolRun
from .doctor_tools import REVIEW as TOOL_REVIEW
from .findings import Finding, at_or_above
from .gates.project_env import merge_setup_commands
from .verdict import NO_SHIP, REVIEW, SHIP, build_verdict
from .verdict import NOT_RUN as VERDICT_NOT_RUN

SCHEMA_VERSION = "sdetkit.doctor.v3"

_LABELS = {
    "test": "FAILING TEST",
    "type": "TYPE ERROR",
    "lint": "LINT",
    "format": "FORMAT",
    "tool_error": "TOOL ERROR",
}


def attach(data: dict[str, Any], report: ToolReport, threshold: str) -> bool:
    """Add the tool runs and findings to the payload; False when they fail the gate: a
    finding at or above the threshold, or a tool the project uses that could not run here."""

    data["schema_version"] = SCHEMA_VERSION
    data["tool_runs"] = [run.as_dict() for run in report.runs]
    data["findings"] = [item.as_dict() for item in report.findings]
    return not at_or_above(report.findings, threshold) and not could_not_run(report)


def could_not_run(report: ToolReport) -> list[ToolRun]:
    """The tools the project uses that did not run here (not installed, could not start, stopped
    by --timeout, pytest collected nothing) and that the caller did not leave out. They proved
    nothing, so doctor fails, as gate fast does."""

    return [
        run for run in report.runs if run.status == NOT_RUN and run.applies and not run.left_out
    ]


def _setup_command(runs: Sequence[ToolRun]) -> str:
    """One command that sets up every tool that could not run, then runs doctor again. The
    first tool's command alone left the others NOT_RUN (python-attrs/attrs: mypy's install
    without the tag fetch the tests needed)."""

    return merge_setup_commands([run.next_command for run in runs], rerun=RERUN)


def build_doctor_verdict(
    data: dict[str, Any], report: ToolReport, threshold: str
) -> dict[str, Any]:
    over = at_or_above(report.findings, threshold)
    failed_checks = [str(item) for item in data.get("failed_checks") or []]
    unchecked = [run for run in report.runs if run.status == NOT_RUN and run.applies]
    # A guard (the secrets scan) can fail the project; its pass proves nothing about the code.
    ran = [
        run for run in report.runs if run.status in (PASSED, FAILED, TOOL_REVIEW) and not run.guard
    ]
    first = report.findings[0] if report.findings else None
    next_action = f"{first.fix}; then run: {first.verify_text()}" if first else ""
    below = [f"{_count(len(report.findings), 'problem')} below {threshold} severity"]
    if over or failed_checks:
        reasons = (
            [f"{_count(len(over), 'problem')} at or above {threshold} severity"] if over else []
        )
        reasons += [f"setup check {check_id} failed" for check_id in failed_checks]
        return build_verdict(
            source="doctor", decision=NO_SHIP, reasons=reasons, next_action=next_action
        )
    if report.findings and not could_not_run(report):
        return build_verdict(
            source="doctor", decision=REVIEW, reasons=below, next_action=next_action
        )
    if unchecked or not ran:
        reasons = [f"{run.tool} did not run: {run.reason}" for run in unchecked]
        if report.findings:
            reasons += below
        if not any(run.applies and not run.guard for run in report.runs):
            reasons.append(
                "no tool checked this project: no tests, and no ruff or mypy configuration"
            )
        return build_verdict(
            source="doctor",
            decision=VERDICT_NOT_RUN,
            reasons=reasons,
            next_action=_setup_command(unchecked) or next_action,
        )
    return build_verdict(
        source="doctor",
        decision=SHIP,
        reasons=[f"{', '.join(run.tool for run in ran)} found no problems"],
    )


def next_action_card(data: dict[str, Any], report: ToolReport) -> dict[str, str] | None:
    """Doctor's next action: setting up a tool that could not run when nothing outranks it, as
    gate fast says, else the first finding, or None when there is neither."""

    verdict = data.get("verdict") or {}
    unrunnable = could_not_run(report)
    if unrunnable and verdict.get("decision") == VERDICT_NOT_RUN:
        first_run = unrunnable[0]
        return {
            "decision": "NOT_RUN",
            "classification": "environment",
            "first_failure": f"{first_run.tool} did not run: {first_run.reason}",
            "affected_file": "",
            "next_command": _setup_command(unrunnable) or RERUN,
            "authority": "review-first",
        }
    findings = data.get("findings")
    if not isinstance(findings, list) or not findings:
        return None
    first = findings[0]
    location = first.get("location") or {}
    verify = [str(part) for part in first.get("verify") or []]
    return {
        "decision": "NO-SHIP" if not data.get("ok") else "REVIEW",
        "classification": str(first.get("kind", "")),
        "first_failure": str(first.get("id", "")),
        "affected_file": str(location.get("file") or ""),
        "next_command": shlex.join(verify)
        if first.get("tool") in {"go", "mvn", "./mvnw"}
        else " ".join(verify),
        "authority": "review-first",
    }


def _count(number: int, noun: str) -> str:
    return f"{number} {noun}{'' if number == 1 else 's'}"


def _seconds(milliseconds: int) -> str:
    return f"{milliseconds / 1000:.1f}s"


def _join(names: Sequence[str]) -> str:
    names = list(dict.fromkeys(names))
    if len(names) <= 1:
        return "".join(names)
    return ", ".join(names[:-1]) + " and " + names[-1]


def _headline(project: str, report: ToolReport) -> str:
    total_ms = sum(run.duration_ms for run in report.runs)
    ran = [
        run.tool
        for run in report.runs
        if run.status in (PASSED, FAILED, TOOL_REVIEW) and not run.guard
    ]
    if report.findings:
        found_by = _join([item.tool for item in report.findings])
        return (
            f"{project}: {_count(len(report.findings), 'problem')} found by {found_by} "
            f"(ran in {_seconds(total_ms)})"
        )
    if ran:
        return f"{project}: no problems found by {_join(ran)} (ran in {_seconds(total_ms)})"
    return f"{project}: no tool checked this project"


def _label(item: Finding) -> str:
    if item.kind == "test" and item.severity == "medium" and item.tool in {"mvn", "./mvnw"}:
        return "TEST REVIEW"
    return _LABELS.get(item.kind, item.kind.upper())


def _finding_lines(number: int, item: Finding) -> list[str]:
    label = _label(item)
    where = item.location_text()
    if item.kind == "test" and item.symbol:
        head = f"{number}  {label}  {item.id.removeprefix(f'{item.tool}:')}"
    else:
        head = f"{number}  {label}  {where or item.message}".rstrip()
        if item.symbol:
            head += f" in {item.symbol}()"
        if item.kind == "lint":
            head += f"  {item.code} {item.message}"
        elif item.code and item.kind == "type":
            head += f"  [{item.code}]"
    lines = [head]
    if item.source_line:
        prefix = f"{item.file}:{item.line}" if item.kind == "test" else str(item.line)
        lines.append(f"   {prefix} | {item.source_line}")
    if item.comparison is not None:
        lines.append(f"   {item.comparison.text()}")
    if item.kind in ("test", "type", "format", "tool_error"):
        lines.extend(f"   {line}" for line in _output_lines(item))
    if item.called:
        lines.append(f"   {_called_text(item)}")
    lines.append(f"   fix: {item.fix}")
    if item.verify:
        lines.append(f"   verify: {item.verify_text()}")
    return lines


def _output_lines(item: Finding) -> list[str]:
    """The tool's own lines, less those the expected-and-got line already says."""

    if item.comparison is None:
        return list(item.output or (item.message,))
    return [line for line in item.output if line not in item.comparison.restates]


def _called_text(item: Finding) -> str:
    return "called on that line: " + ", ".join(called.text() for called in item.called)


def _run_line(run: ToolRun) -> str:
    if run.status == NOT_RUN:
        line = f"  {run.tool:<12} not run  {run.reason}"
        if run.next_command:
            line += f"\n  {'':<12}          next: {run.next_command}"
        return line
    detail = run.summary or (_count(run.findings, "finding") if run.findings else "no findings")
    return f"  {run.tool:<12} {run.status:<7}  {detail}, {_seconds(run.duration_ms)}"


def _mapping(value: object) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def render_text(data: dict[str, Any], report: ToolReport, project: str) -> str:
    lines = [_headline(project, report), ""]
    for number, item in enumerate(report.findings, start=1):
        lines.extend(_finding_lines(number, item))
        lines.append("")
    lines.append("tools:")
    lines.extend(_run_line(run) for run in report.runs)
    quality = _mapping(data.get("quality"))
    passed = int(quality.get("passed_checks", 0) or 0)
    failed = int(quality.get("failed_checks", 0) or 0)
    not_run = int(quality.get("skipped_checks", 0) or 0)
    checkup = f"setup checkup: {passed} passed, {failed} failed, {not_run} not run"
    if not_run:
        checkup += " (sdetkit doctor --checkup --all runs every check)"
    lines.append(checkup)
    checks = _mapping(data.get("checks"))
    for check_id in data.get("failed_checks") or []:
        check = _mapping(checks.get(check_id))
        lines.append(f"  [FAIL] {check_id}: {check.get('summary') or ''}")
        for fix in (check.get("fix") or [])[:1]:
            lines.append(f"         fix: {fix}")
    verdict = _mapping(data.get("verdict"))
    if verdict:
        reasons = "; ".join(str(reason) for reason in verdict.get("reasons") or [])
        lines.append(f"verdict: {verdict.get('decision')}" + (f" ({reasons})" if reasons else ""))
    ran = [run for run in report.runs if run.command and run.status != NOT_RUN]
    if ran:
        lines.append("ran:")
        for run in ran:
            place = f"  (in {run.working_directory})" if run.working_directory else ""
            for command in (run.command, *run.more_commands):
                lines.append(f"  {' '.join(command)}{place}")
    return "\n".join(lines) + "\n"


def render_markdown(report: ToolReport) -> str:
    lines = ["### Problems found", ""]
    if not report.findings:
        lines.append("No problems found by the tools that ran.")
    for item in report.findings:
        where = item.location_text()
        lines.append(f"- **{_label(item)}** `{where or item.id}` {item.message}")
        if item.comparison is not None:
            lines.append(f"  - {item.comparison.text()}")
        if item.called:
            lines.append(f"  - {_called_text(item)}")
        lines.append(f"  - fix: {item.fix}")
        if item.verify:
            lines.append(f"  - verify: `{item.verify_text()}`")
    lines.extend(["", "| Tool | Status | Detail |", "| --- | --- | --- |"])
    for run in report.runs:
        detail = (
            run.reason
            if run.status == NOT_RUN
            else (run.summary or _count(run.findings, "finding"))
        )
        lines.append(f"| {run.tool} | {run.status.replace('_', ' ')} | {detail} |")
    return "\n".join(lines) + "\n\n"


def progress_printer(stream: TextIO | None = None) -> Any:
    """Say on stderr when each tool starts and how it ended, so a slow test suite is visible."""

    out = stream or sys.stderr

    def report(tool: str, run: ToolRun | None) -> None:
        if run is None:
            out.write(f"doctor: running {tool}...\n")
        elif run.status == NOT_RUN:
            out.write(f"doctor: {tool} not run: {run.reason}\n")
        else:
            detail = run.summary or _count(run.findings, "finding")
            out.write(f"doctor: {tool} {run.status} ({detail}) in {_seconds(run.duration_ms)}\n")
        out.flush()

    return report
