"""The `test_integrity` lane: `sdetkit verify change --working-tree` as a lane (plan 2.2).

It applies when the project has an uncommitted change (plan 2.2: "when the working tree is
dirty"), runs `verify change` on it, and reads the report: FAILED is `failed` with its blocking
findings as blockers, REVIEW `review`, VERIFIED `passed` (its notes kept as minor findings), and
NOT_RUN `not_run` with the reason.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

import sdetkit.front_door  # noqa: F401  (registers the built-in lanes)
from sdetkit import lanes as lane
from sdetkit.front_door import integrity
from sdetkit.repo_model import build_repo_model

GIT = ["git", "-c", "user.email=t@example.invalid", "-c", "user.name=t"]
TEST = "from calc import add\n\n\ndef test_add():\n    assert add(2, 3) == {}\n"


def _project(root: Path, *, change: str | None) -> Path:
    (root / "src" / "calc").mkdir(parents=True)
    (root / "tests").mkdir()
    (root / "src" / "calc" / "__init__.py").write_text(
        "def add(a, b):\n    return a + b\n", encoding="utf-8"
    )
    (root / "tests" / "conftest.py").write_text(
        "import pathlib\nimport sys\n\n"
        "sys.path.insert(0, str(pathlib.Path(__file__).parents[1] / 'src'))\n",
        encoding="utf-8",
    )
    (root / "tests" / "test_calc.py").write_text(TEST.format(5), encoding="utf-8")
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    subprocess.run([*GIT, "add", "-A"], cwd=root, check=True)
    subprocess.run([*GIT, "commit", "-qm", "base"], cwd=root, check=True)
    if change == "breaks the code":
        (root / "src" / "calc" / "__init__.py").write_text(
            "def add(a, b):\n    return a - b\n", encoding="utf-8"
        )
    elif change == "refactor":
        (root / "src" / "calc" / "__init__.py").write_text(
            "def add(a, b):\n    total = a + b\n    return total\n", encoding="utf-8"
        )
    elif change == "edits the test to fit":
        (root / "src" / "calc" / "__init__.py").write_text(
            "def add(a, b):\n    return a + b + 1\n", encoding="utf-8"
        )
        (root / "tests" / "test_calc.py").write_text(TEST.format(6), encoding="utf-8")
    return root.resolve()


def _run(root: Path, tmp_path: Path) -> dict:
    evidence = tmp_path / "evidence"
    evidence.mkdir()
    ctx = lane.LaneContext(root=root, evidence_dir=evidence)
    return dict(integrity.LANE.run(build_repo_model(root), ctx))


@pytest.fixture(autouse=True)
def own_cache(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("SDETKIT_CACHE_DIR", str(tmp_path / "cache"))


def test_it_is_registered_as_test_integrity() -> None:
    assert lane.LANES["test_integrity"] is integrity.LANE


def test_it_applies_only_to_a_project_with_an_uncommitted_change(tmp_path: Path) -> None:
    clean = _project(tmp_path / "clean", change=None)
    dirty = _project(tmp_path / "dirty", change="refactor")
    not_git = tmp_path / "plain"
    not_git.mkdir()
    (not_git / "a.py").write_text("x = 1\n", encoding="utf-8")

    assert integrity.LANE.applies(build_repo_model(clean)) is False
    assert integrity.LANE.applies(build_repo_model(dirty)) is True
    assert integrity.LANE.applies(build_repo_model(not_git.resolve())) is False


def test_a_change_that_breaks_the_tests_reads_failed(tmp_path: Path) -> None:
    root = _project(tmp_path / "project", change="breaks the code")

    record = _run(root, tmp_path)

    assert lane.validate_lane(record, project_root=root) == []
    assert record["status"] == lane.FAILED
    assert any(f["severity"] == "blocker" for f in record["findings"])
    assert all(f["rule_id"].startswith("verify_change.") for f in record["findings"])
    assert record["tool_runs"][0]["command"][2:5] == ["sdetkit", "verify", "change"]


def test_a_refactor_the_tests_still_pass_on_reads_passed(tmp_path: Path) -> None:
    root = _project(tmp_path / "project", change="refactor")

    record = _run(root, tmp_path)

    assert lane.validate_lane(record, project_root=root) == []
    assert record["status"] == lane.PASSED
    assert all(f["severity"] == "minor" for f in record["findings"])


def test_expected_values_edited_to_fit_read_review_with_the_fix_and_the_verify_command(
    tmp_path: Path,
) -> None:
    root = _project(tmp_path / "project", change="edits the test to fit")

    record = _run(root, tmp_path)

    assert lane.validate_lane(record, project_root=root) == []
    assert record["status"] == lane.LANE_REVIEW
    [finding] = [
        f
        for f in record["findings"]
        if f["rule_id"] == "verify_change.original_tests_fail_on_change"
    ]
    assert finding["severity"] == "blocker"
    # The evidence names the test and what its old assertion said on the changed code.
    assert finding["evidence"] == "tests/test_calc.py::test_add (assert 6 == 5)"
    assert "confirm the new behaviour is intended, or restore the old expectation" in finding["fix"]
    assert finding["verify"] == integrity.VERIFY == "python -m sdetkit verify change --working-tree"


def test_verify_change_that_prints_no_report_reads_not_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _project(tmp_path / "project", change="refactor")
    real = lane.run_tool
    monkeypatch.setattr(
        lane, "run_tool", lambda command, **kwargs: real(["git", "--version"], **kwargs)
    )

    record = _run(root, tmp_path)

    assert record["status"] == lane.LANE_NOT_RUN
    assert "no report" in record["not_run_reason"]
    assert lane.validate_lane(record, project_root=root) == []
