"""Cross-file controls for the experimental engineering audit."""

import copy
import hashlib
import json
from pathlib import Path

import pytest

from tests._cli_inprocess import run_cli
from tests.test_audit_preflight import _plan
from tests.test_engineering_audit import REV, _copy, _json, _run, _write


def test_baseline_path_is_planned_but_exit_is_collected(tmp_path: Path) -> None:
    root = _copy(tmp_path)
    draft = _json(root / "draft.json")
    baseline = draft["checks"]["replay"]["baseline"]
    baseline.pop("exit")
    _write(root / "draft.json", draft)
    fingerprint = json.loads(_plan(root, "--preflight").stdout)["plan_sha256"]
    baseline["exit"] = 1
    _write(root / "draft.json", draft)
    assert _plan(root, "--record", "--expect-plan", fingerprint).returncode == 0
    (root / "other.xml").write_bytes((root / "base.xml").read_bytes())
    baseline["xml"] = "other.xml"
    _write(root / "draft.json", draft)
    changed = _plan(root, "--record", "--expect-plan", fingerprint)
    assert changed.returncode == 2 and "fingerprints" not in json.loads(changed.stdout)


@pytest.mark.parametrize("survived", [False, True])
def test_final_audit_requires_mapped_mutation_targets(tmp_path: Path, survived: bool) -> None:
    root = _copy(tmp_path)
    contract = _json(root / "requirements.json")
    for rule in contract["requirements"]:
        for cell in rule["expected"]:
            cell["test"] = "cart::rounding"
    _write(root / "requirements.json", contract)
    if survived:
        data = _json(root / "mutants.json")
        data["runs"][0].update(xml="head.xml", exit=0)
        _write(root / "mutants.json", data)
    code, audit = _run(root)
    result = audit["checks"]["mutations"]
    assert code == 2 and result["status"] == ("BLOCKED" if survived else "INCOMPLETE")
    assert any("cart::discount" in reason for reason in result["reasons"])


@pytest.mark.parametrize("bad_side", ["reference", "observations"])
def test_missing_scenario_run_preserves_other_run_failure(tmp_path: Path, bad_side: str) -> None:
    root = _copy(tmp_path)
    draft = _json(root / "draft.json")
    scenarios = draft["checks"]["scenarios"]
    scenarios["reference"] = "reference.json"
    observed = _json(root / "observations.json")
    observed["rows"][0]["output"]["amount"] = 700
    other = "observations" if bad_side == "reference" else "reference"
    _write(root / scenarios[other], observed)
    scenarios[bad_side] = "missing.json"
    _write(root / "draft.json", draft)
    code, audit = _run(root)
    result = audit["checks"]["scenarios"]
    assert code == 2 and audit["status"] == result["status"] == "BLOCKED"
    assert any("unexpected output" in reason for reason in result["reasons"])
    assert len(result["reasons"]) >= 2


@pytest.mark.parametrize("problem", ["unrelated", "outside", "omitted", "extra", "stale", "single"])
def test_replay_uses_reviewed_sources_in_both_phases(tmp_path: Path, problem: str) -> None:
    root = _copy(tmp_path)
    draft = _json(root / "draft.json")
    checks = draft["checks"]
    first = checks["replay"]["attempts"][0]
    second = "tests/test_more.py"
    for tree in ("base", "copy"):
        (root / tree / second).write_text("def test_more(): assert 2 + 2 == 4", encoding="utf-8")
    checks["assertions"].append("base/" + second)
    files = {
        path: hashlib.sha256((root / path).read_bytes()).hexdigest()
        for path in checks["assertions"]
    }
    first["tests"] = "sources.json"
    _write(root / "sources.json", {"files": files})
    _write(root / "draft.json", draft)
    assert _plan(root, "--preflight").returncode == 0
    assert _run(root)[0] == 0
    if problem == "unrelated":
        first["tests"] = "selection.txt"
    elif problem == "outside":
        checks["snapshot"]["required"] = ["tests/test_cart.py"]
    elif problem == "omitted":
        files.pop("base/" + second)
    elif problem == "extra":
        files["unknown.py"] = "0" * 64
    elif problem == "stale":
        files["base/" + second] = "f" * 64
    else:
        first["tests"] = checks["assertions"][0]
    _write(root / "draft.json", draft)
    _write(root / "sources.json", {"files": files})
    assert _plan(root, "--preflight").returncode == 2
    code, audit = _run(root)
    assert code == 2 and audit["checks"]["replay"]["status"] == "INCOMPLETE"


def test_unreviewed_source_cannot_clear_or_erase_failed_attempt(tmp_path: Path) -> None:
    root = _copy(tmp_path)
    draft = _json(root / "draft.json")
    primary = draft["checks"]["replay"]["attempts"][0]
    primary["tests"] = "selection.txt"
    _write(root / "draft.json", draft)
    code, audit = _run(root)
    assert code == 2 and audit["checks"]["replay"]["status"] == "INCOMPLETE"
    primary.update(xml="defective.xml", exit=1)
    _write(root / "draft.json", draft)
    code, audit = _run(root)
    assert code == 2 and audit["checks"]["replay"]["status"] == "BLOCKED"


