"""Compare archived CI results by test ID. No checkout or test execution is needed."""

from __future__ import annotations

import html
from collections import Counter
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from .change_verifier import FAILED, NOT_RUN, REVIEW, VERIFIED, compare_runs
from .junit import ReportError, read_report
from .security import SecurityError, safe_path

_SCHEMA = "sdetkit.junit_comparison.v1"
_ACTIONS = {
    FAILED: "Reproduce the new failing IDs against the same baseline.",
    NOT_RUN: "Collect a complete report for each shard and run the comparison again.",
    REVIEW: "Check skipped, missing and previously failing tests before accepting the run.",
    VERIFIED: "No regression found in the supplied results. Verify the revision and CI settings separately.",
}


def _load(paths: Sequence[str], owners: dict[str, str]) -> dict[str, Any]:
    files = []
    issues = []
    failed_sources: dict[str, str] = {}
    cases: dict[str, str] = {}
    for arg in paths:
        try:
            path = safe_path(Path.cwd(), arg, allow_absolute=True)
            if not path.is_file():
                raise ReportError("expected a regular file")
            report = read_report(path)
            duplicate = cases.keys() & report.outcomes.keys()
            if duplicate:
                raise ReportError(f"duplicate test ID across shards: {min(duplicate)}")
            for key, owner in report.ambiguous_owners.items():
                if key in owners and owners[key] != owner:
                    raise ReportError(f"ambiguous test ID across reports: {key}")
            owners.update(report.ambiguous_owners)
        except (OSError, ReportError, SecurityError, RuntimeError) as exc:
            issues.append(f"{Path(arg).name}: {exc}")
            continue
        files.append({"name": path.name, "sha256": report.sha256, "tests": len(report.outcomes)})
        cases.update({k: "error" if k in report.errors else v for k, v in report.outcomes.items()})
        for test, status in report.outcomes.items():
            if status == "failed" and test not in report.errors:
                failed_sources[test] = report.sha256
    if not files:
        raise ReportError("; ".join(issues) or "no reports supplied")
    counts = Counter(cases.values())
    return {
        "files": files,
        **({"reason": "; ".join(issues)} if issues else {}),
        "counts": {k: counts[k] for k in ("passed", "failed", "error", "skipped")},
        "cases": cases,
        "failed_sources": failed_sources,
    }


def _outcomes(cases: dict[str, str]) -> dict[str, dict[str, str]]:
    return {"outcomes": {k: "failed" if v == "error" else v for k, v in cases.items()}}


def compare_outcomes(before: dict[str, str], after: dict[str, str]) -> dict[str, Any]:
    change = compare_runs(_outcomes(before), _outcomes(after))
    change["added"] = sorted(after.keys() - before.keys())
    change["skipped"] = sorted(k for k, v in after.items() if v == "skipped")
    change["added_skips"] = [k for k in change["added"] if after[k] == "skipped"]
    change["errors"] = sorted(k for k, v in after.items() if v == "error")
    baseline_skipped = sorted(k for k, v in before.items() if v == "skipped")
    if baseline_skipped:
        change["baseline_skipped"] = baseline_skipped
    baseline_errors = {k for k, v in before.items() if v == "error"}
    if baseline_errors:
        change["baseline_errors"] = sorted(baseline_errors)
        change["fixed"] = sorted(set(change["fixed"]) - baseline_errors)
    change["error_to_failure"] = sorted(
        k for k, v in after.items() if v == "failed" and before.get(k) == "error"
    )
    return change


def _status(before: dict[str, str], after: dict[str, str], change: dict[str, Any]) -> str:
    if change["regressions"] or change["new_failures"]:
        return FAILED
    if all(v == "skipped" for v in after.values()) or all(v == "skipped" for v in before.values()):
        return NOT_RUN
    if any(change[k] for k in ("missing", "still_failing", "skipped")):
        return REVIEW
    if change.get("baseline_errors"):
        return NOT_RUN if set(before.values()) <= {"error", "skipped"} else REVIEW
    return REVIEW if change.get("baseline_skipped") else VERIFIED


