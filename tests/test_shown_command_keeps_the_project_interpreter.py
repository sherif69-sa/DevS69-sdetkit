"""A shown command names the project's interpreter, relative to the project (plan 1.4, #7).

`_display` followed the link of the venv's python. A venv made from the `python` on PATH
links to it, so the command read `python -m pytest -q`, which runs outside the project's
environment; a venv made from another interpreter showed that machine's absolute path.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from sdetkit import doctor_tools
from sdetkit.doctor_tools import _display


def _symlink_or_skip(link: Path, target: Path) -> None:
    link.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.symlink(target, link)
    except (OSError, NotImplementedError):
        pytest.skip("this machine cannot make symbolic links")


def test_a_venv_python_linking_to_the_path_python_stays_the_venvs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "project"
    venv_python = root / ".venv" / "bin" / "python"
    _symlink_or_skip(venv_python, Path(sys.executable))
    monkeypatch.setattr(doctor_tools, "_python_on_path", lambda: sys.executable)

    shown = _display([str(venv_python), "-m", "pytest", "-q"], root)

    assert shown == [".venv/bin/python", "-m", "pytest", "-q"]


def test_a_venv_python_linking_outside_shows_no_machine_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "project"
    venv_python = root / ".venv" / "bin" / "python"
    _symlink_or_skip(venv_python, Path(sys.executable))
    monkeypatch.setattr(doctor_tools, "_python_on_path", lambda: "")

    shown = _display([str(venv_python), "-m", "mypy", "."], root)

    assert shown[0] == ".venv/bin/python"


def test_the_python_on_path_still_reads_python(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(doctor_tools, "_python_on_path", lambda: sys.executable)

    assert _display([sys.executable, "-m", "pytest"], tmp_path / "project")[0] == "python"


def test_an_interpreter_file_inside_the_project_is_shown_relative(tmp_path: Path) -> None:
    root = tmp_path / "project"
    python = root / ".venv" / "Scripts" / "python.exe"
    python.parent.mkdir(parents=True)
    python.write_bytes(b"")

    assert _display([str(python), "-m", "pytest"], root)[0] == ".venv/Scripts/python.exe"
