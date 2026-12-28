"""The JavaScript planted-defect matrix (PRODUCT_PLAN.md 3.8), run.

Each covered defect, planted in the clean npm project, is caught by its lane with its rule; the
clean project passes every lane that reads JavaScript, and only the lanes that do not read it
yet report it as not tested. It needs `node` and `npm`, which GitHub's Ubuntu runners have.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

import sdetkit.front_door  # noqa: F401  (registers the built-in lanes)
from sdetkit import lanes as lane
from sdetkit.front_door.shuffled import node_cannot_shuffle
from tests.planted_matrix import build
from tests.planted_matrix_js import DEFECTS, NOT_RUN_ON_OLD_NODE, NOT_RUN_YET, base

# The lanes that run the project's tests, or pack and install it, need node and npm (GitHub's
# Ubuntu runners have them);
# the others read files and run anywhere.
_RUNS_TESTS = {"project_checks", "test_integrity", "test_strength", "install"}
needs_node = pytest.mark.skipif(
    shutil.which("node") is None or shutil.which("npm") is None,
    reason="needs node and npm (GitHub's Ubuntu runners have them)",
)

# The flakiness lane shuffles node --test with --test-random-seed, from Node 26.1 (CI sets it up).
needs_node_shuffle = pytest.mark.skipif(
    shutil.which("node") is None or bool(node_cannot_shuffle()),
    reason="needs Node 26.1 or later, which shuffles node --test (CI's Full CI lane sets it up)",
)

COVERED = [defect for defect in DEFECTS if defect.covered]
_CASES = [
    pytest.param(
        defect,
        id=defect.id,
        marks=[needs_node] * (defect.lane in _RUNS_TESTS)
        + [needs_node_shuffle] * (defect.lane == "flakiness")
        + [pytest.mark.network] * defect.network,
    )
    for defect in COVERED
]
# The number of planted problems the front door catches in a JavaScript project: it may only grow.
CAUGHT_AT_LEAST = 17


@pytest.fixture(autouse=True)
def own_cache(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("SDETKIT_CACHE_DIR", str(tmp_path / "cache"))


@pytest.mark.parametrize("defect", _CASES)
def test_each_planted_defect_is_caught_by_its_lane(
    defect, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = build(tmp_path / defect.id, defect, base=base)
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


@needs_node
def test_the_clean_project_passes_every_lane_that_reads_javascript(tmp_path: Path) -> None:
    root = build(tmp_path / "clean", None, base=base)

    records = lane.run_lanes(root).records

    statuses = {record["lane"]: record["status"] for record in records}
    problems = {
        record["lane"]: [f["rule_id"] for f in record["findings"]] or record.get("not_run_reason")
        for record in records
        if record["status"] not in ("passed", "not_run")
    }
    assert problems == {}, statuses
    not_run = {record["lane"] for record in records if record["status"] == "not_run"}
    allowed = NOT_RUN_YET | (NOT_RUN_ON_OLD_NODE if node_cannot_shuffle() else set())
    assert not_run <= allowed, {
        record["lane"]: record.get("not_run_reason")
        for record in records
        if record["lane"] in not_run
    }


def test_the_catch_rate_does_not_go_down_and_every_gap_is_named() -> None:
    assert len(COVERED) >= CAUGHT_AT_LEAST
    assert {defect.lane for defect in COVERED} <= set(lane.LANES)
    for defect in DEFECTS:
        assert defect.covered or defect.why_not, defect.id
        assert defect.covered == (defect.plant is not None), defect.id


def test_the_javascript_matrix_mirrors_the_python_one() -> None:
    from tests.planted_matrix import DEFECTS as PYTHON

    assert {d.id for d in PYTHON} <= {d.id for d in DEFECTS}
