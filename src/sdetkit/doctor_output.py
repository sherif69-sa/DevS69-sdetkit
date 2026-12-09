"""Render the doctor report and write it, with its snapshot and workspace record."""

from __future__ import annotations

import argparse
import difflib
import json
import sys
from pathlib import Path
from typing import Any

from .doctor_advice import _format_next_action_text
from .doctor_base import (
    EXIT_FAILED,
    EXIT_OK,
    SCHEMA_VERSION,
    SEVERITY_ORDER,
    _check_ran,
    _read_text,
    _score_text,
    _stable_json,
    _write_out_file,
)
from .doctor_evidence import _write_evidence
from .evidence.evidence_workspace import record_workspace_run
from .security import SecurityError, safe_path
from .state_dir import shown


def _evidence_identity(item: dict[str, Any]) -> tuple[str, str, str]:
    return (
        str(item.get("type", "")),
        str(item.get("path", "")),
        str(item.get("message", "")),
    )


def _new_snapshot_evidence(snapshot_text: str, current: dict[str, Any]) -> list[dict[str, str]]:
    try:
        previous = json.loads(snapshot_text)
    except json.JSONDecodeError:
        return []
    if not isinstance(previous, dict):
        return []

    previous_checks = previous.get("checks")
    current_checks = current.get("checks")
    if not isinstance(previous_checks, dict) or not isinstance(current_checks, dict):
        return []

    new_items: list[dict[str, str]] = []
    for check_id, check in sorted(current_checks.items()):
        if not isinstance(check, dict):
            continue
        current_evidence = check.get("evidence", [])
        if not isinstance(current_evidence, list):
            continue

        previous_check = previous_checks.get(check_id, {})
        previous_evidence = (
            previous_check.get("evidence", []) if isinstance(previous_check, dict) else []
        )
        previous_keys = {
            _evidence_identity(item) for item in previous_evidence if isinstance(item, dict)
        }

        for item in current_evidence:
            if not isinstance(item, dict):
                continue
            if _evidence_identity(item) in previous_keys:
                continue

            entry = {"check": str(check_id)}
            for field in ("type", "path", "message"):
                value = item.get(field)
                if value is not None:
                    entry[field] = str(value)
            new_items.append(entry)

    return new_items


def _status_label(item: dict[str, Any]) -> str:
    """PASS or FAIL for a check that ran; NOT RUN for one that did not."""
    if not _check_ran(item):
        return "NOT RUN"
    return "PASS" if item.get("ok") else "FAIL"


def _checks_ran_text(quality: object) -> str:
    """How many of the selected checks ran, such as `1 of 13 checks ran`."""
    if not isinstance(quality, dict):
        return "no checks ran"
    ran = int(quality.get("passed_checks", 0) or 0) + int(quality.get("failed_checks", 0) or 0)
    selected = int(quality.get("selected_checks", 0) or 0)
    return f"{ran} of {selected} checks ran"


