"""The Go, Rust and Java planted-defect matrices (PRODUCT_PLAN.md 3.8), run.

For each language: each covered defect is caught by its lane with its rule; the clean project
passes every lane that reads the language, and only the lanes listed as not reading it yet
report "not tested"; the catch rate does not go down; every gap is named. A case whose lane
runs the build needs the language's tools (GitHub's Ubuntu runners have go, cargo, java and
mvn) and is skipped where they are missing; the Java build cases download JUnit, so they are
network tests (CI's Java step runs them).
"""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

import pytest

import sdetkit.front_door  # noqa: F401  (registers the built-in lanes)
from sdetkit import lanes as lane
from tests.planted_matrix import DEFECTS as PYTHON
from tests.planted_matrix import (
    WHOLE_ATTACK_DEFECT,
    Defect,
    attack_release,
    build,
    whole_attack_problems,
)
from tests.planted_matrix_langs import MATRICES, Matrix
from tests.planted_proof import assert_online_detection


def _marks(matrix: Matrix, lane_ids: set[str]) -> list[Any]:
    tools = sorted({tool for lane_id in lane_ids for tool in matrix.tools.get(lane_id, ())})
    marks: list[Any] = []
    if tools:
        missing = [tool for tool in tools if shutil.which(tool) is None]
        marks.append(pytest.mark.skipif(bool(missing), reason=f"needs {', '.join(tools)}"))
    if lane_ids & matrix.network:
        marks.append(pytest.mark.network)
    return marks


_CASES = [
    pytest.param(matrix, defect, id=f"{matrix.language}-{defect.id}",
                 marks=_marks(matrix, {defect.lane}) + [pytest.mark.network] * defect.network)
    for matrix in MATRICES
    for defect in matrix.covered
]  # fmt: skip
_CLEAN = [
    pytest.param(matrix, id=matrix.language, marks=_marks(matrix, set(matrix.tools)))
    for matrix in MATRICES
]


@pytest.fixture(autouse=True)
def own_cache(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("SDETKIT_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.delenv("SDETKIT_ONLINE", raising=False)


@pytest.mark.parametrize(("matrix", "defect"), _CASES)
def test_each_planted_defect_is_caught_by_its_lane(
    matrix: Matrix, defect: Defect, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = build(tmp_path / defect.id, defect, base=matrix.base)
    monkeypatch.setattr(lane, "LANES", {defect.lane: lane.LANES[defect.lane]})
    if defect.network:
        monkeypatch.setenv("SDETKIT_ONLINE", "1")

    [record] = lane.run_lanes(root).records

    rules = [finding["rule_id"] for finding in record["findings"]]
    assert record["status"] in defect.caught_as, (
        record["status"],
        rules,
        record.get("not_run_reason"),
    )
    assert any(rule.startswith(defect.rule_prefix) for rule in rules), rules
    if defect.network:
        assert_online_detection(matrix.language, defect, record)


@pytest.mark.parametrize("matrix", _CLEAN)
def test_the_clean_project_passes_every_lane_that_reads_the_language(
    matrix: Matrix, tmp_path: Path
) -> None:
    root = build(tmp_path / "clean", None, base=matrix.base)

    records = lane.run_lanes(root).records

    statuses = {record["lane"]: record["status"] for record in records}
    problems = {
        record["lane"]: [f["rule_id"] for f in record["findings"]] or record.get("not_run_reason")
        for record in records
        if record["status"] not in ("passed", "not_run")
    }
    assert problems == {}, statuses
    not_run = {
        record["lane"]: record.get("not_run_reason")
        for record in records
        if record["status"] == "not_run"
    }
    assert set(not_run) <= matrix.not_run_yet, not_run


def _not_tested(report: dict[str, Any]) -> dict[str, Any]:
    return {
        record["lane"]: record.get("not_run_reason")
        for record in report["lanes"]
        if record["status"] == "not_run"
    }


@pytest.mark.parametrize("matrix", _CLEAN)
def test_the_whole_front_door_never_refuses_the_clean_project_for_a_release(
    matrix: Matrix, tmp_path: Path
) -> None:
    root = build(tmp_path / "clean", None, base=matrix.base)

    # The Maven trial already needs the network. Its pinned JUnit dependency also needs
    # an actual OSV result before we can assert that the release checks passed.
    rc, report = attack_release(
        root, tmp_path / "attack.json", online_advisories=matrix.language == "java"
    )

    assert whole_attack_problems(report) == {}
    not_tested = _not_tested(report)
    assert set(not_tested) <= matrix.not_run_yet, not_tested
    # SHIP when every lane ran; a lane that cannot read the language is NOT_RUN, never a pass.
    expected = (2, "NOT_RUN") if not_tested else (0, "SHIP")
    assert (rc, report["decision"]) == expected, (not_tested, report["reasons"])
    assert report["profile"] == "release"


@pytest.mark.parametrize("matrix", _CLEAN)
def test_the_whole_front_door_refuses_a_planted_project_for_a_release(
    matrix: Matrix, tmp_path: Path
) -> None:
    [defect] = [d for d in matrix.covered if d.id == WHOLE_ATTACK_DEFECT]
    root = build(tmp_path / defect.id, defect, base=matrix.base)

    rc, report = attack_release(root, tmp_path / "attack.json")

    assert (rc, report["decision"]) == (2, "NO_SHIP"), report["reasons"]
    problems = whole_attack_problems(report)
    assert defect.lane in problems, problems
    assert any(rule.startswith(defect.rule_prefix) for rule in problems[defect.lane]), problems


@pytest.mark.parametrize("matrix", MATRICES, ids=[m.language for m in MATRICES])
def test_the_catch_rate_does_not_go_down_and_every_gap_is_named(matrix: Matrix) -> None:
    assert len(matrix.covered) >= matrix.caught_at_least
    assert {defect.lane for defect in matrix.covered} <= set(lane.LANES)
    for defect in matrix.defects:
        assert defect.covered or defect.why_not, defect.id
        assert defect.covered == (defect.plant is not None), defect.id
    # Each matrix plants every problem the Python one does.
    assert {d.id for d in PYTHON} <= {d.id for d in matrix.defects}


def test_offline_java_release_does_not_credit_unchecked_junit(tmp_path: Path, monkeypatch):
    from sdetkit.front_door.attack import build_report
    from tests.planted_matrix_langs import JAVA

    monkeypatch.delenv("SDETKIT_ONLINE", raising=False)
    root = build(tmp_path / "clean", None, base=JAVA.base)
    report = build_report(root, profile="release", only=["dependencies", "code_security"])
    assert report["decision"] == "NOT_RUN"
    assert any(
        "org.junit.jupiter:junit-jupiter@5.10.2" in row["reason"] for row in report["not_tested"]
    )
