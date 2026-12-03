"""Recommendations, hints, quality summary and next actions for a doctor run."""

from __future__ import annotations

from typing import Any

from .doctor_base import CHECK_ORDER, SEVERITY_ORDER, _int_value
from .utils.bools import coerce_bool


def _build_explain_payload(data: dict[str, Any]) -> dict[str, Any]:
    judgment = data.get("judgment", {}) if isinstance(data.get("judgment"), dict) else {}
    confidence_obj = judgment.get("confidence", {}) if isinstance(judgment, dict) else {}
    confidence_score = confidence_obj.get("score") if isinstance(confidence_obj, dict) else 0
    base_confidence = (
        float(confidence_score) / 100.0 if isinstance(confidence_score, (int, float)) else 0.0
    )
    explain_steps: list[dict[str, Any]] = []
    severity_weight = {"high": 0.95, "medium": 0.75, "low": 0.6}
    for index, action in enumerate(data.get("next_actions", []), start=1):
        if not isinstance(action, dict):
            continue
        severity = str(action.get("severity", "medium"))
        weighted = round(
            min(0.99, max(0.05, base_confidence * severity_weight.get(severity, 0.7))), 2
        )
        fix_list = action.get("fix", [])
        first_fix = (
            fix_list[0] if isinstance(fix_list, list) and fix_list else "Review check output"
        )
        explain_steps.append(
            {
                "priority": index,
                "check_id": str(action.get("id", "unknown")),
                "severity": severity,
                "confidence": weighted,
                "reason": str(action.get("summary", "")),
                "recommended_fix": str(first_fix),
            }
        )
    return {
        "mode": "doctor-explain",
        "overall_ok": bool(data.get("ok")),
        "summary": "Prioritized remediation plan generated from current doctor findings.",
        "steps": explain_steps,
    }