def _format_doctor_markdown(data: dict[str, Any]) -> str:
    checks = data.get("checks", {})
    ordered_ids = sorted(checks)
    quality = data.get("quality", {})
    lines = [
        "### SDET Doctor Report",
        f"- overall: {'PASS' if data.get('ok') else 'FAIL'}",
        f"- score: {_score_text(data.get('score'))} ({_checks_ran_text(quality)})",
        (
            "- quality: "
            f"{quality.get('passed_checks', 0)} passed / "
            f"{quality.get('failed_checks', 0)} failed / "
            f"{quality.get('skipped_checks', 0)} not run"
        ),
        "",
        "| Check | Severity | Status | Summary |",
        "| --- | --- | --- | --- |",
    ]
    for check_id in ordered_ids:
        item = checks[check_id]
        lines.append(
            f"| `{check_id}` | {item.get('severity', 'medium')} | {_status_label(item)} | {item.get('summary') or ''} |"
        )

    action_rows: list[tuple[int, str, str]] = []
    for check_id in ordered_ids:
        item = checks[check_id]
        if not _check_ran(item) or item.get("ok"):
            continue
        severity = str(item.get("severity", "medium"))
        rank = SEVERITY_ORDER.get(severity, SEVERITY_ORDER["medium"])
        for fix in item.get("fix", []):
            action_rows.append((rank, check_id, str(fix)))

    lines.append("")
    lines.append("#### Quality summary")
    if isinstance(quality, dict) and quality:
        pass_rate = quality.get("pass_rate")
        if pass_rate is None:
            lines.append("- pass rate: none, no check ran")
        else:
            lines.append(
                f"- pass rate: {pass_rate}% across {quality.get('actionable_checks', 0)} check(s) that ran"
            )
        lines.append(
            f"- highest failure severity: {quality.get('highest_failure_severity', 'none')}"
        )
        failed_check_ids = quality.get("failed_check_ids", [])
        if isinstance(failed_check_ids, list) and failed_check_ids:
            lines.append(
                "- failing checks: " + ", ".join(f"`{check_id}`" for check_id in failed_check_ids)
            )
        else:
            lines.append("- failing checks: none")
        not_run = quality.get("not_run_check_ids", [])
        if isinstance(not_run, list) and not_run:
            lines.append("- not run: " + ", ".join(f"`{check_id}`" for check_id in not_run))
        lines.append(
            f"- hint coverage: {quality.get('hint_count', 0)} hint(s), {quality.get('fix_count', 0)} fix item(s), {quality.get('evidence_count', 0)} evidence item(s)"
        )
        severity_breakdown = quality.get("failed_severity_breakdown", {})
        if isinstance(severity_breakdown, dict):
            lines.append(
                "- failure mix: "
                f"high {severity_breakdown.get('high', 0)}, "
                f"medium {severity_breakdown.get('medium', 0)}, "
                f"low {severity_breakdown.get('low', 0)}"
            )
        lines.append(
            f"- fix-ready checks: {quality.get('checks_with_fix', 0)}, evidence-rich checks: {quality.get('checks_with_evidence', 0)}"
        )
    else:
        lines.append("- None")
    lines.append("")
    lines.append("#### Action items")
    if action_rows:
        for _rank, check_id, fix in sorted(
            action_rows, key=lambda item: (-item[0], item[1], item[2])
        ):
            lines.append(f"- `{check_id}`: {fix}")
    else:
        lines.append("- None")

    lines.append("")
    lines.append("#### Evidence")
    has_evidence = False
    for check_id in ordered_ids:
        item = checks[check_id]
        if not _check_ran(item) or item.get("ok"):
            continue
        evidence = item.get("evidence", [])
        if not evidence:
            continue
        has_evidence = True
        lines.append(f"- `{check_id}`")
        for ev in evidence:
            message = str(ev.get("message", ""))
            path = ev.get("path")
            if path:
                lines.append(f"  - {message} ({path})")
            else:
                lines.append(f"  - {message}")
    if not has_evidence:
        lines.append("- None")
    lines.append("")
    lines.append("#### Hints")
    hints = data.get("hints", [])
    if hints:
        for hint in hints:
            lines.append(f"- {hint}")
    else:
        lines.append("- None")
    enterprise = data.get("enterprise", {})
    if isinstance(enterprise, dict):
        lines.append("")
        lines.append("#### Enterprise execution")
        profile_mode = str(data.get("profile_mode", "")).strip()
        if profile_mode:
            lines.append(f"- profile mode: `{profile_mode}`")
        lines.append(f"- maturity tier: `{enterprise.get('maturity_tier', 'unknown')}`")
        lines.append(f"- blocker count: {enterprise.get('blocker_count', 0)}")
        next_pass = str(enterprise.get("next_pass_command", "")).strip()
        next_pass_reason = str(enterprise.get("next_pass_reason", "none")).strip() or "none"
        lines.append(f"- next pass reason: `{next_pass_reason}`")
        if next_pass:
            lines.append(f"- next pass command: `{next_pass}`")
        blockers = enterprise.get("blockers", [])
        if isinstance(blockers, list) and blockers:
            lines.append("- blockers:")
            for blocker in blockers[:3]:
                if not isinstance(blocker, dict):
                    continue
                lines.append(f"  - `{blocker.get('id', '')}`: {blocker.get('summary', '')}")
        queue = enterprise.get("optimization_queue", [])
        if isinstance(queue, list) and queue:
            lines.append("- optimization queue:")
            for item in queue[:3]:
                if not isinstance(item, dict):
                    continue
                lines.append(
                    f"  - `{item.get('check_id', '')}` ({item.get('severity', 'medium')}): {item.get('summary', '')}"
                )
        bundle = enterprise.get("remediation_bundle", [])
        if isinstance(bundle, list) and bundle:
            lines.append("- remediation bundle:")
            for row in bundle[:3]:
                if not isinstance(row, dict):
                    continue
                lines.append(f"  - `{row.get('check_id', '')}`: {row.get('action', '')}")
    card = data.get("next_action")
    if isinstance(card, dict):
        lines.append("")
        lines.append("#### Next action")
        lines.append(f"- decision: `{card.get('decision', '')}`")
        lines.append(f"- classification: `{card.get('classification', '')}`")
        lines.append(f"- first_failure: `{card.get('first_failure', '')}`")
        lines.append(f"- affected_file: `{card.get('affected_file', '')}`")
        lines.append(f"- next_command: `{card.get('next_command', '')}`")
        lines.append(f"- authority: `{card.get('authority', '')}`")
    return "\n".join(lines) + "\n"


