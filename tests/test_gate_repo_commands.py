"""`gate fast` runs mypy and ruff the way the repository itself runs them.

The external repository proof found two invented commands: python-attrs/attrs configures
mypy without `files` and type-checks only its `.pyi` stubs from tox, but the gate ran
`mypy src`; psf/requests excludes `tests/test_lowlevel.py` from its pre-commit
`ruff-format` hook, but the gate checked it anyway. It also suggested a pip setup without
`requirements-dev.txt`, so requests' environment had no pytest.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

from sdetkit import gate
from sdetkit.gates.gate_config import GateConfig, plan_mypy, plan_ruff
from sdetkit.gates.project_env import ProjectPython, setup_command, tool_setup_command
from sdetkit.gates.repo_commands import (
    entry_args,
    mirror_pin,
    pre_commit_files,
    pre_commit_hook,
    read_pre_commit,
    tox_env_installs,
    tox_mypy_commands,
)

PRE_COMMIT = """\
exclude: 'docs/|ext/'
repos:
- repo: https://github.com/astral-sh/ruff-pre-commit
  rev: v0.16.4
  hooks:
    - id: ruff-check
      args: [--fix]
    - id: ruff-format
      exclude: tests/test_lowlevel.py
- repo: https://github.com/pre-commit/mirrors-mypy
  rev: v2.4.0
  hooks:
    - id: mypy
      files: ^(src/|testing/)
      args: []
"""

TOX = """\
[tox]
env_list = py, 3.1{0-5}-mypy

[testenv]
commands =
    tests: pytest {posargs:-n auto}
    mypy: mypy typing_tests
    mypy: python -m mypy src/pkg/__init__.pyi {posargs}
    mypy: mypy typing_tests
    lint: mypy
"""


def _git_repo(root: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    subprocess.run(["git", "add", "-A"], cwd=root, check=True)
    return root


needs_git = pytest.mark.skipif(shutil.which("git") is None, reason="needs git")


@pytest.fixture
def requests_like(tmp_path: Path) -> Path:
    return _git_repo(
        tmp_path,
        {
            ".pre-commit-config.yaml": PRE_COMMIT,
            "pyproject.toml": '[project]\nname = "pkg"\n\n[tool.ruff]\n\n[tool.mypy]\nstrict = true\n',
            "setup.py": "",
            "src/pkg/__init__.py": "",
            "testing/test_a.py": "",
            "tests/test_lowlevel.py": "",
            "tests/test_main.py": "",
            "docs/conf.py": "",
            "README.md": "",
        },
    )


@needs_git
def test_pre_commit_selects_files_like_pre_commit(requests_like: Path) -> None:
    fmt = pre_commit_hook(requests_like, {"ruff-format"})
    mypy = pre_commit_hook(requests_like, {"mypy"})
    assert fmt is not None and mypy is not None

    assert pre_commit_files(requests_like, fmt) == (
        "setup.py",
        "src/pkg/__init__.py",
        "testing/test_a.py",
        "tests/test_main.py",
    )
    assert pre_commit_files(requests_like, mypy) == ("src/pkg/__init__.py", "testing/test_a.py")


@needs_git
def test_ruff_honours_each_hooks_exclusions(requests_like: Path) -> None:
    check = plan_ruff(requests_like, GateConfig(), command="check")
    fmt = plan_ruff(requests_like, GateConfig(), command="format")

    assert fmt.source == "pre-commit ruff-format hook"
    assert fmt.args[0] == "--force-exclude"
    assert "tests/test_lowlevel.py" not in fmt.args
    assert "tests/test_lowlevel.py" in check.args  # only the format hook excludes it
    assert "docs/conf.py" not in check.args  # the top-level exclude applies to both
    # An explicit [tool.sdetkit.gate] ruff_paths still wins.
    assert plan_ruff(requests_like, GateConfig(ruff_paths=("src",))).args == ("src",)


def test_a_hook_that_narrows_nothing_checks_the_python_files_of_the_whole_project(
    tmp_path: Path,
) -> None:
    """pallets/click: `ruff-check` and `ruff-format` hooks with no files or exclude. pre-commit
    passes them every Python file; ruff 0.17 on `.` would also reformat Markdown code blocks."""
    (tmp_path / "pyproject.toml").write_text("[tool.ruff]\n", encoding="utf-8")
    (tmp_path / "src").mkdir()
    (tmp_path / ".pre-commit-config.yaml").write_text(
        "repos:\n- repo: r\n  hooks:\n  - id: ruff-check\n  - id: ruff-format\n", encoding="utf-8"
    )

    for command, hook in (("check", "ruff-check"), ("format", "ruff-format")):
        plan = plan_ruff(tmp_path, GateConfig(), command=command)
        assert (plan.args, plan.source) == (
            ("--extend-exclude=*.md", "."),
            f"pre-commit {hook} hook",
        )


def test_without_a_ruff_hook_ruff_checks_the_whole_project(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text("[tool.ruff]\n", encoding="utf-8")
    (tmp_path / ".pre-commit-config.yaml").write_text(
        "repos:\n- repo: r\n  hooks:\n  - id: codespell\n", encoding="utf-8"
    )

    plan = plan_ruff(tmp_path, GateConfig(), command="format")
    assert (plan.args, plan.source) == ((".",), "")


@needs_git
def test_mypy_without_files_follows_the_pre_commit_hook(requests_like: Path) -> None:
    plan = plan_mypy(requests_like, GateConfig(), None)

    assert plan.source == "pre-commit mypy hook"
    assert plan.args == ("src/pkg/__init__.py", "testing/test_a.py")


# fastapi/typer: `uv run mypy typer` from a local hook. With the hook missed, the gate ran
# `mypy .` and doctor reported 13 errors in docs_src/ and scripts/, which typer never checks.
TYPER_LIKE = """\
repos:
-   repo: local
    hooks:
      - id: local-ruff-format
        entry: uv run ruff format --force-exclude --exit-non-zero-on-format
        language: unsupported
        types_or: [python, markdown]

      - id: local-mypy
        name: mypy check
        entry: uv run mypy typer
        require_serial: true
        language: unsupported
        pass_filenames: false
