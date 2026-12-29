"""Check the review, reports and test controls for one candidate."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

from . import lanes, verdict
from .change_verifier import SCHEMA_VERSION as CHANGE_SCHEMA
from .front_door.attack import RELEASE_LANES
from .junit import Report, failure_exit_code
from .release_checks import _unique, read_review
from .review_quality import evaluate_with_candidate
from .security import SecurityError, safe_path
from .utils.atomicio import canonical_json_dumps

_READY = "READY_FOR_REVIEW"
_PRIORITY = ("BLOCKED", "INCOMPLETE", "REVIEW", _READY)
_EXIT = {"BLOCKED": 2, "INCOMPLETE": 2, "REVIEW": 1, _READY: 0}
_ACTION = {
    "BLOCKED": "Resolve the failing checks and reproduce the result on the corrected revision.",
    "INCOMPLETE": "Regenerate missing or mismatched evidence for this revision.",
    "REVIEW": "Investigate outstanding findings and compare all attempts.",
    _READY: "Ask a maintainer to inspect the evidence and decide whether to proceed.",
}
_STATUS = {"VERIFIED": _READY, "REVIEW": "REVIEW", "FAILED": "BLOCKED", "NOT_RUN": "INCOMPLETE"}
_DECISION = {"SHIP": _READY, "REVIEW": "REVIEW", "NO_SHIP": "BLOCKED", "NOT_RUN": "INCOMPLETE"}
_LANE = {"passed": _READY, "failed": "BLOCKED", "review": "REVIEW", "not_run": "INCOMPLETE"}


def _worst(*states: str) -> str:
    return min(states, key=_PRIORITY.index)


def _require(ok: bool, message: str) -> None:
    if not ok:
        raise ValueError(message)


def _attachment(root: Path, row: dict[str, Any]) -> dict[str, Any]:
    name = row.get("evidence")
    if not isinstance(name, str):
        raise ValueError("attach a local JSON report")
    _require(
        bool(name.strip())
        and "\\" not in name
        and ":" not in name
        and not Path(name).is_absolute()
        and ".." not in Path(name).parts,
        "attach a local JSON report",
    )
    path = safe_path(root, name)
    _require(path.is_file(), "missing report file")
    raw = path.read_bytes()
    _require(hashlib.sha256(raw).hexdigest() == row.get("sha256"), "report digest changed")
    data = json.loads(raw, object_pairs_hook=_unique)
    _require(isinstance(data, dict), "expected a JSON object")
    return dict(data)


def _decision(data: dict[str, Any], source: str) -> str:
    _require(
        data["schema_version"] == verdict.SCHEMA_VERSION and data["source"] == source,
        "unexpected verdict",
    )
    return _DECISION[data["decision"]]


def _project(data: dict[str, Any]) -> str:
    state = _decision(data, "attack")
    _require(data["profile"] == "release", "use the full release profile")
    if state == "BLOCKED":
        return state
    records, excluded = data["lanes"], data["not_applicable"]
    _require(
        isinstance(records, list) and bool(records) and isinstance(excluded, list),
        "missing release checks",
    )
    if any(isinstance(row, dict) and row.get("status") == "failed" for row in records):
        return "BLOCKED"
    seen = list(excluded)
    if data["skipped"] != [] or data["not_tested"] != []:
        state = _worst(state, "INCOMPLETE")
    for record in records:
        _require(
            isinstance(record, dict) and not lanes.validate_lane(record),
            "invalid lane or missing tool evidence",
        )
        seen.append(record["lane"])
        state = _worst(state, _LANE[record["status"]])
        for run in record["tool_runs"]:
            if run.get("timed_out", False) is not False or run.get("skipped", False) is not False:
                state = _worst(state, "INCOMPLETE")
            code = run.get("rc")
            if type(code) is not int or code < 0 or (code != 0 and record["status"] == "passed"):
                state = _worst(state, "INCOMPLETE")
        if record.get("not_run_reason"):
            state = _worst(state, "INCOMPLETE")
    _require(
        len(set(seen)) == len(seen) and set(RELEASE_LANES).issubset(seen),
        "missing or repeated release lane",
    )
    return state


def _change(data: dict[str, Any], revision: str) -> str:
    _require(data["schema_version"] == CHANGE_SCHEMA, "expected verify change JSON")
    info = data["change"]
    _require(
        info["head_source"] == "commit" and info["head_sha"] == revision, "candidate commit differs"
    )
    state = _worst(_STATUS[data["status"]], _decision(data["verdict"], "verify change"))
    # A lost test suite can itself be the regression. Keep that failure even
    # if no XML was produced and the separate alignment check is incomplete.
    if state == "BLOCKED":
        return state
    base = info.get("base_sha")
    _require(
        isinstance(base, str)
        and bool(re.fullmatch("[0-9a-f]{40}(?:[0-9a-f]{24})?", base))
        and base != revision,
        "provide a distinct full baseline commit",
    )
    tests = data["tests"]
    _require(tests["base_mode"] == "full", "rerun with --base-run full")
    for side in ("base", "head"):
        run = tests[side]
        cases = run["outcomes"]
        _require(
            isinstance(cases, dict)
            and bool(cases)
            and set(cases.values()) <= {"passed", "failed", "skipped"},
            "missing or invalid test outcomes",
        )
        flags = ("timed_out", "runner_missing", "pytest_missing")
        if any(run.get(key, False) is not False for key in flags) or run.get("junit_error"):
            state = _worst(state, "INCOMPLETE")
        collection_code = run.get("collection_exit_code", 0)
        if (
            run.get("mode", "full") != "full"
            or type(collection_code) is not int
            or collection_code != 0
            or run.get("collection_errors", []) != []
            or run.get("execution_errors", []) != []
        ):
            state = _worst(state, "INCOMPLETE")
        if "exit_code" not in run:
            state = _worst(state, "INCOMPLETE")
        else:
            code = run["exit_code"]
            # A baseline may have genuine failures that the candidate fixes.
            expected = failure_exit_code(run) if "failed" in cases.values() else 0
            if type(code) is not int or code < 0:
                state = _worst(state, "INCOMPLETE")
            elif side == "head" and code not in (0, 1) and "failed" in cases.values():
                state = _worst(state, "BLOCKED")
            elif code != expected:
                state = _worst(state, "INCOMPLETE")
        if set(cases.values()) == {"skipped"}:
            state = _worst(state, "INCOMPLETE")
        if side == "head" and "skipped" in cases.values():
            state = _worst(state, "REVIEW")
    before = tests["base"]["outcomes"]
    after = tests["head"]["outcomes"]
    if before.keys() - after.keys():
        state = _worst(state, "REVIEW")
    for name, result in after.items():
        if result == "failed":
            state = _worst(state, "REVIEW" if before.get(name) == "failed" else "BLOCKED")
    return state


def _check_counts(run: dict[str, Any]) -> str:
    counts = run["counts"]
    _require(
        set(counts) == {"passed", "failed", "error", "skipped"}
        and all(type(n) is int and n >= 0 for n in counts.values()),
        "invalid result counts",
    )
    files = run["files"]
    _require(isinstance(files, list) and bool(files), "missing XML report")
    for item in files:
        _require(
            type(item["tests"]) is int
            and item["tests"] > 0
            and bool(re.fullmatch("[a-f0-9]{64}", item["sha256"])),
            "invalid XML metadata",
        )
    _require(len({item["sha256"] for item in files}) == len(files), "duplicate report shard")
    total = sum(counts.values())
    _require(total == sum(x["tests"] for x in files), "case counts differ")
    if total == counts["skipped"] + counts["error"]:
        return "INCOMPLETE"
    return "REVIEW" if counts["error"] else _READY


def _comparison(data: dict[str, Any]) -> str:
    _require(
        data["schema_version"] == "sdetkit.junit_comparison.v1", "expected JUnit comparison JSON"
    )
    if data.get("status") == "FAILED":
        return "BLOCKED"
    runs = data["runs"]
    _require(isinstance(runs, list) and bool(runs), "no candidate run")
    for run in runs:
        if isinstance(run, dict):
            diff = run.get("comparison")
            if run.get("status") == "FAILED" or (
                isinstance(diff, dict)
                and any(
                    isinstance(diff.get(key), list) and diff[key]
                    for key in ("regressions", "new_failures")
                )
            ):
                return "BLOCKED"
    state = _worst(_STATUS[data["status"]], _check_counts(data["base"]))
    if data["inconsistent"] or data["repeated_failures"]:
        state = _worst(state, "REVIEW")
    seen_shards: set[str] = set()
    for number, run in enumerate(runs, 1):
        _require(type(run["run"]) is int and run["run"] == number, "missing or repeated run")
        state = _worst(state, _STATUS[run["status"]])
        if run["status"] == "NOT_RUN":
            continue
        state = _worst(state, _check_counts(run))
        digests = {item["sha256"] for item in run["files"]}
        if seen_shards & digests:
            state = _worst(state, "REVIEW")
        seen_shards.update(digests)
        diff = run["comparison"]
        for key in ("regressions", "new_failures", "missing", "still_failing", "skipped", "errors"):
            _require(isinstance(diff[key], list), "invalid case comparison")
            if diff[key]:
                state = _worst(
                    state, "BLOCKED" if key in ("regressions", "new_failures") else "REVIEW"
                )
        if run["counts"]["passed"] != sum(run["counts"].values()):
            state = _worst(state, "REVIEW")
    return state


def _candidate_outcomes(candidate: Report, runner: str) -> dict[str, str]:
    if runner != "pytest":
        return candidate.outcomes
    # Pytest collection errors have no class. The verifier ignores xunit1's
    # optional file attribute, while the general JUnit reader uses it as a fallback.
    outcomes: dict[str, str] = {}
    for case in candidate.cases:
        owner = case.get("classname", "")
        name = case.attrib["name"]
        original = f"{owner or case.get('file', '')}::{name}"
        outcomes[f"{owner}::{name}"] = candidate.outcomes[original]
    _require(len(outcomes) == len(candidate.outcomes), "ambiguous pytest IDs")
    return outcomes


def _same_run(
    change: dict[str, Any], comparison: dict[str, Any], candidate: Report | None = None
) -> None:
    # The verifier records one file per side. Later retries never replace the first run.
    for side, run in (("base", comparison["base"]), ("head", comparison["runs"][0])):
        hashes = change["tests"]["junit_sha256"]
        _require(
            [x["sha256"] for x in run["files"]] == [hashes[side]],
            "use the exact base and head XML from verify change as the first comparison",
        )
        recorded = change["tests"][side]
        cases = recorded["outcomes"]
        _require(isinstance(cases, dict), "invalid verifier outcomes")
        if side == "head" and candidate is not None:
            _require(
                cases == _candidate_outcomes(candidate, recorded.get("runner", "")),
                "candidate IDs or results differ from the verifier",
            )
        outcomes = list(cases.values())
        counts = run["counts"]
        _require(
            outcomes.count("passed") == counts["passed"]
            and outcomes.count("skipped") == counts["skipped"]
            and outcomes.count("failed") == counts["failed"] + counts["error"],
            "test outcomes differ between reports",
        )


def summarize(
    file: str, revision: str, audit: str | None = None, integrity: str | None = None
) -> dict[str, Any]:
    components: dict[str, str] = {}
    reasons: list[str] = []
    reports: dict[str, dict[str, Any]] = {}
    digests: dict[str, str] = {}
    try:
        path = safe_path(Path.cwd(), file, allow_absolute=True)
        result, rows = read_review(path, revision)
        components["checklist"] = _READY if result["status"] == "COMPLETE" else result["status"]
        reasons.extend(result["reasons"])
    except (SecurityError, OSError, RuntimeError, ValueError):
        components["checklist"] = "INCOMPLETE"
        reasons.append(
            "Validate the review file, catalog and revision with experimental report checks."
        )
    else:
        for key, check in (
            ("qualification", _project),
            ("regression", lambda d: _change(d, revision)),
            ("reports", _comparison),
        ):
            try:
                data = _attachment(path.parent, rows.get(key, {}))
                status = check(data)
                reports[key] = data
                digests[key] = rows[key]["sha256"]
                if status != _READY:
                    reasons.append(f"{key}: {status}. Inspect the original report.")
            except (
                OSError,
                SecurityError,
                RuntimeError,
                ValueError,
                LookupError,
                TypeError,
                AttributeError,
            ) as exc:
                status = "INCOMPLETE"
                message = str(exc) if type(exc) is ValueError else "missing or invalid report"
                reasons.append(f"{key}: {message}")
            components[key] = status
        candidate = None
        try:
            decision = rows["decision"]
            plan = _attachment(path.parent, decision)
            plan_dir = safe_path(path.parent, decision["evidence"]).parent
            quality, candidate = evaluate_with_candidate(plan_dir, plan, revision)
            components["decision"] = (
                _READY if quality["status"] == "VERIFIED" else quality["status"]
            )
            digests["decision"] = decision["sha256"]
            reasons.extend("quality: " + reason for reason in quality["reasons"])
            if "reports" in reports and [
                x["sha256"] for x in reports["reports"]["runs"][0]["files"]
            ] != [quality["candidate_sha256"]]:
                components["controls"] = "INCOMPLETE"
                reasons.append(
                    "Use the same candidate XML for the test controls and the first comparison."
                )
        except (OSError, RuntimeError, ValueError, TypeError, LookupError):
            components.setdefault("decision", "INCOMPLETE")
            components["controls"] = "INCOMPLETE"
            reasons.append(
                "Check the quality plan and its evidence with experimental report quality."
            )
        if "regression" in reports and "reports" in reports:
            try:
                _same_run(reports["regression"], reports["reports"], candidate)
            except (LookupError, TypeError, ValueError):
                components["alignment"] = "INCOMPLETE"
                reasons.append(
                    "Use the same verifier XML files for the first JUnit comparison and check test IDs, outcomes and counts."
                )
            else:
                components["alignment"] = _READY
    if audit is not None:
        from .engineering_audit import evaluate as evaluate_audit

        assessment = evaluate_audit(audit, revision)
        components["audit"] = _READY if assessment["status"] == "VERIFIED" else assessment["status"]
        reasons.extend("audit: " + reason for reason in assessment["reasons"])
        if "sha256" in assessment:
            digests["audit"] = assessment["sha256"]
        try:
            comparison = reports["reports"]
            first = assessment["checks"]["replay"]
            for key, run in (
                ("base_sha256", comparison["base"]),
                ("head_sha256", comparison["runs"][0]),
            ):
                _require([x["sha256"] for x in run["files"]] == [first[key]], "different test run")
        except (LookupError, TypeError, ValueError):
            components["audit_alignment"] = "INCOMPLETE"
            reasons.append(
                "Use the same two primary XML files for the audit and the JUnit comparison."
            )
        else:
            components["audit_alignment"] = _READY
    if integrity is not None:
        from .runner_integrity import evaluate as evaluate_runner

        runner = evaluate_runner(integrity, revision)
        components["integrity"] = _READY if runner["status"] == "VERIFIED" else runner["status"]
        reasons.extend("integrity: " + reason for reason in runner["reasons"])
        if "sha256" in runner:
            digests["integrity"] = runner["sha256"]
        try:
            primary = reports["reports"]["runs"][0]
            _require(
                [item["sha256"] for item in primary["files"]] == [runner["candidate_sha256"]],
                "different candidate report",
            )
            if audit is not None:
                recorded = assessment["checks"]["replay"]["attempts"][0]["inputs"]
                inputs = runner["checks"]["inputs"]["digests"]
                _require(
                    recorded
                    == {
                        "environment": inputs["runner"],
                        "tests": inputs["tests"],
                        "selection": inputs["selection"],
                    },
                    "different runner inputs",
                )
        except (LookupError, TypeError, ValueError):
            components["integrity_alignment"] = "INCOMPLETE"
            reasons.append(
                "Use the same candidate XML, runner description, tests and selection across the supplied reviews."
            )
        else:
            components["integrity_alignment"] = _READY
    overall = _worst(*components.values())
    return {
        "schema_version": "sdetkit.release_summary.v1",
        "revision": revision if re.fullmatch("[a-f0-9]{40}(?:[a-f0-9]{24})?", revision) else None,
        "status": overall,
        "release_authorized": False,
        "reasons": reasons,
        "next_action": _ACTION[overall],
        "components": components,
        "sha256": digests,
    }


def run_summary(
    file: str, revision: str, fmt: str, audit: str | None = None, integrity: str | None = None
) -> int:
    result = summarize(file, revision, audit, integrity)
    if fmt == "json":
        print(canonical_json_dumps(result).rstrip())
    else:
        print(("## " if fmt == "md" else "") + "Release review: " + result["status"])
        if result["revision"]:
            print("Candidate " + result["revision"])
        for name, status in result["components"].items():
            print(f"- {name}: {status}")
        for reason in result["reasons"]:
            print("- " + reason)
        print("\n" + result["next_action"] + "\nThis report grants no release approval.")
    return _EXIT[result["status"]]
