"""A complete audit must fail on missing controls and incompatible observations."""

from __future__ import annotations

import copy
import hashlib
import json
import shutil
from pathlib import Path

import pytest

from tests._cli_inprocess import run_cli

REV = "a" * 40
CLI = ("experimental", "report", "audit")
EXAMPLE = Path(__file__).parents[1] / "examples/release-review/audit"


def _copy(tmp_path: Path) -> Path:
    root = tmp_path / "audit"
    shutil.copytree(EXAMPLE, root)
    return root


def _json(path: Path) -> dict:
    return json.loads(path.read_bytes())


def _write(path: Path, data: dict) -> None:
    path.write_text(json.dumps(data, sort_keys=True), encoding="utf-8")


def _run(root: Path, *, prepare: bool = True, rev: str = REV) -> tuple[int, dict]:
    if prepare:
        p = run_cli(*CLI, "--manifest", "draft.json", "--revision", REV, "--record", cwd=root)
        assert p.returncode == 0, (p.stderr, p.stdout)
        _write(root / "audit.json", json.loads(p.stdout))
    r = run_cli(*CLI, "--manifest", "audit.json", "--revision", rev, "--format", "json", cwd=root)
    assert r.stdout, r.stderr
    return r.returncode, json.loads(r.stdout)


def test_complete_example_exercises_all_engines(tmp_path: Path) -> None:
    root = _copy(tmp_path)
    rc, data = _run(root)
    assert rc == 0 and data["status"] == "VERIFIED", data
    assert set(data["checks"]) == {
        "assertions",
        "branches",
        "snapshot",
        "replay",
        "scenarios",
        "history",
        "runtime",
        "mutations",
    }
    assert data["release_authorized"] is False
    assert data["checks"]["replay"]["independent_changes"] == 1
    assert data["checks"]["scenarios"]["checked"] >= 4
    assert data["checks"]["mutations"]["caught"] == 1
    for fmt in ["text", "md"]:
        output = run_cli(
            *CLI, "--manifest", "audit.json", "--revision", REV, "--format", fmt, cwd=root
        )
        assert "VERIFIED" in output.stdout


@pytest.mark.parametrize(
    "bad",
    [
        "wrong_revision",
        "changed_xml",
        "modified_source",
        "removed_check",
        "missing_report",
        "duplicate_key",
        "unknown",
        "empty",
        "path",
        "stale_inputs",
    ],
)
def test_bad_evidence_fails_closed(tmp_path: Path, bad: str) -> None:
    root = _copy(tmp_path)
    assert _run(root)[0] == 0
    file = root / "audit.json"
    data = _json(file)
    if bad == "changed_xml":
        (root / "head.xml").write_text("<testsuite/>")
    if bad == "modified_source":
        (root / "copy/tests/test_cart.py").write_text("pass")
    if bad == "removed_check":
        del data["checks"]["history"]
    if bad == "missing_report":
        (root / "head.xml").unlink()
    if bad == "unknown":
        data["checks"]["extra"] = True
    if bad == "empty":
        data["checks"] = {}
    if bad == "path":
        data["checks"]["assertions"] = ["../file.py"]
    if bad == "stale_inputs":
        data["checks"]["replay"]["attempts"][0]["exit"] = 2
    _write(file, data)
    if bad == "duplicate_key":
        file.write_text('{"checks":{},"checks":{}}')
    rc, result = _run(root, prepare=False, rev="b" * 40 if bad == "wrong_revision" else REV)
    assert rc == 2 and result["status"] in {"INCOMPLETE", "BLOCKED"} and result["reasons"]


@pytest.mark.parametrize(
    "issue",
    [
        "changed_runner",
        "changed_tests",
        "missing_case",
        "added_case",
        "repeat_patch",
        "same_label",
        "all_skipped",
        "bad_exit",
        "unexplained_error",
        "repair_only",
    ],
)
def test_replay_controls(tmp_path: Path, issue: str) -> None:
    root = _copy(tmp_path)
    data = _json(root / "draft.json")
    runs = data["checks"]["replay"]["attempts"]
    head = runs[0]
    retry = copy.deepcopy(head)
    retry.update(id="retry", role="retry", xml="retry.xml")
    content = (root / "head.xml").read_text()
    if issue == "changed_runner":
        retry["environment"] = "other.txt"
    if issue == "changed_tests":
        retry["tests"] = "other.txt"
    if issue == "missing_case":
        content = '<testsuite><testcase classname="cart" name="discount"/></testsuite>'
    if issue == "added_case":
        content = content.replace("</testsuite>", '<testcase name="extra"/></testsuite>')
    if issue == "repeat_patch":
        retry["role"] = "candidate"
    if issue == "same_label":
        retry["id"] = head["id"]
    if issue == "bad_exit":
        retry["exit"] = 1
    if issue == "all_skipped":
        content = '<testsuite><testcase classname="cart" name="discount"><skipped/></testcase></testsuite>'
    if issue == "unexplained_error":
        content = '<testsuite><testcase name="x"><error/></testcase></testsuite>'
    (root / "other.txt").write_text("different inputs")
    (root / "retry.xml").write_text(content)
    runs.append(retry)
    if issue == "repair_only":
        head["role"] = retry["role"] = "repair"
    _write(root / "draft.json", data)
    rc, result = _run(root)
    assert rc != 0 and result["checks"]["replay"]["status"] != "VERIFIED"


