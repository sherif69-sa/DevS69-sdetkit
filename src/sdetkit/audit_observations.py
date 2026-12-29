"""Compare observed behavior, worker intervals and finding histories with their contracts."""

from __future__ import annotations

import json
import math
from collections.abc import Callable
from fractions import Fraction
from pathlib import Path, PurePosixPath
from typing import Any


def _fields(item: Any, *keys: str) -> None:
    if not isinstance(item, dict) or set(item) != set(keys):
        raise ValueError(f"expected exactly the fields {', '.join(keys)}")


def _rows(data: dict[str, Any], key: str, *siblings: str) -> list[dict[str, Any]]:
    _fields(data, key, *siblings)
    rows = data[key]
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise ValueError(f"expected a list of {key} records")
    return rows


def _name(value: Any) -> str:
    if not isinstance(value, str) or not value or value.strip() != value or not value.isprintable():
        raise ValueError("expected a nonempty label without surrounding whitespace")
    return value


def _unique(value: Any, seen: set[str]) -> str:
    name = _name(value)
    if name.casefold() in seen:
        raise ValueError(f"duplicate identifier: {name}")
    seen.add(name.casefold())
    return name


def _validate_json(value: Any) -> None:
    if isinstance(value, list):
        for child in value:
            _validate_json(child)
    elif isinstance(value, dict) and all(isinstance(k, str) for k in value):
        for child in value.values():
            _validate_json(child)
    elif value is not None and type(value) not in (str, int, float, bool):
        raise ValueError("expected a JSON value")


def _typed(value: Any) -> str:
    # Python's ordinary equality treats True, 1 and 1.0 as equal, even in nested objects.
    try:
        _validate_json(value)
        return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    except RecursionError as exc:
        raise ValueError("JSON nesting is too deep") from exc


def _expectations(rule: dict[str, Any]) -> dict[str, tuple[str, str]]:
    axes = rule["axes"]
    expected = rule["expected"]
    if not isinstance(axes, dict) or not axes or not isinstance(expected, list):
        raise ValueError("expected a nonempty axis map and a list of expected observations")
    domains: dict[str, set[str]] = {}
    for axis, choices in axes.items():
        if not isinstance(choices, list) or not choices:
            raise ValueError("every axis needs a nonempty list of values")
        values = {_typed(v) for v in choices}
        if len(values) != len(choices):
            raise ValueError(f"duplicate axis value for {axis}")
        domains[_name(axis)] = values

    # Distinct members of the product with the right cardinality prove complete coverage.
    # Materializing the entire product would be expensive for a sparse or invalid plan.
    if math.prod(len(v) for v in domains.values()) != len(expected):
        raise ValueError(f"{rule['id']}: expected rows must cover the complete axis product")
    cells = {}
    for row in expected:
        _fields(row, "when", "output", "test")
        when = row["when"]
        _fields(when, *domains)
        if any(_typed(when[k]) not in domain for k, domain in domains.items()):
            raise ValueError(f"{rule['id']}: assignment outside declared axes")
        key = _typed(when)
        if key in cells:
            raise ValueError(f"{rule['id']}: duplicate expected assignment")
        cells[key] = (_typed(row["output"]), _name(row["test"]))
    return cells


def _case(cases: dict[str, str], test: str) -> str:
    if not isinstance(cases, dict):
        raise ValueError("expected a mapping of test IDs to results")
    result = cases.get(test, "missing")
    if result not in ("missing", "passed", "failed", "skipped", "error"):
        raise ValueError("unknown test outcome")
    return result


def scenario_plan(contract: dict[str, Any]) -> dict[tuple[str, str], tuple[str, str]]:
    requirements = _rows(contract, "requirements")
    if not requirements:
        raise ValueError("at least one requirement is required")
    seen: set[str] = set()
    planned = {}
    for rule in requirements:
        _fields(rule, "id", "axes", "expected")
        name = _unique(rule["id"], seen)
        for assignment, expected in _expectations(rule).items():
            planned[name, assignment] = expected

    return planned


def scenarios(
    contract: dict[str, Any], observations: dict[str, Any], cases: dict[str, str]
) -> dict[str, Any]:
    planned = scenario_plan(contract)
    requirements = contract["requirements"]
    observed = {}
    for row in _rows(observations, "rows"):
        _fields(row, "requirement", "when", "output")
        key = (_name(row["requirement"]), _typed(row["when"]))
        if key in observed or key not in planned:
            raise ValueError(f"{key[0]}: duplicate or unplanned observation")
        observed[key] = _typed(row["output"])

    mismatches = []
    missing = []
    failed: set[str] = set()
    unavailable: set[str] = set()
    for key, (output, test) in sorted(planned.items()):
        label = f"{key[0]} {key[1]}"
        if key not in observed:
            missing.append(label)
        elif observed[key] != output:
            mismatches.append(label)
        outcome = _case(cases, test)
        if outcome == "failed":
            failed.add(test)
        elif outcome != "passed":
            unavailable.add(test)
    reasons = [f"unexpected output: {k}" for k in mismatches]
    reasons.extend(f"failed scenario test: {t}" for t in sorted(failed))
    reasons.extend(f"missing observation: {k}" for k in missing)
    reasons.extend(f"unavailable scenario test: {t}" for t in sorted(unavailable))
    return {
        "status": "BLOCKED" if mismatches or failed else "INCOMPLETE" if reasons else "VERIFIED",
        "reasons": reasons,
        "requirements": len(requirements),
        "expected": len(planned),
        "checked": len(observed),
        "missing": missing,
        "mismatches": mismatches,
        "failed_tests": sorted(failed),
        "unavailable_tests": sorted(unavailable),
    }


