"""The `flakiness` lane: `sdetkit flake-hunter` as a lane (PRODUCT_PLAN.md 2.2, 3.8).

flake-hunter runs the pytest suite five times: as collected, reversed, then shuffled. A test
that fails in some runs is a major finding at its `def` line, and the lane reads `review`; a
suite that fails in every run is a blocker; a suite it cannot run is `not_run`, never a pass.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from sdetkit import lanes as lane
from sdetkit.front_door import flakiness
from tests.planted_matrix import _ORDER_DEPENDENT, build


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("SDETKIT_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setattr(lane, "LANES", {flakiness.LANE_ID: flakiness.LANE})
    return build(tmp_path / "project", None)


def _record(root: Path) -> dict[str, Any]:
    result = lane.run_lanes(root)
    assert result.records, result.not_applicable
    return dict(result.records[0])


def test_an_order_dependent_test_reads_review_at_its_def_line(project: Path) -> None:
    (project / "tests" / "test_state.py").write_text(_ORDER_DEPENDENT, encoding="utf-8")

    record = _record(project)

    assert record["status"] == "review"
    [finding] = record["findings"]
    assert finding["rule_id"] == "flakiness.flaky_test"
    assert finding["severity"] == "major"
    assert finding["location"] == {"file": "tests/test_state.py", "line": 8}
    assert finding["message"].startswith("tests/test_state.py::test_uses_setup failed in ")
    assert "run 2 (reversed)" in finding["evidence"]
    assert "fixture" in finding["fix"]


def test_a_suite_that_passes_in_every_order_passes(project: Path) -> None:
    record = _record(project)

    assert (record["status"], record["findings"]) == ("passed", [])
    report = json.loads(
        (Path(record["evidence_dir"]) / "flake-hunter.json").read_text(encoding="utf-8")
    )
    assert [run["order"] for run in report["runs"]][:2] == [None, "reversed"]


def test_a_suite_that_always_fails_is_a_blocker(project: Path) -> None:
    (project / "tests" / "test_add.py").write_text(
        "def test_add() -> None:\n    assert 1 == 2\n", encoding="utf-8"
    )

    record = _record(project)

    assert record["status"] == "failed"
    assert [f["rule_id"] for f in record["findings"]] == ["flakiness.always_fails"]


def test_a_suite_flake_hunter_cannot_run_is_not_tested(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SDETKIT_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setattr(lane, "LANES", {flakiness.LANE_ID: flakiness.LANE})
    root = tmp_path / "web"
    root.mkdir()
    (root / "package.json").write_text(
        json.dumps({"name": "web", "scripts": {"test": "vitest run"}}), encoding="utf-8"
    )
    (root / "index.test.js").write_text("test('x', () => {});\n", encoding="utf-8")

    record = _record(root)

    assert record["status"] == "not_run"
    assert "flake-hunter runs pytest suites" in record["not_run_reason"]


def test_a_project_without_tests_does_not_apply(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(lane, "LANES", {flakiness.LANE_ID: flakiness.LANE})
    root = tmp_path / "docs"
    root.mkdir()
    (root / "README.md").write_text("# docs\n", encoding="utf-8")

    assert lane.run_lanes(root).not_applicable == ["flakiness"]
