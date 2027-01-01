"""Per-repository configuration for ``sdetkit gate fast``.

The gate enforces the policy a repository declares, not SDETKit's own
conventions. Each step resolves its command from (highest precedence first):

1. explicit CLI flags (``--pytest-args``, ``--mypy-args``, ``--full-pytest``, ``--only``),
2. ``[tool.sdetkit.gate]`` in ``pyproject.toml``,
3. auto-detection of the repository's own tool configuration.

A step whose tool the repository does not configure is skipped with a recorded
reason instead of failing with errors that have nothing to do with the change.
Selecting a step explicitly (``--only <step>``) forces it to run.
"""

from __future__ import annotations

import configparser
import json
import re
import shlex
import shutil
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from .._toml import loads as _toml_loads
from ..adoption_surface.core import walk_files
from ..repo_model import CheckScript, RepoModel, TestSuite
from .repo_commands import (
    MIRRORS_MYPY_DEFAULT_ARGS,
    entry_args,
    hook_args,
    narrows_files,
    passes_filenames,
    pre_commit_files,
    pre_commit_hook,
    tox_mypy_commands,
)

DEFAULT_DOCTOR_ARGS: tuple[str, ...] = ("--dev", "--deps", "--clean-tree")
_TEST_DIR_NAMES = ("tests", "test")


@dataclass(frozen=True)
class StepPlan:
    """Resolved arguments for one gate step, or the reason it is skipped."""

    args: tuple[str, ...] = ()
    skip_reason: str = ""
    # Further invocations after ``args`` (a repository that runs the tool more than once).
    more: tuple[tuple[str, ...], ...] = ()
    # Where the arguments came from when the repository's own configuration supplied them.
    source: str = ""

    @property
    def skipped(self) -> bool:
        return bool(self.skip_reason)


@dataclass(frozen=True)
class GateConfig:
    pytest_args: tuple[str, ...] | None = None
    mypy_args: tuple[str, ...] | None = None
    ruff_paths: tuple[str, ...] | None = None
    doctor_args: tuple[str, ...] = DEFAULT_DOCTOR_ARGS
    ci_templates: bool = False
    errors: tuple[str, ...] = field(default_factory=tuple)


def _read_pyproject(root: Path) -> dict[str, Any]:
    path = root / "pyproject.toml"
    if not path.is_file():
        return {}
    try:
        data = _toml_loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _tool_table(pyproject: dict[str, Any], *keys: str) -> dict[str, Any] | None:
    node: Any = pyproject.get("tool")
    for key in keys:
        if not isinstance(node, dict):
            return None
        node = node.get(key)
    return node if isinstance(node, dict) else None


def _str_list(raw: Any, key: str, errors: list[str]) -> tuple[str, ...] | None:
    if raw is None:
        return None
    if isinstance(raw, list) and all(isinstance(item, str) for item in raw):
        return tuple(raw)
    errors.append(f"[tool.sdetkit.gate] {key} must be a list of strings")
    return None


def load_gate_config(root: Path) -> GateConfig:
    table = _tool_table(_read_pyproject(root), "sdetkit", "gate") or {}
    errors: list[str] = []
    doctor_args = _str_list(table.get("doctor_args"), "doctor_args", errors)
    ci_templates = table.get("ci_templates", False)
    if not isinstance(ci_templates, bool):
        errors.append("[tool.sdetkit.gate] ci_templates must be a boolean")
        ci_templates = False
    return GateConfig(
        pytest_args=_str_list(table.get("pytest_args"), "pytest_args", errors),
        mypy_args=_str_list(table.get("mypy_args"), "mypy_args", errors),
        ruff_paths=_str_list(table.get("ruff_paths"), "ruff_paths", errors),
        doctor_args=doctor_args if doctor_args is not None else DEFAULT_DOCTOR_ARGS,
        ci_templates=ci_templates,
        errors=tuple(errors),
    )