def _recommendations(data: dict[str, Any]) -> list[str]:
    recs: list[str] = []
    if data.get("venv_ok") is False:
        recs.append(
            "Create/activate a virtual environment before running dev checks: python -m venv .venv && source .venv/bin/activate."
        )
    if data.get("missing"):
        recs.append(
            f"Install missing developer tools: {', '.join(str(x) for x in data['missing'])}."
        )
    if data.get("pyproject_ok") is False:
        recs.append("Fix pyproject.toml syntax and re-run doctor before opening a PR.")
    if data.get("non_ascii"):
        recs.append(
            "Replace non-ASCII artifacts in src/ or tools/ with UTF-8 text, or move binaries outside scanned paths."
        )
    if data.get("ci_missing"):
        recs.append(f"Add missing CI workflows: {', '.join(str(x) for x in data['ci_missing'])}.")
    if data.get("security_missing"):
        recs.append(
            f"Add missing governance/security files: {', '.join(str(x) for x in data['security_missing'])}."
        )
    if data.get("pre_commit_ok") is False:
        recs.append("Install and validate pre-commit to enforce local quality gates.")
    if data.get("deps_ok") is False:
        recs.append("Run dependency updates and resolve `pip check` conflicts.")
    if data.get("clean_tree_ok") is False:
        recs.append("Commit or stash pending changes before release/CI validation.")
    upgrade_meta = data.get("checks", {}).get("upgrade_audit", {}).get("meta", {})
    priority_queue = upgrade_meta.get("priority_queue", [])
    if isinstance(priority_queue, list):
        for item in priority_queue[:2]:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name", "")).strip()
            action = str(item.get("manifest_action", "")).strip()
            suggested = item.get("suggested_version")
            next_action = str(item.get("next_action", "")).strip()
            if name and action and action != "none":
                version_text = (
                    f" to {suggested}" if isinstance(suggested, str) and suggested else ""
                )
                recs.append(
                    f"Upgrade-audit priority: {name} via {action}{version_text}. {next_action}"
                )
    impact_summary = upgrade_meta.get("impact_summary", [])
    if isinstance(impact_summary, list):
        for item in impact_summary:
            if not isinstance(item, dict) or int(item.get("actionable_packages", 0)) <= 0:
                continue
            impact_area = str(item.get("impact_area", "")).strip()
            commands = item.get("validation_commands", [])
            command_text = ""
            if isinstance(commands, list) and commands:
                command_text = str(commands[0]).strip()
            if impact_area == "quality-tooling":
                rec = "Quality lane follow-up: batch actionable quality-tooling upgrades with full gate reruns."
                if command_text:
                    rec += f" Start with {command_text}."
                recs.append(rec)
            elif impact_area == "runtime-core":
                rec = "Runtime lane follow-up: validate runtime-core dependency upgrades against the fast gate first."
                if command_text:
                    rec += f" Start with {command_text}."
                recs.append(rec)
            elif impact_area == "integration-adapters":
                rec = "Integration lane follow-up: keep adapter upgrades isolated and verify notification/integration tests."
                if command_text:
                    rec += f" Start with {command_text}."
                recs.append(rec)
            if len(recs) >= 6:
                break
    risk_summary = upgrade_meta.get("risk_summary", [])
    if isinstance(risk_summary, list):
        for item in risk_summary:
            if not isinstance(item, dict):
                continue
            band = str(item.get("risk_band", "")).strip()
            actionable_count = _int_value(item.get("actionable_packages", 0))
            packages = item.get("packages", [])
            package_text = ", ".join(
                str(name).strip() for name in packages[:3] if str(name).strip()
            )
            if band in {"critical", "high"} and actionable_count > 0:
                rec = f"Risk compression: clear the {band}-band upgrade queue before broad repo churn."
                if package_text:
                    rec += f" Start with {package_text}."
                recs.append(rec)
                break
    release_freshness_summary = upgrade_meta.get("release_freshness_summary", [])
    if isinstance(release_freshness_summary, list):
        for item in release_freshness_summary:
            if not isinstance(item, dict):
                continue
            freshness = str(item.get("release_freshness", "")).strip()
            count = int(item.get("count", 0))
            actionable_count = _int_value(item.get("actionable_packages", 0))
            packages = item.get("packages", [])
            package_text = ", ".join(
                str(name).strip() for name in packages[:3] if str(name).strip()
            )
            if freshness == "fresh-release" and count > 0:
                rec = f"Fresh release watchlist: {count} package(s) landed in the last 14 days."
                if package_text:
                    rec += f" Review {package_text} for fast-follow validation."
                recs.append(rec)
            elif freshness == "stale" and actionable_count > 0:
                rec = f"Stale dependency lane: {actionable_count} actionable package(s) target releases older than a year."
                if package_text:
                    rec += f" Start with {package_text}."
                recs.append(rec)
            if len(recs) >= 6:
                break
    validation_summary = upgrade_meta.get("validation_summary", [])
    if isinstance(validation_summary, list):
        for item in validation_summary:
            if not isinstance(item, dict):
                continue
            command = str(item.get("command", "")).strip()
            actionable_count = _int_value(item.get("actionable_packages", 0))
            if command and actionable_count > 0:
                recs.append(
                    f"Validation batching: use `{command}` as a shared guardrail across {actionable_count} actionable package(s)."
                )
                break
    if not recs:
        recs.append(
            "No immediate blockers detected. Keep CI, docs, and tests green for premium delivery quality."
        )
    return recs


