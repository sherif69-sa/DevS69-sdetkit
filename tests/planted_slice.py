"""The first slice of the planted-defect matrix (PRODUCT_PLAN.md 3.8, Phase 0.8).

Three small projects, each with one planted problem that a release must not pass:

- ``failing_test``: one test asserts ``2 + 2 == 5``;
- ``secret``: a source file holds an AWS access key;
- ``missing_tool``: the project's own environment (``.venv``) has no pytest, so its tests
  cannot run.

Each is a git repository with one commit, so commands that read history or the working tree
see a clean checkout.
"""

from __future__ import annotations

import os
import subprocess
import venv
from pathlib import Path

SLICE = ("failing_test", "secret", "missing_tool")

# No [project] table: the planted project needs no install, so `gate fast` runs its tests
# (with one, it reads NOT_RUN, "planted is not installed", for a reason other than the defect).
_PYPROJECT = '[tool.pytest.ini_options]\ntestpaths = ["tests"]\n'
_SOURCE = "def add(a: int, b: int) -> int:\n    return a + b\n"
_PASSING_TEST = "from planted import add\n\n\ndef test_add() -> None:\n    assert add(2, 2) == 4\n"
_FAILING_TEST = "from planted import add\n\n\ndef test_add() -> None:\n    assert add(2, 2) == 5\n"
# Assembled so this file itself holds no key: AKIA followed by sixteen upper-case letters or digits.
_AWS_KEY = "AKIA" + "Z7Q2" * 4


def _git(root: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.email=planted@example.com", "-c", "user.name=planted", *args],
        cwd=root,
        check=True,
        capture_output=True,
    )


def build(root: Path, defect: str) -> Path:
    """Write the project with ``defect`` planted at ``root`` and commit it."""

    if defect not in SLICE:
        raise ValueError(f"unknown planted defect: {defect}")
    (root / "src" / "planted").mkdir(parents=True)
    (root / "tests").mkdir()
    (root / "pyproject.toml").write_text(_PYPROJECT, encoding="utf-8")
    (root / "src" / "planted" / "__init__.py").write_text(_SOURCE, encoding="utf-8")
    (root / "tests" / "conftest.py").write_text(
        "import sys\nfrom pathlib import Path\n\n"
        "sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))\n",
        encoding="utf-8",
    )
    test = _FAILING_TEST if defect == "failing_test" else _PASSING_TEST
    (root / "tests" / "test_add.py").write_text(test, encoding="utf-8")
    if defect == "secret":
        (root / "src" / "planted" / "settings.py").write_text(
            f'AWS_ACCESS_KEY_ID = "{_AWS_KEY}"\n', encoding="utf-8"
        )
    (root / ".gitignore").write_text(".venv/\n.sdetkit/\nbuild/\n__pycache__/\n", encoding="utf-8")
    if defect == "missing_tool":
        # The project's own interpreter, without pytest (or pip): its tests cannot run there.
        venv.EnvBuilder(with_pip=False, symlinks=os.name != "nt").create(root / ".venv")
    _git(root, "init", "-q", "-b", "main")
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "planted")
    return root


def clean_env() -> dict[str, str]:
    """The environment a person runs sdetkit in: no inherited pytest options, no virtualenv,
    and doctor's tools on (`tests/conftest.py` turns them off for the rest of the suite)."""

    env = dict(os.environ)
    for name in ("PYTEST_ADDOPTS", "VIRTUAL_ENV", "SDETKIT_DOCTOR_NO_TOOLS"):
        env.pop(name, None)
    src = Path(__file__).resolve().parents[1] / "src"
    env["PYTHONPATH"] = os.pathsep.join(filter(None, [str(src), env.get("PYTHONPATH", "")]))
    return env
