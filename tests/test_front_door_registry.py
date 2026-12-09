"""The lane registry and the run that drives it (PRODUCT_PLAN.md 2.1).

Each lane says whether it applies to a project (`applies(repo_model)`) and runs from that model
(`run(repo_model, ctx)`). `run_lanes` builds the model once, runs every registered lane that
applies in the plan's order, and lists the ones that do not apply. A lane that crashes, or
returns a record that breaks the contract, reads `not_run` with the reason: never `passed`.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import pytest

from sdetkit import lanes as lane
from sdetkit.verdict import NOT_RUN, SHIP, build_verdict

ENGINE = {"name": "fake", "version": "1", "installed": True, "install_command": "pip install x"}


def _project(root: Path) -> Path:
    (root / "tests").mkdir(parents=True)
    (root / "tests" / "test_a.py").write_text("def test_a():\n    assert True\n", encoding="utf-8")
    (root / "pyproject.toml").write_text('[project]\nname = "demo"\n', encoding="utf-8")
    return root


def _passing(lane_id: str, seen: list[Any] | None = None) -> lane.Lane:
    def run(model: Any, ctx: lane.LaneContext) -> dict[str, Any]:
        if seen is not None:
            seen.append((model, ctx))
        tool = lane.run_tool(
            ["git", "--version"], cwd=ctx.root, evidence_dir=ctx.evidence_dir, name="git"
        )
        return lane.build_lane(
            lane=lane_id,
            status=lane.PASSED,
            engine=ENGINE,
            evidence_dir=ctx.evidence_dir,
            tool_runs=[tool],
        )

    return lane.Lane(id=lane_id, applies=lambda _model: True, run=run)


@pytest.fixture(autouse=True)
def empty_registry(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(lane, "LANES", {})
    monkeypatch.setenv("SDETKIT_CACHE_DIR", str(tmp_path / "cache"))


def test_only_a_known_lane_id_can_be_registered() -> None:
    with pytest.raises(ValueError, match="unknown lane id 'fix'"):
        lane.register_lane(_passing("fix"))

    lane.register_lane(_passing("project_checks"))
    assert list(lane.LANES) == ["project_checks"]


def test_lanes_that_apply_run_in_the_plan_s_order(tmp_path: Path) -> None:
    root = _project(tmp_path / "project")
    seen: list[Any] = []
    lane.register_lane(_passing("dependencies", seen))
    lane.register_lane(_passing("project_checks", seen))
    lane.register_lane(
        lane.Lane(id="database", applies=lambda _model: False, run=_passing("database").run)
    )

    result = lane.run_lanes(root)

    assert [record["lane"] for record in result.records] == ["project_checks", "dependencies"]
    assert all(record["status"] == lane.PASSED for record in result.records)
    assert result.not_applicable == ["database"]
    model, ctx = seen[0]
    assert model.root == root.resolve()
    assert ctx.root == root.resolve()
    assert ctx.evidence_dir.name == "project_checks"


def test_a_lane_that_crashes_reads_not_run(tmp_path: Path) -> None:
    root = _project(tmp_path / "project")

    def crash(_model: Any, _ctx: lane.LaneContext) -> dict[str, Any]:
        raise RuntimeError("boom")

    lane.register_lane(lane.Lane(id="flakiness", applies=lambda _m: True, run=crash))

    [record] = lane.run_lanes(root).records

    assert record["status"] == lane.LANE_NOT_RUN
    assert "boom" in record["not_run_reason"]
    assert record["setup_command"]
    assert lane.validate_lane(record, project_root=root) == []


def test_a_lane_that_cannot_decide_whether_it_applies_reads_not_run(tmp_path: Path) -> None:
    root = _project(tmp_path / "project")

    def broken(_model: Any) -> bool:
        raise KeyError("no such field")

    lane.register_lane(lane.Lane(id="install", applies=broken, run=_passing("install").run))

    [record] = lane.run_lanes(root).records

    assert record["status"] == lane.LANE_NOT_RUN
    assert "no such field" in record["not_run_reason"]


@pytest.mark.parametrize(
    "breakage",
    ["passed without a tool", "another lane's id", "evidence inside the project"],
)
def test_a_record_that_breaks_the_contract_never_reads_passed(
    tmp_path: Path, breakage: str
) -> None:
    root = _project(tmp_path / "project")

    def run(_model: Any, ctx: lane.LaneContext) -> dict[str, Any]:
        record = lane.build_lane(
            lane="code_security", status=lane.PASSED, engine=ENGINE, evidence_dir=ctx.evidence_dir
        )
        if breakage != "passed without a tool":
            record["tool_runs"] = [
                lane.run_tool(["git", "--version"], cwd=ctx.root, evidence_dir=ctx.evidence_dir,
                              name="git")
            ]  # fmt: skip
        if breakage == "another lane's id":
            record["lane"] = "dependencies"
        if breakage == "evidence inside the project":
            record["evidence_dir"] = str(ctx.root / "evidence")
        return record

    lane.register_lane(lane.Lane(id="code_security", applies=lambda _m: True, run=run))

    [record] = lane.run_lanes(root).records

    assert record["lane"] == "code_security"
    assert record["status"] == lane.LANE_NOT_RUN
    assert "broke the contract" in record["not_run_reason"]


def test_evidence_lands_outside_the_project_and_the_checkout_stays_clean(tmp_path: Path) -> None:
    root = _project(tmp_path / "project")
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    lane.register_lane(_passing("project_checks"))

    [record] = lane.run_lanes(root).records

    evidence = Path(record["evidence_dir"])
    assert evidence.is_dir()
    assert not evidence.resolve().is_relative_to(root.resolve())
    assert evidence.resolve().is_relative_to((tmp_path / "cache").resolve())
    status = subprocess.run(
        ["git", "status", "--porcelain", "--ignored"], cwd=root, capture_output=True, text=True
    ).stdout
    assert [line for line in status.splitlines() if "__pycache__" not in line] == [
        "?? pyproject.toml",
        "?? tests/",
    ]


def test_a_lane_that_did_not_run_turns_the_verdict_into_not_run(tmp_path: Path) -> None:
    root = _project(tmp_path / "project")
    lane.register_lane(_passing("project_checks"))
    lane.register_lane(
        lane.Lane(id="dependencies", applies=lambda _m: True, run=lambda _m, _c: 1 / 0)
    )

    result = lane.run_lanes(root)
    verdict = lane.extend_verdict(
        build_verdict(source="attack", decision=SHIP, reasons=[], next_action=""), result.records
    )

    assert verdict["decision"] == NOT_RUN
    assert [item["lane"] for item in verdict["not_tested"]] == ["dependencies"]