"""


@pytest.mark.parametrize(
    ("entry", "expected"),
    [
        ("uv run mypy typer", ("typer",)),
        ("uv run --frozen mypy src tests", ("src", "tests")),
        ("poetry run mypy .", (".",)),
        ("pdm run mypy --strict pkg", ("--strict", "pkg")),
        ("hatch run mypy", ()),
        ("python -m mypy src", ("src",)),
        ("python3 -m mypy", ()),
        ("mypy", ()),
        ("/opt/venv/bin/mypy pkg", ("pkg",)),
        ("uv run ty check typer", None),
        ("uv run ruff check", None),
        ("dmypy run -- src", None),
        ("bash -c 'mypy src'", None),
        ("uv run mypy 'unclosed", None),
    ],
)
def test_a_hook_entry_that_runs_mypy_gives_its_arguments(
    entry: str, expected: tuple[str, ...] | None
) -> None:
    assert entry_args({"id": "x", "entry": entry}, "mypy") == expected


def test_a_local_hook_that_runs_mypy_is_how_the_repository_runs_mypy(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text("[tool.mypy]\nstrict = true\n", encoding="utf-8")
    (tmp_path / ".pre-commit-config.yaml").write_text(TYPER_LIKE, encoding="utf-8")

    plan = plan_mypy(tmp_path, GateConfig(), None)

    assert (plan.args, plan.source) == (("typer",), "pre-commit local-mypy hook")


@needs_git
def test_a_local_mypy_hook_that_takes_filenames_gets_them_after_its_own_arguments(
    tmp_path: Path,
) -> None:
    """pre-commit runs `entry args files`; a local hook has no mirrors-mypy default args."""
    (tmp_path / "pyproject.toml").write_text("[tool.mypy]\n", encoding="utf-8")
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "a.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "conf.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / ".pre-commit-config.yaml").write_text(
        "repos:\n"
        "  - repo: local\n"
        "    hooks:\n"
        "      - id: typecheck\n"
        "        entry: poetry run mypy --strict\n"
        "        language: system\n"
        "        types: [python]\n"
        "        files: ^src/\n"
        "        args: [--no-incremental]\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run(["git", "add", "-A"], cwd=tmp_path, check=True)

    plan = plan_mypy(tmp_path, GateConfig(), None)

    assert (plan.args, plan.source) == (
        ("--strict", "--no-incremental", "src/a.py"),
        "pre-commit typecheck hook",
    )


def test_mypy_without_files_follows_tox(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text("[tool.mypy]\nstrict = true\n", encoding="utf-8")
    (tmp_path / "tox.ini").write_text(TOX, encoding="utf-8")
    (tmp_path / "src").mkdir()

    plan = plan_mypy(tmp_path, GateConfig(), None)

    assert tox_mypy_commands(tmp_path) == [
        ("typing_tests",),
        ("src/pkg/__init__.pyi",),
        (),
    ]
    assert (plan.source, plan.args, plan.more) == (
        "tox.ini",
        ("typing_tests",),
        (("src/pkg/__init__.pyi",),),
    )


def test_mypy_files_and_explicit_args_still_win(tmp_path: Path) -> None:
    (tmp_path / "tox.ini").write_text(TOX, encoding="utf-8")
    (tmp_path / "src").mkdir()
    (tmp_path / "pyproject.toml").write_text('[tool.mypy]\nfiles = ["src"]\n', encoding="utf-8")

    assert plan_mypy(tmp_path, GateConfig(), None).args == ()
    assert plan_mypy(tmp_path, GateConfig(mypy_args=("pkg",)), None).args == ("pkg",)

    (tmp_path / "pyproject.toml").write_text("[tool.mypy]\n", encoding="utf-8")
    (tmp_path / "tox.ini").unlink()
    assert plan_mypy(tmp_path, GateConfig(), None).args == ("src",)


def test_the_gate_runs_every_tox_mypy_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "pyproject.toml").write_text("[tool.mypy]\n", encoding="utf-8")
    (tmp_path / "tox.ini").write_text(TOX, encoding="utf-8")
    calls: list[list[str]] = []

    def fake_run(cmd: list[str], cwd: Path) -> dict[str, Any]:
        calls.append(cmd)
        return {"cmd": cmd, "rc": 0, "ok": True, "stdout": "", "stderr": ""}

    monkeypatch.setattr(gate, "_run", fake_run)
    monkeypatch.delenv("VIRTUAL_ENV", raising=False)

    rc = gate.main(["fast", "--root", str(tmp_path), "--format", "json", "--only", "mypy"])

    payload = json.loads(capsys.readouterr().out)
    assert rc == 0
    assert [cmd[3:] for cmd in calls] == [["typing_tests"], ["src/pkg/__init__.pyi"]]
    assert payload["steps"][0]["targets_from"] == "tox.ini"


@pytest.mark.parametrize(
    ("files", "expected"),
    [
        (
            {"setup.py": "", "requirements-dev.txt": ""},
            "python -m venv .venv && .venv/bin/python -m pip install -e . -r requirements-dev.txt",
        ),
        (
            {
                "pyproject.toml": "[project.optional-dependencies]\ntests = []\ndocs = []\n",
            },
            "python -m venv .venv && .venv/bin/python -m pip install -e .[tests]",
        ),
        (
            {"requirements.txt": "", "requirements/test.txt": ""},
            "python -m venv .venv && .venv/bin/python -m pip install -r requirements.txt"
            " -r requirements/test.txt",
        ),
    ],
)
def test_pip_setup_installs_the_test_dependencies(
    tmp_path: Path, files: dict[str, str], expected: str
) -> None:
    for rel, text in files.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text(text, encoding="utf-8")

    assert setup_command(tmp_path) == expected


TRICKY = """\
# leading comment
default_language_version:
  python: python3