def _build_quality_summary(
    checks: dict[str, dict[str, Any]],
    *,
    selected_checks: list[str],
    hints: list[str] | None = None,
) -> dict[str, Any]:
    ordered_selected = [check_id for check_id in CHECK_ORDER if check_id in selected_checks]
    passed = 0
    failed = 0
    skipped = 0
    highest_failure_severity = "none"
    highest_failure_rank = 0
    failed_check_ids: list[str] = []
    unavailable_check_ids: list[str] = []
    not_run_check_ids: list[str] = []
    fix_count = 0
    evidence_count = 0
    severity_breakdown = {"low": 0, "medium": 0, "high": 0}
    checks_with_fix = 0
    checks_with_evidence = 0

    for check_id in ordered_selected:
        item = checks.get(check_id)
        if not isinstance(item, dict) or not item:
            skipped += 1
            unavailable_check_ids.append(check_id)
            continue
        if item.get("skipped"):
            skipped += 1
            not_run_check_ids.append(check_id)
            continue
        if item.get("ok"):
            passed += 1
            continue
        failed += 1
        failed_check_ids.append(check_id)
        severity = str(item.get("severity", "medium"))
        severity_rank = SEVERITY_ORDER.get(severity, 0)
        if severity_rank > highest_failure_rank:
            highest_failure_rank = severity_rank
            highest_failure_severity = severity
        if severity in severity_breakdown:
            severity_breakdown[severity] += 1
        item_fix_count = len(item.get("fix", []))
        item_evidence_count = len(item.get("evidence", []))
        fix_count += item_fix_count
        evidence_count += item_evidence_count
        if item_fix_count:
            checks_with_fix += 1
        if item_evidence_count:
            checks_with_evidence += 1

    total = len(ordered_selected)
    actionable = passed + failed
    # No check ran: there is no pass rate to report.
    pass_rate = None if actionable == 0 else round((passed / actionable) * 100)

    return {
        "selected_checks": total,
        "actionable_checks": actionable,
        "passed_checks": passed,
        "failed_checks": failed,
        "skipped_checks": skipped,
        "pass_rate": pass_rate,
        "highest_failure_severity": highest_failure_severity,
        "failed_check_ids": failed_check_ids,
        "not_run_check_ids": not_run_check_ids,
        "unavailable_check_ids": unavailable_check_ids,
        "fix_count": fix_count,
        "evidence_count": evidence_count,
        "failed_severity_breakdown": severity_breakdown,
        "checks_with_fix": checks_with_fix,
        "checks_with_evidence": checks_with_evidence,
        "hint_count": len(hints or []),
    }


