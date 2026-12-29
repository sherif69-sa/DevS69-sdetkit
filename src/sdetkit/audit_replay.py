"""Compare saved JUnit runs and check whether planned defects trigger the intended tests."""

from __future__ import annotations

import hashlib
import re
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .junit import Report, read_report

_Get = Callable[[str], Path]
_INVALID = (OSError, ValueError, LookupError, TypeError, RuntimeError)
_INPUTS = ("environment", "tests", "selection")


def _id(item: Any) -> str:
    name = item.get("id") if isinstance(item, dict) else None
    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,99}", name):
        raise ValueError("invalid run identifier")
    return name


def _file(get: _Get, name: Any) -> Path:
    if not isinstance(name, str) or not name.strip():
        raise ValueError("missing artifact name")
    path = get(name)
    if not path.is_file() or not path.stat().st_size:
        raise ValueError("missing or empty artifact")
    return path


def _digest(get: _Get, name: Any) -> str:
    with _file(get, name).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _issues(report: Report, code: Any) -> list[str]:
    issues = []
    if type(code) is not int or code != int("failed" in report.outcomes.values()):
        issues.append("exit code disagrees with JUnit")
    if report.errors:
        issues.append("runner errors are inconclusive")
    if all(state == "skipped" for state in report.outcomes.values()):
        issues.append("no executed tests")
    return issues


def _cases(report: Report, state: str) -> set[str]:
    return {key for key, value in report.outcomes.items() if value == state} - report.errors


def _status(blocked: bool, incomplete: bool, reasons: list[str]) -> str:
    if blocked:
        return "BLOCKED"
    if incomplete:
        return "INCOMPLETE"
    return "REVIEW" if reasons else "VERIFIED"


def replay(data: dict[str, Any], get: _Get, revision: str) -> tuple[dict[str, Any], dict[str, str]]:
    """Use the first candidate as control and retain all subsequent observations.

    Distinct patch bytes identify distinct changes, not independent authors.
    The baseline may have fewer cases. Every attempt must run the same selection.
    """
    baseline = data.get("baseline")
    attempts = data.get("attempts")
    if not isinstance(baseline, dict) or not isinstance(attempts, list) or not attempts:
        raise ValueError("provide a baseline and at least one candidate")
    if not re.fullmatch(r"[a-f0-9]{40}(?:[a-f0-9]{24})?", revision):
        raise ValueError("expected a full revision")
    base_path = _file(get, baseline.get("xml"))
    base = read_report(base_path)
    reasons = ["baseline: " + problem for problem in _issues(base, baseline.get("exit"))]
    incomplete = bool(reasons)
    blocked = False
    before = _cases(base, "passed")
    failing = _cases(base, "failed")
    head: dict[str, str] = {}
    head_sha256 = ""
    inputs: dict[str, str] = {}
    patches: dict[str, str] = {}
    labels: set[str] = set()
    reports = {base_path}
    rows: list[dict[str, Any]] = []
    repairs: list[str] = []
    failures: Counter[str] = Counter()

    for index, attempt in enumerate(attempts):
        row: dict[str, Any] = {"status": "INCOMPLETE", "id": f"attempt-{index + 1}"}
        rows.append(row)
        try:
            name = _id(attempt)
            role = attempt.get("role")
            row.update(id=name, role=role)
            path = _file(get, attempt.get("xml"))
            report = read_report(path)
            problems = _issues(report, attempt.get("exit"))
            if name.casefold() in labels:
                problems.append("duplicate attempt identifier")
            labels.add(name.casefold())
            if path in reports:
                problems.append("reused JUnit artifact")
            reports.add(path)
            if role not in ("candidate", "retry", "repair") or (not index and role != "candidate"):
                problems.append("expected a primary candidate before retries or repairs")
            if attempt.get("revision") != revision:
                problems.append("revision mismatch")
            if role == "repair":
                repairs.append(name)
            if not index:
                head = report.outcomes
                head_sha256 = report.sha256
            missing = (base.outcomes.keys() | head.keys()) - report.outcomes.keys()
            extra = report.outcomes.keys() - head.keys()
            if missing or extra:
                problems.append("test membership changed")
            passed = _cases(report, "passed")
            failed = _cases(report, "failed")
            skipped = _cases(report, "skipped")
            row.update(
                sha256=report.sha256,
                exit=attempt.get("exit"),
                gains=sorted(failing & passed),
                losses=sorted(before - passed),
                added=sorted(report.outcomes.keys() - base.outcomes.keys()),
                missing=sorted(missing),
                unexpected=sorted(extra),
                failed=sorted(failed),
                skipped=sorted(skipped),
                errors=sorted(report.errors),
                counts={
                    "passed": len(passed),
                    "failed": len(failed),
                    "skipped": len(skipped),
                    "errors": len(report.errors),
                },
            )
            if failed:
                blocked = True
                row["status"] = "BLOCKED"
                reasons.append(f"{name}: {len(failed)} assertion failures")
            if skipped:
                reasons.append(f"{name}: {len(skipped)} skipped tests require review")
            observed = {key: _digest(get, attempt.get(key)) for key in _INPUTS}
            patch = _digest(get, attempt.get("patch"))
            row.update(inputs=observed, patch_sha256=patch)
            if not index:
                inputs = observed
            for field in _INPUTS:
                if observed[field] != inputs.get(field):
                    problems.append(f"{field} content changed")
            if role == "candidate" and patch in patches:
                problems.append("duplicate candidate patch")
            if role == "retry":
                if patch not in patches:
                    problems.append("retry lacks a matching candidate patch")
                else:
                    row["retry_of"] = patches[patch]
            row["eligible"] = not problems
            if problems:
                incomplete = True
                reasons.extend(f"{name}: {problem}" for problem in problems)
                continue
            if role == "candidate":
                patches[patch] = name
            if role != "repair":
                failures.update(failed)
            row["status"] = _status(bool(failed), False, sorted(skipped))
        except _INVALID as exc:
            incomplete = True
            reasons.append(f"{row['id']}: unusable attempt ({exc})")

    return {
        "status": _status(blocked, incomplete, reasons),
        "reasons": reasons,
        "base_sha256": base.sha256,
        "head_sha256": head_sha256,
        "independent_changes": len(patches),
        "repairs": repairs,
        "attempts": rows,
        "failure_counts": dict(sorted(failures.items())),
        "repeated_failures": {k: v for k, v in sorted(failures.items()) if v > 1},
    }, head