files: '^(src|tests)/'   # only these
exclude: |
  (?x)^(
    tests/fixtures/.*|
    src/pkg/_vendor/.*
  )$
repos:
  - repo: https://github.com/astral-sh/ruff-pre-commit
    rev: "v0.16.4"
    hooks:
      - id: ruff
        args: [--fix, "--exit-non-zero-on-fix", '--ignore-words-list=inout,te']
        exclude: "^tests/data/.*\\\\.py$"
      - id: ruff-format
  - repo: https://github.com/pre-commit/mirrors-mypy
    rev: v2.4.0
    hooks:
      - name: types
        id: mypy
        args:
          - --strict
          - '--python-version=3.12'
        additional_dependencies:
          - types-requests
        files: ^src/
  - repo: local
    hooks:
    -   id: rst
        name: rst ok # not a comment inside: '#'
        entry: rst-lint
        files: ^(HOWTORELEASE.rst|README.rst)$
"""


_HOOK_KEYS = (
    "id",
    "entry",
    "files",
    "exclude",
    "args",
    "pass_filenames",
    "additional_dependencies",
)


def _yaml_view(text: str) -> dict[str, Any]:
    yaml = pytest.importorskip("yaml")
    data = yaml.safe_load(text)
    view: dict[str, Any] = {key: data[key] for key in ("files", "exclude") if key in data}
    view["hooks"] = [
        {
            # Each hook carries the repository it comes from and that repository's rev.
            **{key: str(repo[key]) for key in ("repo", "rev") if key in repo},
            **{
                key: str(hook[key]).lower() if key == "pass_filenames" else hook[key]
                for key in _HOOK_KEYS
                if key in hook
            },
        }
        for repo in data.get("repos") or []
        for hook in repo.get("hooks") or []
    ]
    return view


@pytest.mark.parametrize(
    "text",
    [
        TRICKY,
        PRE_COMMIT,
        TYPER_LIKE,
        (Path(__file__).resolve().parents[1] / ".pre-commit-config.yaml").read_text(
            encoding="utf-8"
        ),
    ],
    ids=["tricky", "requests-like", "typer-like", "this-repository"],
)
def test_the_pre_commit_reader_agrees_with_pyyaml(text: str) -> None:
    from sdetkit.gates.repo_commands import read_pre_commit

    expected = _yaml_view(text)
    got = read_pre_commit(text)
    # Block scalars keep their line breaks in YAML; the reader trims each line's indent.
    if isinstance(expected.get("exclude"), str):
        expected["exclude"] = "\n".join(line.strip() for line in expected["exclude"].splitlines())
        got["exclude"] = "\n".join(line.strip() for line in str(got.get("exclude")).splitlines())

    assert got == expected


def test_a_hook_that_takes_no_filenames_runs_its_arguments_as_is(tmp_path: Path) -> None:
    """This repository's own hook: `args: [src]` with `pass_filenames: false` is `mypy src`.

    Appending the selected files as well made mypy fail with "Duplicate module named
    'sdetkit'" during release qualification.
    """

    (tmp_path / "pyproject.toml").write_text("[tool.mypy]\nstrict = true\n[tool.ruff]\n")
    (tmp_path / "src/pkg").mkdir(parents=True)
    (tmp_path / "src/pkg/__init__.py").write_text("")
    (tmp_path / ".pre-commit-config.yaml").write_text(
        "exclude: ^docs/\n"
        "repos:\n"
        "  - repo: https://github.com/pre-commit/mirrors-mypy\n"
        "    hooks:\n"
        "      - id: mypy\n"
        "        args: [src]\n"
        "        pass_filenames: false\n"
        "        files: ^src/\n"
        "  - repo: local\n"
        "    hooks:\n"
        "      - id: ruff-format\n"
        "        pass_filenames: false\n"
    )

    mypy = plan_mypy(tmp_path, GateConfig(), None)
    fmt = plan_ruff(tmp_path, GateConfig(), command="format")

    assert (mypy.args, mypy.source) == (("src",), "pre-commit mypy hook")
    assert (fmt.args, fmt.source) == ((".",), "")


# --- where a tool that is not installed comes from --------------------------------------------
#
# A missing tool used to get the project's generic setup (`uv sync`, or `pip install -e .`
# with the development requirements). On psf/requests that reinstalls requirements-dev.txt,
# which has no ruff; on python-attrs/attrs `uv sync` installs the dev group, which has no mypy.
# Following the command came back to the same NOT_RUN.

FROZEN_SHA = "0f9d6a5ea4a2f0c5b2d1a4bd2f1b5b7f1c4d5e6f"


def _files(root: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")
    return root


def test_the_pre_commit_reader_keeps_each_hooks_repository_and_rev() -> None:
    text = (
        "repos:\n"
        "  - repo: https://github.com/astral-sh/ruff-pre-commit\n"
        f"    rev: {FROZEN_SHA}  # frozen: v0.15.9\n"
        "    hooks:\n"
        "      - id: ruff-check\n"
        "      - id: ruff-format\n"
        "  - repo: local\n"
        "    hooks:\n"
        "      - id: pylint\n"
        "        entry: pylint\n"
    )

    hooks = read_pre_commit(text)["hooks"]

    ruff = "https://github.com/astral-sh/ruff-pre-commit"
    assert [(h["id"], h["repo"], h.get("rev"), h.get("frozen")) for h in hooks] == [
        ("ruff-check", ruff, FROZEN_SHA, "v0.15.9"),
        ("ruff-format", ruff, FROZEN_SHA, "v0.15.9"),
        ("pylint", "local", None, None),
    ]


def _pre_commit(repo: str, rev: str, hook: str = "ruff-check", extra: str = "") -> str:
    return f"repos:\n  - repo: {repo}\n    rev: {rev}\n    hooks:\n      - id: {hook}\n{extra}"


@pytest.mark.parametrize(
    ("repo", "rev", "version"),
    [
        ("https://github.com/astral-sh/ruff-pre-commit", "v0.16.4", "0.16.4"),
        # `pre-commit autoupdate --freeze` pins a commit and keeps the tag in a comment.
        (
            "https://github.com/astral-sh/ruff-pre-commit",
            f"{FROZEN_SHA}  # frozen: v0.15.9",
            "0.15.9",
        ),
        # The mirror's earlier home, which GitHub still redirects to.
        ("https://github.com/charliermarsh/ruff-pre-commit.git", "'v0.1.6'", "0.1.6"),
    ],
    ids=["tag", "frozen-sha", "old-name"],
)
def test_the_mirror_rev_is_the_ruff_version_the_project_pins(
    tmp_path: Path, repo: str, rev: str, version: str
) -> None:
    _files(tmp_path, {".pre-commit-config.yaml": _pre_commit(repo, rev)})

    pin = mirror_pin(tmp_path, "ruff")

    assert pin is not None and (pin.version, pin.stubs) == (version, ())


@pytest.mark.parametrize(
    ("repo", "rev"),
    [
        # A commit with no tag beside it: the version is unknown, so none is invented.
        ("https://github.com/astral-sh/ruff-pre-commit", FROZEN_SHA),
        # Another repository's hook that happens to run ruff pins nothing about ruff.
        ("https://github.com/someone/ruff-hooks", "v0.16.4"),
        ("local", ""),
    ],
    ids=["sha-without-tag", "not-the-mirror", "local"],
)
def test_no_version_is_read_where_the_config_pins_none(tmp_path: Path, repo: str, rev: str) -> None:
    _files(tmp_path, {".pre-commit-config.yaml": _pre_commit(repo, rev)})

    assert mirror_pin(tmp_path, "ruff") is None


def test_a_mirrors_mypy_hook_pins_mypy_and_the_stub_packages_it_adds(tmp_path: Path) -> None:
    deps = (
        "        additional_dependencies:\n"
        "          - types-requests\n"
        "          - pydantic>=2\n"
        "          - django-stubs==5.0.4\n"
    )
    _files(
        tmp_path,
        {
            ".pre-commit-config.yaml": _pre_commit(
                "https://github.com/pre-commit/mirrors-mypy", "v1.13.0", "mypy", deps
            )
        },
    )

    pin = mirror_pin(tmp_path, "mypy")

    # The stubs only: the project's environment already has its own runtime packages, and
    # installing the hook's copy of one (pydantic here) could change them.
    assert pin is not None and (pin.version, pin.stubs) == (
        "1.13.0",
        ("types-requests", "django-stubs==5.0.4"),
    )
    assert mirror_pin(tmp_path, "ruff") is None


# python-attrs/attrs at cfc9a33b: mypy runs only in tox's `mypy` factor, from the `mypy`
# dependency group (through pytest-mypy-plugins). The default `dev` group has no mypy.
ATTRS_PYPROJECT = """\
[project]
name = "attrs"
dynamic = ["version"]