def test_repeated_requirement_can_have_different_failing_tests(tmp_path: Path) -> None:
    root = _copy(tmp_path)
    draft = _json(root / "draft.json")
    runs = draft["checks"]["replay"]["attempts"]
    runs[0].update(xml="defective.xml", exit=1)
    other = copy.deepcopy(runs[0])
    other.update(id="second", patch="second.diff", xml="second.xml")
    (root / "second.xml").write_bytes((root / "base.xml").read_bytes())
    (root / "second.diff").write_text("alternative correction")
    runs.append(other)
    _write(root / "draft.json", draft)
    data = _json(root / "requirements.json")
    data["requirements"][0]["expected"][0]["test"] = "cart::discount"
    _write(root / "requirements.json", data)
    code, result = _run(root)
    assert code == 2
    assert result["checks"]["replay"]["repeated_failures"] == {}
    assert result["checks"]["scenarios"]["failed_on_every_candidate"] == ["price"]


@pytest.mark.parametrize(
    "fault",
    ["reference", "different_patch", "no_tests", "excluded", "shared", "escape", "switch_scope"],
)
def test_cross_checks(tmp_path: Path, fault: str) -> None:
    root = _copy(tmp_path)
    data = _json(root / "draft.json")
    checks = data["checks"]
    if fault == "different_patch":
        (root / "other.patch").write_text("another patch")
        checks["replay"]["attempts"][0]["patch"] = "other.patch"
    elif fault == "reference":
        checks["scenarios"]["reference"] = "reference.json"
        reference = _json(root / "observations.json")
        reference["rows"][2]["output"]["amount"] = 42
        _write(root / "reference.json", reference)
    elif fault == "no_tests":
        (root / "empty.py").write_text("import math")
        checks["assertions"] = ["empty.py"]
    elif fault == "excluded":
        checks["runtime"] = {"not_applicable": "Runs in a single process."}
    elif fault == "shared":
        plan = _json(root / "planned.json")
        plan["shared_tests"] = ["cart::absent"]
        _write(root / "planned.json", plan)
    elif fault == "escape":
        checks["assertions"] = ["../outside.py"]
        (tmp_path / "outside.py").write_text("def test_case(): assert True")
    elif fault == "switch_scope":
        checks["snapshot"]["snapshot"] = "base"
    _write(root / "draft.json", data)
    code, result = _run(root)
    assert code > 0 and result["reasons"], result


def test_release_matches_then_loses_audit_evidence(tmp_path: Path) -> None:
    from tests.test_release_checks import _complete, _reports

    root = _copy(tmp_path)
    assert _run(root)[0] == 0
    review = _complete(root)
    inputs = _reports(root)
    diff = run_cli(
        "experimental",
        "report",
        "junit",
        "--base",
        "base.xml",
        "--head",
        "head.xml",
        "--format",
        "json",
        cwd=root,
    )
    report = inputs["reports"] = json.loads(diff.stdout)
    tests = inputs["regression"]["tests"]
    for side, run in (("base", report["base"]), ("head", report["runs"][0])):
        tests["junit_sha256"][side] = run["files"][0]["sha256"]
        tests[side]["exit_code"] = 1 if side == "base" else 0
        tests[side]["outcomes"] = {
            "cart::rounding": "failed" if side == "base" else "passed",
            "cart::discount": "passed",
        }
    plan = inputs["decision"]
    plan["candidate"] = {"path": "head.xml", "sha256": tests["junit_sha256"]["head"]}
    item = plan["requirements"][0]
    item["tests"] = ["cart::discount"]
    (root / "alt.xml").write_bytes((root / "head.xml").read_bytes() + b"\n")
    for control, path in [("valid", "alt.xml"), ("defective", "defective.xml")]:
        item[control] = {
            "path": path,
            "sha256": hashlib.sha256((root / path).read_bytes()).hexdigest(),
        }
    for row in review["checks"]:
        if row["id"] in inputs:
            path = root / row["evidence"]
            _write(path, inputs[row["id"]])
            row["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    _write(root / "review.json", review)
    cmd = (
        "experimental",
        "report",
        "release",
        "--review",
        "review.json",
        "--revision",
        REV,
        "--format",
        "json",
        "--audit",
        "audit.json",
    )
    first = run_cli(*cmd, cwd=root)
    assert first.returncode == 0, first.stdout
    assert json.loads(first.stdout)["components"]["audit_alignment"] == "READY_FOR_REVIEW"
    both = (*cmd, "--integrity", "integrity.json")
    same = run_cli(*both, cwd=root)
    assert same.returncode == 0, same.stdout
    assert json.loads(same.stdout)["components"]["integrity_alignment"] == "READY_FOR_REVIEW"
    receipts = _json(root / "integrity.json")
    (root / "other-selection.txt").write_text("all test files")
    receipts["inputs"]["selection"] = {
        "path": "other-selection.txt",
        "sha256": hashlib.sha256((root / "other-selection.txt").read_bytes()).hexdigest(),
    }
    digest = hashlib.sha256(
        json.dumps(receipts["inputs"], sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    for row in receipts["runs"].values():
        row["inputs_sha256"] = digest
    _write(root / "integrity.json", receipts)
    different = run_cli(*both, cwd=root)
    assert (
        different.returncode == 2
        and json.loads(different.stdout)["components"]["integrity_alignment"] == "INCOMPLETE"
    )
    (root / "runtime.json").unlink()
    last = run_cli(*cmd, cwd=root)
    assert last.returncode == 2 and json.loads(last.stdout)["components"]["audit"] == "INCOMPLETE"
