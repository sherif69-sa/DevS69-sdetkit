"""Enterprise profile insights and the follow-up pass output."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from .doctor_advice import _evidence_next_commands
from .doctor_base import (
    ADAPTIVE_FAILURE_BUNDLE_SCHEMA_VERSION,
    ENTERPRISE_RERUN_FAILED_COMMAND,
    ENTERPRISE_RERUN_HIGH_COMMAND,
    EXIT_FAILED,
    NEXT_PASS_SCHEMA_VERSION,
    SEVERITY_ORDER,
    _write_out_file,
)


def _build_enterprise_insights(data: dict[str, Any]) -> dict[str, Any]:
    checks = data.get("checks", {})
    next_actions = data.get("next_actions", [])
    if not isinstance(next_actions, list):
        next_actions = []

    blockers: list[dict[str, Any]] = []
    optimization_queue: list[dict[str, Any]] = []
    for item in next_actions:
        if not isinstance(item, dict):
            continue
        check_id = str(item.get("id", "")).strip()
        severity = str(item.get("severity", "medium")).strip() or "medium"
        summary = str(item.get("summary", "")).strip()
        fix = item.get("fix", [])
        fix_list = [str(fix_item).strip() for fix_item in fix if str(fix_item).strip()]
        if severity == "high":
            blockers.append({"id": check_id, "summary": summary})
        priority = SEVERITY_ORDER.get(severity, SEVERITY_ORDER["medium"]) * 100
        check_item = checks.get(check_id, {})
        if isinstance(check_item, dict):
            evidence = check_item.get("evidence", [])
            priority += len(evidence) if isinstance(evidence, list) else 0
            priority += 5 if fix_list else 0
        optimization_queue.append(
            {
                "check_id": check_id,
                "severity": severity,
                "priority": priority,
                "summary": summary,
                "first_fix": fix_list[0] if fix_list else "",
            }
        )

    optimization_queue.sort(key=lambda row: (-int(row["priority"]), str(row["check_id"])))
    upgrade_meta = (
        data.get("checks", {}).get("upgrade_audit", {}).get("meta", {})
        if isinstance(data.get("checks", {}), dict)
        else {}
    )
    validation_commands: list[str] = []
    if isinstance(upgrade_meta, dict):
        validation_summary = upgrade_meta.get("validation_summary", [])
        if isinstance(validation_summary, list):
            for item in validation_summary:
                if not isinstance(item, dict):
                    continue
                command = str(item.get("command", "")).strip()
                if command and command not in validation_commands:
                    validation_commands.append(command)

    remediation_bundle: list[dict[str, Any]] = []
    checks_map = data.get("checks", {})
    for item in optimization_queue[:3]:
        check_id = str(item.get("check_id", "")).strip()
        check_row = checks_map.get(check_id, {}) if isinstance(checks_map, dict) else {}
        fix_items = check_row.get("fix", []) if isinstance(check_row, dict) else []
        fix_list = [str(fix).strip() for fix in fix_items if str(fix).strip()]
        if not fix_list:
            continue
        remediation_bundle.append(
            {
                "check_id": check_id,
                "severity": str(item.get("severity", "medium")),
                "action": fix_list[0],
                "validation": validation_commands[0] if validation_commands else "",
                "owner_hint": "repo-ops",
            }
        )

    score = data.get("score")
    if blockers:
        maturity_tier = "at_risk"
    elif not isinstance(score, int) or isinstance(score, bool):
        maturity_tier = "not_measured"  # no check ran
    elif score >= 95:
        maturity_tier = "production_hardened"
    elif score >= 80:
        maturity_tier = "hardening"
    else:
        maturity_tier = "stabilizing"

    next_pass_command = ""
    next_pass_reason = "none"
    alternate_commands: list[str] = []
    if blockers:
        next_pass_command = ENTERPRISE_RERUN_HIGH_COMMAND
        next_pass_reason = "blockers_present"
        alternate_commands = [ENTERPRISE_RERUN_HIGH_COMMAND, ENTERPRISE_RERUN_FAILED_COMMAND]
    elif next_actions:
        next_pass_command = ENTERPRISE_RERUN_FAILED_COMMAND
        next_pass_reason = "failed_checks_present"
        alternate_commands = [ENTERPRISE_RERUN_FAILED_COMMAND]

    return {
        "maturity_tier": maturity_tier,
        "blocker_count": len(blockers),
        "blockers": blockers[:5],
        "optimization_queue": optimization_queue[:8],
        "remediation_bundle": remediation_bundle,
        "execution_commands": _evidence_next_commands(data),
        "next_pass_command": next_pass_command,
        "next_pass_reason": next_pass_reason,
        "alternate_commands": alternate_commands,
        "focus": "Resolve blockers first, then execute the optimization queue in priority order.",
    }


def _load_adaptive_failure_bundle_signal(path: Path) -> dict[str, Any]:
    resolved = path.resolve()
    try:
        payload = json.loads(resolved.read_text(encoding="utf-8"))
    except Exception as exc:
        return {
            "enabled": True,
            "ok": False,
            "path": resolved.as_posix(),
            "error": f"failed to read adaptive failure bundle: {exc}",
        }

    if not isinstance(payload, dict):
        return {
            "enabled": True,
            "ok": False,
            "path": resolved.as_posix(),
            "error": "adaptive failure bundle payload is not a JSON object",
        }

    schema_version = str(payload.get("schema_version", ""))
    if schema_version != ADAPTIVE_FAILURE_BUNDLE_SCHEMA_VERSION:
        return {
            "enabled": True,
            "ok": False,
            "path": resolved.as_posix(),
            "schema_version": schema_version,
            "error": "unsupported adaptive failure bundle schema",
        }

    artifacts = payload.get("artifacts", {})
    artifacts_map = artifacts if isinstance(artifacts, dict) else {}
    status = str(payload.get("status", "unknown"))
    review_first = bool(payload.get("review_first", False))
    diagnosis_count = int(payload.get("diagnosis_count", 0) or 0)

    return {
        "enabled": True,
        "ok": status in {"clear", "monitor"} and diagnosis_count == 0 and not review_first,
        "path": resolved.as_posix(),
        "schema_version": schema_version,
        "status": status,
        "primary_diagnosis_code": str(payload.get("primary_diagnosis_code", "") or ""),
        "diagnosis_count": diagnosis_count,
        "review_first": review_first,
        "safe_to_auto_fix": bool(payload.get("safe_to_auto_fix", False)),
        "operator_brief_markdown": str(artifacts_map.get("operator_brief_markdown", "")),
    }


def _emit_next_pass_only(ns: argparse.Namespace, data: dict[str, Any]) -> int:
    """Write only the enterprise follow-up command (`--enterprise-next-pass-only`)."""
    enterprise_raw = data.get("enterprise", {})
    enterprise = enterprise_raw if isinstance(enterprise_raw, dict) else {}
    next_pass = str(enterprise.get("next_pass_command", "")).strip()
    next_pass_reason = str(enterprise.get("next_pass_reason", "none")).strip()
    alternate_commands = enterprise.get("alternate_commands", [])
    if not isinstance(alternate_commands, list):
        alternate_commands = []
    alternate_commands = [
        str(command).strip() for command in alternate_commands if str(command).strip()
    ]
    if str(getattr(ns, "failure_bundle", "")):
        data["adaptive_failure_bundle"] = _load_adaptive_failure_bundle_signal(
            Path(str(ns.failure_bundle))
        )

    if ns.diagnose or ns.prescribe:
        output_format = "json" if (ns.format == "json" or ns.json) else "text"
        diagnosis_out_path = Path(ns.out) if ns.out else None

        from . import doctor_diagnosis

        diagnosis_contract = doctor_diagnosis.build_diagnosis_payload(data)

        if ns.prescribe:
            from . import doctor_prescriptions

            prescription_contract = doctor_prescriptions.build_prescription_payload(
                diagnosis_contract
            )
            doctor_prescriptions.write_output(
                prescription_contract,
                diagnosis_out_path,
                output_format=output_format,
            )
        else:
            doctor_diagnosis.write_output(
                diagnosis_contract,
                diagnosis_out_path,
                output_format=output_format,
            )
        return 0

    if ns.format == "json" or ns.json:
        payload = {
            "schema_version": NEXT_PASS_SCHEMA_VERSION,
            "workflow": "doctor",
            "profile": "enterprise",
            "profile_mode": str(data.get("profile_mode", "")),
            "selected_checks": list(data.get("selected_checks", [])),
            "next_pass_command": next_pass,
            "next_pass_reason": next_pass_reason or "none",
            "alternate_commands": alternate_commands,
            "has_next_pass": bool(next_pass),
            "exit_code_hint": 2 if next_pass else 0,
            "message": "no follow-up pass required" if not next_pass else "next pass available",
        }
        output = json.dumps(payload, sort_keys=True) + "\n"
    elif ns.format == "md":
        first_line = f"`{next_pass}`" if next_pass else "_no follow-up pass required_"
        alt_line = (
            "`alternates: " + " | ".join(alternate_commands) + "`"
            if alternate_commands
            else "`alternates: none`"
        )
        output = (
            first_line + "\n" + f"`reason: {next_pass_reason or 'none'}`" + "\n" + alt_line + "\n"
        )
    else:
        first_line = next_pass or "no follow-up pass required"
        alt_line = "alternates: " + (
            " | ".join(alternate_commands) if alternate_commands else "none"
        )
        output = (
            first_line + "\n" + f"reason: {next_pass_reason or 'none'}" + "\n" + alt_line + "\n"
        )
    if ns.out:
        if not _write_out_file(Path(ns.out), output):
            return EXIT_FAILED
    else:
        sys.stdout.write(output)
    if ns.enterprise_next_pass_exit_code and next_pass:
        return 2
    return 0