def _count(value: Any) -> int:
    if type(value) is not int or value < 0:
        raise ValueError("expected a nonnegative integer")
    return value


def _time(value: Any) -> Fraction:
    if (
        type(value) not in (int, float)
        or value < 0
        or (isinstance(value, float) and not math.isfinite(value))
    ):
        raise ValueError("expected a finite nonnegative time")
    # Compare decimal timestamps exactly at the configured limit.
    return Fraction(str(value))


def runtime_policy(
    policy: dict[str, Any],
) -> tuple[int, int, Fraction, int, str, Fraction | None]:
    if not isinstance(policy, dict):
        raise ValueError("expected a runtime policy")
    checkpoint = _time(policy["checkpoint"]) if "checkpoint" in policy else None
    _fields(
        policy,
        "max_argument_bytes",
        "max_peak_bytes",
        "max_duration",
        "min_parallel",
        "state_after",
        *(("checkpoint",) if checkpoint is not None else ()),
    )
    arguments = _count(policy["max_argument_bytes"])
    memory = _count(policy["max_peak_bytes"])
    duration = _time(policy["max_duration"])
    minimum = _count(policy["min_parallel"])
    if not minimum or not duration:
        raise ValueError("min_parallel and max_duration must be positive")
    if not isinstance(policy["state_after"], dict) or not policy["state_after"]:
        raise ValueError("provide the expected final state fields")
    target = _typed(policy["state_after"])
    return arguments, memory, duration, minimum, target, checkpoint


def runtime(policy: dict[str, Any], observations: dict[str, Any]) -> dict[str, Any]:
    arguments, memory, duration, minimum, target, checkpoint = runtime_policy(policy)
    workers = _rows(observations, "workers")
    seen: set[str] = set()
    owners: dict[str, str] = {}
    events = []
    reasons = []
    at_checkpoint = 0
    for worker in workers:
        _fields(
            worker,
            "id",
            "start",
            "finish",
            "argument_bytes",
            "peak_bytes",
            "remaining",
            "state_after",
            "workspace",
        )
        name = _unique(worker["id"], seen)
        start, finish = _time(worker["start"]), _time(worker["finish"])
        if finish <= start:
            raise ValueError(f"{name}: finish must follow start")
        if checkpoint is not None and start <= checkpoint < finish:
            at_checkpoint += 1
        events.extend([(start, 1), (finish, -1)])
        workspace = PurePosixPath(_name(worker["workspace"]).replace("\\", "/"))
        if not workspace.name or ".." in workspace.parts:
            raise ValueError(f"{name}: expected a distinct workspace")
        owner = owners.setdefault(workspace.as_posix().casefold(), name)
        if owner != name:
            reasons.append(f"{name}: workspace already owned by {owner}")
        if finish - start > duration:
            reasons.append(f"{name}: duration exceeded")
        if _count(worker["argument_bytes"]) > arguments:
            reasons.append(f"{name}: argument size exceeded")
        if _count(worker["peak_bytes"]) > memory:
            reasons.append(f"{name}: peak memory exceeded")
        if _count(worker["remaining"]):
            reasons.append(f"{name}: resources left after completion")
        if _typed(worker["state_after"]) != target:
            reasons.append(f"{name}: final state differs")

    # End events precede start events at equal timestamps. Adjacent intervals never overlap.
    active = peak = 0
    for _, delta in sorted(events):
        active += delta
        peak = max(peak, active)
    status = "BLOCKED" if reasons else "VERIFIED"
    if peak < minimum:
        reasons.append(f"only {peak} simultaneous workers recorded, need {minimum}")
    if checkpoint is not None and at_checkpoint < minimum:
        reasons.append(f"only {at_checkpoint} workers active at checkpoint, need {minimum}")
    if reasons and status == "VERIFIED":
        status = "INCOMPLETE"
    result: dict[str, Any] = {
        "status": status,
        "reasons": reasons,
        "workers": len(workers),
        "peak_parallel": peak,
    }
    if checkpoint is not None:
        result["checkpoint_parallel"] = at_checkpoint
    return result


