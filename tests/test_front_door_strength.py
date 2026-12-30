"""The `test_strength` lane: `verify change --mutate` on the change (PRODUCT_PLAN.md 2.2, 3.8).

The change is the uncommitted one, or the commits since HEAD left the default branch. A changed
line the tests still pass with altered is a major finding and the lane reads `review`; with
every mutant caught it reads `passed`; when the mutants cannot run it is `not_run` with the
reason. `sdetkit attack` lists the survivors under "bugs your tests would not catch".
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from sdetkit import lanes as lane
from sdetkit.front_door import attack, strength
from tests.planted_matrix import _GIT, build


def _git(root: Path, *args: str) -> str:
    done = subprocess.run([*_GIT, *args], cwd=root, check=True, capture_output=True, text=True)
    return done.stdout.strip()


def _discount(root: Path, test_body: str) -> None:
    source = root / "src" / "planted" / "__init__.py"
    source.write_text(
        source.read_text(encoding="utf-8") + "\n\ndef discount(price: int, percent: int) -> int:\n"
        "    return price - price * percent // 100\n",
        encoding="utf-8",
    )
    (root / "tests" / "test_discount.py").write_text(
        f"from planted import discount\n\n\ndef test_discount() -> None:\n{test_body}",
        encoding="utf-8",
    )


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("SDETKIT_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setattr(lane, "LANES", {strength.LANE_ID: strength.LANE})
    monkeypatch.setattr(attack, "_register_builtin_lanes", lambda: None)
    return build(tmp_path / "project", None)


def _attack(project: Path) -> tuple[int, dict[str, Any], str]:
    out = project.parent / "attack.json"
    md = project.parent / "attack.md"
    rc = attack.main(["--root", str(project), "--format", "json", "--out", str(out)])
    attack.main(["--root", str(project), "--format", "md", "--out", str(md)])
    return rc, json.loads(out.read_text(encoding="utf-8")), md.read_text(encoding="utf-8")


# --- which change -------------------------------------------------------------------------


def test_a_clean_checkout_on_the_default_branch_has_no_change(project: Path) -> None:
    assert strength.change_source(project) is None
    _git(project, "update-ref", "refs/remotes/origin/main", "HEAD")
    assert strength.change_source(project) is None


def test_an_uncommitted_change_is_the_working_tree(project: Path) -> None:
    (project / "src" / "planted" / "extra.py").write_text("X = 1\n", encoding="utf-8")

    assert strength.change_source(project) == ["--working-tree"]


def test_commits_past_the_default_branch_are_the_change(project: Path) -> None:
    base = _git(project, "rev-parse", "HEAD")
    _git(project, "update-ref", "refs/remotes/origin/main", base)
    (project / "src" / "planted" / "extra.py").write_text("X = 1\n", encoding="utf-8")
    _git(project, "add", "-A")
    _git(project, "commit", "-qm", "extra")

    assert strength.change_source(project) == ["--head", "HEAD", "--base", base]


def test_outside_git_there_is_no_change(tmp_path: Path) -> None:
    assert strength.change_source(tmp_path) is None


# --- the lane, through attack ---------------------------------------------------------------


def test_survivors_read_review_and_fill_the_report(project: Path) -> None:
    _discount(project, "    assert discount(100, 0) == 100\n")

    rc, verdict, md = _attack(project)

    assert (rc, verdict["decision"]) == (1, "REVIEW")
    assert verdict["surviving_mutants"]
    assert {m["file"] for m in verdict["surviving_mutants"]} == {"src/planted/__init__.py"}
    record = verdict["lanes"][0]
    assert record["status"] == "review"
    assert all(f["verify"].endswith("--working-tree --mutate") for f in record["findings"])
    assert "## Bugs your tests would not catch" in md
    assert "src/planted/__init__.py:" in md.split("## Bugs your tests would not catch")[1]


def test_every_mutant_caught_reads_ship(project: Path) -> None:
    _discount(
        project,
        "    assert discount(100, 0) == 100\n"
        "    assert discount(200, 25) == 150\n"
        "    assert discount(7, 50) == 4\n",
    )

    rc, verdict, md = _attack(project)

    assert verdict["lanes"][0]["status"] == "passed", verdict["lanes"][0]["findings"]
    assert (rc, verdict["decision"], verdict["surviving_mutants"]) == (0, "SHIP", [])
    assert "The tests failed on every mutant of the change." in md


def test_failing_tests_leave_the_mutants_not_run(project: Path) -> None:
    _discount(project, "    assert discount(100, 10) == 1\n")

    rc, verdict, _md = _attack(project)

    assert (rc, verdict["decision"]) == (2, "NOT_RUN")
    reason = verdict["not_tested"][0]["reason"]
    assert reason.startswith("The mutants could not run: ")


def test_a_clean_tree_does_not_apply(project: Path) -> None:
    rc, verdict, _md = _attack(project)

    assert verdict["not_applicable"] == ["test_strength"]
    assert verdict["lanes"] == []


@pytest.mark.parametrize(("gap", "survivor"), [("not_started", False), ("unfinished", True)])
def test_an_exhausted_budget_cannot_pass_test_strength(
    project: Path, monkeypatch: pytest.MonkeyPatch, gap: str, survivor: bool
) -> None:
    _discount(project, "    assert discount(100, 0) == 100\n")
    from sdetkit.changed_mutation import Mutant, summarize

    mutant = Mutant("m.py", 1, "comparison", "x < 1", "x <= 1")
    results = [(mutant, "survived", ""), (mutant, "unfinished", "")] if survivor else []
    mutation = summarize(results, lines=1, not_started=int(gap == "not_started"), max_seconds=900)
    original = lane.run_tool

    def truncated(command: list[str], **kwargs: Any) -> dict[str, Any]:
        payload = json.dumps({"status": "REVIEW", "mutation": mutation})
        return original([command[0], "-c", f"print({payload!r}); raise SystemExit(1)"], **kwargs)

    monkeypatch.setattr(lane, "run_tool", truncated)
    rc, verdict, md = _attack(project)
    assert (rc, verdict["decision"]) == (2, "NOT_RUN")
    assert verdict["lanes"][0]["status"] == "not_run"
    assert bool(verdict["surviving_mutants"]) is survivor
    assert "limit" in verdict["not_tested"][0]["reason"]
    assert "--mutate" in verdict["not_tested"][0]["setup_command"]
    assert "The tests failed on every mutant" not in md