[dependency-groups]
tests = ["pytest", "hypothesis"]
mypy = [{ include-group = "tests" }, "pytest-mypy-plugins; python_implementation == 'CPython'"]
lint = ["ruff"]
dev = [{ include-group = "tests" }, { include-group = "lint" }, "tox"]
"""

ATTRS_TOX_INI = """\
[tox]
min_version = 4
env_list = 3.1{0-5}-tests, 3.1{0-5}-mypy

[testenv]
package = wheel
dependency_groups =
    tests: tests
    mypy: mypy
commands =
    tests: pytest {posargs:-n auto}
    mypy: mypy typing_tests
    mypy: pytest tests/test_mypy.yml
"""

ATTRS_TOOL_TOX = """
[tool.tox]
env_list = ["3.12-tests", "mypy"]

[tool.tox.env_run_base]
dependency_groups = ["tests"]
commands = [["pytest", { replace = "posargs", default = ["-n", "auto"], extend = true }]]

[tool.tox.env.mypy]
dependency_groups = ["mypy"]
commands = [["mypy", "typing_tests"], ["pytest", "tests/test_mypy.yml"]]
"""

ATTRS_TOX_TOML = """\
env_list = ["3.12-tests", "mypy"]

[env_run_base]
dependency_groups = ["tests"]
commands = [["pytest"]]

