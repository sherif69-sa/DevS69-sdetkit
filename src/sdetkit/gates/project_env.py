"""The Python environment a repository's own checks run in, and failures that belong to it.

`gate fast` used to run ruff, mypy and pytest with the interpreter SDETKit itself was
installed in. On a fresh clone of a src-layout project that interpreter has neither the
project nor its dependencies, so pytest failed with "No module named <the project>" and
the gate blamed a test file; mypy read whatever stubs that interpreter happened to have
and failed inside site-packages. Both read as NO_SHIP code failures.

This module finds the project's own interpreter (``--python``, then ``.venv`` / ``venv``
in the repository, then Poetry's or Pipenv's environment, then an activated virtualenv;
inside a pre-commit hook, the developer's interpreter on PATH rather than the hook's own
environment) and recognises failures caused by the environment rather than the code, with
the command that sets the environment up.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .._toml import loads as _toml_loads
from ..lockfiles import python_lockfiles

SDETKIT_SOURCE = "sdetkit"
TOOLS = ("ruff", "mypy", "pytest")

_SETUP_COMMANDS = {
    "uv.lock": "uv sync",
    "poetry.lock": "poetry install",
    "pdm.lock": "pdm install",
    "Pipfile.lock": "pipenv install --dev",
}
# Tools that keep the project's environment outside the repository, and how to ask for it.
# Requirement files that hold a pip project's test and development dependencies.
_DEV_REQUIREMENTS = (
    "requirements-dev.txt",
    "dev-requirements.txt",
    "requirements/dev.txt",
    "requirements-test.txt",
    "test-requirements.txt",
    "requirements-tests.txt",
    "requirements/test.txt",
    "requirements/tests.txt",
)
# Extras that, by convention, install what the tests need.
_TEST_EXTRAS = ("test", "tests", "testing", "dev")
_ENV_LOCATORS = (
    ("poetry.lock", ("poetry", "env", "info", "--executable")),
    ("Pipfile.lock", ("pipenv", "--py")),
)
_MISSING_MODULE = re.compile(r"No module named '([A-Za-z0-9_.]+)'")
_MYPY_ERROR = re.compile(r"^(?P<path>[^\s:][^:\n]*):\d+(?::\d+)?: error:", re.MULTILINE)
_INSTALLED_PACKAGE_DIRS = {"site-packages", "dist-packages"}
_PROBE = (
    "import importlib.util, sys; print(sys.prefix); "
    "print(' '.join(m for m in sys.argv[1:] if importlib.util.find_spec(m)))"
)
# Which copy of the project an interpreter imports: the installed distribution's version,
# where an editable install points, and where each top-level package resolves from.
_CHECKOUT_PROBE = """
import importlib.metadata as md, importlib.util as iu, json, sys
name, packages = sys.argv[1], sys.argv[2:]
out = {"version": None, "editable": None, "origins": {}}
try:
    dist = md.distribution(name)
except md.PackageNotFoundError:
    dist = None
if dist is not None:
    out["version"] = dist.version
    try:
        direct = json.loads(dist.read_text("direct_url.json") or "null") or {}
    except ValueError:
        direct = {}
    if (direct.get("dir_info") or {}).get("editable"):
        out["editable"] = direct.get("url")
for package in packages:
    try:
        spec = iu.find_spec(package)
    except (ImportError, ValueError):
        spec = None
    out["origins"][package] = spec.origin if spec is not None else None
print(json.dumps(out))
"""


@dataclass(frozen=True)
class ProjectPython:
    """The interpreter that runs the repository's own checks, and where it was found."""

    executable: str
    source: str
    tools: frozenset[str] = frozenset()
    note: str = ""

    @property
    def is_sdetkit(self) -> bool:
        return self.source == SDETKIT_SOURCE

    def runner(self, tool: str) -> list[str]:
        """The command prefix for a tool: the project's copy when it has one, else SDETKit's."""

        if self.is_sdetkit or tool in self.tools:
            return [self.executable, "-m", tool]
        return [sys.executable, "-m", tool]

    def as_dict(self) -> dict[str, str]:
        out = {"python": self.executable, "source": self.source}
        if self.note:
            out["note"] = self.note
        return out