def _build_hints(data: dict[str, Any], *, limit: int = 8) -> list[str]:
    hints: list[str] = []

    next_actions = data.get("next_actions", [])
    if isinstance(next_actions, list):
        for item in next_actions[:3]:
            if not isinstance(item, dict):
                continue
            check_id = str(item.get("id", "")).strip()
            summary = str(item.get("summary", "")).strip()
            fix_list = item.get("fix", [])
            first_fix = ""
            if isinstance(fix_list, list) and fix_list:
                first_fix = str(fix_list[0]).strip()
            parts = [
                part
                for part in [f"{check_id}: {summary}" if check_id and summary else "", first_fix]
                if part
            ]
            if parts:
                hints.append(" - ".join(parts))

    upgrade_meta = data.get("checks", {}).get("upgrade_audit", {}).get("meta", {})
    priority_queue = upgrade_meta.get("priority_queue", [])
    if isinstance(priority_queue, list):
        for item in priority_queue[:3]:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name", "")).strip()
            if not name:
                continue
            action = str(item.get("manifest_action", "")).strip()
            target = str(item.get("suggested_version", "")).strip()
            validations = item.get("validation_commands", [])
            validation = ""
            if isinstance(validations, list) and validations:
                validation = str(validations[0]).strip()
            lane = str(item.get("lane", "")).strip()
            actionable = action and action != "none"
            if actionable:
                detail = f"{name}: {action}"
                if target:
                    detail += f" -> {target}"
                if lane:
                    detail += f" [{lane}]"
                if validation:
                    detail += f" - validate with {validation}"
                hints.append(detail)
                continue
            detail = f"watchlist {name}"
            if lane:
                detail += f" [{lane}]"
            if validation:
                detail += f" - keep validating with {validation}"
            hints.append(detail)

    lane_summary = upgrade_meta.get("lane_summary", [])
    if isinstance(lane_summary, list):
        for item in lane_summary[:2]:
            if not isinstance(item, dict):
                continue
            lane = str(item.get("lane", "")).strip()
            count = int(item.get("count", 0))
            actionable_count = _int_value(item.get("actionable_packages", 0))
            packages = item.get("packages", [])
            package_text = ""
            if isinstance(packages, list) and packages:
                package_text = ", ".join(
                    str(name).strip() for name in packages[:3] if str(name).strip()
                )
            if lane and count > 0:
                detail = f"lane {lane}: {count} package(s)"
                if actionable_count > 0:
                    detail += f", actionable {actionable_count}"
                if package_text:
                    detail += f" - focus on {package_text}"
                hints.append(detail)

    impact_summary = upgrade_meta.get("impact_summary", [])
    if isinstance(impact_summary, list):
        for item in impact_summary[:2]:
            if not isinstance(item, dict):
                continue
            impact_area = str(item.get("impact_area", "")).strip()
            actionable_count = _int_value(item.get("actionable_packages", 0))
            commands = item.get("validation_commands", [])
            command_text = ""
            if isinstance(commands, list) and commands:
                command_text = str(commands[0]).strip()
            if impact_area and actionable_count > 0:
                detail = f"impact {impact_area}: {actionable_count} actionable package(s)"
                if command_text:
                    detail += f" - validate with {command_text}"
                hints.append(detail)

    release_freshness_summary = upgrade_meta.get("release_freshness_summary", [])
    if isinstance(release_freshness_summary, list):
        for item in release_freshness_summary[:2]:
            if not isinstance(item, dict):
                continue
            freshness = str(item.get("release_freshness", "")).strip()
            count = int(item.get("count", 0))
            actionable_count = _int_value(item.get("actionable_packages", 0))
            packages = item.get("packages", [])
            package_text = ""
            if isinstance(packages, list) and packages:
                package_text = ", ".join(
                    str(name).strip() for name in packages[:3] if str(name).strip()
                )
            if freshness and count > 0:
                detail = f"release freshness {freshness}: {count} package(s)"
                if actionable_count > 0:
                    detail += f", actionable {actionable_count}"
                if package_text:
                    detail += f" - includes {package_text}"
                hints.append(detail)

    action_summary = upgrade_meta.get("action_summary", [])
    if isinstance(action_summary, list):
        for item in action_summary[:2]:
            if not isinstance(item, dict):
                continue
            action = str(item.get("manifest_action", "")).strip()
            count = int(item.get("count", 0))
            packages = item.get("packages", [])
            package_text = ""
            if isinstance(packages, list) and packages:
                package_text = ", ".join(
                    str(name).strip() for name in packages[:3] if str(name).strip()
                )
            if action and count > 0:
                detail = f"action {action}: {count} package(s)"
                if package_text:
                    detail += f" - includes {package_text}"
                hints.append(detail)

    hotspots = upgrade_meta.get("hotspots", [])
    if isinstance(hotspots, list):
        for item in hotspots[:2]:
            if not isinstance(item, dict):
                continue
            path = str(item.get("path", "")).strip()
            actionable_count = _int_value(item.get("actionable_packages", 0))
            packages = item.get("packages", [])
            package_text = ""
            if isinstance(packages, list) and packages:
                package_text = ", ".join(
                    str(name).strip() for name in packages[:3] if str(name).strip()
                )
            commands = item.get("validation_commands", [])
            command_text = ""
            if isinstance(commands, list) and commands:
                command_text = str(commands[0]).strip()
            if path:
                detail = f"hotspot {path}: {actionable_count} actionable package(s)"
                if package_text:
                    detail += f" - packages {package_text}"
                if command_text:
                    detail += f" - validate with {command_text}"
                hints.append(detail)

    risk_summary = upgrade_meta.get("risk_summary", [])
    if isinstance(risk_summary, list):
        for item in risk_summary[:2]:
            if not isinstance(item, dict):
                continue
            band = str(item.get("risk_band", "")).strip()
            count = int(item.get("count", 0))
            actionable_count = _int_value(item.get("actionable_packages", 0))
            packages = item.get("packages", [])
            package_text = ""
            if isinstance(packages, list) and packages:
                package_text = ", ".join(
                    str(name).strip() for name in packages[:3] if str(name).strip()
                )
            if band and count > 0:
                detail = f"risk {band}: {count} package(s)"
                if actionable_count > 0:
                    detail += f", actionable {actionable_count}"
                if package_text:
                    detail += f" - includes {package_text}"
                hints.append(detail)

    for key, label in (("group_summary", "group"), ("source_summary", "source")):
        summary_rows = upgrade_meta.get(key, [])
        if not isinstance(summary_rows, list):
            continue
        for item in summary_rows[:2]:
            if not isinstance(item, dict):
                continue
            name = str(item.get(label, "")).strip()
            count = int(item.get("count", 0))
            actionable_count = _int_value(item.get("actionable_packages", 0))
            if name and count > 0 and actionable_count > 0:
                hints.append(f"{label} {name}: {count} package(s), actionable {actionable_count}")

    validation_summary = upgrade_meta.get("validation_summary", [])
    if isinstance(validation_summary, list):
        for item in validation_summary[:2]:
            if not isinstance(item, dict):
                continue
            command = str(item.get("command", "")).strip()
            actionable_count = _int_value(item.get("actionable_packages", 0))
            count = int(item.get("count", 0))
            if command and count > 0:
                detail = f"validation {command}: {count} package(s)"
                if actionable_count > 0:
                    detail += f", actionable {actionable_count}"
                hints.append(detail)

    deduped: list[str] = []
    seen: set[str] = set()
    for hint in hints:
        normalized = hint.strip()
        if not normalized or normalized in seen:
            continue
        seen.add(normalized)
        deduped.append(normalized)
    return deduped[: max(limit, 0)]


