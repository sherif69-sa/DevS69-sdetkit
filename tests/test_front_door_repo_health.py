"""The `repo_health` lane: `sdetkit doctor`'s checkup wrapped as a lane (PRODUCT_PLAN.md 2.2).

It runs `doctor --checkup --ci --deps --clean-tree --release` on the project and reads its
report. Each failed check is a finding, at doctor's own severity (high a blocker, medium major,
low minor), with three caps: an uncommitted working tree is major at most, since the front door
often runs mid-change; a CI that lacks a linter or a security scanner, and missing governance
files, are minor at most, since a healthy project whose CI runs its tests is no reason to stop
a change; no CI at all is major at most. By plan 3.3, a blocker fails the lane and a major
finding makes it `review`.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

import sdetkit.front_door  # noqa: F401  (registers the built-in lanes)
from sdetkit import lanes as lane
from sdetkit.doctor import _check_clean_tree
from sdetkit.front_door import repo_health
from sdetkit.repo_model import build_repo_model

GIT = ["git", "-c", "user.email=t@example.invalid", "-c", "user.name=t"]


# A CI that tests, lints and scans; and one that runs the project's tests and nothing else.
FULL_CI = ("python -m pytest", "ruff check .", "pip-audit")
TESTS_ONLY_CI = ("python -m pytest -q",)
GOVERNANCE = ("SECURITY.md", "CONTRIBUTING.md", "CODE_OF_CONDUCT.md", "LICENSE")


def _project(
    root: Path,
    *,
    ci: tuple[str, ...] | None = FULL_CI,
    governance: tuple[str, ...] = GOVERNANCE,
    commit: bool = True,
) -> Path:
    (root / "tests").mkdir(parents=True)
    (root / "tests" / "test_math.py").write_text(
        "def test_add():\n    assert 1 + 1 == 2\n", encoding="utf-8"
    )
    for name in governance:
        (root / name).write_text(f"# {name}\n", encoding="utf-8")
    if ci is not None:
        workflows = root / ".github" / "workflows"
        workflows.mkdir(parents=True)
        steps = "".join(f"      - run: {step}\n" for step in ci)
        (workflows / "ci.yml").write_text(
            "on: [push]\njobs:\n  t:\n    runs-on: ubuntu-latest\n    steps:\n" + steps,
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
    root = _project(tmp_path / "project")

    record = _run(root, tmp_path)

    assert lane.validate_lane(record, project_root=root) == []
    assert record["status"] == lane.PASSED, record["findings"]
    assert record["tool_runs"][0]["command"][2:4] == ["sdetkit", "doctor"]


def test_no_ci_at_all_is_a_review_point_not_a_blocker(tmp_path: Path) -> None:
    # Nothing runs the tests before a merge: a person should look, but the change itself is
    # not broken (Q5).
    root = _project(tmp_path / "project", ci=None)

    record = _run(root, tmp_path)

    assert lane.validate_lane(record, project_root=root) == []
    assert record["status"] == lane.LANE_REVIEW
    finding = next(f for f in record["findings"] if f["rule_id"] == "doctor.ci_workflows")
    assert finding["severity"] == "major"
    assert "workflow group: ci" in finding["evidence"]
    assert finding["fix"] == "Add minimal CI workflow"
    assert finding["verify"].startswith("python -m sdetkit doctor --checkup")


def test_ci_that_runs_only_the_tests_is_a_minor_point_and_the_lane_passes(tmp_path: Path) -> None:
    # click, google/uuid and commander run their tests in CI and no linter or scanner that
    # doctor knows; they read NO_SHIP before Q5.
    root = _project(tmp_path / "project", ci=TESTS_ONLY_CI)

    record = _run(root, tmp_path)

    assert lane.validate_lane(record, project_root=root) == []
    finding = next(f for f in record["findings"] if f["rule_id"] == "doctor.ci_workflows")
    assert finding["severity"] == "minor"
    assert "quality, security" in finding["message"]
    # The project has CI: the fix names what it lacks, not "add a CI workflow".
    assert "minimal CI" not in finding["fix"]
    assert "linter" in finding["fix"]
    assert record["status"] == lane.PASSED, record["findings"]


def test_missing_governance_files_are_a_minor_point_and_the_lane_passes(tmp_path: Path) -> None:
    # commander has SECURITY.md and LICENSE, and no CODE_OF_CONDUCT.md.
    root = _project(tmp_path / "project", governance=("SECURITY.md", "LICENSE"))

    record = _run(root, tmp_path)

    assert lane.validate_lane(record, project_root=root) == []
    finding = next(f for f in record["findings"] if f["rule_id"] == "doctor.security_files")
    assert finding["severity"] == "minor"
    assert "CONTRIBUTING.md, CODE_OF_CONDUCT.md" in finding["message"]
    # The fix names a file that is missing, not the first of the list.
    assert finding["fix"] == "Add CONTRIBUTING.md"
    assert record["status"] == lane.PASSED, record["findings"]


def test_an_uncommitted_tree_is_a_review_point_not_a_blocker(tmp_path: Path) -> None:
    root = _project(tmp_path / "project", commit=False)

    record = _run(root, tmp_path)

    finding = next(f for f in record["findings"] if f["rule_id"] == "doctor.clean_tree")
    assert finding["severity"] == "major"
    assert record["status"] == lane.LANE_REVIEW


EMPTY_LOG = b"# TLS secrets log file, generated by OpenSSL / Python\n"
SET_LOG = 'monkeypatch.setenv("SSLKEYLOGFILE", "session.log")'


def _log_project(tmp_path: Path, statement: str = SET_LOG) -> Path:
    root = _project(tmp_path / "project", commit=False)
    (root / "tests/test_transport.py").write_text(
        f"def test_transport(monkeypatch):\n    {statement}\n", encoding="utf-8"
    )
    subprocess.run([*GIT, "add", "-A"], cwd=root, check=True)
    subprocess.run([*GIT, "commit", "-qm", "base"], cwd=root, check=True)
    (root / "session.log").write_bytes(EMPTY_LOG)
    return root


def test_only_an_empty_log_matching_a_tracked_test_is_minor(tmp_path: Path) -> None:
    root = _log_project(tmp_path)
    record = _run(root, tmp_path)

    assert lane.validate_lane(record, project_root=root) == []
    assert not _check_clean_tree(root)
    assert (root / "session.log").read_bytes() == EMPTY_LOG
    finding = next(f for f in record["findings"] if f["rule_id"] == "doctor.clean_tree")
    if not hasattr(os, "O_NOFOLLOW"):
        assert finding["severity"] == "major"
        assert record["status"] == lane.LANE_REVIEW
        return
    assert finding["severity"] == "minor"
    assert record["status"] == lane.PASSED
    assert "session.log" in finding["evidence"]
    assert "tests/test_transport.py:2" in finding["evidence"]
    assert "SSLKEYLOGFILE" in finding["evidence"]
    assert "tmp_path" in finding["fix"]
    assert "commit" not in finding["fix"].lower()
    assert finding["verify"] == repo_health.VERIFY


@pytest.mark.parametrize(
    "statement",
    [
        "pass",
        f"pass  # {SET_LOG}",
        repr(SET_LOG),
        SET_LOG.replace("session.log", "other.log"),
        SET_LOG.replace('"session.log"', "target"),
        SET_LOG.replace("SSLKEYLOGFILE", "OTHER"),
        f"if False: {SET_LOG}",
    ],
)
def test_the_header_alone_is_insufficient(tmp_path: Path, statement: str) -> None:
    record = _run(_log_project(tmp_path, statement), tmp_path)
    assert record["status"] == lane.LANE_REVIEW
    assert any(
        f["rule_id"] == "doctor.clean_tree" and f["severity"] == "major" for f in record["findings"]
    )


def test_no_file_open_for_a_log_with_data(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _log_project(tmp_path)
    log = root / "session.log"
    log.write_bytes(EMPTY_LOG + b"synthetic extra line\n")
    real_open = os.open

    def guarded_open(path, *args, **kwargs):
        assert path != log
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(os, "open", guarded_open)
    assert repo_health._empty_test_log(root) is None


def test_missing_git_evidence_keeps_review(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _log_project(tmp_path)

    def timeout(*args: object) -> bytes:
        raise subprocess.TimeoutExpired("git", 10)

    monkeypatch.setattr(repo_health, "_git", timeout)
    assert _run(root, tmp_path)["status"] == lane.LANE_REVIEW


@pytest.mark.parametrize(
    "case", ["extra", "edited", "staged", "nested", "symlink", "hardlink", "same_size", "data"]
)
def test_log_exemption_never_covers_other_changes(tmp_path: Path, case: str) -> None:
    root = _log_project(tmp_path)
    log = root / "session.log"
    if case == "extra":
        (root / "new.py").write_text("pass\n", encoding="utf-8")
    elif case == "edited":
        (root / "tests/test_math.py").write_text("pass\n", encoding="utf-8")
    elif case == "staged":
        subprocess.run([*GIT, "add", "session.log"], cwd=root, check=True)
    elif case == "nested":
        log.rename(root / "tests/session.log")
    elif case == "symlink":
        outside = log.rename(tmp_path / "outside")
        log.symlink_to(outside)
    elif case == "hardlink":
        (tmp_path / "outside").hardlink_to(log)
    elif case == "same_size":
        log.write_bytes(b"x" * len(EMPTY_LOG))
    elif case == "data":
        log.write_bytes(EMPTY_LOG + b"synthetic extra line\n")

    record = _run(root, tmp_path)
    assert record["status"] == lane.LANE_REVIEW
    finding = next(f for f in record["findings"] if f["rule_id"] == "doctor.clean_tree")
    assert finding["severity"] == "major"
    assert "synthetic extra line" not in str(record)


def test_doctor_that_writes_no_report_reads_not_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _project(tmp_path / "project")
    real = lane.run_tool
    monkeypatch.setattr(
        lane, "run_tool", lambda command, **kwargs: real(["git", "--version"], **kwargs)
    )

    record = _run(root, tmp_path)

    assert record["status"] == lane.LANE_NOT_RUN
    assert "no report" in record["not_run_reason"]
    assert lane.validate_lane(record, project_root=root) == []


def test_both_lanes_run_together(tmp_path: Path) -> None:
    root = _project(tmp_path / "project", ci=None)

    result = lane.run_lanes(root)

    lanes_run = [r["lane"] for r in result.records]
    assert lanes_run.index("project_checks") < lanes_run.index("repo_health")
