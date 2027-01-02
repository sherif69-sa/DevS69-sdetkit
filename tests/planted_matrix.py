"""The planted-defect matrix (PRODUCT_PLAN.md 3.8): proof that the front door catches everything.

One small Python project per defect, each built from the same clean base with exactly one
problem planted, and the clean base itself, which every lane must pass. Each entry names the
lane that must catch it, the statuses that count as caught, and the `rule_id` its finding has.

Entries whose lane does not exist yet, or which no lane can catch today, are listed with
`covered=False` and the reason, so the result reads "caught X of Y" honestly. Credentials and
look-alike names are assembled at run time, so this file holds none that sdetkit's own scans
would report.
"""

from __future__ import annotations

import json
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

_GIT = ["git", "-c", "user.email=planted@example.com", "-c", "user.name=planted"]
# No [project] table: the project needs no install, so `gate fast` runs its tests directly.
_PYPROJECT = (
    '[tool.pytest.ini_options]\ntestpaths = ["tests"]\n\n'
    '[tool.ruff]\nline-length = 100\n\n[tool.mypy]\nstrict = true\nfiles = ["src"]\n\n'
    "[tool.coverage.report]\nfail_under = 90\n"
)
_SOURCE = "def add(a: int, b: int) -> int:\n    return a + b\n"
_CONFTEST = (
    "import sys\nfrom pathlib import Path\n\n"
    'sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))\n'
)
_TEST = "from planted import add\n\n\ndef test_add() -> None:\n    assert add(2, 2) == 4\n"
# A CI that runs the tests and nothing else, as on click and other healthy projects: no linter or
# scanner in CI is no reason to hold a change back (Q5), so the clean project still reads SHIP.
_CI = (
    "name: ci\non: [push, pull_request]\njobs:\n  test:\n    runs-on: ubuntu-latest\n"
    "    steps:\n      - uses: actions/checkout@v4\n      - run: python -m pytest -q\n"
)
_DISCOUNT = (
    "\n\ndef discount(price: int, percent: int) -> int:\n"
    "    return price - price * percent // 100\n"
)
_DISCOUNT_TEST = (
    "from planted import discount\n\n\n"
    "def test_no_discount() -> None:\n    assert discount(100, 0) == 100\n"
)
_ORDER_DEPENDENT = (
    "STATE = {'ready': False}\n\n\n"
    "def test_setup() -> None:\n    STATE['ready'] = True\n\n\n"
    "def test_uses_setup() -> None:\n    assert STATE['ready']\n"
)
# Packaging metadata, so the project installs with `pip install .` (the install lane applies).
_PACKAGED = (
    '[build-system]\nrequires = ["setuptools>=61"]\nbuild-backend = "setuptools.build_meta"\n\n'
    '[project]\nname = "planted"\nversion = "0.1.0"\ndependencies = []\n\n'
    '[tool.setuptools.packages.find]\nwhere = ["src"]\n\n'
)
_AWS_KEY = "".join(("AKIA", "Z7Q2Z7Q2", "Z7Q2Z7Q2"))
_LOOK_ALIKE = "".join(("col", "orma"))
# A random key (32 base62 characters) and the credential names it is bound to.
_RANDOM_KEY = "".join(("Zq8vN3xW", "p4L7Rk2T", "b9Hc5Jm1", "Xy6Ft0Gd"))
_API_TOKEN = "API_" + "TO" + "KEN"
_SECRET_KEY = "SEC" + "RET_KEY"
_PW = "pass" + "word"
# A test that logs in with a password it made up: the scan lists it, as a test fixture, and does
# not count it, so the clean project stays clean.
_LOGIN_TEST = (
    f"def login(user: str, {_PW}: str) -> bool:\n"
    f"    return bool(user and {_PW})\n\n\n"
    "def test_login() -> None:\n"
    f'    assert login(user="user", {_PW}="{_PW}123")\n'
)


def _base(root: Path) -> None:
    files = {
        "pyproject.toml": _PYPROJECT,
        "src/planted/__init__.py": _SOURCE,
        "tests/conftest.py": _CONFTEST,
        "tests/test_add.py": _TEST,
        "tests/test_login.py": _LOGIN_TEST,
        "requirements.txt": "idna==3.10\n",
        ".github/workflows/ci.yml": _CI,
        ".gitignore": ".venv/\n.sdetkit/\nbuild/\n__pycache__/\n.pytest_cache/\n.ruff_cache/\n"
        ".mypy_cache/\n",
    }
    files.update({name: f"# {name}\n" for name in
                  ("SECURITY.md", "CONTRIBUTING.md", "CODE_OF_CONDUCT.md", "LICENSE")})  # fmt: skip
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


def _write(root: Path, name: str, text: str) -> None:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