def test_repairs_do_not_erase_regressions(tmp_path: Path) -> None:
    root = _copy(tmp_path)
    draft = _json(root / "draft.json")
    runs = draft["checks"]["replay"]["attempts"]
    repair = copy.deepcopy(runs[0])
    repair.update(id="manual", role="repair")
    runs[0].update(xml="defective.xml", exit=1)
    runs.append(repair)
    _write(root / "draft.json", draft)
    code, report = _run(root)
    replay = report["checks"]["replay"]
    assert code == 2 and replay["status"] == "BLOCKED"
    assert replay["independent_changes"] == 1 and replay["repairs"] == ["manual"]


@pytest.mark.parametrize(
    ("issue", "section"),
    [
        ("missing_cell", "scenarios"),
        ("bad_type", "scenarios"),
        ("wrong_scale", "scenarios"),
        ("extra_case", "scenarios"),
        ("lost_finding", "history"),
        ("reopened", "history"),
        ("no_proof", "history"),
        ("survivor", "mutations"),
        ("wrong_kill", "mutations"),
        ("leak", "runtime"),
        ("arg_limit", "runtime"),
        ("no_overlap", "runtime"),
        ("locked", "runtime"),
        ("duplicate_owner", "runtime"),
        ("too_slow", "runtime"),
    ],
)
def test_observed_defects_and_incomplete_evidence_cannot_clear(
    tmp_path: Path, issue: str, section: str
) -> None:
    root = _copy(tmp_path)
    path = (
        root
        / {
            "scenarios": "observations.json",
            "history": "current.json",
            "mutations": "mutants.json",
            "runtime": "runtime.json",
        }[section]
    )
    data = _json(path)
    if issue == "missing_cell":
        data["rows"].pop()
    elif issue == "extra_case":
        data["rows"].append(data["rows"][0])
    elif issue == "bad_type":
        data["rows"][0]["output"]["active"] = 1
    elif issue == "wrong_scale":
        data["rows"][0]["output"]["amount"] = 9000
    elif issue == "lost_finding":
        data["findings"] = []
    elif issue == "reopened":
        data["findings"][0]["status"] = "open"
    elif issue == "no_proof":
        data["findings"][0].pop("evidence")
    elif issue == "survivor":
        data["runs"][0].update(xml="head.xml", exit=0)
    elif issue == "wrong_kill":
        data["runs"][0].update(xml="base.xml", exit=1)
    elif issue == "leak":
        data["workers"][0]["remaining"] = 1
    elif issue == "arg_limit":
        data["workers"][0]["argument_bytes"] = 9000000
    elif issue == "no_overlap":
        data["workers"][1]["start"] = 1000
        data["workers"][1]["finish"] = 1001
    elif issue == "locked":
        data["workers"][0]["state_after"] = {"locked": True}
    elif issue == "duplicate_owner":
        data["workers"][0]["workspace"] = data["workers"][1]["workspace"]
    elif issue == "too_slow":
        data["workers"][0]["peak_bytes"] = 9999999999
    _write(path, data)
    code, report = _run(root)
    assert code > 0 and report["checks"][section]["status"] != "VERIFIED", (issue, report)


def test_recording_does_not_rewrite_an_existing_lock(tmp_path: Path) -> None:
    root = _copy(tmp_path)
    _run(root)
    file = root / "audit.json"
    original = file.read_bytes()
    result = run_cli(*CLI, "--manifest", "audit.json", "--revision", REV, "--record", cwd=root)
    assert result.returncode == 2 and file.read_bytes() == original


def test_incomplete_audit_cannot_hide_a_known_failure(tmp_path: Path) -> None:
    root = _copy(tmp_path)
    _run(root)
    (root / "head.xml").unlink()
    (root / "copy/tests/test_cart.py").write_text("pass")
    code, record = _run(root, prepare=False)
    assert code == 2 and record["status"] == "BLOCKED"
    assert record["checks"]["snapshot"]["status"] == "BLOCKED"
    assert record["checks"]["replay"]["status"] == "INCOMPLETE"


def test_audit_release_integration(tmp_path: Path) -> None:
    root = _copy(tmp_path)
    _run(root)
    from tests.test_release_checks import _complete, _reports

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
    )
    assert run_cli(*cmd, cwd=root).returncode == 0
    outcome = run_cli(*cmd, "--audit", "audit.json", cwd=root)
    assert (
        outcome.returncode == 2
        and json.loads(outcome.stdout)["components"]["audit_alignment"] == "INCOMPLETE"
    )