def _ini_has_section(path: Path, *sections: str) -> bool:
    if not path.is_file():
        return False
    parser = configparser.ConfigParser()
    try:
        parser.read(path, encoding="utf-8")
    except (configparser.Error, UnicodeDecodeError):
        return False
    return any(parser.has_section(section) for section in sections)


def _pytest_configured(root: Path) -> bool:
    if any(
        (root / name).is_file()
        for name in ("conftest.py", "pytest.ini", ".pytest.ini", "pytest.toml", ".pytest.toml")
    ):
        return True
    if _tool_table(_read_pyproject(root), "pytest") is not None:
        return True
    if _ini_has_section(root / "setup.cfg", "tool:pytest"):
        return True
    return _ini_has_section(root / "tox.ini", "pytest")


def has_tests(root: Path) -> bool:
    return (
        any((root / name).is_dir() for name in _TEST_DIR_NAMES)
        or _pytest_configured(root)
        or any(root.glob("test_*.py"))
        or any(root.glob("*_test.py"))
    )


def ruff_configured(root: Path) -> bool:
    if (root / "ruff.toml").is_file() or (root / ".ruff.toml").is_file():
        return True
    if _tool_table(_read_pyproject(root), "ruff") is not None:
        return True
    pre_commit = root / ".pre-commit-config.yaml"
    if pre_commit.is_file():
        try:
            return "ruff" in pre_commit.read_text(encoding="utf-8")
        except OSError:
            return False
    return False


def _mypy_config(root: Path) -> tuple[bool, bool]:
    """Return ``(configured, declares_files)`` for the repository's mypy setup."""

    table = _tool_table(_read_pyproject(root), "mypy")
    if table is not None:
        return True, "files" in table
    for name, section in (("mypy.ini", "mypy"), (".mypy.ini", "mypy"), ("setup.cfg", "mypy")):
        path = root / name
        if not _ini_has_section(path, section):
            continue
        parser = configparser.ConfigParser()
        parser.read(path, encoding="utf-8")
        return True, parser.has_option(section, "files")
    return False, False


# The project's own test script, where a repository keeps the environment its tests need.
TEST_SCRIPTS = ("scripts/test.sh", "scripts/test", "scripts/tests.sh", "test.sh")
_RUNS_PYTEST = re.compile(r"(?:^|[\s;&|(])pytest\b", re.MULTILINE)
# A top-level `export NAME=value` (an indented one sits in a block that may not run) whose
# value needs no shell to compute: no `$`, backtick or escape.
_STATIC_EXPORT = re.compile(
    r"""^export\s+(?P<name>[A-Z_][A-Z0-9_]*)="""
    r"""(?:"(?P<double>[^"$`\\]*)"|'(?P<single>[^']*)'|(?P<bare>[^\s"'$`\\#;&|()]*))"""
    r"""\s*(?:#.*)?$"""
)


def project_test_env(root: Path) -> tuple[dict[str, str], str]:
    """The environment the project's own test script exports before it runs pytest.

    typer's `scripts/test.sh` sets `TERMINAL_WIDTH=3000` and `_TYPER_FORCE_DISABLE_TERMINAL=1`;
    without them its tests fail on CI. Only upper-case names with a literal value are read: a
    value the shell would compute (`$HOME/x`, a backtick) is left out, never guessed. Returns
    the variables and the script they came from, or ``({}, "")``.
    """

    for relative in TEST_SCRIPTS:
        path = root / relative
        try:
            text = path.read_text(encoding="utf-8") if path.is_file() else ""
        except (OSError, UnicodeDecodeError):
            continue
        if not _RUNS_PYTEST.search(text):
            continue
        env: dict[str, str] = {}
        for line in text.splitlines():
            match = _STATIC_EXPORT.match(line)
            if match:
                quoted = (match[group] for group in ("double", "single", "bare"))
                env[match["name"]] = next((value for value in quoted if value is not None), "")
        if env:
            return env, relative
    return {}, ""