def _evidence_next_commands(data: dict[str, Any]) -> list[str]:
    commands: list[str] = []
    seen: set[str] = set()

    def _add(candidate: str) -> None:
        item = candidate.strip()
        if not item:
            return
        lowered = item.lower()
        if not (
            item.startswith("python ")
            or item.startswith("python3 ")
            or item.startswith("sdetkit ")
            or item.startswith("git ")
            or lowered.startswith("run ")
        ):
            return
        if item in seen:
            return
        seen.add(item)
        commands.append(item)

    for rec in data.get("recommendations", []):
        if not isinstance(rec, str):
            continue
        _add(rec)
        for token in rec.split("`"):
            _add(token)

    for action in data.get("next_actions", []):
        if not isinstance(action, dict):
            continue
        for fix in action.get("fix", []):
            if isinstance(fix, str):
                _add(fix)

    return commands[:8]


def _surface_consistency(data: dict[str, Any], checks: dict[str, Any]) -> dict[str, Any]:
    sync_checks = [
        ("ci_workflows", "ci_workflows"),
        ("security_files", "security_files"),
        ("pre_commit", "pre_commit"),
        ("deps", "deps"),
        ("clean_tree", "clean_tree"),
        ("repo_readiness", "repo_readiness"),
        ("upgrade_audit", "upgrade_audit"),
    ]
    key_alias = {
        "ci_workflows": "ci_missing",
        "security_files": "security_missing",
        "pre_commit": "pre_commit_ok",
        "deps": "deps_ok",
        "clean_tree": "clean_tree_ok",
        "repo_readiness": "repo_readiness_missing",
        "upgrade_audit": "upgrade_audit_ok",
    }
    mismatches: list[dict[str, str]] = []
    for check_id, alias_key in sync_checks:
        item = checks.get(check_id)
        if not isinstance(item, dict) or item.get("skipped"):
            continue
        if alias_key not in data:
            continue
        alias_value = data.get(alias_key)
        check_ok = bool(item.get("ok"))
        if alias_key.endswith("_ok"):
            if bool(alias_value) != check_ok:
                mismatches.append(
                    {
                        "check_id": check_id,
                        "field": alias_key,
                        "message": f"check status ({check_ok}) differs from {alias_key} ({bool(alias_value)})",
                    }
                )
            continue
        if isinstance(alias_value, list):
            alias_ok = len(alias_value) == 0
            if alias_ok != check_ok:
                mismatches.append(
                    {
                        "check_id": check_id,
                        "field": alias_key,
                        "message": f"check status ({check_ok}) differs from {alias_key} emptiness ({alias_ok})",
                    }
                )
            continue
        normalized_key = key_alias.get(check_id, "")
        if normalized_key and normalized_key in data and data[normalized_key] != alias_value:
            mismatches.append(
                {
                    "check_id": check_id,
                    "field": alias_key,
                    "message": f"cross-surface alias mismatch for {check_id}",
                }
            )
    return {
        "ok": len(mismatches) == 0,
        "mismatch_count": len(mismatches),
        "mismatches": mismatches,
    }