def compare_reports(base: Sequence[str], heads: Sequence[Sequence[str]]) -> dict[str, Any]:
    """Each group is a run, each path in a group is a disjoint shard."""
    owners: dict[str, str] = {}
    try:
        baseline = _load(base, owners)
    except ReportError as exc:
        return {
            "schema_version": _SCHEMA,
            "status": NOT_RUN,
            "reasons": [f"base: {exc}"],
            "next_action": _ACTIONS[NOT_RUN],
            "runs": [],
        }
    before = baseline.pop("cases")
    baseline.pop("failed_sources")
    failures: dict[str, set[str]] = {}
    runs: list[dict[str, Any]] = []
    observations: list[dict[str, str]] = []
    seen_shards: set[str] = set()
    reused = False
    reasons = [f"base: {baseline['reason']}"] if "reason" in baseline else []
    for index, paths in enumerate(heads, 1):
        try:
            run = _load(paths, owners)
        except ReportError as exc:
            reasons.append(f"run {index}: {exc}")
            runs.append({"run": index, "status": NOT_RUN, "reason": str(exc)})
            continue
        digests = {item["sha256"] for item in run["files"]}
        if seen_shards & digests:
            reused = True
            reasons.append(f"run {index}: repeated shard digest, verify retry provenance")
        seen_shards.update(digests)
        after = run.pop("cases")
        for test, digest in run.pop("failed_sources").items():
            failures.setdefault(test, set()).add(digest)
        observations.append(after)
        comparison = compare_outcomes(before, after)
        # Missing shards can conceal cases or earlier failures. Retain positive
        # evidence of a regression but do not infer additions, losses or fixes.
        if "reason" in baseline:
            comparison["added"] = []
            comparison["added_skips"] = []
            comparison["new_failures"] = [t for t in comparison["new_failures"] if t in before]
        if "reason" in run:
            reasons.append(f"run {index}: {run['reason']}")
            comparison["missing"] = []
        status = _status(before, after, comparison)
        if "reason" in baseline or "reason" in run:
            comparison["fixed"] = []
            if status != FAILED:
                status = NOT_RUN
        elif status == NOT_RUN:
            reasons.append(f"run {index}: no completed tests in the baseline or candidate")
        if comparison.get("baseline_errors"):
            reasons.append(f"run {index}: resolve baseline execution errors before claiming fixes")
        runs.append({**run, "run": index, "status": status, "comparison": comparison})
    ids = set().union(*(obs.keys() for obs in observations))
    inconsistent = sorted(k for k in ids if len({obs.get(k) for obs in observations}) > 1)
    # Copying one shard into multiple attempts does not provide independent observations.
    recurring = sorted(test for test, digests in failures.items() if len(digests) > 1)
    priority = (FAILED, NOT_RUN, REVIEW, VERIFIED)
    status = min((r["status"] for r in runs), key=priority.index, default=NOT_RUN)
    if status == VERIFIED and (inconsistent or reused):
        status = REVIEW
    return {
        "schema_version": _SCHEMA,
        "status": status,
        "reasons": reasons,
        "next_action": _ACTIONS[status],
        "base": baseline,
        "runs": runs,
        "inconsistent": inconsistent,
        "repeated_failures": recurring,
    }


def render(report: dict[str, Any], *, markdown: bool = False) -> str:
    def safe(value: str) -> str:
        text = " ".join(value.splitlines()).replace("\x1b", "")
        return "<code>" + html.escape(text) + "</code>" if markdown else text

    title = "## " if markdown else ""
    lines = [f"{title}JUnit comparison: {report['status']}", "", report["next_action"], ""]
    lines.extend(f"- {safe(reason)}" for reason in report["reasons"])
    for run in report["runs"]:
        lines.append(f"- Run {run['run']}: {run['status']}")
        for key, items in run.get("comparison", {}).items():
            if items:
                lines.append(
                    f"  - {key.replace('_', ' ')} ({len(items)}): " + ", ".join(map(safe, items))
                )
    for key in ("inconsistent", "repeated_failures"):
        if report.get(key):
            lines.append(f"- {key.replace('_', ' ')}: " + ", ".join(map(safe, report[key])))
    return "\n".join(lines) + "\n"