CONTINUE_PAST_COLLECTION_ERRORS = "--continue-on-collection-errors"
_COLLECTION_INTERRUPTED = re.compile(r"Interrupted: \d+ errors? during collection")


def rerun_past_collection_errors(args: Sequence[str], output: str) -> list[str] | None:
    """The pytest arguments to run again when a loading error stopped every test, else None.

    pytest stops at a collection error before running any test, so a failing test in another
    file is never run. The re-run collects past the error; it costs nothing when there is none.
    """

    if CONTINUE_PAST_COLLECTION_ERRORS in args or not _COLLECTION_INTERRUPTED.search(output):
        return None
    return [*args, CONTINUE_PAST_COLLECTION_ERRORS]


def _only_native_tests(root: Path, model: RepoModel) -> bool:
    """A CMake project's test/ and a root helper like conanfile.py are not a Python suite."""
    if "cpp" not in model.languages or "python" in model.languages:
        return False
    if not any(suite.ecosystem == "cpp" for suite in model.test_suites):
        return False
    for filename in (*model.ci_files, *TEST_SCRIPTS):
        script = root / filename
        if script.is_file():
            try:
                if "pytest" in script.read_text(encoding="utf-8"):
                    return False
            except (OSError, UnicodeDecodeError):
                return False
    native = False
    for path in walk_files(root):
        name = path.rsplit("/", 1)[-1]
        in_tests = path.split("/", 1)[0] in _TEST_DIR_NAMES
        if name.endswith(".py") and (
            in_tests
            or name.startswith("test_")
            or name.endswith("_test.py")
            or name == "conftest.py"
        ):
            return False
        if in_tests and (name == "CMakeLists.txt" or name.endswith((".cpp", ".cc", ".cxx"))):
            native = True
    return native


def plan_pytest(
    root: Path,
    config: GateConfig,
    cli_args: str | None,
    full: bool,
    *,
    force: bool = False,
    model: RepoModel | None = None,
) -> StepPlan:
    if cli_args:
        return StepPlan(tuple(shlex.split(cli_args)))
    if full:
        return StepPlan(("-q",))
    if config.pytest_args is not None:
        return StepPlan(config.pytest_args)
    if not force and model is not None and model.other_languages and not model.has_python:
        return StepPlan(
            skip_reason="no Python detected (repository languages: "
            + ", ".join(model.other_languages)
            + ")"
        )
    if not force and model is not None and _only_native_tests(root, model):
        return StepPlan(skip_reason="native C++ tests detected without a pytest suite")
    if not force and not has_tests(root):
        return StepPlan(skip_reason="no tests detected (tests/, test/, or pytest config)")
    # The default recursive walk can import another project's tests with
    # the wrong configuration or collide with an identically named module.
    # Each workspace gets its own run. Preserve explicit root selections.
    if model and (nested := model.nested_python_suites()) and not _pytest_configured(root):
        return StepPlan(("-q", *(f"--ignore={suite.working_directory}" for suite in nested)))
    return StepPlan(("-q",))


@dataclass(frozen=True)
class ProjectPytest:
    """The project's own pytest run: its interpreter, the gate's pytest arguments and the
    variables its test script exports. gate fast's pytest step runs it as it is; flake-hunter
    adds its own options to each of its runs. Both run it again past a collection error."""

    executable: str
    args: tuple[str, ...]
    env: dict[str, str] = field(default_factory=dict)
    env_from: str = ""

    def command(self, *extra: str) -> list[str]:
        """``<python> -m pytest <args> <extra>``, with ``extra`` ahead of a ``--`` in ``args``:
        pytest reads every word after it as a path."""

        args = list(self.args)
        at = args.index("--") if "--" in args else len(args)
        return [self.executable, "-m", "pytest", *args[:at], *extra, *args[at:]]

    def past_collection_errors(self, output: str) -> ProjectPytest | None:
        """The same run past a loading error that stopped every test, or None when ``output``
        shows none."""

        args = rerun_past_collection_errors(self.args, output)
        return None if args is None else replace(self, args=tuple(args))


