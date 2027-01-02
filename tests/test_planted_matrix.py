"""The planted-defect matrix (PRODUCT_PLAN.md 3.8): every planted defect is caught by its lane,
and the clean project passes every lane: no false SHIP, no false NO_SHIP.

The catalogue is `tests/planted_matrix.py`. The result reads "caught X of Y planted problems";
`COVERED` pins X, so a catch rate that goes down fails here.
"""

from __future__ import annotations

from pathlib import Path

import pytest

import sdetkit.front_door  # noqa: F401  (registers the built-in lanes)
from sdetkit import lanes as lane
from sdetkit.verdict import NO_SHIP, SHIP, build_verdict
from tests.planted_matrix import (
    DEFECTS,
    WHOLE_ATTACK_DEFECT,
    _base,
    attack_release,
    build,
    whole_attack_problems,
)

COVERED = [defect for defect in DEFECTS if defect.covered]
# The number of planted problems the front door catches today: it may only grow.
CAUGHT_AT_LEAST = 20


@pytest.fixture(autouse=True)
def own_cache(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("SDETKIT_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.delenv("SDETKIT_ONLINE", raising=False)
    # The planted projects run their tests the way a person would.
    monkeypatch.delenv("PYTEST_ADDOPTS", raising=False)


@pytest.mark.parametrize("defect", COVERED, ids=[d.id for d in COVERED])
def test_each_planted_defect_is_caught_by_its_lane(
    defect, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = build(tmp_path / defect.id, defect)
    monkeypatch.setattr(lane, "LANES", {defect.lane: lane.LANES[defect.lane]})

    [record] = lane.run_lanes(root).records

    rules = [finding["rule_id"] for finding in record["findings"]]
    assert record["status"] in defect.caught_as, (record["status"], rules)
    assert any(rule.startswith(defect.rule_prefix) for rule in rules), rules


def test_the_clean_project_passes_every_lane(tmp_path: Path) -> None:
    root = build(tmp_path / "clean", None)

    result = lane.run_lanes(root)
    verdict = lane.extend_verdict(
        build_verdict(source="planted", decision=SHIP, reasons=[], next_action=""),
        result.records,
    )

    statuses = {record["lane"]: record["status"] for record in result.records}
    assert verdict["decision"] == SHIP, (statuses, verdict["reasons"])


def test_the_whole_front_door_ships_the_clean_project_for_a_release(tmp_path: Path) -> None:
    def no_external_pins(path: Path) -> None:
        _base(path)
        (path / "requirements.txt").write_text("# No dependencies.\n", encoding="utf-8")

    root = build(tmp_path / "clean", None, base=no_external_pins)

    rc, report = attack_release(root, tmp_path / "attack.json")

    assert whole_attack_problems(report) == {}
    assert report["not_tested"] == []
    assert (rc, report["decision"], report["profile"]) == (0, SHIP, "release"), report["reasons"]


def test_the_whole_front_door_refuses_a_planted_project_for_a_release(tmp_path: Path) -> None:
    [defect] = [d for d in DEFECTS if d.id == WHOLE_ATTACK_DEFECT]
    root = build(tmp_path / defect.id, defect)

    rc, report = attack_release(root, tmp_path / "attack.json")

    assert (rc, report["decision"]) == (2, NO_SHIP), report["reasons"]
    problems = whole_attack_problems(report)
    assert defect.lane in problems, problems
    assert any(rule.startswith(defect.rule_prefix) for rule in problems[defect.lane]), problems


def test_the_catch_rate_does_not_go_down() -> None:
    covered_lanes = {defect.lane for defect in COVERED}

    assert len(COVERED) >= CAUGHT_AT_LEAST
    assert covered_lanes <= set(lane.LANES), covered_lanes - set(lane.LANES)
    for defect in DEFECTS:
        assert defect.covered or defect.why_not, defect.id
        assert defect.covered == (defect.plant is not None), defect.id


def test_a_relative_cache_folder_is_made_absolute(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Found by the matrix: with SDETKIT_CACHE_DIR=../cache, doctor rejected its own workspace
    # ("unsafe path rejected: traversal is not allowed") and gate fast read NO_SHIP.
    from sdetkit.state_dir import cache_home

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("SDETKIT_CACHE_DIR", "../cache")

    assert cache_home() == (tmp_path.parent / "cache").resolve()
    assert ".." not in cache_home().parts


def test_the_pinned_project_still_needs_advisory_evidence_for_release(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.delenv("SDETKIT_ONLINE", raising=False)
    root = build(tmp_path / "pinned", None)
    rc, report = attack_release(root, tmp_path / "attack.json")
    assert (rc, report["decision"]) == (2, "NOT_RUN")
    [deps] = [r for r in report["lanes"] if r["lane"] == "dependencies"]
    assert deps["status"] == "not_run"
    assert "idna@3.10" in deps["not_run_reason"]
    assert whole_attack_problems(report) == {}