def _render_text_report(ns: argparse.Namespace, data: dict[str, Any]) -> str:
    """Render the default plain-text report."""
    lines = [
        f"doctor score: {_score_text(data.get('score'))} ({_checks_ran_text(data.get('quality'))})"
    ]
    judgment = data.get("judgment", {})
    if isinstance(judgment, dict):
        lines.append(
            "judgment_summary: "
            f"status={judgment.get('status')} severity={judgment.get('severity')} confidence={judgment.get('confidence', {}).get('score')}"
        )
    checks = data.get("checks", {})
    for key in sorted(checks):
        item = checks[key]
        marker = {"PASS": "OK", "FAIL": "FAIL"}.get(_status_label(item), "NOT RUN")
        lines.append(f"[{marker}] {key}: {item.get('summary') or ''}")
    top = judgment.get("top_judgment", {}) if isinstance(judgment, dict) else {}
    if isinstance(top, dict) and top.get("next_move"):
        lines.append(f"judgment_next_move: {top.get('next_move')}")
    contradictions = judgment.get("contradictions", []) if isinstance(judgment, dict) else []
    if isinstance(contradictions, list) and contradictions:
        lines.append(f"judgment_contradictions: {len(contradictions)}")
    lines.append("recommendations:")
    for rec in data.get("recommendations", []):
        lines.append(f"- {rec}")
    hints = data.get("hints", [])
    if hints:
        lines.append("hints:")
        for hint in hints:
            lines.append(f"- {hint}")
    enterprise = data.get("enterprise", {})
    if isinstance(enterprise, dict):
        lines.append("enterprise:")
        profile_mode = str(data.get("profile_mode", "")).strip()
        if profile_mode:
            lines.append(f"- profile_mode: {profile_mode}")
        lines.append(f"- maturity_tier: {enterprise.get('maturity_tier')}")
        lines.append(f"- blocker_count: {enterprise.get('blocker_count', 0)}")
        next_pass = str(enterprise.get("next_pass_command", "")).strip()
        next_pass_reason = str(enterprise.get("next_pass_reason", "none")).strip() or "none"
        lines.append(f"- next_pass_reason: {next_pass_reason}")
        if next_pass:
            lines.append(f"- next_pass_command: {next_pass}")
        blockers = enterprise.get("blockers", [])
        if isinstance(blockers, list):
            for blocker in blockers[:3]:
                if not isinstance(blocker, dict):
                    continue
                lines.append(f"- blocker {blocker.get('id')}: {blocker.get('summary', '')}")
        queue = enterprise.get("optimization_queue", [])
        if isinstance(queue, list) and queue:
            lines.append("- optimization_queue:")
            for item in queue[:3]:
                if not isinstance(item, dict):
                    continue
                lines.append(
                    f"  - {item.get('check_id')} ({item.get('severity')}): {item.get('summary', '')}"
                )
        bundle = enterprise.get("remediation_bundle", [])
        if isinstance(bundle, list) and bundle:
            lines.append("- remediation_bundle:")
            for row in bundle[:3]:
                if not isinstance(row, dict):
                    continue
                lines.append(f"  - {row.get('check_id')}: {row.get('action', '')}")
    if getattr(ns, "explain", False):
        explain = data.get("explain", {})
        if isinstance(explain, dict):
            lines.append("explain:")
            for step in explain.get("steps", []):
                if not isinstance(step, dict):
                    continue
                lines.append(
                    f"- p{step.get('priority')} {step.get('check_id')} confidence={step.get('confidence')}: {step.get('recommended_fix')}"
                )
    lines.extend(_format_next_action_text(data))
    return "\n".join(lines) + "\n"


def _apply_snapshot_options(
    ns: argparse.Namespace, data: dict[str, Any], output: str, gate_ok: bool, *, is_json: bool
) -> tuple[str, bool]:
    """Handle `--snapshot` and `--diff-snapshot`; return the output and the gate result."""
    snap_base = data
    stable_text = _stable_json(snap_base)

    if isinstance(getattr(ns, "snapshot", None), str) and ns.snapshot:
        Path(ns.snapshot).write_text(stable_text, encoding="utf-8")

    if isinstance(getattr(ns, "diff_snapshot", None), str) and ns.diff_snapshot:
        snap_path = Path(ns.diff_snapshot)
        snap_text = _read_text(snap_path) if snap_path.exists() else ""
        diff_ok = snap_text == stable_text
        diff_summary: list[str] = []
        if not diff_ok:
            diff_summary.append("snapshot drift detected")
            if not snap_path.exists():
                diff_summary.append("snapshot file missing")
            gate_ok = False
            data["ok"] = False

        data["snapshot_diff_ok"] = diff_ok
        data["snapshot_diff_summary"] = diff_summary
        new_evidence = _new_snapshot_evidence(snap_text, data) if snap_text else []
        if new_evidence:
            data["snapshot_new_evidence"] = new_evidence

        if getattr(ns, "diff", False) and not diff_ok:
            n = int(getattr(ns, "diff_context", 3) or 0)
            n = n if n >= 0 else 0
            a = snap_text
            b = stable_text
            try:
                ao = json.loads(a)
                a = json.dumps(ao, sort_keys=True, indent=2, ensure_ascii=True) + "\n"
            except json.JSONDecodeError:
                a = snap_text
            try:
                bo = json.loads(b)
                b = json.dumps(bo, sort_keys=True, indent=2, ensure_ascii=True) + "\n"
            except json.JSONDecodeError:
                b = stable_text
            diff_lines = difflib.unified_diff(
                a.splitlines(keepends=True),
                b.splitlines(keepends=True),
                fromfile="snapshot",
                tofile="current",
                n=n,
            )
            diff_text = "".join(diff_lines)
            if diff_text and not diff_text.endswith("\n"):
                diff_text += "\n"
            data["snapshot_diff"] = diff_text

        if is_json:
            output = _stable_json(data)
    return output, gate_ok