def project_pytest(root: Path, executable: str, plan: StepPlan) -> ProjectPytest:
    """How the project's tests run: ``plan``'s arguments, with its test script's environment."""

    env, env_from = project_test_env(root)
    return ProjectPytest(executable, plan.args, env, env_from)


def plan_suite(root: Path, suite: TestSuite) -> StepPlan:
    """Run a non-Python workspace's own test chain, or say why it cannot run here."""

    if suite.unresolved_rust_workspace and not suite.commands:
        return StepPlan(
            skip_reason=f"Cannot verify the Cargo workspace selection in {suite.unresolved_rust_workspace}"
        )
    workdir = root / suite.working_directory
    if not workdir.is_dir():
        return StepPlan(skip_reason=f"working directory {suite.working_directory} is missing")
    for argv in suite.argv():
        executable = argv[0] if argv else ""
        local = "/" in executable and (workdir / executable).is_file()
        if not executable or not (local or shutil.which(executable)):
            return StepPlan(skip_reason=f"{executable or 'command'} is not installed")
    return StepPlan(suite.commands)


def _node_dependencies_installed(root: Path, workdir: Path) -> bool:
    """A workspace that declares dependencies has them in node_modules (its own or one above it
    in the repository) or in Yarn Plug'n'Play's `.pnp.cjs`."""

    try:
        manifest = json.loads((workdir / "package.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return True
    if not isinstance(manifest, dict) or not any(
        manifest.get(key) for key in ("dependencies", "devDependencies")
    ):
        return True
    top = root.resolve()
    folder = workdir.resolve()
    while True:
        if any((folder / name).exists() for name in ("node_modules", ".pnp.cjs", ".pnp.js")):
            return True
        if folder == top or folder.parent == folder:
            return False
        folder = folder.parent


def _clippy_installed(root: Path) -> bool:
    """`cargo clippy` works: the clippy component is installed for the toolchain here."""

    try:
        done = subprocess.run(["cargo", "clippy", "--version"], cwd=root, capture_output=True,
                              text=True, timeout=60, check=False)  # fmt: skip
    except (OSError, subprocess.SubprocessError):
        return False
    return done.returncode == 0


# `rustc 1.100.1 (hash date)`, `rustc 1.102.0-nightly (hash date)`, `rustc 1.101.0-beta.3 (...)`.
_RUSTC_VERSION = re.compile(r"\brustc (?P<version>\d+\.\d+\.\d+)(?:-(?P<channel>[a-z]+))?")


def local_rust_toolchain(workdir: Path) -> tuple[str, str] | None:
    """The channel and version of the toolchain cargo runs in ``workdir`` (rustup reads the
    project's rust-toolchain file there): ``("stable", "1.100.1")``; None when rustc does not
    say."""

    try:
        done = subprocess.run(["rustc", "--version"], cwd=workdir, capture_output=True,
                              text=True, timeout=60, check=False)  # fmt: skip
    except (OSError, subprocess.SubprocessError):
        return None
    found = _RUSTC_VERSION.search(done.stdout or "")
    if done.returncode != 0 or found is None:
        return None
    return found.group("channel") or "stable", found.group("version")


def plan_check(root: Path, check: CheckScript) -> StepPlan:
    """Run a check script the project defines (lint, format, types), or say why it cannot run."""

    workdir = root / check.working_directory
    if not workdir.is_dir():
        return StepPlan(skip_reason=f"working directory {check.working_directory} is missing")
    runner = (check.argv() or [""])[0]
    if not runner or not shutil.which(runner):
        return StepPlan(skip_reason=f"{runner or 'command'} is not installed")
    if (
        check.ecosystem == "rust"
        and check.script == "cargo clippy"
        and not _clippy_installed(workdir)
    ):
        return StepPlan(skip_reason="clippy is not installed: rustup component add clippy")
    if check.ecosystem != "javascript_typescript":
        return StepPlan((check.command,))
    if not _node_dependencies_installed(root, workdir):
        return StepPlan(
            skip_reason=f"its dependencies are not installed (no node_modules): run {runner} install"
        )
    return StepPlan((check.command,))


def plan_mypy(
    root: Path, config: GateConfig, cli_args: str | None, *, force: bool = False
) -> StepPlan:
    if cli_args:
        return StepPlan(tuple(shlex.split(cli_args)))
    if config.mypy_args is not None:
        return StepPlan(config.mypy_args)
    configured, declares_files = _mypy_config(root)
    if not configured and not force:
        return StepPlan(skip_reason="mypy is not configured (pyproject [tool.mypy] or mypy.ini)")
    if declares_files:
        return StepPlan(())
    # No `files`: run mypy the way the repository runs it, before falling back to `src`.
    # The hook is mirrors-mypy's (`id: mypy`) or a local one whose entry runs mypy
    # (`entry: uv run mypy typer`); pre-commit runs `entry args [files]`.
    hook = pre_commit_hook(root, {"mypy"}, runs="mypy")
    if hook is not None:
        label = f"pre-commit {hook.get('id')} hook"
        entry = entry_args(hook, "mypy")
        # mirrors-mypy's entry is in its own repository, with default arguments of its own.
        defaults = MIRRORS_MYPY_DEFAULT_ARGS if entry is None else ()
        if not passes_filenames(hook):
            # `pass_filenames: false`: pre-commit runs the hook's arguments as they are.
            args = (*(entry or ()), *hook_args(hook, ()))
            if any(not arg.startswith("-") for arg in args):
                return StepPlan(args, source=label)
        else:
            files = pre_commit_files(root, hook)
            if files:
                return StepPlan((*(entry or ()), *hook_args(hook, defaults), *files), source=label)
    tox_commands = [args for args in tox_mypy_commands(root) if args]
    if tox_commands:
        return StepPlan(tox_commands[0], more=tuple(tox_commands[1:]), source="tox.ini")
    return StepPlan(("src",) if (root / "src").is_dir() else (".",))


_RUFF_HOOKS = {"check": {"ruff", "ruff-check"}, "format": {"ruff-format"}}


def plan_ruff(
    root: Path, config: GateConfig, *, force: bool = False, command: str = "check"
) -> StepPlan:
    if config.ruff_paths is not None:
        return StepPlan(config.ruff_paths)
    if not force and not ruff_configured(root):
        return StepPlan(skip_reason="ruff is not configured (pyproject [tool.ruff] or ruff.toml)")
    hook = pre_commit_hook(root, _RUFF_HOOKS.get(command, set()))
    if hook is not None and passes_filenames(hook):
        label = f"pre-commit {hook.get('id')} hook"
        if narrows_files(root, hook):
            # The repository's pre-commit hook excludes files: check exactly what it checks.
            files = pre_commit_files(root, hook)
            if files == ():
                return StepPlan(skip_reason=f"the {label} selects no Python files")
            if files is not None:
                return StepPlan(("--force-exclude", *files), source=label)
        else:
            # The hook gets every Python file in the project: the whole project, less the
            # Markdown that ruff 0.17 formats by default. ruff-pre-commit's hooks take only
            # Python files up to v0.15.9 (pallets/click pins it), so there the code blocks of
            # the docs are not the repository's policy. Later ruff-format hooks take Markdown
            # too: leaving it out may miss a code block, but never reports one the hook skips.
            # One argument: `--extend-exclude` takes several values and would read `.` as one.
            return StepPlan(("--extend-exclude=*.md", "."), source=label)
    # The whole project, as the repository's ruff configuration scopes it (its include,
    # exclude and extend-exclude, .gitignore and ruff's default excludes): what a bare
    # `ruff check` covers. Guessing `src` and `tests` would skip a flat-layout package.
    return StepPlan((".",))
