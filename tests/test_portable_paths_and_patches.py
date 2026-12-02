"""Paths and patches that work the same on Windows and Linux.

`safe_path` takes folder names with spaces or non-ASCII letters and Windows drive paths, and
still refuses traversal and names no file system allows. Patches keep each file's bytes (CRLF
line endings, text that is not UTF-8), so `git apply` takes them back on every platform.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import time
from pathlib import Path

import pytest

from sdetkit import change_verifier, remediation_loop
from sdetkit.security import SecurityError, safe_path
from sdetkit.utils.patchio import decode_git_output, patch_bytes, read_patch, write_patch

needs_git = pytest.mark.skipif(shutil.which("git") is None, reason="needs git")

CRLF_BEFORE = b"one\r\ntwo\r\nthree\r\n"
CRLF_AFTER = b"one\r\nTWO\r\nthree\r\n"
LATIN1_BEFORE = b"caf\xe9 = 1\n"
LATIN1_AFTER = b"caf\xe9 = 2\n"


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(
        [
            "git",
            "-c",
            "core.autocrlf=false",
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@example.invalid",
            *args,
        ],
        cwd=cwd,
        check=True,
        capture_output=True,
    )


def _repo(tmp_path: Path) -> Path:
    """A repository with a CRLF file and a Latin-1 file, stored exactly as written."""

    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / ".gitattributes").write_bytes(b"* -text\n")
    (repo / "crlf.txt").write_bytes(CRLF_BEFORE)
    (repo / "latin1.txt").write_bytes(LATIN1_BEFORE)
    _git(repo, "init", "-q")
    _git(repo, "config", "core.autocrlf", "false")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "base")
    return repo


# --- patches ----------------------------------------------------------------------------


def test_a_patch_keeps_every_byte_through_text() -> None:
    raw = b"--- a/x\r\n+++ b/x\r\n+caf\xe9\r\n+line\n"
    text = decode_git_output(raw)
    assert "\r\n" in text
    assert patch_bytes(text) == raw


def test_a_patch_file_is_written_and_read_byte_for_byte(tmp_path: Path) -> None:
    raw = b"--- a/x\n+++ b/x\n@@ -1 +1 @@\n-old\r\n+caf\xe9\r\n"
    path = tmp_path / "change.patch"
    write_patch(path, decode_git_output(raw))
    assert path.read_bytes() == raw  # no CRLF added on Windows, no CR dropped anywhere
    assert patch_bytes(read_patch(path)) == raw


@needs_git
def test_a_patch_of_crlf_and_non_utf8_files_applies_byte_for_byte(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    (repo / "crlf.txt").write_bytes(CRLF_AFTER)
    (repo / "latin1.txt").write_bytes(LATIN1_AFTER)
    patch = change_verifier.working_tree_patch(repo)
    assert "TWO\r\n" in patch
    _git(repo, "checkout", "--", ".")

    workspace = tmp_path / "work" / "clone"
    change = change_verifier.build_change(
        repo_root=repo, workspace=workspace, base="HEAD", patch_text=patch
    )

    assert (workspace / "crlf.txt").read_bytes() == CRLF_AFTER
    assert (workspace / "latin1.txt").read_bytes() == LATIN1_AFTER
    assert change["patch_sha256"] == hashlib.sha256(patch_bytes(change["diff"])).hexdigest()
    assert sorted(item["path"] for item in change["changed"]) == ["crlf.txt", "latin1.txt"]


@needs_git
def test_the_working_tree_patch_converts_line_endings_as_a_commit_would(tmp_path: Path) -> None:
    # Git for Windows checks files out with CRLF and stores them with LF (core.autocrlf=true).
    # The patch holds the one edited line, not every line of every file turned to CRLF.
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "core.autocrlf", "true")
    (repo / "a.py").write_bytes(b"x = 1\r\ny = 2\r\n")
    (repo / "untouched.py").write_bytes(b"z = 3\r\n")
    _git(repo, "-c", "core.autocrlf=true", "add", "-A")
    _git(repo, "commit", "-qm", "base")
    edited = repo / "a.py"
    edited.write_bytes(b"x = 1\r\ny = 20\r\n")
    # Older than the index git builds, so `diff --cached` reads it from the working tree.
    past = time.time() - 60
    os.utime(edited, (past, past))

    patch = change_verifier.working_tree_patch(repo)

    assert [line for line in patch.splitlines() if line.startswith("diff --git")] == [
        "diff --git a/a.py b/a.py"
    ]
    assert "-y = 2\n+y = 20\n" in patch


@needs_git
def test_the_remediation_loop_reads_git_output_byte_for_byte(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    assert remediation_loop._git(repo, "show", "HEAD:crlf.txt") == CRLF_BEFORE.decode("ascii")
    assert patch_bytes(remediation_loop._git(repo, "show", "HEAD:latin1.txt")) == LATIN1_BEFORE


# --- safe_path --------------------------------------------------------------------------


def test_safe_path_accepts_names_with_spaces_and_non_ascii_letters(tmp_path: Path) -> None:
    root = tmp_path / "My Project é"
    root.mkdir()
    resolved = root.resolve()

    assert safe_path(root, "out dir/rapport é.json") == resolved / "out dir" / "rapport é.json"
    inside = root / "build dir" / "report.json"
    assert safe_path(root, str(inside)) == inside.resolve()
    elsewhere = tmp_path / "other place" / "r.json"
    assert safe_path(root, str(elsewhere), allow_absolute=True) == elsewhere.resolve()
    assert safe_path(root, ".env") == resolved / ".env"


@pytest.mark.parametrize(
    "unsafe",
    [
        "../x",
        "a/../../b",
        "a\\..\\..\\b",
        "a/.../b",
        "a/ /b",
        "a/b:c",
        "a/b?c",
        "a/b*c",
        'a/b"c',
        "a/b<c",
        "a/b|c",
        "a/b\x01c",
        "a/b\x00c",
    ],
)
def test_safe_path_still_refuses_traversal_and_unusable_names(tmp_path: Path, unsafe: str) -> None:
    with pytest.raises(SecurityError):
        safe_path(tmp_path, unsafe)


def test_safe_path_keeps_paths_outside_the_root_out_unless_allowed(tmp_path: Path) -> None:
    root = tmp_path / "root"
    root.mkdir()
    with pytest.raises(SecurityError, match="escapes root"):
        safe_path(root, str(tmp_path / "elsewhere.txt"))


@pytest.mark.skipif(os.name != "nt", reason="Windows drive paths")
def test_safe_path_accepts_windows_drive_paths(tmp_path: Path) -> None:
    target = tmp_path / "x y" / "z.json"
    assert safe_path(tmp_path, str(target)) == target.resolve()
    assert safe_path(tmp_path, target.as_posix()) == target.resolve()
    drive = tmp_path.drive
    assert safe_path(tmp_path, f"{drive}\\", allow_absolute=True) == Path(f"{drive}/").resolve()
    with pytest.raises(SecurityError, match="invalid path segment"):
        safe_path(tmp_path, f"{drive}relative")
    with pytest.raises(SecurityError, match="unsupported absolute path format"):
        safe_path(tmp_path, "\\\\server\\share\\x", allow_absolute=True)


@pytest.mark.skipif(os.name == "nt", reason="drive paths are Windows-only")
def test_safe_path_refuses_drive_paths_off_windows(tmp_path: Path) -> None:
    with pytest.raises(SecurityError, match="unsupported absolute path format"):
        safe_path(tmp_path, "C:/Windows", allow_absolute=True)