def _write_outputs(
    ns: argparse.Namespace,
    root: Path,
    data: dict[str, Any],
    output: str,
    *,
    gate_ok: bool,
    is_json: bool,
) -> int:
    """Write the report, the evidence pack and the workspace record; return the exit code."""
    out_path: Path | None = None
    out_path_display: str | None = None
    if ns.out:
        try:
            out_path = safe_path(root, str(ns.out), allow_absolute=True)
        except SecurityError as exc:
            sys.stderr.write(f"doctor: --out rejected: {exc}\n")
            return EXIT_FAILED
        if not _write_out_file(out_path, output):
            return EXIT_FAILED
        out_path_display = str(ns.out)
        data["output_path"] = out_path_display
    else:
        data["output_path"] = ""

    evidence_dir: Path | None = None
    if isinstance(ns.evidence_dir, str) and ns.evidence_dir.strip():
        try:
            evidence_dir = safe_path(root, ns.evidence_dir.strip(), allow_absolute=True)
        except SecurityError as exc:
            sys.stderr.write(f"doctor: --evidence-dir rejected: {exc}\n")
            return EXIT_FAILED

    if isinstance(ns.evidence_dir, str) and ns.evidence_dir.strip():
        evidence_ok, evidence_error = _write_evidence(
            root,
            evidence_dir if evidence_dir is not None else Path(ns.evidence_dir.strip()),
            data,
            profile=str(getattr(ns, "evidence_profile", "full")),
            include=str(getattr(ns, "evidence_include", "all")),
        )
        if not evidence_ok:
            if is_json:
                fail_payload = {
                    "schema_version": SCHEMA_VERSION,
                    "ok": False,
                    "error": {
                        "code": "doctor_evidence_empty",
                        "message": evidence_error,
                    },
                }
                sys.stdout.write(_stable_json(fail_payload))
            sys.stderr.write(f"doctor: evidence write failed: {evidence_error}\n")
            return EXIT_FAILED

    if not ns.no_workspace:
        try:
            validated_workspace_root = safe_path(root, str(ns.workspace_root), allow_absolute=True)
        except SecurityError as exc:
            sys.stderr.write(f"doctor: --workspace-root rejected: {exc}\n")
            return EXIT_FAILED
        requested_workspace_root = Path(str(ns.workspace_root))
        workspace_root = (
            validated_workspace_root
            if requested_workspace_root.is_absolute()
            else requested_workspace_root
        )
        workspace_artifacts: dict[str, str] = {}
        if out_path_display is not None:
            workspace_artifacts["doctor_output"] = out_path_display
        if evidence_dir is not None:
            workspace_artifacts["doctor_evidence_json"] = (
                evidence_dir / "doctor-evidence.json"
            ).as_posix()
            workspace_artifacts["doctor_evidence_markdown"] = (
                evidence_dir / "doctor-evidence.md"
            ).as_posix()
            workspace_artifacts["doctor_evidence_manifest"] = (
                evidence_dir / "doctor-evidence-manifest.json"
            ).as_posix()
        workspace_entry = record_workspace_run(
            workspace_root=workspace_root,
            workflow="doctor",
            scope=root.name or "repo",
            payload=data,
            artifacts=workspace_artifacts,
            recommendations=list(data.get("recommendations", [])),
        )
        # The user's cache path is this machine's: the report shows `<sdetkit-cache>/...`.
        workspace_entry["workspace_manifest"] = shown(workspace_entry["workspace_manifest"], root)
        data["workspace"] = workspace_entry
        if is_json:
            output = _stable_json(data)
            if out_path is not None:
                out_path.write_text(output, encoding="utf-8")

    sys.stdout.write(output)

    if not gate_ok and not is_json:
        sys.stderr.write("doctor: problems found\n")

    return EXIT_OK if gate_ok else EXIT_FAILED
