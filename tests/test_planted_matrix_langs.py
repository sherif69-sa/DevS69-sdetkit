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
from tests.planted_matrix import Defect, build
from tests.planted_matrix_langs import MATRICES, Matrix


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


@pytest.mark.parametrize("matrix", MATRICES, ids=[m.language for m in MATRICES])
def test_the_catch_rate_does_not_go_down_and_every_gap_is_named(matrix: Matrix) -> None:
    assert len(matrix.covered) >= matrix.caught_at_least
    assert {defect.lane for defect in matrix.covered} <= set(lane.LANES)
    for defect in matrix.defects:
        assert defect.covered or defect.why_not, defect.id
        assert defect.covered == (defect.plant is not None), defect.id
    # Each matrix plants every problem the Python one does.
    assert {d.id for d in PYTHON} <= {d.id for d in matrix.defects}
