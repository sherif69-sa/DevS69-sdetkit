"""A test failing on a clone's missing tags is traced to the clone, not the code (plan 1.3, #4).

attrs takes its version from git tags (hatch-vcs). A shallow clone has none, so the installed
version is the fallback `0.1.dev50`, and attrs' own version parser raises
`ValueError: invalid literal for int() with base 10: 'dev50'`. Doctor said "fix the ValueError
raised at src/attr/_version_info.py:48": the code is fine; the clone lacks its tags.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from sdetkit.gates.project_env import vcs_version_problem

FAILURE = (
    "src/attr/_version_info.py:48: in _from_version_string\n"
    "E   ValueError: invalid literal for int() with base 10: 'dev50'\n"
    "FAILED tests/test_packaging.py::test_import_star[attrs-root] - ValueError: in...\n"
)
HATCH_VCS = (
    '[build-system]\nrequires = ["hatchling", "hatch-vcs"]\nbuild-backend = "hatchling.build"\n\n'
    '[project]\nname = "attrs"\ndynamic = ["version"]\n\n[tool.hatch.version]\nsource = "vcs"\n'
)


def _git(root: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.email=t@t", "-c", "user.name=t", *args],
        cwd=root,
        check=True,
        capture_output=True,
    )


def _repo(root: Path, pyproject: str = HATCH_VCS, *, tag: str | None = None) -> Path:
    root.mkdir()
    (root / "pyproject.toml").write_text(pyproject, encoding="utf-8")
    _git(root, "init", "-q")
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "init")
    if tag:
        _git(root, "tag", tag)
    return root


def test_a_tagless_clone_explains_the_fallback_version(tmp_path: Path) -> None:
    root = _repo(tmp_path / "attrs")

    problem = vcs_version_problem(FAILURE, root, "0.1.dev50")

    assert problem is not None
    reason, fix = problem
    assert "0.1.dev50" in reason
    assert "no tags" in reason
    assert fix.startswith("git fetch --tags")


@pytest.mark.parametrize(
    "pyproject",
    [
        '[tool.setuptools_scm]\n\n[project]\nname = "pkg"\ndynamic = ["version"]\n',
        '[tool.pdm.version]\nsource = "scm"\n\n[project]\nname = "pkg"\ndynamic = ["version"]\n',
    ],
    ids=["setuptools-scm", "pdm"],
)
def test_other_version_from_git_tools_are_read(tmp_path: Path, pyproject: str) -> None:
    root = _repo(tmp_path / "pkg", pyproject)

    assert vcs_version_problem(FAILURE, root, "0.1.dev50") is not None


def test_a_clone_with_its_tags_is_not_this_problem(tmp_path: Path) -> None:
    root = _repo(tmp_path / "attrs", tag="25.4.0")

    assert vcs_version_problem(FAILURE, root, "0.1.dev50") is None


def test_a_static_version_is_not_this_problem(tmp_path: Path) -> None:
    root = _repo(tmp_path / "pkg", '[project]\nname = "pkg"\nversion = "1.0"\n')

    assert vcs_version_problem(FAILURE, root, "0.1.dev50") is None


def test_a_real_version_is_not_this_problem(tmp_path: Path) -> None:
    root = _repo(tmp_path / "attrs")

    assert vcs_version_problem(FAILURE, root, "25.4.0") is None


def test_a_failure_that_does_not_quote_the_version_is_the_codes(tmp_path: Path) -> None:
    root = _repo(tmp_path / "attrs")
    other = "E   AssertionError: assert 2 == 3\nFAILED tests/test_x.py::test_x - assert 2 == 3\n"

    assert vcs_version_problem(other, root, "0.1.dev50") is None
