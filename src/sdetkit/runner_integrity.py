"""Verify saved runner controls without starting a job or executing project code."""

from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Any

from .engineering_audit import _ERRORS, _digest, _error, _Evidence, _fields, _object
from .junit import read_report
from .security import safe_path
from .utils.atomicio import canonical_json_dumps

_ROLES = {
    "negative": (1, "failed"),
    "interrupted": (130, "cancelled"),
    "positive": (0, "passed"),
    "candidate": (0, "passed"),
}
_NEXT = {
    "BLOCKED": "Investigate the contradictory results and repeat the controls using the actual job entry point.",
    "INCOMPLETE": "Restore the original run records, input fingerprints and complete test reports.",
    "VERIFIED": "Inspect the job provenance, the control labels and the scope of the tests before review.",
}


def _ids(values: Any) -> set[str]:
    if (
        not isinstance(values, list)
        or not values
        or any(not isinstance(v, str) or not v.strip() or v.strip() != v for v in values)
        or len(set(values)) != len(values)
    ):
        raise ValueError("declare distinct, nonempty test IDs")
    return set(values)


def _inputs(evidence: _Evidence, inputs: dict[str, Any]) -> dict[str, Any]:
    _fields(inputs, "runner", "tests", "selection")
    paths: set[Path] = set()
    actual = {}
    for name, ref in inputs.items():
        _fields(ref, "path", "sha256")
        path = evidence.get(ref["path"])
        if path in paths or evidence.files[ref["path"]] != ref["sha256"]:
            raise ValueError("restore distinct, matching runner, test and selection inputs")
        paths.add(path)
        actual[name] = ref["sha256"]
    return {"status": "VERIFIED", "reasons": [], "digests": actual}


def _run(
    evidence: _Evidence,
    role: str,
    data: dict[str, Any],
    revision: str,
    identity: str,
    expected: set[str],
    failures: set[str],
    seen: set[str],
    reports: dict[Path, str],
) -> dict[str, Any]:
    _fields(
        data,
        "id",
        "revision",
        "inputs_sha256",
        "xml",
        "sha256",
        "exit",
        "wrapper_exit",
        "job",
        "timed_out",
    )
    run = data["id"]
    if data["revision"] != revision or data["inputs_sha256"] != identity:
        raise ValueError("use the same revision and runner inputs for all observations")
    code, job = _ROLES[role]
    if (
        type(data["exit"]) is not int
        or type(data["wrapper_exit"]) is not int
        or type(data["timed_out"]) is not bool
    ):
        raise ValueError("record integer process and wrapper exits and a boolean timeout flag")
    reasons = []
    if data["wrapper_exit"] != data["exit"]:
        reasons.append("wrapper exit differs from the test process")
    if data["job"] != job:
        reasons.append(f"expected the job conclusion {job}")
    if data["exit"] != code:
        reasons.append(f"expected process exit {code}")
    if data["timed_out"]:
        reasons.append("timeout cannot establish a complete result")
    if role == "interrupted" and (data["xml"] is not None or data["sha256"] is not None):
        reasons.append("a cancelled control cannot supply a completed result")
    result: dict[str, Any] = {"reasons": reasons, "id": run if isinstance(run, str) else ""}
    if not isinstance(run, str) or not run.strip() or run.strip() != run or run.casefold() in seen:
        result["status"] = "BLOCKED" if reasons else "INCOMPLETE"
        reasons.append("supply a distinct job identifier")
        return result
    seen.add(run.casefold())
    if role != "interrupted":
        try:
            path = evidence.get(data["xml"])
            if any(path.samefile(old) for old in reports):
                raise ValueError("each observation needs a separate XML file")
            report = read_report(path)
            if report.sha256 != data["sha256"] or report.sha256 != evidence.files[data["xml"]]:
                raise ValueError("the recorded report digest differs")
            if report.sha256 in reports.values():
                raise ValueError("collect independently identifiable XML observations")
            reports[path] = report.sha256
        except _ERRORS as exc:
            result["status"] = "BLOCKED" if reasons else "INCOMPLETE"
            reasons.append(_error(exc))
            return result
        observed = set(report.outcomes)
        skipped = {t for t, s in report.outcomes.items() if s == "skipped"}
        failed = {t for t, s in report.outcomes.items() if s == "failed"} - report.errors
        result.update(
            sha256=report.sha256,
            missing=sorted(expected - observed),
            unexpected=sorted(observed - expected),
            skipped=sorted(skipped),
            errors=sorted(report.errors),
            failed=sorted(failed),
        )
        if expected != observed:
            reasons.append("test selection differs from the declared IDs")
        if skipped or report.errors:
            reasons.append("every declared case must run without skips or runner errors")
        if failed != failures:
            reasons.append("assertion failures differ from the expected control outcomes")
    result["status"] = "BLOCKED" if reasons else "VERIFIED"
    return result


