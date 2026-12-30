"""The runner must preserve a passing, failing and interrupted control."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from tests._cli_inprocess import run_cli
from tests.test_engineering_audit import REV, _copy, _json, _write

CMD = ("experimental", "report", "integrity", "--plan", "integrity.json", "--revision", REV)


def _check(root: Path, plan: dict) -> tuple[int, dict]:
    _write(root / "integrity.json", plan)
    result = run_cli(*CMD, "--format", "json", cwd=root)
    assert result.stdout, result.stderr
    return result.returncode, json.loads(result.stdout)


def test_intact_control_set(tmp_path: Path) -> None:
    root = _copy(tmp_path)
    code, result = _check(root, _json(root / "integrity.json"))
    assert code == 0 and result["status"] == "VERIFIED", result
    assert result["release_authorized"] is False
    assert (
        result["candidate_sha256"] == hashlib.sha256((root / "head.xml").read_bytes()).hexdigest()
    )
    for fmt in ("md", "text"):
        rendered = run_cli(*CMD, "--format", fmt, cwd=root)
        assert "VERIFIED" in rendered.stdout and "interrupted" in rendered.stdout


@pytest.mark.parametrize(
    "problem",
    [
        "wrapper",
        "green_job",
        "stale",
        "deleted",
        "timed_out",
        "skip",
        "unrelated",
        "runner_error",
        "different_id",
        "same_run",
        "same_xml",
        "old_commit",
        "runner_changed",
        "wrong_config",
        "empty_inputs",
        "interrupted_green",
        "interrupted_report",
        "bad_exit",
        "missing",
        "unknown",
        "duplicate",
        "changed_digest",
        "incomplete_selection",
        "no_negative",
        "case_sensitive",
    ],
)
def test_inconsistent_control_never_clears(tmp_path: Path, problem: str) -> None:
    root = _copy(tmp_path)
    plan = _json(root / "integrity.json")
    runs = plan["runs"]
    bad = runs["negative"]
    if problem == "wrapper":
        bad["wrapper_exit"] = 0
    if problem == "green_job":
        bad["job"] = "passed"
    if problem == "stale":
        (root / "defective.xml").write_bytes((root / "head.xml").read_bytes())
    if problem == "deleted":
        (root / "head.xml").unlink()
    if problem == "timed_out":
        runs["candidate"]["timed_out"] = True
    if problem in {"skip", "unrelated", "runner_error", "different_id"}:
        path = root / "defective.xml"
        data = path.read_text()
        if problem == "skip":
            data = data.replace('<failure message="price differs"/>', "<skipped/>")
        if problem == "unrelated":
            data = (root / "base.xml").read_text()
        if problem == "runner_error":
            data = data.replace('<failure message="price differs"/>', "<error/>")
        if problem == "different_id":
            data = data.replace("discount", "another")
        path.write_text(data)
        bad["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    if problem == "same_run":
        bad["id"] = runs["positive"]["id"]
    if problem == "same_xml":
        runs["positive"].update(xml="head.xml", sha256=runs["candidate"]["sha256"])
    if problem == "old_commit":
        bad["revision"] = "b" * 40
    if problem == "runner_changed":
        (root / "runner-info.txt").write_text("another environment")
    if problem == "wrong_config":
        bad["inputs_sha256"] = "f" * 64
    if problem == "empty_inputs":
        plan["inputs"] = {}
    if problem == "interrupted_green":
        runs["interrupted"]["job"] = "passed"
    if problem == "interrupted_report":
        runs["interrupted"].update(xml="head.xml", sha256=runs["candidate"]["sha256"])
    if problem == "bad_exit":
        bad["exit"] = True
    if problem == "missing":
        del runs["interrupted"]
    if problem == "unknown":
        runs["candidate"]["unexpected"] = 1
    if problem == "duplicate":
        plan["control_tests"].append(plan["control_tests"][0])
    if problem == "changed_digest":
        bad["sha256"] = "0" * 64
    if problem == "incomplete_selection":
        plan["candidate_tests"].append("cart::missing")
    if problem == "no_negative":
        plan["expected_failures"] = []
    if problem == "case_sensitive":
        plan["expected_failures"] = ["cart::Discount"]
    code, result = _check(root, plan)
    assert code == 2 and result["status"] in {"INCOMPLETE", "BLOCKED"} and result["reasons"], result


def test_green_wrapper_outranks_unavailable_artifact(tmp_path: Path) -> None:
    root = _copy(tmp_path)
    data = _json(root / "integrity.json")
    data["runs"]["negative"]["wrapper_exit"] = 0
    (root / "head.xml").unlink()
    code, result = _check(root, data)
    assert code == 2 and result["status"] == "BLOCKED"
    assert result["checks"]["candidate"]["status"] == "INCOMPLETE"
    assert result["checks"]["negative"]["status"] == "BLOCKED"


def test_release_rejects_other_candidate(tmp_path: Path) -> None:
    from tests.test_release_checks import _complete, _reports

    root = _copy(tmp_path)
    review = _complete(root)
    inputs = _reports(root)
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
        "--integrity",
        "integrity.json",
    )
    result = run_cli(*cmd, cwd=root)
    assert (
        result.returncode == 2
        and json.loads(result.stdout)["components"]["integrity_alignment"] == "INCOMPLETE"
    )
    plan = _json(root / "integrity.json")
    plan["candidate_tests"] = ["cart::test"]
    plan["runs"]["candidate"].update(
        xml="test.xml", sha256=hashlib.sha256((root / "test.xml").read_bytes()).hexdigest()
    )
    _write(root / "integrity.json", plan)
    aligned = run_cli(*cmd, cwd=root)
    assert aligned.returncode == 0, aligned.stdout
    plan["runs"]["negative"]["job"] = "passed"
    _write(root / "integrity.json", plan)
    final = run_cli(*cmd, cwd=root)
    assert final.returncode == 2 and json.loads(final.stdout)["status"] == "BLOCKED"


def test_renamed_positive_report_does_not_prove_a_candidate_run(tmp_path: Path) -> None:
    root = _copy(tmp_path)
    plan = _json(root / "integrity.json")
    runs = plan["runs"]
    positive = root / runs["positive"]["xml"]
    (root / runs["candidate"]["xml"]).write_bytes(positive.read_bytes())
    runs["candidate"]["sha256"] = runs["positive"]["sha256"]
    code, result = _check(root, plan)
    assert code == 2 and result["status"] == "INCOMPLETE"
    assert "independently identifiable XML" in str(result["checks"]["candidate"]["reasons"])
    assert not result["release_authorized"]


@pytest.mark.parametrize("blank", [True, False])
def test_failed_wrapper_remains_visible_with_invalid_id(tmp_path: Path, blank: bool) -> None:
    root = _copy(tmp_path)
    plan = _json(root / "integrity.json")
    job = "" if blank else plan["runs"]["negative"]["id"]
    plan["runs"]["candidate"].update(id=job, wrapper_exit=1)
    code, result = _check(root, plan)
    assert code == 2 and result["status"] == "BLOCKED"
    assert "wrapper exit" in str(result["reasons"])
    assert "distinct job" in str(result["reasons"])


def test_repeated_job_id_cannot_hide_a_completed_cancelled_control(tmp_path: Path) -> None:
    root = _copy(tmp_path)
    plan = _json(root / "integrity.json")
    runs = plan["runs"]
    runs["interrupted"].update(
        id=runs["negative"]["id"].upper(),
        xml=runs["candidate"]["xml"],
        sha256=runs["candidate"]["sha256"],
    )
    code, result = _check(root, plan)
    assert code == 2 and result["status"] == "BLOCKED"
    reasons = str(result["checks"]["interrupted"]["reasons"])
    assert "distinct job" in reasons and "cancelled control" in reasons