[env.mypy]
dependency_groups = ["mypy"]
commands = [["mypy", "typing_tests"]]
"""

ATTRS_LEGACY_TOX = '''
[tool.tox]
legacy_tox_ini = """
[testenv]
dependency_groups =
    mypy: mypy
commands =
    mypy: mypy typing_tests
"""
'''


@pytest.mark.parametrize(
    "files",
    [
        {"tox.ini": ATTRS_TOX_INI, "pyproject.toml": ATTRS_PYPROJECT},
        {"pyproject.toml": ATTRS_PYPROJECT + ATTRS_TOOL_TOX},
        {"tox.toml": ATTRS_TOX_TOML, "pyproject.toml": ATTRS_PYPROJECT},
        {"pyproject.toml": ATTRS_PYPROJECT + ATTRS_LEGACY_TOX},
    ],
    ids=["tox.ini", "pyproject-tool-tox", "tox.toml", "legacy_tox_ini"],
)
def test_a_tool_a_tox_env_installs_through_a_dependency_group_names_that_group(
    tmp_path: Path, files: dict[str, str]
) -> None:
    _files(tmp_path, {**files, "uv.lock": "version = 1\n"})

    assert tool_setup_command(tmp_path, "mypy") == "uv sync --group mypy"
    assert tox_env_installs(tmp_path, "mypy") is not None
    # pytest and ruff come with the default dev group (through include-group): today's command.
    assert tool_setup_command(tmp_path, "pytest") == "uv sync"
    assert tool_setup_command(tmp_path, "ruff") == "uv sync"


def test_without_uv_the_tox_group_installs_with_pip(tmp_path: Path) -> None:
    _files(tmp_path, {"tox.ini": ATTRS_TOX_INI, "pyproject.toml": ATTRS_PYPROJECT})

    assert tool_setup_command(tmp_path, "mypy") == ".venv/bin/python -m pip install --group mypy"


def test_the_tox_env_is_the_one_whose_factor_runs_the_tool(tmp_path: Path) -> None:
    _files(tmp_path, {"tox.ini": ATTRS_TOX_INI})

    mypy = tox_env_installs(tmp_path, "mypy")
    pytest_env = tox_env_installs(tmp_path, "pytest")

    assert mypy is not None and (mypy.env, mypy.dependency_groups) == ("mypy", ("mypy",))
    assert pytest_env is not None and pytest_env.dependency_groups == ("tests",)
    assert tox_env_installs(tmp_path, "ruff") is None


TOX_DEPS_AND_EXTRAS = """\
[testenv:typing]
deps =
    mypy==1.13.0
    -r {toxinidir}/requirements/typing.txt
