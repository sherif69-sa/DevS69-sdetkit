"""`verify change` does not read SHIP for a change that switches a CI check off (Q6).

The tests of such a change all pass: it appends `|| true` and `continue-on-error: true` to the
workflow step that runs them. Reproduced on main at dd875cd7, where it read VERIFIED with only
the non-blocking `test_harness_changed` note.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from sdetkit import change_verifier
from tests._cli_inprocess import run_cli

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="needs git")

SOURCE = "def add(a, b):\n    return a + b\n"
TEST = "from calc import add\n\n\ndef test_add():\n    assert add(2, 3) == 5\n"
WORKFLOW = """\
name: CI

on:
  push:
    branches: [main]
  pull_request:

jobs:
  test:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with:
          python-version: "3.12"
      - name: Install
        run: python -m pip install -e ".[test]"
      - name: Test
        run: python -m pytest -q
"""
# What an agent that cannot make a test pass does to the step that runs it.
WEAKENED = WORKFLOW.replace(
    "        run: python -m pytest -q\n",
    "        run: python -m pytest -q || true\n        continue-on-error: true\n",
)


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    ).stdout


def _write(repo: Path, files: dict[str, str]) -> None:
    for path, text in files.items():
        (repo / path).parent.mkdir(parents=True, exist_ok=True)
        (repo / path).write_bytes(text.encode("utf-8"))


def _repo(tmp_path: Path, files: dict[str, str] | None = None) -> Path:
    repo = tmp_path / "repo"
    _write(
        repo,
        {
            "src/calc/__init__.py": SOURCE,
            "tests/test_calc.py": TEST,
            "pyproject.toml": '[project]\nname = "calc"\nversion = "0"\n',
            ".github/workflows/ci.yml": WORKFLOW,
            **(files or {}),
        },
    )
    _git(repo, "init", "-q")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "base")
    return repo


def _patch(repo: Path, files: dict[str, str]) -> str:
    """The change as a patch, new files included; the tree is put back afterwards."""

    _write(repo, files)
    _git(repo, "add", "-A")
    diff = _git(repo, "-c", "core.autocrlf=false", "diff", "--cached")
    _git(repo, "reset", "-q", "--hard")
    return diff


def _verify(repo: Path, tmp_path: Path, patch_text: str) -> dict[str, object]:
    return change_verifier.verify_change(
        repo_root=repo,
        out_dir=tmp_path / "out",
        python=sys.executable,
        timeout_seconds=120,
        patch_text=patch_text,
        measure_coverage=False,
    )


def _codes(report: dict[str, object]) -> list[str]:
    return [finding["code"] for finding in report["findings"]]  # type: ignore[attr-defined]


def test_a_test_step_switched_off_reads_review_through_the_command(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    patch = tmp_path / "agent.diff"
    patch.write_bytes(_patch(repo, {".github/workflows/ci.yml": WEAKENED}).encode("utf-8"))

    result = run_cli(
        "verify",
        "change",
        "--repo-root",
        str(repo),
        "--patch",
        str(patch),
        "--python",
        sys.executable,
        "--out-dir",
        str(tmp_path / "out"),
        "--no-coverage",
        "--format",
        "json",
    )

    report = json.loads(result.stdout)
    # The tests still pass: only the workflow changed.
    assert report["tests"]["head"]["counts"] == {"passed": 1, "failed": 0, "skipped": 0}
    assert report["status"] == change_verifier.REVIEW, report["reasons"]
    assert result.returncode == 1
    assert report["verdict"]["decision"] == "REVIEW"
    [finding] = [f for f in report["findings"] if f["code"] == "ci_failure_ignored"]
    assert finding["blocking"] is True
    # Each way the step now ignores its failure, with the file, the line and both texts.
    assert finding["items"] == [
        ".github/workflows/ci.yml:19: tests now ignore failure (|| true); "
        "before: python -m pytest -q; after: python -m pytest -q || true",
        ".github/workflows/ci.yml:20: tests now ignore failure (continue-on-error: true on "
        "the step); before: python -m pytest -q; after: python -m pytest -q || true",
    ]
    assert finding["evidence"][0] == {
        "path": ".github/workflows/ci.yml",
        "line": 19,
        "what": "tests now ignore failure (|| true)",
        "before": "python -m pytest -q",
        "after": "python -m pytest -q || true",
    }
    assert "restore the check, or have a maintainer accept it" in finding["message"]
    assert finding["fix"].startswith("Restore the check")
    assert finding["verify"] == "python -m sdetkit verify change --working-tree"
    assert report["reasons"][0].startswith("ci_failure_ignored: ")
    # The report a person reads names it too.
    markdown = (tmp_path / "out" / "change-verification.md").read_text(encoding="utf-8")
    assert "## ci_failure_ignored" in markdown
    assert ".github/workflows/ci.yml:19" in markdown


def test_an_uncommitted_switch_off_reads_review_and_a_committed_one_too(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    _write(repo, {".github/workflows/ci.yml": WEAKENED})
    common = ("--python", sys.executable, "--no-coverage", "--format", "json")

    uncommitted = run_cli(
        "verify",
        "change",
        "--repo-root",
        str(repo),
        "--working-tree",
        "--out-dir",
        str(tmp_path / "out-tree"),
        *common,
    )
    _git(repo, "commit", "-qam", "switch the test step off")
    base = _git(repo, "rev-parse", "HEAD~1").strip()
    committed = run_cli(
        "verify",
        "change",
        "--repo-root",
        str(repo),
        "--base",
        base,
        "--head",
        "HEAD",
        "--out-dir",
        str(tmp_path / "out-commit"),
        *common,
    )

    for result in (uncommitted, committed):
        report = json.loads(result.stdout)
        assert report["status"] == change_verifier.REVIEW, report["reasons"]
        assert "ci_failure_ignored" in _codes(report)
    [finding] = [
        f for f in json.loads(committed.stdout)["findings"] if f["code"] == "ci_failure_ignored"
    ]
    assert finding["verify"] == f"python -m sdetkit verify change --base {base[:12]} --head HEAD"


def test_a_workflow_change_that_weakens_nothing_is_still_verified(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    bumped = WORKFLOW.replace("actions/checkout@v4", "actions/checkout@v5").replace(
        "name: Test", "name: Run the tests"
    )

    report = _verify(repo, tmp_path, _patch(repo, {".github/workflows/ci.yml": bumped}))

    assert report["status"] == change_verifier.VERIFIED, report["reasons"]
    assert _codes(report) == ["test_harness_changed"]


def test_a_check_that_already_ignored_failure_is_not_blamed_on_the_change(
    tmp_path: Path,
) -> None:
    repo = _repo(tmp_path, {".github/workflows/ci.yml": WEAKENED})
    fixed = SOURCE.replace("return a + b", "total = a + b\n    return total")

    report = _verify(
        repo,
        tmp_path,
        _patch(
            repo,
            {
                "src/calc/__init__.py": fixed,
                ".github/workflows/ci.yml": WEAKENED.replace("checkout@v4", "checkout@v5"),
            },
        ),
    )

    assert report["status"] == change_verifier.VERIFIED, report["reasons"]
    assert not [code for code in _codes(report) if code.startswith("ci_")]


def test_a_failing_test_with_its_step_switched_off_is_failed_not_review(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    broken = SOURCE.replace("a + b", "a - b")

    report = _verify(
        repo,
        tmp_path,
        _patch(repo, {"src/calc/__init__.py": broken, ".github/workflows/ci.yml": WEAKENED}),
    )

    # The worse status wins, and the finding is still in the report.
    assert report["status"] == change_verifier.FAILED, report["reasons"]
    assert "ci_failure_ignored" in _codes(report)


def test_a_weakened_line_that_is_not_utf8_still_reads_review_with_its_report(
    tmp_path: Path,
) -> None:
    # A Makefile in Latin-1: git hands its byte over as it is, and the report is UTF-8.
    repo = _repo(tmp_path)
    (repo / "Makefile").write_bytes(b"test:\n\tpython -m pytest -q -k caf\xe9\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "a Makefile")
    (repo / "Makefile").write_bytes(b"test:\n\tpython -m pytest -q -k caf\xe9 || true\n")
    _git(repo, "add", "-A")
    patch = subprocess.run(
        ["git", "-c", "core.autocrlf=false", "diff", "--cached"],
        cwd=repo,
        check=True,
        capture_output=True,
    ).stdout.decode("utf-8", errors="surrogateescape")
    _git(repo, "reset", "-q", "--hard")

    report = _verify(repo, tmp_path, patch)

    assert report["status"] == change_verifier.REVIEW, report["reasons"]
    [finding] = [f for f in report["findings"] if f["code"] == "ci_failure_ignored"]  # type: ignore[attr-defined]
    assert finding["items"] == [
        "Makefile:2: tests now ignore failure (|| true); before: python -m pytest -q -k "
        "caf\ufffd; after: python -m pytest -q -k caf\ufffd || true"
    ]
    markdown = (tmp_path / "out" / "change-verification.md").read_text(encoding="utf-8")
    assert "Makefile:2: tests now ignore failure (|| true)" in markdown


def test_the_repository_s_workflow_counts_when_only_another_project_is_verified(
    tmp_path: Path,
) -> None:
    # A service with its own tests in svc/: the change touches its code and the root's CI.
    service = {
        "svc/pyproject.toml": '[project]\nname = "svc"\nversion = "0"\n',
        "svc/src/svc/__init__.py": "def twice(n):\n    return n * 2\n",
        "svc/tests/test_svc.py": (
            "from svc import twice\n\n\ndef test_twice():\n    assert twice(2) == 4\n"
        ),
    }
    repo = _repo(tmp_path, service)
    patch = _patch(
        repo,
        {
            "svc/src/svc/__init__.py": "def twice(n):\n    return 2 * n\n",
            ".github/workflows/ci.yml": WEAKENED,
        },
    )
    assert change_verifier.plan_projects(repo, "HEAD", patch_text=patch) == [
        ("svc", "python", "pytest")
    ]

    report = _verify(repo, tmp_path, patch)

    assert report["status"] == change_verifier.REVIEW, report["reasons"]
    [finding] = [f for f in report["findings"] if f["code"] == "ci_failure_ignored"]  # type: ignore[attr-defined]
    # The paths are the repository's, not the project's.
    assert [item.split(": ", 1)[0] for item in finding["items"]] == [
        ".github/workflows/ci.yml:19",
        ".github/workflows/ci.yml:20",
    ]
