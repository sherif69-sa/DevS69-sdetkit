"""`sdetkit ship` runs the project's tests and measures risk from the change (Phase 0.3).

It used to run `gate fast --skip ci_templates,pytest,tests`, so a project with a failing
test could ship, and its risk tier was the number of uncommitted files times 5%.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from sdetkit import safety_gate

# No [project] table: the planted project needs no install, so gate fast can run its tests.
PYPROJECT = '[tool.pytest.ini_options]\ntestpaths = ["tests"]\n'
FAILING_TEST = "def test_planted_failure():\n    assert 2 + 2 == 5\n"


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.email=t@t", "-c", "user.name=t", *args],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def _commit_all(repo: Path, message: str) -> None:
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", message)


@pytest.fixture
def planted_repo(tmp_path: Path) -> Path:
    (tmp_path / "pyproject.toml").write_text(PYPROJECT, encoding="utf-8")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_planted.py").write_text(FAILING_TEST, encoding="utf-8")
    _git(tmp_path, "init", "-q", "-b", "main")
    _commit_all(tmp_path, "init")
    return tmp_path


def test_ship_runs_the_project_tests() -> None:
    gate = next(check for check in safety_gate.ship_checks(1) if check.name == "gate_fast")
    assert "--skip" not in gate.args
    assert "pytest" not in " ".join(gate.args)


def test_a_planted_failing_test_cannot_ship(planted_repo: Path) -> None:
    result = subprocess.run(
        [sys.executable, "-m", "sdetkit", "ship", "--format", "json"],
        cwd=planted_repo,
        capture_output=True,
        text=True,
        timeout=900,
    )
    report = json.loads(result.stdout)
    gate = next(check for check in report["checks"] if check["name"] == "gate_fast")

    assert gate["decision"] == "NO_SHIP", gate
    assert report["verdict"] == "NO_SHIP"
    assert result.returncode == 1


def _package_repo(tmp_path: Path, importers: int) -> Path:
    repo = tmp_path
    (repo / "pkg").mkdir()
    (repo / "pkg" / "__init__.py").write_text("", encoding="utf-8")
    (repo / "pkg" / "core.py").write_text("VALUE = 1\n", encoding="utf-8")
    (repo / "pkg" / "leaf.py").write_text("LEAF = 1\n", encoding="utf-8")
    for index in range(importers):
        (repo / "pkg" / f"user_{index}.py").write_text(
            "from pkg.core import VALUE\n", encoding="utf-8"
        )
    (repo / "docs").mkdir()
    for index in range(30):
        (repo / "docs" / f"page_{index}.md").write_text("# page\n", encoding="utf-8")
    _git(repo, "init", "-q", "-b", "main")
    _commit_all(repo, "init")
    return repo


def test_many_uncommitted_docs_stay_on_the_fast_path(tmp_path: Path) -> None:
    repo = _package_repo(tmp_path, importers=2)
    for index in range(30):
        (repo / "docs" / f"page_{index}.md").write_text("# page, edited\n", encoding="utf-8")

    tier, name, radius, reasons = safety_gate.determine_risk_tier(repo, "auto")

    # 30 files times 5% used to read 100% and Tier 3.
    assert (tier, name) == (1, "Fast Path")
    assert radius is not None and radius < 20.0
    assert any("blast radius" in reason.lower() for reason in reasons)


def test_a_committed_change_on_a_branch_counts_against_the_base(tmp_path: Path) -> None:
    repo = _package_repo(tmp_path, importers=12)
    _git(repo, "checkout", "-q", "-b", "feature")
    (repo / "pkg" / "core.py").write_text("VALUE = 2\n", encoding="utf-8")
    _commit_all(repo, "change core")

    tier, _, radius, reasons = safety_gate.determine_risk_tier(repo, "auto")

    # The working tree is clean; the change is the branch's commit against main.
    assert radius is not None and radius > 0.0
    assert not any("Clean working tree" in reason for reason in reasons)
    assert any("pkg/core.py" in reason or "1 file" in reason for reason in reasons)
    assert tier >= 1


def test_a_widely_imported_change_reads_wider_than_a_leaf(tmp_path: Path) -> None:
    repo = _package_repo(tmp_path, importers=12)
    (repo / "pkg" / "leaf.py").write_text("LEAF = 2\n", encoding="utf-8")
    _, _, leaf_radius, _ = safety_gate.determine_risk_tier(repo, "auto")
    _git(repo, "checkout", "-q", "--", "pkg/leaf.py")
    (repo / "pkg" / "core.py").write_text("VALUE = 2\n", encoding="utf-8")
    _, _, core_radius, _ = safety_gate.determine_risk_tier(repo, "auto")

    # One changed file either way: the measure is the reach, not the file count.
    assert leaf_radius is not None and core_radius is not None
    assert core_radius > leaf_radius


def test_an_unmeasurable_radius_never_picks_the_fast_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _package_repo(tmp_path, importers=1)

    def broken(*_args: object, **_kwargs: object) -> dict[str, object]:
        raise RuntimeError("graph failed")

    monkeypatch.setattr(safety_gate, "evaluate_blast_radius", broken, raising=False)
    tier, name, radius, reasons = safety_gate.determine_risk_tier(repo, "auto")

    assert radius is None
    assert (tier, name) == (2, "Elevated Path")
    assert any("could not measure" in reason for reason in reasons)
    report = {"verdict": "REVIEW", "tier": tier, "tier_name": name, "blast_radius_percent": None}
    assert "not measured" in safety_gate.render_ship_text(report)
    assert "not measured" in safety_gate.render_ship_markdown(report)
