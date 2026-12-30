"""The same assertions must accept an equivalent fix and detect the broken version."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from tests._cli_inprocess import run_cli

REV = "a" * 40


def _file(root: Path, name: str, text: str) -> dict:
    path = root / name
    path.write_bytes(text.encode())
    return {"path": name, "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}


def _xml(root: Path, name: str, tag: str = "") -> dict:
    return _file(
        root,
        name,
        f'<testsuite name="{name}"><testcase classname="cart" name="test">{tag}</testcase></testsuite>',
    )


def _plan(root: Path) -> dict:
    return {
        "schema_version": "sdetkit.quality_plan.v1",
        "revision": REV,
        "candidate": _xml(root, "candidate.xml"),
        "requirements": [
            {
                "id": "R1",
                "behavior": "Apply a discount exactly once.",
                "tests": ["cart::test"],
                "valid": _xml(root, "alternative.xml"),
                "defective": _xml(root, "incorrect.xml", "<failure/>"),
            }
        ],
        "findings": [],
    }


def _run(root: Path, plan: dict) -> tuple[int, dict]:
    (root / "plan.json").write_text(json.dumps(plan))
    args = ("experimental", "report", "quality", "--plan", "plan.json", "--revision", REV)
    result = run_cli(*args, "--format", "json", cwd=root)
    assert result.stdout, result.stderr
    report = json.loads(result.stdout)
    assert report["status"] in run_cli(*args, "--format", "md", cwd=root).stdout
    return result.returncode, report


def test_quality_control_pair_accepts_the_alternative_and_detects_the_defect(
    tmp_path: Path,
) -> None:
    code, result = _run(tmp_path, _plan(tmp_path))
    assert (code, result["status"]) == (0, "VERIFIED")
    assert result["requirements"][0]["detected_by"] == ["cart::test"]


@pytest.mark.parametrize(
    ("side", "tag", "issue", "code"),
    [
        ("candidate", "<failure/>", "candidate_failure", 2),
        ("valid", "<failure/>", "false_positive", 2),
        ("defective", "", "false_negative", 2),
        ("valid", "<skipped/>", "not_executed", 2),
        ("defective", "<error/>", "not_executed", 2),
        ("defective", "<skipped/>", "not_executed", 2),
        ("candidate", "<error/>", "not_executed", 2),
    ],
)
def test_quality_distinguishes_false_alarms_missed_defects_and_broken_runs(
    tmp_path: Path, side: str, tag: str, issue: str, code: int
) -> None:
    plan = _plan(tmp_path)
    target = plan if side == "candidate" else plan["requirements"][0]
    target[side] = _xml(tmp_path, side + ".xml", tag)
    rc, record = _run(tmp_path, plan)
    assert rc == code
    assert issue in record["requirements"][0]["issues"]
    if issue == "not_executed":
        assert record["status"] == "INCOMPLETE"


@pytest.mark.parametrize(
    "change",
    [
        "missing",
        "empty",
        "duplicate",
        "stale",
        "outside",
        "unknown_test",
        "duplicate_test",
        "changed",
        "no_rules",
        "same_file",
        "unrelated",
    ],
)
def test_quality_incomplete_evidence_never_passes(tmp_path: Path, change: str) -> None:
    plan = _plan(tmp_path)
    rule = plan["requirements"][0]
    if change == "missing":
        rule.pop("valid")
    elif change == "empty":
        rule["tests"] = []
    elif change == "duplicate":
        plan["requirements"].append(rule)
    elif change == "stale":
        plan["revision"] = "b" * 40
    elif change == "outside":
        plan["candidate"]["path"] = "../candidate.xml"
    elif change == "unknown_test":
        rule["tests"] = ["other"]
    elif change == "duplicate_test":
        rule["tests"] *= 2
    elif change == "changed":
        (tmp_path / "incorrect.xml").write_text("other")
    elif change == "no_rules":
        plan["requirements"] = []
    elif change == "same_file":
        rule["valid"] = plan["candidate"]
    elif change == "unrelated":
        rule["defective"] = _file(
            tmp_path,
            "different.xml",
            '<testsuite><testcase classname="cart" name="test"/><testcase name="x"><failure/></testcase></testsuite>',
        )
    code, result = _run(tmp_path, plan)
    assert code == 2 and result["reasons"]


def _vote(root: Path, reviewer: str, decision: str) -> dict:
    return {
        "reviewer": reviewer,
        "verdict": decision,
        "reason": "Compared the threshold with a control.",
        "evidence": _file(
            root, reviewer + ".txt", reviewer + " recorded a threshold reproduction."
        ),
    }


def test_ai_findings_need_independent_review_and_disagreements_stay_open(tmp_path: Path) -> None:
    plan = _plan(tmp_path)
    finding = {
        "id": "A1",
        "requirement": "R1",
        "source": "ai",
        "claim": "The discount applies twice.",
        "location": "cart.py:5",
        "reviews": [],
    }
    plan["findings"] = [finding]
    assert _run(tmp_path, plan)[1]["status"] == "REVIEW"
    finding["reviews"] = [_vote(tmp_path, "qa", "dismissed")]
    assert _run(tmp_path, plan)[0] == 1
    finding["reviews"].append(_vote(tmp_path, "dev", "confirmed"))
    assert _run(tmp_path, plan)[1]["status"] == "REVIEW"
    finding["resolution"] = _vote(tmp_path, "qa", "dismissed")
    assert _run(tmp_path, plan)[0] == 2
    finding["resolution"] = _vote(tmp_path, "lead", "confirmed")
    assert _run(tmp_path, plan)[1]["status"] == "BLOCKED"
    finding["resolution"] = _vote(tmp_path, "lead", "dismissed")
    assert _run(tmp_path, plan)[0] == 0
    (tmp_path / "lead.txt").write_text("changed")
    assert _run(tmp_path, plan)[0] == 2


def test_observed_failure_outweighs_a_skipped_control(tmp_path: Path) -> None:
    plan = _plan(tmp_path)
    plan["candidate"] = _xml(tmp_path, "failed.xml", "<failure/>")
    plan["requirements"][0]["defective"] = _xml(tmp_path, "skipped.xml", "<skipped/>")
    record = _run(tmp_path, plan)[1]
    assert record["status"] == "BLOCKED"
    assert {"candidate_failure", "not_executed"} == set(record["requirements"][0]["issues"])


@pytest.mark.parametrize("missing", ["valid", "defective"])
def test_candidate_failure_survives_a_missing_control(tmp_path: Path, missing: str) -> None:
    plan = _plan(tmp_path)
    plan["candidate"] = _xml(tmp_path, "failed.xml", "<failure/>")
    plan["requirements"][0][missing]["path"] = "absent.xml"
    code, result = _run(tmp_path, plan)
    assert (code, result["status"]) == (2, "BLOCKED")
    row = result["requirements"][0]
    assert row["candidate_failures"] == ["cart::test"]
    assert {"candidate_failure", "coverage_gap_or_invalid_control"} <= set(row["issues"])


def test_rejected_valid_control_survives_a_missing_defective_report(tmp_path: Path) -> None:
    plan = _plan(tmp_path)
    rule = plan["requirements"][0]
    rule["valid"] = _xml(tmp_path, "failed.xml", "<failure/>")
    rule.pop("defective")
    code, result = _run(tmp_path, plan)
    assert (code, result["status"]) == (2, "BLOCKED")
    assert result["requirements"][0]["rejected_valid"] == ["cart::test"]


def test_human_finding_cannot_be_outvoted_by_the_same_reviewer(tmp_path: Path) -> None:
    plan = _plan(tmp_path)
    vote = _vote(tmp_path, "qa", "dismissed")
    plan["findings"] = [
        {
            "id": "H1",
            "requirement": "R1",
            "source": "human",
            "claim": "Discount appears twice.",
            "location": "checkout.py:8",
            "reviews": [vote, vote],
        }
    ]
    assert _run(tmp_path, plan)[0] == 2
    plan["findings"][0]["reviews"] = [vote, _vote(tmp_path, "owner", "dismissed")]
    assert _run(tmp_path, plan)[0] == 0
    plan["findings"][0]["requirement"] = "unknown"
    assert _run(tmp_path, plan)[0] == 2


@pytest.mark.parametrize(
    "failure",
    [
        '<failure type="TimeoutError"/>',
        '<failure type="java.util.concurrent.TimeoutException"/>',
        '<failure type="org.junit.runners.model.TestTimedOutException"/>',
        '<failure message="Failed: Timeout (&gt;5.0s) from pytest-timeout."/>',
        '<failure type="builtins.ModuleNotFoundError"/>',
        '<failure type="ImportError"/>',
        '<failure type="Exception" message="TimeoutError: worker stalled"/>',
        '<failure type="failure" message="ModuleNotFoundError: missing dependency"/>',
        '<failure message="ModuleNotFoundError: No module named missing_dep"/>',
        "<failure>ImportError: missing dependency</failure>",
    ],
)
def test_infrastructure_failure_is_not_defect_detection(tmp_path: Path, failure: str) -> None:
    plan = _plan(tmp_path)
    rule = plan["requirements"][0]
    rule["defective"] = _xml(tmp_path, "broken.xml", failure)
    code, report = _run(tmp_path, plan)
    assert (code, report["status"]) == (2, "INCOMPLETE")
    assert not report["requirements"][0]["detected_by"]


def test_assertion_mentioning_an_exception_remains_an_assertion(tmp_path: Path) -> None:
    plan = _plan(tmp_path)
    rule = plan["requirements"][0]
    tag = '<failure message="AssertionError: missing TimeoutError"/>'
    rule["defective"] = _xml(tmp_path, "broken.xml", tag)
    assert _run(tmp_path, plan)[1]["requirements"][0]["detected_by"] == ["cart::test"]


def test_invalid_review_cannot_hide_a_rejected_valid_control(tmp_path: Path) -> None:
    plan = _plan(tmp_path)
    plan["requirements"][0]["valid"] = _xml(tmp_path, "rejected.xml", "<failure/>")
    vote = _vote(tmp_path, "qa", "dismissed")
    plan["findings"] = [
        {
            "id": "H1",
            "requirement": "R1",
            "source": "human",
            "claim": "Discount appears twice.",
            "location": "checkout.py:8",
            "reviews": [vote, vote],
        }
    ]
    code, result = _run(tmp_path, plan)
    assert (code, result["status"]) == (2, "BLOCKED")
    assert result["requirements"][0]["rejected_valid"] == ["cart::test"]
    assert result["findings"][0]["status"] == "INCOMPLETE"


@pytest.mark.parametrize("section", ["findings", "requirements"])
@pytest.mark.parametrize("invalid", [None, {}, {"id": "r1"}, {"id": "not an ID"}])
def test_bad_entry_cannot_erase_an_observed_failure(
    tmp_path: Path, section: str, invalid: object
) -> None:
    plan = _plan(tmp_path)
    plan["candidate"] = _xml(tmp_path, "failed.xml", "<failure/>")
    plan[section].append(invalid)
    code, result = _run(tmp_path, plan)
    assert (code, result["status"]) == (2, "BLOCKED")
    assert result["requirements"][0]["candidate_failures"] == ["cart::test"]
    assert any("identifier" in reason for reason in result["reasons"])


def test_invalid_identifier_never_passes_even_when_controls_are_green(tmp_path: Path) -> None:
    plan = _plan(tmp_path)
    plan["findings"] = [{}]
    code, result = _run(tmp_path, plan)
    assert (code, result["status"]) == (2, "INCOMPLETE")
    assert result["requirements"][0]["status"] == "VERIFIED"
    assert "findings[0]" in result["reasons"][0]