def evaluate(file: str, revision: str) -> dict[str, Any]:
    result: dict[str, Any] = {
        "schema_version": "sdetkit.runner_integrity.v1",
        "release_authorized": False,
    }
    checks: dict[str, dict[str, Any]] = {}
    reasons: list[str] = []
    try:
        path = safe_path(Path.cwd(), file, allow_absolute=True)
        if not path.is_file():
            raise ValueError("supply a local runner plan")
        raw = path.read_bytes()
        plan = _object(raw)
        _fields(
            plan,
            "schema_version",
            "revision",
            "inputs",
            "control_tests",
            "candidate_tests",
            "expected_failures",
            "runs",
        )
        if (
            plan["schema_version"] != "sdetkit.runner_plan.v1"
            or plan["revision"] != revision
            or not re.fullmatch("[a-f0-9]{40}(?:[a-f0-9]{24})?", revision)
        ):
            raise ValueError("check the schema and full candidate revision")
        result.update(revision=revision, sha256=hashlib.sha256(raw).hexdigest())
        evidence = _Evidence(path.parent)
        controls = _ids(plan["control_tests"])
        candidate = _ids(plan["candidate_tests"])
        failures = _ids(plan["expected_failures"])
        if not failures <= controls:
            raise ValueError("each expected control failure must be in the control selection")
        runs = plan["runs"]
        if not isinstance(runs, dict) or set(runs) - _ROLES.keys():
            raise ValueError("check the four named runs")
        seen: set[str] = set()
        reports: dict[Path, str] = {}
        for role in ("inputs", *_ROLES):
            try:
                if role == "inputs":
                    check = _inputs(evidence, plan["inputs"])
                else:
                    check = _run(
                        evidence,
                        role,
                        runs[role],
                        revision,
                        _digest(plan["inputs"]),
                        candidate if role == "candidate" else controls,
                        failures if role == "negative" else set(),
                        seen,
                        reports,
                    )
            except _ERRORS as exc:
                check = {"status": "INCOMPLETE", "reasons": [_error(exc)]}
            checks[role] = check
            reasons.extend(f"{role}: {reason}" for reason in check["reasons"])
        result["candidate_sha256"] = checks["candidate"].get("sha256")
        status = min(
            (check["status"] for check in checks.values()),
            key=("BLOCKED", "INCOMPLETE", "VERIFIED").index,
        )
    except _ERRORS as exc:
        status = "INCOMPLETE"
        reasons.append(_error(exc))
    return {
        **result,
        "status": status,
        "checks": checks,
        "reasons": reasons,
        "next_action": _NEXT[status],
    }


def run(file: str, revision: str, fmt: str) -> int:
    result = evaluate(file, revision)
    if fmt == "json":
        print(canonical_json_dumps(result).rstrip())
    else:
        print(("## " if fmt == "md" else "") + "Test runner integrity: " + result["status"])
        for name, check in result["checks"].items():
            print(f"- {name}: {check['status']}")
        for reason in result["reasons"]:
            print("- " + reason)
        print(result["next_action"])
    return 0 if result["status"] == "VERIFIED" else 2
