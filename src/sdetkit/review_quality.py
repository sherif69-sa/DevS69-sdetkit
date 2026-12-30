"""Calibrate assertions with labeled controls and independently reviewed findings."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from .junit import Report, read_report
from .release_checks import _unique
from .security import safe_path
from .utils.atomicio import canonical_json_dumps

_PRIORITY = ("BLOCKED", "INCOMPLETE", "REVIEW", "VERIFIED")
_ACTIONS = {
    "BLOCKED": "Reproduce the discrepancy and correct the product, assertion or control label.",
    "INCOMPLETE": "Collect the missing observations and check report identities and digests.",
    "REVIEW": "Resolve open findings with independent reproductions.",
    "VERIFIED": "Check the control labels and requirement coverage with a human reviewer.",
}


def _text(value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("expected nonempty text")
    return value.strip()


def _identifier(value: Any, seen: set[str]) -> str:
    name = _text(value)
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,99}", name) or name.casefold() in seen:
        raise ValueError("invalid or duplicate identifier")
    seen.add(name.casefold())
    return name


def _path(root: Path, ref: dict[str, Any]) -> Path:
    name = _text(ref["path"])
    if "\\" in name or ":" in name or Path(name).is_absolute() or ".." in Path(name).parts:
        raise ValueError("expected a file inside the review directory")
    path = safe_path(root, name)
    if not path.is_file() or not path.stat().st_size:
        raise ValueError("missing evidence file")
    return path


def _report(root: Path, ref: dict[str, Any], cache: dict[Path, Report]) -> Report:
    path = _path(root, ref)
    if path not in cache:
        cache[path] = read_report(path)
    result = cache[path]
    if result.sha256 != ref["sha256"]:
        raise ValueError("changed report")
    return result


def _assess(
    root: Path, rule: dict[str, Any], candidate: Report, cache: dict[Path, Report]
) -> dict[str, Any]:
    _text(rule["behavior"])
    tests = rule["tests"]
    if (
        not isinstance(tests, list)
        or not tests
        or len(set(tests)) != len(tests)
        or any(_text(t) != t for t in tests)
    ):
        raise ValueError("map each requirement to distinct test IDs")

    # An unreadable control must not erase a failure in a different observation.
    def control(name: str) -> Report | None:
        try:
            report = _report(root, rule[name], cache)
        except (OSError, ValueError, TypeError, LookupError, RuntimeError):
            return None
        return None if report is candidate else report

    valid = control("valid")
    defective = control("defective")
    if valid is defective:
        valid = defective = None
    issues = []
    if valid is None or defective is None:
        issues.append("coverage_gap_or_invalid_control")
    detected = []
    rejected = []
    failed = []
    missing = []
    for test in tests:
        if any(
            r is None or test in r.errors or r.outcomes.get(test) not in ("passed", "failed")
            for r in (candidate, valid, defective)
        ):
            missing.append(test)
        if test not in candidate.errors and candidate.outcomes.get(test) == "failed":
            failed.append(test)
        if valid is not None and test not in valid.errors and valid.outcomes.get(test) == "failed":
            rejected.append(test)
        if (
            valid is not None
            and defective is not None
            and candidate.outcomes.get(test) == valid.outcomes.get(test) == "passed"
            and test not in defective.errors
            and defective.outcomes.get(test) == "failed"
        ):
            detected.append(test)
    if missing:
        issues.append("not_executed")
    if failed:
        issues.append("candidate_failure")
    if rejected:
        issues.append("false_positive")
    if not missing and not failed and not rejected and not detected:
        issues.append("false_negative")
    if not issues and valid is not None and candidate.sha256 == valid.sha256:
        issues.append("identical_control")
    state = "VERIFIED"
    if failed or rejected or "false_negative" in issues:
        state = "BLOCKED"
    elif missing:
        state = "INCOMPLETE"
    elif issues:
        state = "REVIEW"
    return {
        "id": rule["id"],
        "status": state,
        "issues": issues,
        "detected_by": detected,
        "rejected_valid": rejected,
        "candidate_failures": failed,
        "unavailable": missing,
        "valid_sha256": valid.sha256 if valid else None,
        "defective_sha256": defective.sha256 if defective else None,
    }


def _finding(root: Path, finding: dict[str, Any], requirements: set[str]) -> dict[str, Any]:
    if finding["source"] not in ("human", "ai") or finding["requirement"] not in requirements:
        raise ValueError("finding lacks a source or requirement")
    _text(finding["claim"])
    _text(finding["location"])
    reviewers: set[str] = set()
    digests: set[str] = set()

    def vote(item: dict[str, Any]) -> str:
        _identifier(item["reviewer"], reviewers)
        _text(item["reason"])
        ref = item["evidence"]
        with _path(root, ref).open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        if digest != ref["sha256"] or digest in digests:
            raise ValueError("changed or reused observation")
        digests.add(digest)
        result = _text(item["verdict"])
        if result not in ("confirmed", "dismissed", "fixed"):
            raise ValueError("unknown finding verdict")
        return result

    reviews = finding["reviews"]
    if not isinstance(reviews, list) or len(reviews) > 2:
        raise ValueError("use two reviews and a separate resolution")
    votes = [vote(item) for item in reviews]
    decision = "open"
    disputed = len(set(votes)) == 2
    if "resolution" in finding:
        if not disputed:
            raise ValueError("resolution requires two conflicting observations")
        decision = vote(finding["resolution"])
    elif len(votes) == 2 and not disputed:
        decision = votes[0]
    status = {
        "confirmed": "BLOCKED",
        "dismissed": "VERIFIED",
        "fixed": "VERIFIED",
        "open": "REVIEW",
    }[decision]
    return {
        "id": finding["id"],
        "source": finding["source"],
        "requirement": finding["requirement"],
        "status": status,
        "verdict": decision,
        "disputed": disputed,
        "observations": len(digests),
    }


def evaluate_with_candidate(
    root: Path, plan: dict[str, Any], revision: str
) -> tuple[dict[str, Any], Report]:
    """Keep the parsed candidate available to verify IDs without reopening its file."""
    if (
        not re.fullmatch(r"[a-f0-9]{40}(?:[a-f0-9]{24})?", revision)
        or plan["revision"] != revision
        or plan["schema_version"] != "sdetkit.quality_plan.v1"
    ):
        raise ValueError("stale quality plan or unsupported schema")
    rules = plan["requirements"]
    if not isinstance(rules, list) or not rules or not isinstance(plan["findings"], list):
        raise ValueError("provide requirements and a findings list")
    cache: dict[Path, Report] = {}
    candidate = _report(root, plan["candidate"], cache)
    identifiers: set[str] = set()
    required: set[str] = set()
    results = []
    findings = []
    reasons: list[str] = []

    def entries(section: str) -> Iterator[tuple[str, dict[str, Any]]]:
        # An invalid ID invalidates this entry, not the other observations.
        for index, item in enumerate(plan[section]):
            try:
                key = _identifier(item.get("id") if isinstance(item, dict) else None, identifiers)
            except ValueError:
                reasons.append(f"{section}[{index}]: missing, invalid or duplicate identifier")
                continue
            yield key, item

    for key, rule in entries("requirements"):
        required.add(key)
        try:
            row = _assess(root, rule, candidate, cache)
        except (OSError, ValueError, TypeError, LookupError, RuntimeError):
            row = {"id": key, "status": "INCOMPLETE", "issues": ["coverage_gap_or_invalid_control"]}
        results.append(row)
        if row["issues"]:
            reasons.append(key + " " + ", ".join(row["issues"]))
    for key, finding in entries("findings"):
        try:
            row = _finding(root, finding, required)
        except (OSError, ValueError, TypeError, LookupError, RuntimeError):
            # Invalid reviewer evidence must not conceal an observed control failure.
            row = {"id": key, "status": "INCOMPLETE", "verdict": "invalid review evidence"}
        findings.append(row)
        if row["status"] != "VERIFIED":
            reasons.append(key + " " + row["verdict"])
    states = [r["status"] for r in results + findings]
    if len(results) != len(rules) or len(findings) != len(plan["findings"]):
        states.append("INCOMPLETE")
    status = min(states, key=_PRIORITY.index)
    return {
        "schema_version": "sdetkit.quality_report.v1",
        "status": status,
        "revision": revision,
        "candidate_sha256": candidate.sha256,
        "requirements": results,
        "findings": findings,
        "reasons": reasons,
        "next_action": _ACTIONS[status],
    }, candidate


def evaluate(root: Path, plan: dict[str, Any], revision: str) -> dict[str, Any]:
    result, _ = evaluate_with_candidate(root, plan, revision)
    return result


def run_quality(file: str, revision: str, fmt: str) -> int:
    try:
        path = safe_path(Path.cwd(), file, allow_absolute=True)
        data = json.loads(path.read_bytes(), object_pairs_hook=_unique)
        result = evaluate(path.parent, data, revision)
    except (OSError, ValueError, TypeError, LookupError, RuntimeError):
        result = {
            "schema_version": "sdetkit.quality_report.v1",
            "status": "INCOMPLETE",
            "reasons": [
                "Check plan fields, revision, unique IDs, controls and independent review files."
            ],
            "next_action": _ACTIONS["INCOMPLETE"],
        }
    status = result["status"]
    if fmt == "json":
        print(canonical_json_dumps(result).rstrip())
    else:
        print(("## " if fmt == "md" else "") + "Test quality and code review: " + status)
        for row in result.get("requirements", []):
            print(f"- {row['id']}: {row['status']}")
        for reason in result["reasons"]:
            print("- " + reason)
        print(result["next_action"])
    return {"VERIFIED": 0, "REVIEW": 1, "BLOCKED": 2, "INCOMPLETE": 2}[status]
