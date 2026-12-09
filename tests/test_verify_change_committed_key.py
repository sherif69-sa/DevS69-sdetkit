"""`verify change` fails a change that commits a credential (Phase 0.8 follow-up).

Its tests can all pass, but a change that adds an AWS key, a GitHub token or a private key
must not read VERIFIED (SHIP): the key is published the moment the change merges.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from sdetkit import change_verifier

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="needs git")

# Assembled so this file holds no key.
AWS_KEY = "AKIA" + "Z7Q2" * 4
SOURCE = "def add(a, b):\n    return a + b\n"
TEST = "from calc import add\n\n\ndef test_add():\n    assert add(2, 3) == 5\n"


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    ).stdout


def _repo(tmp_path: Path, files: dict[str, str]) -> Path:
    repo = tmp_path / "repo"
    for path, text in {
        "src/calc/__init__.py": SOURCE,
        "tests/test_calc.py": TEST,
        "pyproject.toml": '[project]\nname = "calc"\nversion = "0"\n',
        **files,
    }.items():
        (repo / path).parent.mkdir(parents=True, exist_ok=True)
        (repo / path).write_text(text, encoding="utf-8")
    _git(repo, "init", "-q")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "base")
    return repo


def _patch(repo: Path, files: dict[str, str]) -> str:
    """The change as a patch, new files included; the tree is put back afterwards."""

    for path, text in files.items():
        (repo / path).parent.mkdir(parents=True, exist_ok=True)
        (repo / path).write_text(text, encoding="utf-8")
    _git(repo, "add", "-A")
    diff = _git(repo, "diff", "--cached")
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


def test_a_change_that_adds_a_key_fails_though_its_tests_pass(tmp_path: Path) -> None:
    repo = _repo(tmp_path, {})
    settings = f'REGION = "eu-west-1"\nAWS_ACCESS_KEY_ID = "{AWS_KEY}"\n'

    report = _verify(repo, tmp_path, _patch(repo, {"src/calc/settings.py": settings}))

    assert report["status"] == change_verifier.FAILED, report["reasons"]
    assert report["verdict"]["decision"] == "NO_SHIP"  # type: ignore[index]
    [finding] = [f for f in report["findings"] if f["code"] == "credential_added"]  # type: ignore[attr-defined]
    assert finding["blocking"] is True
    assert finding["items"] == ["src/calc/settings.py:2 (Potential AWS access key)"]
    assert str(report["reasons"][0]).startswith("credential_added")  # type: ignore[index]
    # The report names where the key is, never the key.
    out = tmp_path / "out"
    for written in out.rglob("*"):
        if written.is_file() and written.suffix in {".json", ".md", ".txt"}:
            assert AWS_KEY not in written.read_text(encoding="utf-8", errors="replace"), written


def test_a_key_the_change_did_not_add_is_not_blamed_on_it(tmp_path: Path) -> None:
    settings = f'AWS_ACCESS_KEY_ID = "{AWS_KEY}"\n'
    repo = _repo(tmp_path, {"src/calc/settings.py": settings})

    patch = _patch(repo, {"src/calc/settings.py": 'REGION = "eu-west-1"\n' + settings})
    report = _verify(repo, tmp_path, patch)

    assert report["status"] == change_verifier.VERIFIED, report["reasons"]
    assert "credential_added" not in [f["code"] for f in report["findings"]]  # type: ignore[attr-defined]


def test_a_name_that_looks_like_a_credential_is_not_one(tmp_path: Path) -> None:
    repo = _repo(tmp_path, {})
    settings = "pass" + "word = get_password_from_environment()\n"

    report = _verify(repo, tmp_path, _patch(repo, {"src/calc/settings.py": settings}))

    assert report["status"] == change_verifier.VERIFIED, report["reasons"]
