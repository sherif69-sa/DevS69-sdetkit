"""The repository root holds exactly the entries scripts/check_repo_layout.py allows.

ci.sh, quality.sh, security.sh and `sdetkit doctor --repo` (which gate fast runs) call the
script, so a root entry that is not on ROOT_ALLOWLIST, or a listed entry that is gone, fails
them by name.
"""

from __future__ import annotations

import importlib.util
import re
import shutil
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "check_repo_layout.py"


def _layout() -> ModuleType:
    spec = importlib.util.spec_from_file_location("check_repo_layout", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


layout = _layout()
needs_git = pytest.mark.skipif(shutil.which("git") is None, reason="needs git")


def _git(root: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)


def _repo_like_sdetkit(root: Path) -> Path:
    """A git repository holding one tracked file for each allowed root entry."""

    _git(root, "init", "-q")
    for rel in layout.REQUIRED_TEMPLATES:
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text("x\n", encoding="utf-8")
    for name in layout.ROOT_ALLOWLIST:
        if (ROOT / name).is_dir():
            (root / name).mkdir(exist_ok=True)
            (root / name / "README.md").write_text("x\n", encoding="utf-8")
        else:
            (root / name).write_text("", encoding="utf-8")
    _git(root, "add", "-A")
    return root


@needs_git
def test_the_repository_root_matches_the_allowlist() -> None:
    tracked = layout.tracked_root_entries(ROOT)
    if tracked is None:
        pytest.skip("not a git checkout")
    assert layout.root_violations(tracked) == []

    proc = subprocess.run(
        [sys.executable, "scripts/check_repo_layout.py"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert "ok: repo layout invariants hold" in proc.stdout


def test_every_allowed_root_entry_says_why_it_is_there() -> None:
    assert len(layout.ROOT_ALLOWLIST) == len(set(layout.ROOT_ALLOWLIST))
    for name, reason in layout.ROOT_ALLOWLIST.items():
        assert "/" not in name, name
        assert reason.strip() and "\n" not in reason, name
        assert reason.isascii(), name


def test_the_structure_page_lists_every_root_entry() -> None:
    """docs/project-structure.md gives the same entries, one table row each, as the allowlist."""

    page = (ROOT / "docs" / "project-structure.md").read_text(encoding="utf-8")
    guide = page.split("## Root directory guide", 1)[1].split("### Prefer subdirectories", 1)[0]
    first_cells = [line.split("|")[1] for line in guide.splitlines() if line.startswith("| `")]
    named = [name.rstrip("/") for cell in first_cells for name in re.findall(r"`([^`]+)`", cell)]

    assert sorted(named) == sorted(layout.ROOT_ALLOWLIST)
    assert f"The root holds {len(layout.ROOT_ALLOWLIST)} entries" in guide


@needs_git
def test_a_root_like_sdetkit_passes(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    repo = _repo_like_sdetkit(tmp_path)

    assert layout.main(["--root", str(repo)]) == 0
    assert "ok: repo layout invariants hold" in capsys.readouterr().out


@needs_git
def test_an_extra_root_entry_fails_and_is_named(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = _repo_like_sdetkit(tmp_path)
    (repo / "notes.txt").write_text("scratch\n", encoding="utf-8")
    (repo / "build").mkdir()
    (repo / "build" / "report.json").write_text("{}\n", encoding="utf-8")
    _git(repo, "add", "-A")

    assert layout.main(["--root", str(repo)]) == 1
    err = capsys.readouterr().err
    assert "not on the root allowlist: build " in err
    assert "not on the root allowlist: notes.txt " in err
    assert "but not tracked" not in err


@needs_git
def test_a_listed_entry_that_is_gone_fails_and_is_named(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = _repo_like_sdetkit(tmp_path)
    _git(repo, "rm", "-q", "-f", "WORKFLOW.md")
    _git(repo, "rm", "-q", "-r", "-f", "tools")

    assert layout.main(["--root", str(repo)]) == 1
    err = capsys.readouterr().err
    assert "on the root allowlist but not tracked: WORKFLOW.md " in err
    assert "on the root allowlist but not tracked: tools " in err
    assert "not on the root allowlist:" not in err


@needs_git
def test_doctor_repo_names_the_entry_that_is_not_on_the_allowlist(tmp_path: Path) -> None:
    """doctor --repo, which gate fast runs, keeps the script's first line as its evidence."""

    from sdetkit import doctor

    repo = _repo_like_sdetkit(tmp_path)
    (repo / "scripts" / "check_repo_layout.py").write_text(
        SCRIPT.read_text(encoding="utf-8"), encoding="utf-8"
    )
    (repo / "scripts" / "bootstrap.sh").write_text("", encoding="utf-8")
    (repo / ".pre-commit-config.yaml").write_text(
        "- id: ruff\n- id: ruff-format\n- id: mypy\n", encoding="utf-8"
    )
    (repo / "notes.txt").write_text("scratch\n", encoding="utf-8")
    _git(repo, "add", "-A")

    evidence, missing = doctor._check_repo_readiness(repo)

    assert missing == ["scripts/check_repo_layout.py:failed"]
    messages = [item["message"] for item in evidence if item["type"] == "repo_layout"]
    assert len(messages) == 1
    assert "not on the root allowlist: notes.txt " in messages[0]


@needs_git
def test_an_untracked_root_file_is_not_counted(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = _repo_like_sdetkit(tmp_path)
    (repo / "scratch.log").write_text("local only\n", encoding="utf-8")

    assert layout.main(["--root", str(repo)]) == 0
    capsys.readouterr()


@needs_git
def test_a_missing_reference_template_fails_and_is_named(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = _repo_like_sdetkit(tmp_path)
    (repo / layout.REQUIRED_TEMPLATES[2]).unlink()

    assert layout.main(["--root", str(repo)]) == 1
    assert f"missing: {layout.REQUIRED_TEMPLATES[2]}" in capsys.readouterr().err


def test_without_git_the_allowlist_is_skipped_with_a_note(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    for rel in layout.REQUIRED_TEMPLATES:
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text("x\n", encoding="utf-8")
    (tmp_path / "notes.txt").write_text("scratch\n", encoding="utf-8")

    def no_git(*args: object, **kwargs: object) -> subprocess.CompletedProcess[bytes]:
        raise FileNotFoundError("git")

    monkeypatch.setattr(layout.subprocess, "run", no_git)

    assert layout.main(["--root", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "root allowlist was not checked" in out
    assert "ok: repo layout invariants hold" in out