@dataclass(frozen=True)
class Defect:
    id: str
    category: str
    lane: str
    plant: Callable[[Path], None] | None
    caught_as: tuple[str, ...] = ("failed",)
    rule_prefix: str = ""
    covered: bool = True
    why_not: str = ""
    # Planted as an uncommitted change on top of the clean commit (the change under review).
    uncommitted: bool = False
    # Planted in a commit on top of the clean one, then reverted: gone from the files, still in
    # the history every clone has.
    in_history: bool = False
    # Caught online only (OSV or deps.dev): the case runs with `--online`, as a network test.
    network: bool = False


def _remove(name: str) -> Callable[[Path], None]:
    return lambda root: (root / name).unlink()


DEFECTS: tuple[Defect, ...] = (
    Defect(
        "failing_test", "project checks", "project_checks",
        lambda r: _write(r, "tests/test_add.py", _TEST.replace("== 4", "== 5")),
        rule_prefix="gate_fast.pytest",
    ),
    Defect(
        "test_loading_error", "project checks", "project_checks",
        lambda r: _write(r, "tests/test_add.py", "import planted.missing_module\n\n" + _TEST),
        rule_prefix="gate_fast.pytest",
    ),
    Defect(
        "lint_error", "project checks", "project_checks",
        lambda r: _write(r, "src/planted/__init__.py", "import os\n\n\n" + _SOURCE),
        rule_prefix="gate_fast.ruff",
    ),
    Defect(
        "type_error", "project checks", "project_checks",
        lambda r: _write(r, "src/planted/__init__.py", _SOURCE + "\n\nVALUE: int = add(1, 2) + 'x'\n"),
        rule_prefix="gate_fast.mypy",
    ),
    Defect(
        "secret_in_a_file", "code security", "code_security",
        lambda r: _write(r, "web/config.js", f"export const key = '{_AWS_KEY}';\n"),
        rule_prefix="security.SEC_SECRET_PATTERN",
    ),
    Defect(
        # A random token bound to a credential name in the shipped source.
        "credential_literal_in_source", "code security", "code_security",
        lambda r: _write(r, "src/planted/client.py", f'{_API_TOKEN} = "{_RANDOM_KEY[:24]}"\n'),
        rule_prefix="security.SEC_SECRET_PATTERN",
    ),
    Defect(
        # Django's settings shape: a random SECRET_KEY, which no name guess read (SHIP until
        # 2026-12-17).
        "secret_key_in_settings", "code security", "code_security",
        lambda r: _write(r, "src/planted/settings.py", f'{_SECRET_KEY} = "{_RANDOM_KEY}"\n'),
        rule_prefix="security.SEC_SECRET_PATTERN",
    ),
    Defect(
        "dangerous_call", "code security", "code_security",
        lambda r: _write(r, "src/planted/run.py",
                         "import subprocess\n\n\ndef run(cmd: str) -> None:\n"
                         "    subprocess.call(cmd, shell=True)\n"),  # fmt: skip
        rule_prefix="security.SEC_SUBPROCESS_SHELL_TRUE",
    ),
    Defect(
        "vulnerable_pin", "dependencies", "code_security",
        lambda r: _write(r, "requirements.txt", "idna==3.10\npyyaml==5.3.1\n"),
        rule_prefix="security.SEC_DEP_VULN",
    ),
    Defect(
        "look_alike_package", "dependencies", "dependencies",
        lambda r: _write(r, "requirements.txt", f"idna==3.10\n{_LOOK_ALIKE}==0.1.0\n"),
        rule_prefix="provenance.SUSPICIOUS_NAME",
    ),
    Defect(
        "unpinned_requirement", "dependencies", "dependencies",
        lambda r: _write(r, "requirements.txt", "idna>=3\n"),
        caught_as=("review", "failed"),
        rule_prefix="provenance.UNPINNED",
    ),
    Defect(
        "disallowed_license", "dependencies", "dependencies",
        lambda r: _write(r, "requirements.txt", "idna==3.10\nPyQt5==5.15.10\n"),
        rule_prefix="provenance.LICENSE_RISK",
    ),
    Defect(
        # Nothing tests a change before it merges: a person looks (Q5); the change is not broken.
        "no_ci", "repository health", "repo_health", _remove(".github/workflows/ci.yml"),
        caught_as=("review",), rule_prefix="doctor.ci_workflows",
    ),
    Defect(
        "weakened_assertion", "test integrity", "test_integrity",
        lambda r: _write(r, "tests/test_add.py", _TEST.replace("assert add(2, 2) == 4", "assert add(2, 2)")),
        caught_as=("review", "failed"), rule_prefix="verify_change.assertions_loosened", uncommitted=True,
    ),
    Defect(
        "skipped_test", "test integrity", "test_integrity",
        lambda r: _write(r, "tests/test_add.py", "import pytest\n\n" + _TEST.replace(
            "def test_add", "@pytest.mark.skip(reason='later')\ndef test_add")),
        caught_as=("review", "failed"), rule_prefix="verify_change.skip_added", uncommitted=True,
    ),
    Defect(
        "lowered_threshold", "test integrity", "test_integrity",
        lambda r: _write(r, "pyproject.toml", (r / "pyproject.toml").read_text(encoding="utf-8")
                         .replace("fail_under = 90", "fail_under = 10")),
        caught_as=("review", "failed"), rule_prefix="verify_change.coverage_threshold_lowered",
        uncommitted=True,
    ),
    Defect(
        "secret_in_git_history", "code security", "code_security",
        lambda r: _write(r, "src/app/settings.py", f'ACCESS_KEY = "{_AWS_KEY}"\n'),
        rule_prefix="security.SEC_SECRET_IN_HISTORY", in_history=True,
    ),
    Defect(
        # A new function whose one test checks the 0% case only: `-` to `+` still passes.
        "surviving_mutant", "test strength", "test_strength",
        lambda r: (
            _write(r, "src/planted/__init__.py", _SOURCE + _DISCOUNT),
            _write(r, "tests/test_discount.py", _DISCOUNT_TEST),
        )[-1],
        caught_as=("review",), rule_prefix="test_strength.surviving_mutant", uncommitted=True,
    ),
    Defect(
        # Passes as collected; run after the other test, it fails.
        "order_dependent_test", "flakiness", "flakiness",
        lambda r: _write(r, "tests/test_state.py", _ORDER_DEPENDENT),
        caught_as=("review",), rule_prefix="flakiness.flaky_test",
    ),
    Defect(
        # The code imports idna, the package metadata does not declare it: the checkout (where
        # idna is installed) works, a fresh `pip install .` does not.
        "broken_fresh_install", "install", "install",
        lambda r: (
            _write(r, "pyproject.toml", _PACKAGED + _PYPROJECT),
            _write(r, "src/planted/__init__.py", "import idna  # noqa: F401\n\n" + _SOURCE),
        )[-1],
        rule_prefix="install.import_fails",
    ),
)  # fmt: skip


