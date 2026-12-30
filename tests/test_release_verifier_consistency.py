"""Contradictions within attached verifier and project reports cannot qualify a release."""

from pathlib import Path

import pytest

from sdetkit.change_verifier import compare_runs
from tests.test_release_checks import _reports, _summary


@pytest.mark.parametrize("side", ["base", "head"])
@pytest.mark.parametrize(
    "counts",
    [
        {"passed": 0, "failed": 1, "skipped": 0},
        {"passed": True, "failed": 0, "skipped": 0},
        {"passed": 1, "failed": 0},
        None,
    ],
)
def test_verifier_counts_must_match_actual_outcomes(
    tmp_path: Path, side: str, counts: object
) -> None:
    reports = _reports(tmp_path)
    reports["regression"]["tests"][side]["counts"] = counts
    code, result = _summary(tmp_path, reports)
    assert (code, result["components"]["regression"]) == (2, "INCOMPLETE")


@pytest.mark.parametrize(
    ("field", "expected"),
    [
        ("regressions", "BLOCKED"),
        ("new_failures", "BLOCKED"),
        ("fixed", "INCOMPLETE"),
        ("still_failing", "INCOMPLETE"),
        ("now_skipped", "INCOMPLETE"),
        ("missing", "INCOMPLETE"),
    ],
)
def test_verifier_comparison_cannot_disagree_with_green_cases(
    tmp_path: Path, field: str, expected: str
) -> None:
    reports = _reports(tmp_path)
    tests = reports["regression"]["tests"]
    tests["comparison"] = compare_runs(tests["base"], tests["head"])
    tests["comparison"][field] = ["cart::test"]
    code, result = _summary(tmp_path, reports)
    assert (code, result["components"]["regression"]) == (2, expected)


@pytest.mark.parametrize(
    ("finding", "expected", "exit_code"),
    [
        ("credential_added", "BLOCKED", 2),
        ("changed_code_not_supported", "REVIEW", 1),
    ],
)
def test_verifier_finding_remains_visible_despite_verified_label(
    tmp_path: Path, finding: str, expected: str, exit_code: int
) -> None:
    reports = _reports(tmp_path)
    reports["regression"]["findings"] = [
        {"code": finding, "message": "Synthetic control", "blocking": True, "items": ["demo.py"]}
    ]
    code, result = _summary(tmp_path, reports)
    assert (code, result["components"]["regression"]) == (exit_code, expected)


@pytest.mark.parametrize("failure", ["status", "decision", "credential", "comparison"])
def test_independent_verifier_failure_survives_incomplete_evidence(
    tmp_path: Path, failure: str
) -> None:
    reports = _reports(tmp_path)
    change = reports["regression"]
    if failure == "status":
        change["status"] = "FAILED"
        change.pop("verdict")
    elif failure == "decision":
        change["verdict"]["decision"] = "NO_SHIP"
        change.pop("status")
    elif failure == "credential":
        change["findings"] = [
            {"code": "credential_added", "message": "Synthetic control", "blocking": True}
        ]
        change.pop("tests")
    else:
        change["tests"]["comparison"] = {"new_failures": ["cart::test"]}
        change["tests"].pop("base")
    code, result = _summary(tmp_path, reports)
    assert (code, result["status"], result["components"]["regression"]) == (2, "BLOCKED", "BLOCKED")


@pytest.mark.parametrize("missing", ["profile", "not_applicable", "decision"])
def test_project_failure_survives_an_unrelated_missing_field(tmp_path: Path, missing: str) -> None:
    reports = _reports(tmp_path)
    project = reports["qualification"]
    if missing == "profile":
        project["decision"] = "NO_SHIP"
    else:
        project["lanes"][-1]["status"] = "failed"
    project.pop(missing)
    code, result = _summary(tmp_path, reports)
    assert (code, result["components"]["qualification"]) == (2, "BLOCKED")


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("installed", False),
        ("command", []),
        ("command", ["  "]),
        ("command", ["pytest", None]),
        ("stdout", ""),
        ("duration", -1),
    ],
)
def test_passed_lane_requires_an_installed_engine_and_tool_evidence(
    tmp_path: Path, key: str, value: object
) -> None:
    reports = _reports(tmp_path)
    lane = reports["qualification"]["lanes"][0]
    target = lane["engine"] if key == "installed" else lane["tool_runs"][0]
    target[key] = value
    code, result = _summary(tmp_path, reports)
    assert (code, result["components"]["qualification"]) == (2, "INCOMPLETE")


def test_report_with_matching_optional_metadata_and_nonblocking_note(tmp_path: Path) -> None:
    reports = _reports(tmp_path)
    change = reports["regression"]
    change["findings"] = [
        {"code": "tests_do_not_prove_the_change", "message": "Note", "blocking": False}
    ]
    tests = change["tests"]
    for side in ("base", "head"):
        tests[side]["counts"] = {"passed": 1, "failed": 0, "skipped": 0}
    tests["comparison"] = compare_runs(tests["base"], tests["head"])
    reports["qualification"]["lanes"][0]["tool_runs"][0]["interpreter"] = None
    code, result = _summary(tmp_path, reports)
    assert (code, result["status"]) == (0, "READY_FOR_REVIEW")


@pytest.mark.parametrize(
    ("change", "status"),
    [
        ({"not_started": 1}, "INCOMPLETE"),
        ({"unfinished": 1}, "INCOMPLETE"),
        ({"timed_out": 1}, "INCOMPLETE"),
        ({"not_built": 1}, "INCOMPLETE"),
        ({"ran": False}, "INCOMPLETE"),
        ({"score": None}, "INCOMPLETE"),
        ({"score": True}, "INCOMPLETE"),
        ({"score": 101}, "INCOMPLETE"),
        ({"killed": 79, "survived": 21, "score": 79}, "REVIEW"),
        ({"minimum": 66.7, "killed": 2, "survived": 1, "score": 66.7}, "REVIEW"),
        ({"killed": 0, "survived": 0, "score": 100}, "INCOMPLETE"),
        ({"killed": 0, "survived": 1, "score": 100}, "INCOMPLETE"),
        ({"killed": True}, "INCOMPLETE"),
        ({"killed": -1}, "INCOMPLETE"),
        ({"mutants": [{"outcome": "survived"}]}, "INCOMPLETE"),
        ({"minimum": 0, "not_started": 2}, "INCOMPLETE"),
        ({"killed": 4, "survived": 1, "score": 80}, "READY_FOR_REVIEW"),
    ],
)
def test_release_rechecks_the_verifier_mutation_threshold(
    tmp_path: Path, change: dict, status: str
) -> None:
    reports = _reports(tmp_path)
    reports["regression"]["mutation"] = {
        "minimum": 80,
        "ran": True,
        "score": 100,
        "killed": 1,
        "survived": 0,
        "not_started": 0,
        "unfinished": 0,
        "timed_out": 0,
        "not_built": 0,
        **change,
    }
    assert _summary(tmp_path, reports)[1]["components"]["regression"] == status
