"""Evaluate locally collected engineering evidence without launching project code."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path, PurePosixPath
from typing import Any

from . import assertion_review, audit_observations, audit_replay, coverage_review, snapshot_review
from .release_checks import _unique
from .security import safe_path
from .utils.atomicio import canonical_json_dumps

_SCHEMAS = ("sdetkit.audit_plan.v1", "sdetkit.engineering_audit.v1")
_AREAS = (
    "replay",
    "snapshot",
    "assertions",
    "branches",
    "scenarios",
    "mutations",
    "history",
    "runtime",
)
_PRIORITY = ("BLOCKED", "INCOMPLETE", "REVIEW", "VERIFIED")
_ACTION = {
    "BLOCKED": "Correct the observed defect and collect fresh evidence for the new candidate.",
    "INCOMPLETE": "Supply all missing inputs and compare their fingerprints with the original collection.",
    "REVIEW": "Inspect the flagged cases and document the decision with an independent reviewer.",
    "VERIFIED": "Review the scope and provenance of the inputs before making a release decision.",
}
_ERRORS = (ValueError, OSError, LookupError, TypeError, RuntimeError, AttributeError, OverflowError)


def _reject(value: str) -> None:
    raise ValueError("non-finite JSON number")


def _object(raw: bytes) -> dict[str, Any]:
    data = json.loads(raw, object_pairs_hook=_unique, parse_constant=_reject)
    if not isinstance(data, dict):
        raise ValueError("expected a JSON object")
    json.dumps(data, allow_nan=False)
    return data


def _digest(value: Any) -> str:
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    ).hexdigest()


def _fields(data: dict[str, Any], *names: str) -> None:
    if not isinstance(data, dict) or set(data) != set(names):
        raise ValueError("expected exactly these fields: " + ", ".join(names))


def _error(exc: Exception) -> str:
    if type(exc) is ValueError:
        return str(exc)
    return "Check the supplied fields, file paths and report formats."


def _incomplete(result: dict[str, Any], reason: str) -> None:
    result["reasons"].append(reason)
    if result["status"] != "BLOCKED":
        result["status"] = "INCOMPLETE"


def _require_targets(targets: dict[str, set[str]], tests: set[str]) -> None:
    missing = sorted(set().union(*targets.values()) - tests)
    if missing:
        raise ValueError("map each mutation target to a requirement: " + ", ".join(missing))


class _Evidence:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.files: dict[str, str] = {}
        self.trees: dict[str, str | None] = {}
        self.cases: dict[str, str] = {}
        self.candidates: list[dict[str, Any]] = []
        self.scenario_tests: set[str] = set()

    @staticmethod
    def validate_name(name: str) -> None:
        if (
            not isinstance(name, str)
            or not name.strip()
            or any(c in name for c in "\\:\x00\r\n")
            or any(s in ("", ".", "..") for s in name.split("/"))
        ):
            raise ValueError("use a relative path within the evidence folder")

    def path(self, name: str) -> Path:
        self.validate_name(name)
        path = self.root
        for part in name.split("/"):
            path = path / part
            if path.is_symlink() or getattr(path.lstat(), "st_file_attributes", 0) & 0x400:
                raise ValueError("links in evidence paths are unsupported")
        return safe_path(self.root, name)

    def get(self, name: str) -> Path:
        path = self.path(name)
        if not path.is_file() or not path.stat().st_size:
            raise ValueError("expected a nonempty file")
        with path.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        if self.files.setdefault(name, digest) != digest:
            raise ValueError("evidence changed during collection")
        return path

    def read(self, name: str) -> dict[str, Any]:
        return _object(self.get(name).read_bytes())

    def reviewed_sources(self, plan: dict[str, Any], attempts: list[dict[str, Any]]) -> None:
        sources = plan["assertions"]
        if not isinstance(sources, list):
            # An explicit exclusion is already sent for review by the assertions check.
            return
        snapshot = plan["snapshot"]
        files: dict[str, str] = {}
        for source in sources:
            self.get(source)
            files[source] = self.files[source]
            if "not_applicable" not in snapshot:
                if not any(
                    PurePosixPath(source).is_relative_to(PurePosixPath(snapshot[tree]) / selected)
                    for tree in ("base", "snapshot")
                    for selected in snapshot["required"] or ["."]
                ):
                    raise ValueError(f"reviewed test outside the snapshot selection: {source}")
        for name in {attempt["tests"] for attempt in attempts}:
            if sources == [name]:
                continue
            if name in files or self.read(name) != {"files": files}:
                raise ValueError("use the reviewed test source or an exact SHA-256 inventory")

    def scenario_run(self, contract: dict[str, Any], path: str) -> dict[str, Any]:
        try:
            return audit_observations.scenarios(contract, self.read(path), self.cases)
        except _ERRORS as exc:
            return {"status": "INCOMPLETE", "reasons": [_error(exc)]}

    def check(self, name: str, item: Any, revision: str) -> dict[str, Any]:
        if name != "replay" and isinstance(item, dict) and set(item) == {"not_applicable"}:
            why = item["not_applicable"]
            if not isinstance(why, str) or not why.strip():
                raise ValueError("explain the exclusion")
            return {"status": "REVIEW", "reasons": ["Confirm the stated exclusion: " + why]}
        if name == "assertions":
            if not isinstance(item, list) or not item or len(set(item)) != len(item):
                raise ValueError("list the individual test sources once each")
            findings = [
                {"file": file, **entry}
                for file in item
                for entry in assertion_review.analyze(self.get(file), require_test=True)
            ]
            return {
                "status": "REVIEW" if findings else "VERIFIED",
                "files": len(item),
                "findings": findings,
                "reasons": [f"{f['file']}:{f['line']} {f['rule']}. {f['fix']}" for f in findings],
            }
        if name == "replay":
            _fields(item, "baseline", "attempts")
            result, self.cases = audit_replay.replay(item, self.get, revision)
            self.candidates = [
                row
                for row in result["attempts"]
                if row.get("eligible") and row["role"] == "candidate"
            ]
            return result
        if name == "snapshot":
            _fields(item, "base", "snapshot", "required")
            result = snapshot_review.assess(
                self.path(item["base"]), self.path(item["snapshot"]), item["required"]
            )
            self.trees = {key: result[key] for key in ("base_sha256", "snapshot_sha256")}
            return result
        if name == "branches":
            _fields(item, "diff", "coverage")
            result = coverage_review.assess(self.get(item["diff"]), self.get(item["coverage"]))
            return result
        if name == "scenarios":
            fields = ["contract", "observations"]
            if "reference" in item:
                fields.append("reference")
            _fields(item, *fields)
            contract = self.read(item["contract"])
            cells = audit_observations.scenario_plan(contract)
            self.scenario_tests = {test for _, test in cells.values()}
            result = self.scenario_run(contract, item["observations"])
            if "reference" in item:
                if item["reference"] == item["observations"]:
                    control = {
                        "status": "INCOMPLETE",
                        "reasons": ["collect a separate direct execution for comparison"],
                    }
                else:
                    control = self.scenario_run(contract, item["reference"])
                result["reference"] = control["status"]
                result["reasons"].extend(
                    "direct execution: " + reason for reason in control["reasons"]
                )
                result["status"] = min(result["status"], control["status"], key=_PRIORITY.index)
            failures = {}
            for rule in contract["requirements"]:
                tests = {row["test"] for row in rule["expected"]}
                failures[rule["id"]] = {
                    run["id"]: sorted(tests.intersection(run["failed"]))
                    for run in self.candidates
                    if tests.intersection(run["failed"])
                }
            result["candidate_failures"] = failures
            result["failed_on_every_candidate"] = sorted(
                name
                for name, runs in failures.items()
                if len(self.candidates) >= 2 and len(runs) == len(self.candidates)
            )
            return result
        if name == "history":
            _fields(item, "previous", "current")
            return audit_observations.history(
                self.read(item["previous"]), self.read(item["current"]), self.cases, self.get
            )
        if name == "runtime":
            _fields(item, "policy", "observations")
            return audit_observations.runtime(
                self.read(item["policy"]), self.read(item["observations"])
            )
        _fields(item, "plan", "observations")
        mutation_plan = self.read(item["plan"])
        result = audit_replay.mutations(
            mutation_plan, self.read(item["observations"]), self.get, self.cases
        )
        try:
            _require_targets(audit_replay.mutation_plan(mutation_plan), self.scenario_tests)
        except ValueError as exc:
            _incomplete(result, str(exc))
        return result


def _collection_paths(plan: dict[str, Any], evidence: _Evidence) -> None:
    """Validate future destinations without requiring any results to exist."""
    replay = plan["replay"]
    outputs = [replay["baseline"]["xml"], *(row["xml"] for row in replay["attempts"])]
    for name, source, destination in (
        ("branches", "diff", "coverage"),
        ("scenarios", "contract", "observations"),
        ("mutations", "plan", "observations"),
        ("runtime", "policy", "observations"),
        ("history", "previous", "current"),
    ):
        section = plan[name]
        if isinstance(section, dict) and set(section) == {"not_applicable"}:
            continue
        extra = ("reference",) if name == "scenarios" and "reference" in section else ()
        _fields(section, source, destination, *extra)
        outputs.append(section[destination])
        if extra:
            outputs.append(section["reference"])
        if name == "runtime":
            audit_observations.runtime_policy(evidence.read(section[source]))
        if name == "history":
            evidence.read(section[source])
    existing = {evidence.root / name for name in evidence.files}
    for output in outputs:
        evidence.validate_name(output)
        path = evidence.root
        for part in PurePosixPath(output).parts:
            path = path / part
            if path.is_symlink():
                raise ValueError("links in evidence paths are unsupported")
            if path.exists():
                final = path == evidence.root / output
                if not (path.is_file() if final else path.is_dir()):
                    raise ValueError("check the output file and its parent directories")
        if path.exists():
            if path.stat().st_nlink > 1 and any(path.samefile(other) for other in existing):
                raise ValueError("separate files are required for inputs and outputs")
            existing.add(path)
    paths = {PurePosixPath(name) for name in outputs}
    inputs = {PurePosixPath(name) for name in evidence.files}
    if len(paths) != len(outputs) or paths & inputs:
        raise ValueError("choose separate output paths, distinct from the planned inputs")
    for planned_path in paths | inputs:
        if any(parent in paths or parent in inputs for parent in planned_path.parents):
            raise ValueError("a planned file cannot also be a directory")


def _preflight(root: Path, plan: dict[str, Any], revision: str) -> dict[str, Any]:
    evidence = _Evidence(root)
    checks: dict[str, dict[str, Any]] = {}
    reasons: list[str] = []
    tests: set[str] = set()
    baseline: dict[str, Any] = {}
    for name in ("snapshot", "assertions", "replay", "scenarios", "mutations"):
        item = plan[name]
        try:
            if name in ("snapshot", "assertions"):
                result = evidence.check(name, item, revision)
            elif name == "replay":
                _fields(item, "baseline", "attempts")
                first = item["attempts"][0]
                evidence.validate_name(item["baseline"]["xml"])
                evidence.validate_name(first["xml"])
                baseline = dict(item["baseline"])
                baseline.pop("exit", None)
                if first["role"] != "candidate" or first["revision"] != revision:
                    raise ValueError("start with the requested candidate revision")
                for key in ("patch", "environment", "tests", "selection"):
                    evidence.get(first[key])
                evidence.reviewed_sources(plan, [first])
                branches = plan["branches"]
                evidence.get(branches["diff"])
                if evidence.files[branches["diff"]] != evidence.files[first["patch"]]:
                    raise ValueError("collect coverage for the same patch")
                result = {
                    "status": "VERIFIED",
                    "reasons": [],
                    "patch_sha256": evidence.files[first["patch"]],
                }
            elif name == "scenarios":
                cells = audit_observations.scenario_plan(evidence.read(item["contract"]))
                tests = {test for _, test in cells.values()}
                result = {
                    "status": "VERIFIED",
                    "reasons": [],
                    "cells": len(cells),
                    "tests": sorted(tests),
                }
            else:
                targets = audit_replay.mutation_plan(evidence.read(item["plan"]))
                _require_targets(targets, tests)
                result = {"status": "VERIFIED", "reasons": [], "planned": len(targets)}
        except _ERRORS as exc:
            result = {"status": "INCOMPLETE", "reasons": [_error(exc)]}
        checks[name] = result
        reasons.extend(f"{name}: {reason}" for reason in result["reasons"])
    # Baseline and primary outcomes are unknown at planning time. Follow-up
    # attempts may be appended without changing the original input selection.
    primary = (
        dict(plan["replay"]["attempts"][0]) if checks["replay"]["status"] == "VERIFIED" else {}
    )
    primary.pop("exit", None)
    planned = {**plan, "replay": {"baseline": baseline, "primary": primary}}
    if primary:
        _collection_paths(plan, evidence)
    fingerprint = _digest([revision, planned, evidence.files, evidence.trees])
    worst = min((r["status"] for r in checks.values()), key=_PRIORITY.index)
    ready = worst == "VERIFIED"
    return {
        "schema_version": "sdetkit.audit_preflight.v1",
        "revision": revision,
        "status": "READY_TO_TEST" if ready else worst,
        "checks": checks,
        "plan_sha256": fingerprint,
        "release_authorized": False,
        "results_evaluated": False,
        "reasons": reasons,
        "next_action": "Run the planned tests and save each original result."
        if ready
        else _ACTION[worst],
    }


def _inspect(
    path: Path, raw: bytes, revision: str, record: bool, preflight: bool, expected_plan: str | None
) -> dict[str, Any]:
    data = _object(raw)
    if record and "fingerprints" in data:
        raise ValueError("use the original draft to record a fresh collection")
    expected = {"schema_version", "revision", "checks"}
    if not record and not preflight:
        expected.add("fingerprints")
    if (
        set(data) != expected
        or data.get("schema_version") != _SCHEMAS[0]
        or not re.fullmatch("[a-f0-9]{40}(?:[a-f0-9]{24})?", revision)
        or data.get("revision") != revision
    ):
        raise ValueError("check the audit schema, full revision and recording step")
    plan = data["checks"]
    _fields(plan, *_AREAS)
    if expected_plan is not None and not record:
        raise ValueError("use --expect-plan with --record")
    if preflight or expected_plan is not None:
        before = _preflight(path.parent, plan, revision)
        if preflight:
            return before
        if before["status"] != "READY_TO_TEST" or before["plan_sha256"] != expected_plan:
            raise ValueError("the inputs no longer match a successful preflight")
    evidence = _Evidence(path.parent)
    results: dict[str, dict[str, Any]] = {}
    reasons: list[str] = []
    for name in _AREAS:
        try:
            result = evidence.check(name, plan[name], revision)
            if name == "replay":
                try:
                    evidence.reviewed_sources(plan, plan[name]["attempts"])
                except _ERRORS as exc:
                    _incomplete(result, "Cannot verify reviewed test sources: " + _error(exc))
            if name == "branches" and "diff" in plan[name]:
                patch = plan["replay"]["attempts"][0]["patch"]
                if evidence.files[plan[name]["diff"]] != evidence.files.get(patch):
                    _incomplete(result, "Use the same patch as the primary candidate.")
        except _ERRORS as exc:
            result = {"status": "INCOMPLETE", "reasons": [_error(exc)]}
        results[name] = result
        reasons.extend(f"{name}: {reason}" for reason in result["reasons"])
    stored = data.pop("fingerprints", None)
    fingerprints = {"plan_sha256": _digest(data), "files": evidence.files, "trees": evidence.trees}
    if record:
        # Recording only inventories the draft. It never returns a verdict.
        return {**data, "fingerprints": fingerprints}
    statuses = [result["status"] for result in results.values()]
    if stored != fingerprints:
        statuses.append("INCOMPLETE")
        reasons.append("The audit configuration or its files differ from the recorded collection.")
    status = min(statuses, key=_PRIORITY.index)
    return {
        "schema_version": _SCHEMAS[1],
        "revision": revision,
        "status": status,
        "checks": results,
        "reasons": reasons,
        "release_authorized": False,
        "next_action": _ACTION[status],
        "sha256": hashlib.sha256(raw).hexdigest(),
    }


def evaluate(
    file: str,
    revision: str,
    *,
    record: bool = False,
    preflight: bool = False,
    expected_plan: str | None = None,
) -> dict[str, Any]:
    try:
        path = safe_path(Path.cwd(), file, allow_absolute=True)
        if not path.is_file():
            raise ValueError("provide an audit manifest")
        return _inspect(path, path.read_bytes(), revision, record, preflight, expected_plan)
    except _ERRORS as exc:
        return {
            "schema_version": _SCHEMAS[1],
            "status": "INCOMPLETE",
            "checks": {},
            "reasons": [_error(exc)],
            "release_authorized": False,
            "next_action": _ACTION["INCOMPLETE"],
        }


def run(
    file: str,
    revision: str,
    record: bool,
    fmt: str,
    preflight: bool = False,
    expected_plan: str | None = None,
) -> int:
    result = evaluate(
        file, revision, record=record, preflight=preflight, expected_plan=expected_plan
    )
    if record or fmt == "json":
        print(canonical_json_dumps(result).rstrip())
    else:
        print(("## " if fmt == "md" else "") + "Engineering audit: " + result["status"])
        if "plan_sha256" in result:
            print("Plan SHA-256 " + result["plan_sha256"])
        for name, check in result["checks"].items():
            print(f"- {name}: {check['status']}")
        for reason in result["reasons"]:
            print("- " + reason)
        print(result["next_action"])
    if record and "fingerprints" in result:
        return 0
    return {"READY_TO_TEST": 0, "VERIFIED": 0, "REVIEW": 1, "INCOMPLETE": 2, "BLOCKED": 2}[
        result["status"]
    ]
