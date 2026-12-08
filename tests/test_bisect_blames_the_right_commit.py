"""`sdetkit bisect` blames the commit that broke the test, never one it could not test (Phase 0.9).

A commit where the test file did not exist yet read "broken" and was blamed, and when
`git worktree add` failed the hunt ran on the current files instead of that commit.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from sdetkit.flake_hunter import flaky_bisect

TARGET = "tests/test_widget.py"


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.email=t@t", "-c", "user.name=t", *args],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def _commit(repo: Path, files: dict[str, str], message: str) -> str:
    for name, text in files.items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", message)
    return _git(repo, "rev-parse", "HEAD")


@pytest.fixture
def history(tmp_path: Path) -> dict[str, str]:
    """good -> two commits without the test -> the test arrives broken -> two more commits."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    shas = {"good": _commit(repo, {"app.py": "VALUE = 1\n"}, "base")}
    shas["before_1"] = _commit(repo, {"app.py": "VALUE = 2\n"}, "unrelated 1")
    shas["before_2"] = _commit(repo, {"README.md": "# app\n"}, "unrelated 2")
    shas["culprit"] = _commit(
        repo, {TARGET: "def test_widget():\n    assert 2 + 2 == 5\n"}, "add the widget test"
    )
    shas["after_1"] = _commit(repo, {"app.py": "VALUE = 3\n"}, "unrelated 3")
    shas["after_2"] = _commit(repo, {"README.md": "# app v2\n"}, "unrelated 4")
    shas["root"] = str(repo)
    return shas


def test_a_test_added_mid_range_blames_the_commit_that_added_it(history: dict[str, str]) -> None:
    report = flaky_bisect.bisect_flaky_test(
        Path(history["root"]), TARGET, good_ref=history["good"], runs=1, timeout=120
    )

    assert report["verdict"] == "ATTRIBUTED"
    assert report["culprit_commit"]["full_sha"] == history["culprit"]
    by_commit = {item["commit"]: item for item in report["history"]}
    for key in ("before_1", "before_2"):
        item = by_commit.get(history[key][:8])
        if item is not None:
            assert item["verdict"] == "not_run"
            assert "not present" in item["reason"]


def test_a_failed_checkout_never_produces_a_culprit(
    history: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    real_git = flaky_bisect._git_cmd

    def no_worktrees(root: Path, args: list[str]) -> str:
        if args[:2] == ["worktree", "add"]:
            return ""  # the checkout fails: no directory appears
        return real_git(root, args)

    hunted: list[Path] = []

    def hunt(root: Path, **_kwargs: object) -> dict[str, object]:
        hunted.append(root)
        return {"verdict": "broken", "flake_rate": 100.0}

    monkeypatch.setattr(flaky_bisect, "_git_cmd", no_worktrees)
    monkeypatch.setattr(flaky_bisect, "hunt_flakes", hunt)
    report = flaky_bisect.bisect_flaky_test(
        Path(history["root"]), TARGET, good_ref=history["good"], runs=1
    )

    # The current files hold the broken test; they must never stand in for a commit.
    assert hunted == []
    assert report["verdict"] == "NOT_RUN"
    assert report["culprit_commit"] is None
    assert all(item["verdict"] == "not_run" for item in report["history"])
    assert flaky_bisect.render_bisect_markdown(report)
