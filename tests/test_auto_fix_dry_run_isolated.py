"""The auto-fix dry run never touches the real files, and a restore is byte-exact (Phase 0.7).

The "dry run" ran the fix commands on the real files, then wrote back snapshots read as
text: a file the fix created stayed, and the write-back could turn LF into CRLF or back.
"""

from __future__ import annotations

import hashlib
import subprocess
import sys
from pathlib import Path

import pytest

from sdetkit import auto_fix

LF = b"def f():  \n    return 1\n"
CRLF = b"def g():  \r\n    return 2\r\n"


def _tree_hash(root: Path) -> dict[str, str]:
    return {
        path.relative_to(root).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(root.rglob("*"))
        if path.is_file() and ".git" not in path.relative_to(root).parts
    }


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    (tmp_path / "lf.py").write_bytes(LF)
    (tmp_path / "crlf.py").write_bytes(CRLF)
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run(["git", "config", "core.autocrlf", "false"], cwd=tmp_path, check=True)
    subprocess.run(["git", "add", "-A"], cwd=tmp_path, check=True)
    subprocess.run(
        ["git", "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "init"],
        cwd=tmp_path,
        check=True,
    )
    return tmp_path


def _plan(*commands: list[str], proof: list[list[str]] | None = None) -> dict[str, object]:
    return {
        "clean": False,
        "safe_to_auto_fix": True,
        "classification": "SAFE_FORMAT_ONLY",
        "affected_files": ["lf.py", "crlf.py"],
        "fix_whitespace": True,
        "commands": list(commands),
        "proof_commands": proof or [],
    }


def test_a_dry_run_leaves_the_tree_byte_identical(repo: Path) -> None:
    writes_a_file = [sys.executable, "-c", "open('created_by_fix.txt', 'w').write('x')"]
    before = _tree_hash(repo)

    result = auto_fix.execute_safe_fix(_plan(writes_a_file), root=repo, dry_run=True)

    assert _tree_hash(repo) == before
    assert not (repo / "created_by_fix.txt").exists()
    assert result["dry_run"] is True
    # The preview still shows what the fix would change.
    assert set(result["changed_files"]) == {"lf.py", "crlf.py", "created_by_fix.txt"}
    assert "-def f():  " in result["diff"]


def test_a_failed_proof_restores_the_exact_bytes(repo: Path) -> None:
    failing_proof = [[sys.executable, "-c", "raise SystemExit(1)"]]
    before = _tree_hash(repo)

    result = auto_fix.execute_safe_fix(_plan(proof=failing_proof), root=repo, dry_run=False)

    assert result["applied"] is False
    assert _tree_hash(repo) == before
    assert (repo / "lf.py").read_bytes() == LF
    assert (repo / "crlf.py").read_bytes() == CRLF


def test_the_whitespace_fix_keeps_each_line_ending(repo: Path) -> None:
    result = auto_fix.execute_safe_fix(_plan(), root=repo, dry_run=False)

    assert result["applied"] is True
    assert (repo / "lf.py").read_bytes() == b"def f():\n    return 1\n"
    assert (repo / "crlf.py").read_bytes() == b"def g():\r\n    return 2\r\n"
