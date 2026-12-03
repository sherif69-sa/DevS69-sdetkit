"""Doctor policy overrides, the failure threshold, the gate and the score."""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any

from .doctor_base import SEVERITY_ORDER, _check_ran, _make_check
from .security import safe_path


def _calculate_score(checks: list[bool]) -> int | None:
    """The percentage of the checks that ran which passed; None when no check ran."""
    if not checks:
        return None
    passed = sum(1 for item in checks if item)
    return round((passed / len(checks)) * 100)


def _resolve_policy_path(root: Path, policy_path: str | None) -> Path:
    if policy_path:
        return safe_path(root, policy_path, allow_absolute=True)
    return root / "sdetkit.policy.toml"


def _apply_policy(
    checks: dict[str, dict[str, Any]],
    policy: dict[str, Any],
    *,
    strict: bool,
) -> tuple[list[str], str | None]:
    policy_checks = policy.get("checks") if isinstance(policy, dict) else None
    unknown: list[str] = []
    if isinstance(policy_checks, dict):
        for key in sorted(policy_checks):
            if key not in checks:
                unknown.append(key)
                continue
            cfg = policy_checks.get(key)
            if not isinstance(cfg, dict):
                continue
            severity = cfg.get("severity")
            if severity in SEVERITY_ORDER:
                checks[key]["severity"] = severity
            require_ok = cfg.get("require_ok")
            if isinstance(require_ok, bool):
                checks[key].setdefault("meta", {})["require_ok"] = require_ok
            weight = cfg.get("weight")
            if isinstance(weight, int) and 0 <= weight <= 100:
                checks[key].setdefault("meta", {})["weight"] = weight
            enabled = cfg.get("enabled")
            if enabled is False:
                checks[key] = _make_check(
                    ok=True,
                    severity=checks[key].get("severity", "medium"),
                    summary=f"{key} check disabled by policy",
                    evidence=[],
                    fix=[],
                    skipped=True,
                    meta=checks[key].get("meta", {}),
                )
    strict_error = None
    if strict and unknown:
        strict_error = f"unknown policy checks: {', '.join(unknown)}"
    return unknown, strict_error


def _resolve_threshold(ns: argparse.Namespace, policy: dict[str, Any]) -> str:
    if isinstance(ns.fail_on, str):
        return ns.fail_on
    thresholds = policy.get("thresholds") if isinstance(policy, dict) else None
    if isinstance(thresholds, dict):
        candidate = thresholds.get("fail_on")
        if isinstance(candidate, str) and candidate in SEVERITY_ORDER:
            return candidate
    return "high"


def _evaluate_gate(checks: dict[str, dict[str, Any]], threshold: str) -> tuple[bool, list[str]]:
    failed: list[str] = []
    gate = SEVERITY_ORDER[threshold]
    for check_id in sorted(checks):
        item = checks[check_id]
        if not _check_ran(item):
            continue  # a check that did not run cannot fail the gate
        require_ok = item.get("meta", {}).get("require_ok", True)
        if not require_ok:
            continue
        sev = item.get("severity", "medium")
        sev_rank = SEVERITY_ORDER.get(sev, SEVERITY_ORDER["medium"])
        if (not item.get("ok", False)) and sev_rank >= gate:
            failed.append(check_id)
    return (not failed), failed