def mypy_command(env: ProjectPython, args: Sequence[str]) -> list[str]:
    """mypy with `args`, checking the project's code against the project's installed packages."""

    cmd = [*env.runner("mypy"), *args]
    if cmd[0] != env.executable and not any(a.startswith("--python-executable") for a in args):
        # SDETKit's own mypy: point it at the project's interpreter.
        cmd.append(f"--python-executable={env.executable}")
    return cmd


def venv_python(venv: Path) -> Path | None:
    for rel in ("bin/python", "Scripts/python.exe", "python.exe"):
        candidate = venv / rel
        if candidate.is_file():
            return candidate
    return None


def _located_env_python(root: Path) -> tuple[str, str] | None:
    for lockfile, command in _ENV_LOCATORS:
        if not (root / lockfile).is_file() or shutil.which(command[0]) is None:
            continue
        try:
            proc = subprocess.run(
                list(command), cwd=root, capture_output=True, text=True, timeout=60, check=False
            )
        except (OSError, subprocess.SubprocessError):
            continue
        found = proc.stdout.strip().splitlines()[-1:] if proc.returncode == 0 else []
        if found and Path(found[0]).is_file():
            return found[0], command[0]
    return None


def _candidates(
    root: Path, explicit: str | None, environ: Mapping[str, str]
) -> list[tuple[str, str]]:
    if explicit:
        return [(explicit, "--python")]
    found: list[tuple[str, str]] = []
    for name in (".venv", "venv"):
        python = venv_python(root / name)
        if python is not None:
            found.append((str(python), name))
    located = _located_env_python(root) if not found else None
    if located is not None:
        found.append(located)
    active = environ.get("VIRTUAL_ENV", "")
    if active and _is_pre_commit_env(Path(active), environ):
        # pre-commit installed SDETKit in an environment of its own and pointed VIRTUAL_ENV
        # at it. The developer's interpreter is the first one on PATH outside that one.
        outside = _python_on_path(environ.get("PATH", ""), skip=Path(active))
        if outside is not None:
            found.append((outside, "PATH"))
        return found
    python = venv_python(Path(active)) if active else None
    if python is not None:
        found.append((str(python), "VIRTUAL_ENV"))
    return found


def _is_pre_commit_env(venv: Path, environ: Mapping[str, str]) -> bool:
    """A hook environment pre-commit built: it marks each one with an install-state file."""

    if not environ.get("PRE_COMMIT"):
        return False
    return any((venv / name).is_file() for name in (".install_state_v1", ".install_state_v2"))


def _python_on_path(path: str, *, skip: Path) -> str | None:
    skipped = skip.resolve()
    for entry in path.split(os.pathsep):
        if not entry:
            continue
        directory = Path(entry).resolve()
        if directory == skipped or skipped in directory.parents:
            continue
        for name in ("python3", "python"):
            found = shutil.which(name, path=str(directory))
            if found is not None:
                return found
    return None


