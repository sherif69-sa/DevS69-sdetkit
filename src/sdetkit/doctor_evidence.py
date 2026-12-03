"""Write the doctor evidence pack."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .doctor_advice import _evidence_next_commands, _surface_consistency
from .doctor_base import (
    CHECK_ORDER,
    EVIDENCE_MANIFEST_SCHEMA_VERSION,
    EVIDENCE_SCHEMA_VERSION,
    _score_or_none,
    _score_text,
)


def _evidence_diagnostics_rows(checks: dict[str, Any]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for check_id in CHECK_ORDER:
        item = checks.get(check_id)
        if not isinstance(item, dict) or item.get("skipped"):
            continue
        fix = item.get("fix", [])
        evidence = item.get("evidence", [])
        rows.append(
            {
                "id": check_id,
                "status": "pass" if item.get("ok") else "fail",
                "severity": str(item.get("severity", "medium")),
                "summary": str(item.get("summary", "")),
                "fix_count": len(fix) if isinstance(fix, list) else 0,
                "evidence_count": len(evidence) if isinstance(evidence, list) else 0,
            }
        )
    return rows


def _structured_recommendations(data: dict[str, Any]) -> list[dict[str, Any]]:
    recs: list[dict[str, Any]] = []
    for priority, item in enumerate(data.get("next_actions", []), start=1):
        if not isinstance(item, dict):
            continue
        fixes = item.get("fix", [])
        fix_list = [str(fix) for fix in fixes if isinstance(fix, str)]
        commands: list[str] = []
        for candidate in fix_list:
            if candidate.startswith("python ") or candidate.startswith("python3 "):
                commands.append(candidate)
        recs.append(
            {
                "check_id": str(item.get("id", "")),
                "priority": priority,
                "purpose": str(item.get("summary", "")),
                "severity": str(item.get("severity", "medium")),
                "summary": str(item.get("summary", "")),
                "suggested_command": commands[0] if commands else "",
                "commands": commands[:3],
                "actions": fix_list[:5],
                "related_checks": [str(item.get("id", ""))] if item.get("id") else [],
                "related_evidence_refs": [],
            }
        )
    evidence_refs = data.get("evidence_refs_by_check", {})
    if isinstance(evidence_refs, dict):
        for rec in recs:
            check_id = str(rec.get("check_id", ""))
            refs = evidence_refs.get(check_id, [])
            if not isinstance(refs, list):
                continue
            rec["related_evidence_refs"] = sorted(str(ref) for ref in refs if str(ref).strip())[:5]
    return recs


def _select_evidence_rows(
    *,
    profile: str,
    include: str,
    failed_checks: list[dict[str, Any]],
    passing_controls: list[dict[str, Any]],
    diagnostics_rows: list[dict[str, Any]],
    structured_recommendations: list[dict[str, Any]],
    evidence_refs: list[dict[str, str]],
) -> dict[str, Any]:
    failed_ids = {str(row.get("id", "")) for row in failed_checks}
    actionable_ids = {
        str(row.get("check_id", ""))
        for row in structured_recommendations
        if str(row.get("check_id", "")).strip()
    }
    if not actionable_ids:
        actionable_ids = set(failed_ids)
    selected_ids = set(failed_ids)
    include_pass_controls = True
    include_recommendations = True
    if include == "failed":
        include_pass_controls = False
        include_recommendations = False
    elif include == "actionable":
        selected_ids = actionable_ids
    elif include == "all":
        selected_ids = {
            str(row.get("id", "")) for row in diagnostics_rows if str(row.get("id", "")).strip()
        }
    if profile == "ci":
        allowed = {
            "pyproject",
            "ci_workflows",
            "security_files",
            "pre_commit",
            "deps",
            "clean_tree",
        }
        selected_ids = {check_id for check_id in selected_ids if check_id in allowed}
    elif profile == "release":
        allowed = {
            "pyproject",
            "clean_tree",
            "release_meta",
            "repo_readiness",
            "upgrade_audit",
            "ci_workflows",
        }
        selected_ids = {check_id for check_id in selected_ids if check_id in allowed}
    filtered_failed = [row for row in failed_checks if row.get("id") in selected_ids]
    filtered_controls = [row for row in passing_controls if row.get("id") in selected_ids]
    filtered_diag = [row for row in diagnostics_rows if row.get("id") in selected_ids]
    filtered_recs = [
        row for row in structured_recommendations if str(row.get("check_id", "")) in selected_ids
    ]
    filtered_refs = [row for row in evidence_refs if row.get("check_id") in selected_ids]
    if not include_pass_controls:
        filtered_controls = []
    if not include_recommendations:
        filtered_recs = []
    return {
        "failed_checks": filtered_failed,
        "passing_controls": filtered_controls,
        "diagnostics_rows": filtered_diag,
        "structured_recommendations": filtered_recs,
        "evidence_refs": filtered_refs,
        "selected_check_ids": sorted(selected_ids),
    }


def _write_evidence(
    root: Path, evidence_dir: Path, data: dict[str, Any], *, profile: str, include: str
) -> tuple[bool, str]:
    quality = data.get("quality", {})
    checks = data.get("checks", {})
    selected = data.get("selected_checks", [])
    if (
        not isinstance(quality, dict)
        or not isinstance(checks, dict)
        or not isinstance(selected, list)
        or int(quality.get("actionable_checks", 0)) <= 0
    ):
        return (
            False,
            "doctor evidence requires at least one actionable check; rerun doctor with checks enabled",
        )

    failed_checks: list[dict[str, Any]] = []
    passing_controls: list[dict[str, Any]] = []
    evidence_refs: list[dict[str, str]] = []
    evidence_refs_by_check: dict[str, list[str]] = {}

    for check_id in CHECK_ORDER:
        item = checks.get(check_id)
        if not isinstance(item, dict) or item.get("skipped"):
            continue
        row = {
            "id": check_id,
            "severity": str(item.get("severity", "medium")),
            "summary": str(item.get("summary", "")),
        }
        if item.get("ok"):
            if row["severity"] in {"high", "medium"}:
                passing_controls.append(row)
        else:
            failed_checks.append(row)
        for ev in item.get("evidence", []):
            if not isinstance(ev, dict):
                continue
            path = str(ev.get("path", "")).strip()
            if path:
                evidence_refs_by_check.setdefault(check_id, []).append(path)
                evidence_refs.append(
                    {
                        "check_id": check_id,
                        "path": path,
                        "message": str(ev.get("message", "")).strip(),
                    }
                )

    next_commands = _evidence_next_commands(data)
    if not failed_checks and not passing_controls and not evidence_refs and not next_commands:
        return (
            False,
            "doctor evidence is empty: no failures or actionable next commands were found",
        )

    diagnostics_rows = _evidence_diagnostics_rows(checks)
    data["evidence_refs_by_check"] = evidence_refs_by_check
    structured_recommendations = _structured_recommendations(data)
    surface_consistency = _surface_consistency(data, checks)
    filtered = _select_evidence_rows(
        profile=profile,
        include=include,
        failed_checks=failed_checks,
        passing_controls=passing_controls,
        diagnostics_rows=diagnostics_rows,
        structured_recommendations=structured_recommendations,
        evidence_refs=evidence_refs,
    )

    evidence_payload = {
        "schema_version": EVIDENCE_SCHEMA_VERSION,
        "doctor_schema_version": data.get("schema_version"),
        "profile": profile,
        "include": include,
        "ok": bool(data.get("ok")),
        "score": _score_or_none(data.get("score")),
        "policy": data.get("policy", {}),
        "quality": quality,
        "summary": {
            "selected_checks": len(selected),
            "actionable_checks": int(quality.get("actionable_checks", 0)),
            "failed_checks": int(quality.get("failed_checks", 0)),
            "passed_checks": int(quality.get("passed_checks", 0)),
            "skipped_checks": int(quality.get("skipped_checks", 0)),
            "highest_failure_severity": str(quality.get("highest_failure_severity", "none")),
        },
        "failed_checks": filtered["failed_checks"],
        "passing_controls": filtered["passing_controls"],
        "next_commands": next_commands,
        "structured_recommendations": filtered["structured_recommendations"],
        "diagnostics_rows": filtered["diagnostics_rows"],
        "surface_consistency": surface_consistency,
        "evidence_refs": sorted(
            filtered["evidence_refs"],
            key=lambda item: (item["check_id"], item["path"], item["message"]),
        ),
        "selected_check_ids": filtered["selected_check_ids"],
        "artifacts": {
            "doctor_output": str(data.get("output_path", "")),
            "evidence_json": "doctor-evidence.json",
            "evidence_markdown": "doctor-evidence.md",
            "evidence_manifest": "doctor-evidence-manifest.json",
        },
    }

    evidence_lines = [
        "# SDETKit doctor evidence",
        "",
        f"- overall: {'PASS' if evidence_payload['ok'] else 'FAIL'}",
        f"- score: {_score_text(evidence_payload['score'])}",
        (
            "- quality: "
            f"{evidence_payload['summary']['passed_checks']} passed / "
            f"{evidence_payload['summary']['failed_checks']} failed / "
            f"{evidence_payload['summary']['skipped_checks']} skipped"
        ),
        "",
        "## Failed checks",
    ]
    if evidence_payload["failed_checks"]:
        for row in evidence_payload["failed_checks"]:
            evidence_lines.append(f"- `{row['id']}` ({row['severity']}): {row['summary']}")
    else:
        evidence_lines.append("- none")

    evidence_lines.append("")
    evidence_lines.append("## Stable passing controls")
    if evidence_payload["passing_controls"]:
        for row in evidence_payload["passing_controls"]:
            evidence_lines.append(f"- `{row['id']}` ({row['severity']}): {row['summary']}")
    else:
        evidence_lines.append("- none")

    evidence_lines.append("")
    evidence_lines.append("## Recommended next commands")
    if next_commands:
        for cmd in next_commands:
            evidence_lines.append(f"- `{cmd}`")
    else:
        evidence_lines.append("- none")

    evidence_lines.append("")
    evidence_lines.append("## Diagnostics rows")
    evidence_lines.append("| Check | Status | Severity | Evidence | Actions |")
    evidence_lines.append("| --- | --- | --- | ---: | ---: |")
    for row in evidence_payload["diagnostics_rows"]:
        evidence_lines.append(
            f"| `{row['id']}` | {row['status']} | {row['severity']} | {row['evidence_count']} | {row['fix_count']} |"
        )

    evidence_lines.append("")
    evidence_lines.append("## Evidence references")
    if evidence_payload["evidence_refs"]:
        for ref in evidence_payload["evidence_refs"][:20]:
            detail = f"- `{ref['check_id']}`: `{ref['path']}`"
            if ref["message"]:
                detail += f" \u2014 {ref['message']}"
            evidence_lines.append(detail)
    else:
        evidence_lines.append("- none")

    evidence_lines.append("")
    evidence_lines.append("## Surface consistency")
    if surface_consistency["ok"]:
        evidence_lines.append("- doctor evidence surfaces are consistent")
    else:
        evidence_lines.append(
            f"- detected {surface_consistency['mismatch_count']} cross-surface mismatch(es)"
        )
        for mismatch in surface_consistency["mismatches"][:10]:
            evidence_lines.append(
                f"- `{mismatch['check_id']}` / `{mismatch['field']}`: {mismatch['message']}"
            )
    evidence_lines.append("")
    evidence_lines.append("## Evidence profile")
    evidence_lines.append(f"- profile: `{profile}`")
    evidence_lines.append(f"- include: `{include}`")
    evidence_lines.append(
        f"- selected checks: {', '.join(f'`{check_id}`' for check_id in evidence_payload['selected_check_ids']) or 'none'}"
    )
    evidence_lines.append("")

    evidence_dir.mkdir(parents=True, exist_ok=True)
    manifest_payload = {
        "schema_version": EVIDENCE_MANIFEST_SCHEMA_VERSION,
        "doctor_schema_version": data.get("schema_version"),
        "profile": profile,
        "include": include,
        "ok": bool(evidence_payload["ok"]),
        "score": _score_or_none(evidence_payload["score"]),
        "summary": {
            "selected_checks": len(evidence_payload["selected_check_ids"]),
            "failed_checks": len(evidence_payload["failed_checks"]),
            "passing_controls": len(evidence_payload["passing_controls"]),
            "recommendations": len(evidence_payload["structured_recommendations"]),
            "evidence_refs": len(evidence_payload["evidence_refs"]),
        },
        "artifacts": {
            "doctor_output": str(data.get("output_path", "")),
            "evidence_json": "doctor-evidence.json",
            "evidence_markdown": "doctor-evidence.md",
            "evidence_manifest": "doctor-evidence-manifest.json",
        },
        "ordering": {
            "check_order_source": "sdetkit.doctor.CHECK_ORDER",
            "evidence_refs_sorted_by": ["check_id", "path", "message"],
            "structured_recommendations_sorted_by": ["priority", "check_id"],
        },
        "surface_consistency": {
            "ok": bool(surface_consistency.get("ok", False)),
            "mismatch_count": int(surface_consistency.get("mismatch_count", 0)),
            "mismatches": list(surface_consistency.get("mismatches", []))[:5],
        },
    }
    (evidence_dir / "doctor-evidence.json").write_text(
        json.dumps(evidence_payload, sort_keys=True, indent=2) + "\n",
        encoding="utf-8",
    )
    (evidence_dir / "doctor-evidence.md").write_text("\n".join(evidence_lines), encoding="utf-8")
    (evidence_dir / "doctor-evidence-manifest.json").write_text(
        json.dumps(manifest_payload, sort_keys=True, indent=2) + "\n",
        encoding="utf-8",
    )
    return True, ""