# The planted problem each language's whole front door run is given: a key with a known
# shape in a file. Code security must name it, whatever the other lanes say of it.
WHOLE_ATTACK_DEFECT = "secret_in_a_file"


def attack_release(
    root: Path, out: Path, *, online_advisories: bool = False
) -> tuple[int, dict[str, Any]]:
    """`sdetkit attack --profile release` on the project at ``root``: its exit code and its
    report. The lane-by-lane cases prove each lane; this proves the one verdict a person reads."""

    from sdetkit.front_door import attack

    rc = attack.main(
        [
            "--root",
            str(root),
            "--profile",
            "release",
            "--format",
            "json",
            "--out",
            str(out),
            *(["--online-advisories"] if online_advisories else []),
        ]
    )
    report: dict[str, Any] = json.loads(out.read_text(encoding="utf-8"))
    return rc, report


def whole_attack_problems(report: dict[str, Any]) -> dict[str, Any]:
    """The lanes of a whole run that found something, with their rules: empty on a clean project."""

    return {
        record["lane"]: [finding["rule_id"] for finding in record["findings"]]
        for record in report["lanes"]
        if record["status"] not in ("passed", "not_run")
    }


def build(root: Path, defect: Defect | None, *, base: Callable[[Path], None] | None = None) -> Path:
    """The clean base at ``root``, with ``defect`` planted (None: the clean project), committed.
    ``base`` writes another clean project (the JavaScript matrix's); default: the Python one."""

    root.mkdir(parents=True)
    (base or _base)(root)
    if defect is not None and defect.plant is None:
        raise ValueError(f"{defect.id} is not planted yet: {defect.why_not}")
    if defect is not None and not (defect.uncommitted or defect.in_history):
        assert defect.plant is not None
        defect.plant(root)
    subprocess.run([*_GIT, "init", "-q", "-b", "main"], cwd=root, check=True)
    subprocess.run([*_GIT, "add", "-A"], cwd=root, check=True)
    subprocess.run([*_GIT, "commit", "-qm", "planted"], cwd=root, check=True)
    if defect is not None and defect.uncommitted:
        assert defect.plant is not None
        defect.plant(root)
    if defect is not None and defect.in_history:
        assert defect.plant is not None
        defect.plant(root)
        subprocess.run([*_GIT, "add", "-A"], cwd=root, check=True)
        subprocess.run([*_GIT, "commit", "-qm", "settings"], cwd=root, check=True)
        subprocess.run([*_GIT, "revert", "--no-edit", "HEAD"], cwd=root, check=True,
                       capture_output=True)  # fmt: skip
    return root.resolve()