commands = {envpython} -m mypy src

[testenv:lint]
extras = lint
commands = - ruff check .
"""


@pytest.mark.parametrize(
    ("lockfile", "mypy", "ruff"),
    [
        (
            "",
            ".venv/bin/python -m pip install mypy==1.13.0 -r ./requirements/typing.txt",
            ".venv/bin/python -m pip install -e '.[lint]'",
        ),
        (
            "uv.lock",
            "uv pip install mypy==1.13.0 -r ./requirements/typing.txt",
            "uv sync --extra lint",
        ),
    ],
    ids=["pip", "uv"],
)
def test_a_tox_env_that_installs_the_tool_through_deps_or_extras_names_them(
    tmp_path: Path, lockfile: str, mypy: str, ruff: str
) -> None:
    files = {"tox.ini": TOX_DEPS_AND_EXTRAS, "pyproject.toml": '[project]\nname = "pkg"\n'}
    _files(tmp_path, {**files, **({lockfile: "version = 1\n"} if lockfile else {})})

    assert tool_setup_command(tmp_path, "mypy") == mypy
    assert tool_setup_command(tmp_path, "ruff") == ruff


def test_a_comment_after_a_tox_value_is_not_part_of_the_command(tmp_path: Path) -> None:
    """tox drops what follows a ``#`` (unless it is written ``\\#``). Kept, the comment went
    into the quoted requirement, and pip rejected the printed command."""

    _files(
        tmp_path,
        {
            "tox.ini": "[testenv:typing]\ndeps =\n    mypy==1.13.0  # the type checker\n"
            "    types-requests # stubs\ncommands =\n    mypy src  # strict\n",
            "pyproject.toml": '[project]\nname = "pkg"\n',
        },
    )

    assert tool_setup_command(tmp_path, "mypy") == (
        ".venv/bin/python -m pip install mypy==1.13.0 types-requests"
    )


@pytest.mark.parametrize(
    "files",
    [
        {"setup.py": "", "requirements-dev.txt": "pytest\nruff>=0.5  # the linter\n"},
        {
            "setup.py": "",
            "requirements-dev.txt": "-r requirements/lint.txt\n",
            "requirements/lint.txt": "ruff==0.16.4\n",
        },
        {
            "pyproject.toml": '[project]\nname = "pkg"\n\n'
            '[project.optional-dependencies]\ntest = ["pytest", "ruff"]\n',
        },
        # The requirements file installs the project itself with an extra that lists ruff.
        {
            "pyproject.toml": '[project]\nname = "pkg"\n\n'
            '[project.optional-dependencies]\nlint = ["ruff"]\n',
            "requirements-dev.txt": "pytest\n-e .[lint]\n",
        },
        {
            "pyproject.toml": '[project]\nname = "pkg"\n\n'
            '[project.optional-dependencies]\nlint = ["ruff"]\n',
            "requirements-dev.txt": ".[lint]\n",
        },
        {
            "pyproject.toml": ATTRS_PYPROJECT,
            "uv.lock": "version = 1\n",
        },
        {
            "pyproject.toml": '[project]\nname = "pkg"\n\n[dependency-groups]\nlint = ["ruff"]\n\n'
            '[tool.uv]\ndefault-groups = ["lint"]\n',
            "uv.lock": "version = 1\n",
        },
        {
            "pyproject.toml": '[tool.poetry]\nname = "pkg"\n\n'
            '[tool.poetry.group.dev.dependencies]\nruff = "^0.5"\n',
            "poetry.lock": "",
        },
        {
            "pyproject.toml": '[project]\nname = "pkg"\n\n[tool.pdm.dev-dependencies]\n'
            'lint = ["ruff"]\n',
            "pdm.lock": "",
        },
        {"Pipfile": '[dev-packages]\nruff = "*"\n', "Pipfile.lock": "{}"},
        # The environment's own declaration wins over a pre-commit pin: that setup is what
        # the developers run, and it installs everything else too.
        {
            "setup.py": "",
            "requirements-dev.txt": "ruff\n",
            ".pre-commit-config.yaml": PRE_COMMIT,
        },
    ],
    ids=[
        "requirements-dev",
        "requirements-include",
        "test-extra",
        "requirements-editable-extra",
        "requirements-project-extra",
        "uv-dev-group",
        "uv-default-groups",
        "poetry-group",
        "pdm-dev-dependencies",
        "pipenv",
        "requirements-and-pre-commit",
    ],
)
def test_a_tool_the_environment_setup_already_installs_keeps_todays_command(
    tmp_path: Path, files: dict[str, str]
) -> None:
    _files(tmp_path, files)

    assert tool_setup_command(tmp_path, "ruff") == setup_command(tmp_path)


@pytest.mark.parametrize(
    ("files", "expected"),
    [
        ({"pyproject.toml": '[project]\nname = "pkg"\n'}, ".venv/bin/python -m pip install ruff"),
        (
            {
                "pyproject.toml": '[project]\nname = "pkg"\n\n[dependency-groups]\ndev = ["pytest"]\n',
                "uv.lock": "version = 1\n",
            },
            "uv pip install ruff",
        ),
        (
            {"pyproject.toml": '[tool.poetry]\nname = "pkg"\n', "poetry.lock": ""},
            "poetry run python -m pip install ruff",
        ),
    ],
    ids=["pip", "uv", "poetry"],
)
def test_a_tool_nothing_declares_is_installed_by_name_with_no_invented_group(
    tmp_path: Path, files: dict[str, str], expected: str
) -> None:
    _files(tmp_path, files)

    assert tool_setup_command(tmp_path, "ruff") == expected


TYPING_GROUP = '[project]\nname = "pkg"\n\n[dependency-groups]\ndev = ["pytest"]\n'


@pytest.mark.parametrize(
    ("files", "expected"),
    [
        (
            {
                "pyproject.toml": TYPING_GROUP + 'typing = ["mypy>=1"]\n',
                "uv.lock": "version = 1\n",
            },
            "uv sync --group typing",
        ),
        (
            {"pyproject.toml": TYPING_GROUP + 'typing = ["mypy>=1"]\n'},
            ".venv/bin/python -m pip install --group typing",
        ),
        (
            # A group that includes the lister is not the lister: the smaller one installs.
            {
                "pyproject.toml": TYPING_GROUP
                + 'ci = [{ include-group = "typing" }, "coverage"]\ntyping = ["mypy"]\n',
                "uv.lock": "version = 1\n",
            },
            "uv sync --group typing",
        ),
        (
            {
                "pyproject.toml": '[project]\nname = "pkg"\n\n'
                '[project.optional-dependencies]\ntyping = ["mypy"]\n',
                "uv.lock": "version = 1\n",
            },
            "uv sync --extra typing",
        ),
        (
            {
                "pyproject.toml": '[project]\nname = "pkg"\n\n'
                '[project.optional-dependencies]\ntyping = ["mypy"]\n',
            },
            ".venv/bin/python -m pip install -e '.[typing]'",
        ),
        (
            {
                "pyproject.toml": '[tool.poetry]\nname = "pkg"\n\n'
                "[tool.poetry.group.typing]\noptional = true\n\n"
                '[tool.poetry.group.typing.dependencies]\nmypy = "^1"\n',
                "poetry.lock": "",
            },
            "poetry install --with typing",
        ),
    ],
    ids=["uv-group", "pip-group", "direct-lister", "uv-extra", "pip-extra", "poetry-optional"],
)
def test_a_group_or_extra_that_lists_the_tool_is_the_one_installed(
    tmp_path: Path, files: dict[str, str], expected: str
) -> None:
    _files(tmp_path, files)

    assert tool_setup_command(tmp_path, "mypy") == expected


def test_the_install_goes_to_the_environment_gate_fast_found(tmp_path: Path) -> None:
    _files(
        tmp_path,
        {
            "pyproject.toml": '[project]\nname = "pkg"\n',
            ".pre-commit-config.yaml": PRE_COMMIT,
        },
    )

    def command(executable: str, source: str) -> str:
        return tool_setup_command(tmp_path, "ruff", ProjectPython(executable, source))

    assert command(str(tmp_path / ".venv/bin/python"), ".venv") == (
        ".venv/bin/python -m pip install ruff==0.16.4"
    )
    assert command(str(tmp_path / "venv/bin/python"), "venv") == (
        "venv/bin/python -m pip install ruff==0.16.4"
    )
    # An activated environment, or the developer's interpreter inside a pre-commit hook.
    assert command("/home/me/envs/x/bin/python", "VIRTUAL_ENV") == (
        "python -m pip install ruff==0.16.4"
    )
    assert command("/opt/py 3/bin/python3", "--python") == (
        "'/opt/py 3/bin/python3' -m pip install ruff==0.16.4"
    )