def _findings(rows: list[dict[str, Any]], *, current: bool) -> dict[str, dict[str, Any]]:
    seen: set[str] = set()
    entries = {}
    for row in rows:
        if row.get("status") not in ("fixed", "open"):
            raise ValueError("expected open or fixed finding")
        if (current and row["status"] == "fixed") or "test" in row or "evidence" in row:
            _fields(row, "id", "status", "test", "evidence")
            _name(row["test"])
            _name(row["evidence"])
        else:
            _fields(row, "id", "status")
        entries[_unique(row["id"], seen)] = row
    return entries


def _decisions(data: dict[str, Any]) -> dict[str, tuple[str, str]]:
    seen: set[str] = set()
    decisions = {}
    for row in _rows(data, "expectations", "findings"):
        _fields(row, "id", "decision", "test", "reason")
        name = _unique(row["id"], seen)
        if row["decision"] not in ("required", "rejected"):
            raise ValueError(f"{name}: expected a required or rejected decision")
        _name(row["reason"])
        decisions[name] = (row["decision"], _name(row["test"]))
    return decisions


def history(
    previous: dict[str, Any],
    current: dict[str, Any],
    cases: dict[str, str],
    get: Callable[[str], Path],
) -> dict[str, Any]:
    """Require a current passing test and a local evidence file for every claimed fix."""
    if not isinstance(previous, dict) or not isinstance(current, dict):
        raise ValueError("expected previous and current finding records")
    tracked = "expectations" in previous or "expectations" in current
    siblings = ("expectations",) if tracked else ()
    old = _findings(_rows(previous, "findings", *siblings), current=False)
    new = _findings(_rows(current, "findings", *siblings), current=True)
    prior = _decisions(previous) if tracked else {}
    latest = _decisions(current) if tracked else {}
    dropped = sorted(old.keys() - new.keys())
    reopened = []
    pending = []
    fixed = []
    failed = []
    unavailable = []
    for key, row in sorted(new.items()):
        if row["status"] == "open":
            if key in old and old[key]["status"] == "fixed":
                reopened.append(key)
            else:
                pending.append(key)
            continue
        ref = row["evidence"]
        if ":" in ref or "\\" in ref or any(p in ("", ".", "..") for p in ref.split("/")):
            raise ValueError(f"{key}: expected a relative evidence file")
        try:
            path = get(ref)
            if path.is_symlink() or not path.is_file() or not path.stat().st_size:
                raise ValueError(f"{key}: missing or empty evidence")
        except (OSError, KeyError) as exc:
            raise ValueError(f"{key}: could not read evidence") from exc
        result = _case(cases, row["test"])
        if result == "passed":
            fixed.append(key)
        elif result == "failed":
            failed.append(key)
        else:
            unavailable.append(key)
    reasons = [f"dropped finding: {k}" for k in dropped]
    reasons.extend(f"reopened finding: {k}" for k in reopened)
    reasons.extend(f"fix failed its test: {k}" for k in failed)
    reasons.extend(f"fix lacks a passing observation: {k}" for k in unavailable)
    reasons.extend(f"open finding: {k}" for k in pending)
    lost = sorted(prior.keys() - latest.keys())
    reversals = []
    reassigned = []
    executed = []
    broken = []
    missing = []
    for name, (decision, test) in sorted(latest.items()):
        if name in prior:
            if prior[name][0] != decision:
                reversals.append(name)
            if prior[name][1] != test:
                reassigned.append(name)
        outcome = _case(cases, test)
        if decision == "rejected":
            if outcome not in ("missing", "skipped"):
                executed.append(name)
        elif outcome in ("failed", "error"):
            broken.append(name)
        elif outcome != "passed":
            missing.append(name)
    reasons.extend(f"dropped expectation: {k}" for k in lost)
    reasons.extend(f"decision reversed: {k}" for k in reversals)
    reasons.extend(f"test binding changed: {k}" for k in reassigned)
    reasons.extend(f"rejected test executed: {k} {latest[k][1]}" for k in executed)
    reasons.extend(f"required test failed: {k} {latest[k][1]}" for k in broken)
    reasons.extend(f"required test unavailable: {k} {latest[k][1]}" for k in missing)
    if not old and not new and not prior and not latest:
        reasons.append("no findings supplied for comparison")
    status = "VERIFIED"
    if dropped or reopened or failed or lost or executed or broken:
        status = "BLOCKED"
    elif unavailable or missing or (not new and not latest):
        status = "INCOMPLETE"
    elif pending or reversals or reassigned:
        status = "REVIEW"
    report: dict[str, Any] = {
        "status": status,
        "reasons": reasons,
        "checked": len(new),
        "fixed": fixed,
        "open": pending,
        "reopened": reopened,
        "dropped": dropped,
        "failed": failed,
        "unavailable": unavailable,
    }
    if tracked:
        report["expectations"] = {
            "checked": len(latest),
            "dropped": lost,
            "reversed": reversals,
            "reassigned": reassigned,
            "rejected_executed": executed,
            "failed": broken,
            "unavailable": missing,
        }
    return report
