"""Subprocess environments for tests of installed SDETKit integrations."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path


def installed_project_env() -> dict[str, str]:
    # conftest adds src to PYTHONPATH. After a wheel build, pip check can then
    # see SDETKit's egg-info in the sample project. CI also passes pytest options
    # such as -n auto that require plugins the sample does not install.
    return {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("VIRTUAL_ENV", "PYTHON", "PYTEST_"))
    }


def template_environment(tmp_path: Path, package: Path) -> dict[str, str]:
    """Give the pipeline a fresh Python on PATH and the package under test."""
    env = installed_project_env()
    # Keep the template's own arguments when the caller also sets this variable.
    env.pop("SDETKIT_ARGS", None)
    image = tmp_path / "image"
    subprocess.run([sys.executable, "-m", "venv", str(image)], check=True, env=env)
    env["PATH"] = f"{image / 'bin'}{os.pathsep}{env['PATH']}"
    # pip builds a local project in place. Parallel template jobs must not
    # clean each other's build directory or share generated metadata.
    source = tmp_path / "package"
    source.mkdir()
    for name in ("pyproject.toml", "README.md", "LICENSE"):
        shutil.copyfile(package / name, source / name)
    shutil.copytree(
        package / "src",
        source / "src",
        ignore=shutil.ignore_patterns("*.egg-info", "__pycache__", "*.pyc"),
    )
    env["SDETKIT_PACKAGE"] = str(source)
    return env