def _next_action_card(payload: dict[str, Any]) -> dict[str, str]:
    ok = coerce_bool(payload.get("ok"), default=False)
    failed_checks = [str(item) for item in (payload.get("failed_checks") or [])]
    if ok and not failed_checks:
        return {
            "decision": "CONTINUE",
            "classification": "",
            "first_failure": "",
            "affected_file": "",
            "next_command": "",
            "authority": "review-first",
        }

    next_actions = payload.get("next_actions")
    first_action = None
    if isinstance(next_actions, list):
        for item in next_actions:
            if isinstance(item, dict) and item.get("id"):
                first_action = item
                break
    if isinstance(first_action, dict) and first_action.get("id"):
        first_check_id = str(first_action.get("id"))
    else:
        first_check_id = failed_checks[0] if failed_checks else "unknown"

    checks = payload.get("checks")
    check = checks.get(first_check_id) if isinstance(checks, dict) else None
    evidence: list[dict[str, Any]] = []
    if isinstance(check, dict):
        raw_evidence = check.get("evidence")
        if isinstance(raw_evidence, list):
            evidence = [item for item in raw_evidence if isinstance(item, dict)]

    if not evidence:
        return {
            "decision": "NO-SHIP",
            "classification": "unknown",
            "first_failure": first_check_id,
            "affected_file": "",
            "next_command": "python -m sdetkit doctor --format json --out build/doctor.json",
            "authority": "review-first",
        }

    summary = ""
    if isinstance(first_action, dict):
        summary = str(first_action.get("summary", "") or "")
    if not summary and isinstance(check, dict):
        summary = str(check.get("summary", "") or "")

    affected_file = ""
    for item in evidence:
        path = str(item.get("path", "") or "").strip()
        if path:
            affected_file = path
            break

    fixes: list[str] = []
    for source in (first_action, check):
        if not isinstance(source, dict):
            continue
        raw_fix = source.get("fix")
        if not isinstance(raw_fix, list):
            continue
        fixes = [str(fix).strip() for fix in raw_fix if str(fix).strip()]
        if fixes:
            break

    return {
        "decision": "NO-SHIP",
        "classification": first_check_id,
        "first_failure": summary or first_check_id,
        "affected_file": affected_file,
        "next_command": (
            fixes[0] if fixes else "python -m sdetkit doctor --format json --out build/doctor.json"
        ),
        "authority": "review-first",
    }


def _attach_next_action(payload: dict[str, Any]) -> dict[str, Any]:
    payload["next_action"] = _next_action_card(payload)
    return payload


def _format_next_action_text(payload: dict[str, Any]) -> list[str]:
    card = payload.get("next_action")
    if not isinstance(card, dict):
        return []
    lines = ["next_action:"]
    for key in (
        "decision",
        "classification",
        "first_failure",
        "affected_file",
        "next_command",
        "authority",
    ):
        lines.append(f"{key}: {card.get(key, '')}")
    return lines
