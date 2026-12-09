"""The `repo_health` lane: `sdetkit doctor`'s checkup wrapped as a lane (PRODUCT_PLAN.md 2.2).

It runs `doctor --checkup --ci --deps --clean-tree --release` on the project and reads its
report. Each failed check is a finding, at doctor's own severity (high a blocker, medium major,
low minor), except an uncommitted working tree, which is major at most: the front door often
runs mid-change. By plan 3.3, a blocker fails the lane and a major finding makes it `review`.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

import sdetkit.front_door  # noqa: F401  (registers the built-in lanes)
from sdetkit import lanes as lane
from sdetkit.front_door import repo_health
from sdetkit.repo_model import build_repo_model

GIT = ["git", "-c", "user.email=t@example.invalid", "-c", "user.name=t"]


def _project(root: Path, *, ci: bool, commit: bool = True) -> Path:
    (root / "tests").mkdir(parents=True)
    (root / "tests" / "test_math.py").write_text(
        "def test_add():\n    assert 1 + 1 == 2\n", encoding="utf-8"
    )
    for name in ("SECURITY.md", "CONTRIBUTING.md", "CODE_OF_CONDUCT.md", "LICENSE"):
        (root / name).write_text(f"# {name}\n", encoding="utf-8")
    if ci:
        workflows = root / ".github" / "workflows"
        workflows.mkdir(parents=True)
        (workflows / "ci.yml").write_text(
            "on: [push]\njobs:\n  t:\n    runs-on: ubuntu-latest\n    steps:\n"
            "      - run: python -m pytest\n      - run: ruff check .\n      - run: pip-audit\n",
            encoding="utf-8",
        )
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    if commit:
        subprocess.run([*GIT, "add", "-A"], cwd=root, check=True)
        subprocess.run([*GIT, "commit", "-qm", "base"], cwd=root, check=True)
    return root.resolve()


def _run(root: Path, tmp_path: Path) -> dict:
    evidence = tmp_path / "evidence"
    evidence.mkdir()
    ctx = lane.LaneContext(root=root, evidence_dir=evidence)
    return dict(repo_health.LANE.run(build_repo_model(root), ctx))


@pytest.fixture(autouse=True)
def own_cache(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("SDETKIT_CACHE_DIR", str(tmp_path / "cache"))


def test_it_is_registered_as_repo_health() -> None:
    assert lane.LANES["repo_health"] is repo_health.LANE


def test_a_healthy_committed_project_reads_passed(tmp_path: Path) -> None:
    root = _project(tmp_path / "project", ci=True)

    record = _run(root, tmp_path)

    assert lane.validate_lane(record, project_root=root) == []
    assert record["status"] == lane.PASSED, record["findings"]
    assert record["tool_runs"][0]["command"][2:4] == ["sdetkit", "doctor"]


def test_missing_ci_is_a_blocker_and_fails_the_lane(tmp_path: Path) -> None:
    root = _project(tmp_path / "project", ci=False)

    record = _run(root, tmp_path)

    assert lane.validate_lane(record, project_root=root) == []
    assert record["status"] == lane.FAILED
    finding = next(f for f in record["findings"] if f["rule_id"] == "doctor.ci_workflows")
    assert finding["severity"] == "blocker"
    assert "workflow group" in finding["evidence"]
    assert finding["verify"].startswith("python -m sdetkit doctor --checkup")


def test_an_uncommitted_tree_is_a_review_point_not_a_blocker(tmp_path: Path) -> None:
    root = _project(tmp_path / "project", ci=True, commit=False)

    record = _run(root, tmp_path)

    finding = next(f for f in record["findings"] if f["rule_id"] == "doctor.clean_tree")
    assert finding["severity"] == "major"
    assert record["status"] == lane.LANE_REVIEW


def test_doctor_that_writes_no_report_reads_not_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _project(tmp_path / "project", ci=True)
    real = lane.run_tool
    monkeypatch.setattr(
        lane, "run_tool", lambda command, **kwargs: real(["git", "--version"], **kwargs)
    )

    record = _run(root, tmp_path)

    assert record["status"] == lane.LANE_NOT_RUN
    assert "no report" in record["not_run_reason"]
    assert lane.validate_lane(record, project_root=root) == []


def test_both_lanes_run_together(tmp_path: Path) -> None:
    root = _project(tmp_path / "project", ci=False)

    result = lane.run_lanes(root)

<<<<<<< HEAD
    lanes_run = [r["lane"] for r in result.records]
    assert lanes_run.index("project_checks") < lanes_run.index("repo_health")
=======
    assert [r["lane"] for r in result.records] == ["project_checks", "repo_health"]
>>>>>>> origin/main
