"""Constants and small helpers shared by the doctor modules."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

from .release_readiness_utilities import parse_check_csv as _parse_check_csv_impl

SEVERITY_ORDER = {"low": 1, "medium": 2, "high": 3}


CHECK_ORDER = [
    "pyproject",
    "stdlib_shadowing",
    "venv",
    "dev_tools",
    "clean_tree",
    "deps",
    "pre_commit",
    "ci_workflows",
    "security_files",
    "repo_readiness",
    "release_meta",
    "upgrade_audit",
    "ascii",
]


SCHEMA_VERSION = "sdetkit.doctor.v2"


EXIT_OK = 0


EXIT_FAILED = 2


EVIDENCE_SCHEMA_VERSION = "sdetkit.doctor.evidence.v2"


EVIDENCE_MANIFEST_SCHEMA_VERSION = "sdetkit.doctor.evidence.manifest.v1"


NEXT_PASS_SCHEMA_VERSION = "sdetkit.doctor.next_pass.v1"


ADAPTIVE_FAILURE_BUNDLE_SCHEMA_VERSION = "sdetkit.adaptive.failure_bundle.v1"


EVIDENCE_PROFILES = ("ci", "release", "full")


EVIDENCE_INCLUDES = ("failed", "actionable", "all")


ENTERPRISE_RERUN_FAILED_COMMAND = "python -m sdetkit doctor --enterprise-rerun-failed --json"


ENTERPRISE_RERUN_HIGH_COMMAND = "python -m sdetkit doctor --enterprise-rerun-high --json"


DEFAULT_RELEASE_FRESHNESS_BUCKETS = (
    "latest",
    "recent",
    "stale",
    "unknown",
)


def _make_check(
    *,
    ok: bool,
    severity: str = "medium",
    summary: str = "",
    evidence: list[dict[str, Any]] | None = None,
    fix: list[str] | None = None,
    skipped: bool | None = None,
    meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build a check result.

    A skipped check did not run, so it neither passed nor failed: its `ok` is None
    and its status is `not_run`.
    """
    not_run = bool(skipped)
    item: dict[str, Any] = {
        "ok": None if not_run else ok,
        "status": "not_run" if not_run else ("pass" if ok else "fail"),
        "severity": severity,
        "summary": summary,
        "evidence": evidence or [],
        "fix": fix or [],
    }
    if skipped is not None:
        item["skipped"] = skipped
    if meta:
        item["meta"] = meta
    return item


def _check_ran(item: object) -> bool:
    """True for a check result that ran, whether it passed or failed."""
    return isinstance(item, dict) and bool(item) and not item.get("skipped")


def _completeness(quality: object) -> float:
    """The share of the selected checks that ran, from the quality summary."""
    if not isinstance(quality, dict):
        return 0.0
    selected = _int_value(quality.get("selected_checks"))
    ran = _int_value(quality.get("passed_checks")) + _int_value(quality.get("failed_checks"))
    return round(ran / selected, 2) if selected > 0 else 0.0


def _score_or_none(score: object) -> int | None:
    """A score doctor measured, or None when no check ran."""
    return score if isinstance(score, int) and not isinstance(score, bool) else None


def _score_text(score: object) -> str:
    """Show a score, or say that nothing was measured."""
    measured = _score_or_none(score)
    return "not measured" if measured is None else f"{measured}%"


def _int_value(value: object) -> int:
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value
    try:
        return int(str(value))
    except (TypeError, ValueError):
        return 0


def _baseline_checks() -> dict[str, dict[str, Any]]:
    return {
        "ascii": _make_check(
            ok=True,
            summary="ASCII scan not requested",
            skipped=True,
            fix=["Run doctor with --ascii to scan src/ and tools/."],
        ),
        "stdlib_shadowing": _make_check(
            ok=True,
            summary="no stdlib shadowing detected",
            fix=["Rename top-level modules under src/ that shadow stdlib names."],
        ),
        "ci_workflows": _make_check(
            ok=True,
            summary="CI workflow check not requested",
            skipped=True,
            fix=["Run doctor with --ci to verify workflow policy."],
        ),
        "security_files": _make_check(
            ok=True,
            summary="security governance file check not requested",
            skipped=True,
            fix=["Run doctor with --ci to verify governance files."],
        ),
        "clean_tree": _make_check(
            ok=True,
            summary="clean tree check not requested",
            skipped=True,
            fix=["Run doctor with --clean-tree."],
        ),
        "deps": _make_check(
            ok=True,
            summary="dependency consistency check not requested",
            skipped=True,
            fix=["Run doctor with --deps."],
        ),
        "pre_commit": _make_check(
            ok=True,
            summary="pre-commit check not requested",
            skipped=True,
            fix=["Run doctor with --pre-commit."],
        ),
        "repo_readiness": _make_check(
            ok=True,
            summary="repo readiness check not requested",
            skipped=True,
            fix=[
                "Run doctor with --repo to validate gate scripts, templates, and pre-commit hooks."
            ],
        ),
        "release_meta": _make_check(
            ok=True,
            severity="high",
            summary="release metadata check not requested",
            skipped=True,
            fix=[
                "Run doctor with --release to validate version, changelog, and release workflow wiring."
            ],
        ),
        "upgrade_audit": _make_check(
            ok=True,
            severity="medium",
            summary="upgrade audit check not requested",
            skipped=True,
            fix=[
                "Run doctor with --upgrade-audit to surface dependency upgrade hints and impact areas."
            ],
        ),
    }


def _parse_check_csv(value: str | None) -> list[str]:
    return _parse_check_csv_impl(value)


def _stable_json(data: dict[str, Any]) -> str:
    return (
        json.dumps(
            data,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
        )
        + "\n"
    )


def _read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _write_out_file(path: Path, text: str) -> bool:
    """Write the `--out` file, creating missing parent folders.

    On failure, say why on stderr and return False.
    """
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    except OSError as exc:
        sys.stderr.write(f"doctor: cannot write --out: {exc}\n")
        return False
    return True