def mutation_plan(plan: dict[str, Any]) -> dict[str, set[str]]:
    mutants = plan.get("mutants")
    if not isinstance(mutants, list) or not mutants or set(plan) - {"mutants", "shared_tests"}:
        raise ValueError("provide a nonempty mutation plan")
    shared = plan.get("shared_tests", [])
    if (
        not isinstance(shared, list)
        or any(not isinstance(t, str) or not t.strip() for t in shared)
        or len(set(shared)) != len(shared)
    ):
        raise ValueError("list each shared test ID once")
    planned: dict[str, set[str]] = {}
    seen: set[str] = set()
    for mutant in mutants:
        name = _id(mutant)
        tests = mutant.get("tests")
        if (
            name.casefold() in seen
            or not isinstance(tests, list)
            or not tests
            or any(not isinstance(t, str) or not t.strip() for t in tests)
            or len(set(tests)) != len(tests)
        ):
            raise ValueError("provide distinct mutant identifiers and mapped test IDs")
        planned[name] = set(tests) | set(shared)
        seen.add(name.casefold())
    return planned


def mutations(
    plan: dict[str, Any], observations: dict[str, Any], get: _Get, cases: dict[str, str]
) -> dict[str, Any]:
    """Require a passing control and a planned assertion failure for every defect."""
    planned = mutation_plan(plan)
    shared = plan.get("shared_tests", [])
    runs = observations.get("runs")
    if not isinstance(runs, list):
        raise ValueError("provide observed mutation runs")
    by_id: dict[str, list[dict[str, Any]]] = {}
    for run in runs:
        by_id.setdefault(_id(run), []).append(run)
    reasons = [f"{name}: unplanned mutant" for name in sorted(by_id.keys() - planned.keys())]
    incomplete = bool(reasons)
    blocked = False
    rows: list[dict[str, Any]] = []
    reports: set[Path] = set()
    caught = 0
    for name, targets in planned.items():
        row: dict[str, Any] = {"id": name, "disposition": "inconclusive", "detected_by": []}
        rows.append(row)
        try:
            if len(by_id.get(name, [])) != 1:
                raise ValueError("expected exactly one observation")
            run = by_id[name][0]
            path = _file(get, run.get("xml"))
            if path in reports:
                raise ValueError("reused mutant report")
            reports.add(path)
            report = read_report(path)
            row["sha256"] = report.sha256
            problems = _issues(report, run.get("exit"))
            if any(cases.get(test) != "passed" for test in targets):
                problems.append("missing passing control")
            if any(report.outcomes.get(test) not in ("passed", "failed") for test in targets):
                problems.append("missing or skipped target")
            failed = _cases(report, "failed")
            row["unrelated_failures"] = sorted(failed - targets)
            if failed - targets:
                problems.append("unrelated failures")
            if problems:
                raise ValueError(", ".join(problems))
            if failed & targets:
                row.update(
                    disposition="caught",
                    detected_by=sorted(failed & targets),
                    shared_detections=sorted(failed.intersection(shared)),
                )
                caught += 1
            else:
                blocked = True
                row["disposition"] = "survived"
                reasons.append(f"{name}: planned tests passed with the defect present")
        except _INVALID as exc:
            incomplete = True
            reasons.append(f"{name}: {exc}")
    return {
        "status": _status(blocked, incomplete, reasons),
        "reasons": reasons,
        "planned": len(planned),
        "caught": caught,
        "dispositions": rows,
    }