def _probe(executable: str, root: Path) -> tuple[Path, frozenset[str]] | None:
    """The interpreter's prefix (a venv's python is a symlink to the base one) and its tools."""

    try:
        proc = subprocess.run(
            [executable, "-c", _PROBE, *TOOLS],
            cwd=root,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    lines = proc.stdout.splitlines()
    if proc.returncode != 0 or not lines:
        return None
    return Path(lines[0]).resolve(), frozenset(" ".join(lines[1:]).split())


def resolve_project_python(
    root: Path, explicit: str | None = None, environ: Mapping[str, str] | None = None
) -> ProjectPython:
    """The repository's own interpreter, falling back to the one SDETKit runs in.

    Raises ValueError when an explicit ``--python`` does not run.
    """

    env = os.environ if environ is None else environ
    own_prefix = Path(sys.prefix).resolve()
    broken: list[str] = []
    for executable, source in _candidates(root, explicit, env):
        probed = _probe(executable, root)
        if probed is None:
            if source == "--python":
                raise ValueError(f"--python {executable} did not run")
            broken.append(f"{source} ({executable})")
            continue
        if probed[0] == own_prefix:
            return ProjectPython(sys.executable, source, frozenset(TOOLS))
        return ProjectPython(executable, source, probed[1])
    note = f"ignored {', '.join(broken)}: the interpreter did not run" if broken else ""
    return ProjectPython(sys.executable, SDETKIT_SOURCE, note=note)


def setup_command(root: Path) -> str:
    """The command that creates the project's environment with its dependencies."""

    for lockfile in python_lockfiles(root):
        if lockfile in _SETUP_COMMANDS:
            return _SETUP_COMMANDS[lockfile]
    install = ".venv/bin/python -m pip install"
    dev = "".join(f" -r {rel}" for rel in _DEV_REQUIREMENTS if (root / rel).is_file())
    if (root / "pyproject.toml").is_file() or (root / "setup.py").is_file():
        extras = "" if dev else _test_extras(root)
        return f"python -m venv .venv && {install} -e .{extras}{dev}"
    if (root / "requirements.txt").is_file():
        return f"python -m venv .venv && {install} -r requirements.txt{dev}"
    return "python -m venv .venv"


def _test_extras(root: Path) -> str:
    """``[test,dev]``-style extras the project declares for its tests, or ""."""

    try:
        data = _toml_loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    project = data.get("project")
    declared = project.get("optional-dependencies") if isinstance(project, dict) else None
    names = [name for name in _TEST_EXTRAS if isinstance(declared, dict) and name in declared]
    return f"[{','.join(names)}]" if names else ""


def own_import_names(root: Path) -> set[str]:
    """Top-level import names this repository defines (src layout and flat layout)."""

    names: set[str] = set()
    for base in (root / "src", root):
        if not base.is_dir():
            continue
        for entry in base.iterdir():
            if entry.name in {"tests", "test", "conftest.py", "setup.py"}:
                continue
            if entry.is_dir() and (entry / "__init__.py").is_file():
                names.add(entry.name)
            elif base.name == "src" and entry.suffix == ".py":
                names.add(entry.stem)
    return names


def missing_tool_problem(output: str, tool: str, executable: str, env: ProjectPython) -> str | None:
    """`python -m <tool>` failing because that interpreter does not have the tool.

    The reason names the interpreter that ran the tool, why that one ran it, and what
    installing the tool there would take.
    """

    if not re.search(rf"No module named '?{re.escape(tool)}'?\s*$", output, re.MULTILINE):
        return None
    if env.is_sdetkit:
        return (
            f"{tool} is not installed in SDETKit's own interpreter ({executable}), which ran it "
            "because no environment of the project's own was found; create the project's "
            f"environment and install {tool} in it"
        )
    if executable != env.executable:
        # The project has an environment without this tool, so SDETKit's own copy ran instead.
        return (
            f"{tool} is not installed in the project's environment ({env.executable}) or in "
            f"SDETKit's own interpreter ({executable}), which ran it instead; install {tool} in "
            "the project's environment"
        )
    return (
        f"{tool} is not installed in the project's environment ({executable}), which ran it; "
        f"install {tool} in the project's environment"
    )


_FAILED_TEST = re.compile(r"^FAILED (\S+::\S+)(?: - (.*))?$", re.MULTILINE)
_IMPORT_FAILURE = re.compile(r"^(ModuleNotFoundError|ImportError)\b")


def code_failures(output: str) -> list[str]:
    """Tests pytest ran that failed for a reason other than a missing import.

    These count against the code even when another file could not load for want of a module.
    """

    return [
        match[1]
        for match in _FAILED_TEST.finditer(output)
        if not _IMPORT_FAILURE.match(match[2] or "")
    ]


def pytest_environment_problem(output: str, root: Path, env: ProjectPython) -> str | None:
    """Why pytest failing here says nothing about the code, or None when it might."""

    if code_failures(output):
        return None
    own = own_import_names(root)
    for name in _MISSING_MODULE.findall(output):
        top = name.split(".", 1)[0]
        if top in own:
            if env.is_sdetkit:
                return (
                    f"pytest could not import this project's own package '{top}': the project "
                    f"is not installed in SDETKit's own interpreter ({env.executable}), which "
                    "ran the tests because no environment of the project's own was found; "
                    "create the project's environment and install the project in it"
                )
            return (
                f"pytest could not import this project's own package '{top}': the project is "
                f"not installed in the project's environment ({env.executable}), which ran the "
                "tests; install the project in the project's environment (pip install -e .)"
            )
        if env.is_sdetkit and top not in TOOLS:
            return (
                f"pytest could not import '{top}': no environment of the project's own was "
                f"found, so the tests ran with SDETKit's own interpreter ({env.executable}), "
                "which does not have the project's dependencies; create the project's "
                "environment with its dependencies installed"
            )
    return None


def _outside_repo(path_text: str, root: Path) -> bool:
    path = Path(path_text)
    if _INSTALLED_PACKAGE_DIRS & set(path.parts):
        return True
    full = path if path.is_absolute() else root / path
    try:
        full.resolve().relative_to(root.resolve())
    except ValueError:
        return True
    return False


def mypy_environment_problem(output: str, root: Path) -> str | None:
    """Mypy errors that all sit outside the repository come from installed packages."""

    paths = [match["path"] for match in _MYPY_ERROR.finditer(output)]
    if not paths or not all(_outside_repo(path, root) for path in paths):
        return None
    files = ", ".join(dict.fromkeys(paths))
    return (
        f"mypy reported errors only in installed packages, not in this repository ({files}): "
        "it is reading an environment that is not the project's"
    )


# What hatch-vcs, setuptools-scm and PDM call a checkout with no tag to count from.
_FALLBACK_VERSION = re.compile(r"^0(?:\.0|\.1)?(?:\.0)?(?:\.(?P<dev>dev\d+))?(?:\+.*)?$")
_ERROR_LINE = re.compile(r"^E\s+(?P<exc>[A-Za-z_][\w.]*(?:Error|Exception))\b.*$", re.MULTILINE)
_FAILED_REASON = re.compile(r"^FAILED \S+ - (?P<reason>.*)$", re.MULTILINE)


def version_from_git(root: Path) -> bool:
    """Whether the project's version comes from its git tags (hatch-vcs, setuptools-scm, PDM)."""

    try:
        data = _toml_loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False

    def table(parent: object, key: str) -> dict[str, Any]:
        value = parent.get(key) if isinstance(parent, dict) else None
        return value if isinstance(value, dict) else {}

    tool = table(data, "tool")
    return (
        "setuptools_scm" in tool
        or table(table(tool, "hatch"), "version").get("source") == "vcs"
        or table(table(tool, "pdm"), "version").get("source") == "scm"
    )


def _git_text(root: Path, *args: str) -> str | None:
    try:
        completed = subprocess.run(
            ["git", *args], cwd=root, capture_output=True, text=True, timeout=30, check=False
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return completed.stdout.strip() if completed.returncode == 0 else None


def installed_version(executable: str, name: str) -> str | None:
    """The version of ``name`` installed in the interpreter at ``executable``."""

    code = "import importlib.metadata as m, sys; print(m.version(sys.argv[1]))"
    try:
        completed = subprocess.run(
            [executable, "-c", code, name], capture_output=True, text=True, timeout=60, check=False
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if completed.returncode != 0:
        return None
    return completed.stdout.strip() or None


def vcs_version_problem(output: str, root: Path, version: str | None) -> tuple[str, str] | None:
    """A test run failing on the version a clone without tags gives the project.

    The project takes its version from git tags; this clone has none (a shallow clone fetches
    no tags), so the build tool fell back to ``0.1.devN``, and the failing output quotes that
    version. Returns the reason and the command that fetches the tags and reinstalls, or None.
    Every failing test must fail the same way, so a real failure beside it still counts.
    """

    match = _FALLBACK_VERSION.match(version or "")
    if match is None or not version_from_git(root):
        return None
    quoted = [marker for marker in (version, match["dev"]) if marker and marker in output]
    if not quoted:
        return None
    if _git_text(root, "describe", "--tags", "--abbrev=0") is not None:
        return None  # the clone has a tag to count from: the version is not the fallback's
    errors = {m["exc"] for m in _ERROR_LINE.finditer(output) if any(q in m[0] for q in quoted)}
    reasons = [m["reason"] for m in _FAILED_REASON.finditer(output)]
    if reasons and not (errors and all(reason.startswith(tuple(errors)) for reason in reasons)):
        return None
    shallow = _git_text(root, "rev-parse", "--is-shallow-repository") == "true"
    fetch = "git fetch --tags --unshallow" if shallow else "git fetch --tags"
    clone = "this shallow clone has no tags" if shallow else "this clone has no tags"
    reason = (
        f"the project's version comes from its git tags and {clone}, so it was installed as "
        f"{version}, and the tests failed on that version ({quoted[-1]!r} in their output); "
        "fetch the tags and reinstall the project"
    )
    return reason, fetch


def tagless_clone_problem(output: str, root: Path, env: ProjectPython) -> tuple[str, str] | None:
    """`vcs_version_problem` for the project as installed in ``env``'s interpreter."""

    identity = project_identity(root)
    if identity is None or identity[1] is not None or not version_from_git(root):
        return None
    return vcs_version_problem(output, root, installed_version(env.executable, identity[0]))


def project_identity(root: Path) -> tuple[str, str | None] | None:
    """The project's distribution name and its static version (None when it is dynamic)."""

    try:
        data = _toml_loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    tool = data.get("tool")
    poetry = tool.get("poetry") if isinstance(tool, dict) else None
    for table in (data.get("project"), poetry):
        if not isinstance(table, dict):
            continue
        name = table.get("name")
        if isinstance(name, str) and name:
            version = table.get("version")
            dynamic = "version" in (table.get("dynamic") or [])
            return name, version if isinstance(version, str) and not dynamic else None
    return None


def _src_packages(root: Path) -> list[str]:
    src = root / "src"
    if not src.is_dir():
        return []
    return sorted(
        entry.name
        for entry in src.iterdir()
        if entry.is_dir() and (entry / "__init__.py").is_file()
    )


def _inside(path_text: str, root: Path) -> bool:
    try:
        Path(path_text).resolve().relative_to(root.resolve())
    except (OSError, ValueError):
        return False
    return True


@dataclass(frozen=True)
class CheckoutProblem:
    """The interpreter that ran the checks does not have this checkout installed.

    ``installed`` is False when the project is not installed there at all (its dependencies
    are missing too, which breaks mypy as well as pytest), and True when another copy of
    the project is installed in its place (only the tests import it).
    """

    reason: str
    installed: bool


def checkout_problem(root: Path, env: ProjectPython) -> CheckoutProblem | None:
    """Why the interpreter that ran the checks does not import this checkout, or None.

    The checkout counts as installed when the project's distribution is an editable install
    of this directory, when its version equals the checkout's static version (a wheel built
    from it), or when every src-layout package resolves inside the repository. A project
    with no name in pyproject.toml is never judged.
    """

    identity = project_identity(root)
    if identity is None:
        return None
    name, static_version = identity
    packages = _src_packages(root)
    try:
        proc = subprocess.run(
            [env.executable, "-c", _CHECKOUT_PROBE, name, *packages],
            cwd=root,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        probe = json.loads(proc.stdout) if proc.returncode == 0 else None
    except (OSError, subprocess.SubprocessError, ValueError):
        probe = None
    if not isinstance(probe, dict):
        return None
    version = probe.get("version")
    origins = probe.get("origins") or {}
    if version is None:
        if not env.is_sdetkit:
            return None
        return CheckoutProblem(
            f"{name} is not installed in SDETKit's own interpreter ({env.executable}), which "
            "ran the checks because no environment of the project's own was found, so "
            f"{name}'s dependencies are missing there; create the project's environment and "
            f"install {name} in it",
            installed=False,
        )
    editable = str(probe.get("editable") or "")
    if editable.startswith("file://") and _inside(editable[len("file://") :], root):
        return None
    if static_version is not None and version == static_version:
        return None
    elsewhere = {
        # An installed copy inside the repository's own .venv is still not the checkout.
        pkg: origin
        for pkg, origin in origins.items()
        if origin and _outside_repo(origin, root)
    }
    if not elsewhere:
        return None
    package, origin = sorted(elsewhere.items())[0]
    return CheckoutProblem(
        f"the tests imported {name} {version} installed at {origin}, not this checkout "
        f"('{package}' resolves outside the repository in {env.executable})",
        installed=True,
    )
