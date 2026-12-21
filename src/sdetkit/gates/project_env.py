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

import fnmatch
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .._toml import loads as _toml_loads
from ..lockfiles import normalize_name, python_lockfiles
from .repo_commands import mirror_pin, requirement_name, tox_env_installs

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


# --- the command that installs a tool that is not installed ----------------------------------
#
# A missing tool used to get `setup_command`, which installs what the project's environment
# declares. On psf/requests that is requirements-dev.txt, with no ruff (ruff comes from a
# pre-commit mirror pinned at v0.16.4); on python-attrs/attrs it is `uv sync`, whose default
# dev group has no mypy (mypy comes from the dependency group of tox's mypy environment).
# Following the command came back to the same NOT_RUN. sdetkit prints the command; it installs
# nothing, so a check stays NOT_RUN until its tool really runs.

# How a package is added to the project's environment, by the tool that manages it: uv's
# environments have no pip, and Poetry's, PDM's and Pipenv's can live outside the repository.
_PIP_INSTALLS = {
    "uv.lock": "uv pip install",
    "poetry.lock": "poetry run python -m pip install",
    "pdm.lock": "pdm run python -m pip install",
    "Pipfile.lock": "pipenv run python -m pip install",
}
# A pip environment gate fast found, and the interpreter that installs into it: the active
# one is `python` (PATH: the developer's own, when SDETKit runs inside a pre-commit hook).
_SOURCE_PYTHONS = {
    ".venv": ".venv/bin/python",
    "venv": "venv/bin/python",
    "VIRTUAL_ENV": "python",
    "PATH": "python",
}


def _setup_lockfile(root: Path) -> str | None:
    """The lockfile `setup_command` follows, or None for a pip project."""

    return next((rel for rel in python_lockfiles(root) if rel in _SETUP_COMMANDS), None)


def _pip_install(root: Path, env: ProjectPython | None) -> str:
    lockfile = _setup_lockfile(root)
    if lockfile is not None:
        return _PIP_INSTALLS[lockfile]
    if env is not None and env.source == "--python":
        return f"{shlex.quote(env.executable)} -m pip install"
    python = _SOURCE_PYTHONS.get(env.source if env is not None else "", ".venv/bin/python")
    return f"{python} -m pip install"


def _read_toml(path: Path) -> dict[str, Any]:
    try:
        loaded = _toml_loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    except (OSError, UnicodeDecodeError, ValueError):
        return {}
    return loaded if isinstance(loaded, dict) else {}


def _table(parent: object, key: str) -> dict[str, Any]:
    value = parent.get(key) if isinstance(parent, dict) else None
    return value if isinstance(value, dict) else {}


def _names(specs: object) -> set[str]:
    """The normalized names a list of requirement strings installs."""

    if not isinstance(specs, list):
        return set()
    found = (requirement_name(spec) for spec in specs if isinstance(spec, str))
    return {name for name in found if name}


def _group_names(groups: Mapping[str, Any], group: str, seen: set[str] | None = None) -> set[str]:
    """What a PEP 735 dependency group installs, following its ``include-group`` entries."""

    seen = set() if seen is None else seen
    key = normalize_name(group)
    if key in seen:
        return set()
    seen.add(key)
    entries = next((v for k, v in groups.items() if normalize_name(k) == key), None)
    names = _names(entries)
    for entry in entries if isinstance(entries, list) else []:
        included = entry.get("include-group") if isinstance(entry, dict) else None
        if isinstance(included, str):
            names |= _group_names(groups, included, seen)
    return names


_REQUIREMENT_INCLUDE = re.compile(r"^(?:-r|--requirement)(?:\s*=\s*|\s+|(?=\S))(?P<path>\S+)$")
# The project itself, with its extras: `-e .[test]`, `.[dev]`.
_THE_PROJECT = re.compile(r"^(?:(?:-e|--editable)\s+)?\.(?:\[(?P<extras>[^\]]*)\])?$")


def _requirement_file_names(
    path: Path, extras: Mapping[str, Any], seen: set[Path] | None = None
) -> set[str]:
    """What a pip requirements file installs by name, through its ``-r`` includes, and the
    extras of an ``-e .[extra]`` line."""

    seen = set() if seen is None else seen
    if path in seen:
        return set()
    seen.add(path)
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return set()
    names: set[str] = set()
    for raw in text.splitlines():
        line = raw.split(" #", 1)[0].strip()
        if not line or line.startswith("#"):
            continue
        include = _REQUIREMENT_INCLUDE.match(line)
        if include is not None:
            names |= _requirement_file_names(path.parent / include["path"], extras, seen)
            continue
        project = _THE_PROJECT.match(line)
        if project is not None:
            for extra in (project["extras"] or "").split(","):
                names |= _names(extras.get(extra.strip()))
            continue
        if not line.startswith("-"):
            names |= _names([line])
    return names


def _setup_installs(root: Path, pyproject: Mapping[str, Any]) -> set[str]:
    """The packages `setup_command(root)` installs by name: the project's dependencies, the
    groups its lockfile tool installs by default, or the development requirement files and
    test extras its pip command names."""

    project = _table(pyproject, "project")
    extras = _table(project, "optional-dependencies")
    groups = _table(pyproject, "dependency-groups")
    tool = _table(pyproject, "tool")
    names = _names(project.get("dependencies"))
    lockfile = _setup_lockfile(root)
    if lockfile == "uv.lock":
        uv = _table(tool, "uv")
        default = uv.get("default-groups", ["dev"])
        selected = list(groups) if default == "all" else default
        for group in selected if isinstance(selected, list) else []:
            if isinstance(group, str):
                names |= _group_names(groups, group)
        names |= _names(uv.get("dev-dependencies"))
    elif lockfile == "poetry.lock":
        poetry = _table(tool, "poetry")
        tables = [_table(poetry, "dependencies"), _table(poetry, "dev-dependencies")]
        tables += [
            _table(group, "dependencies")
            for group in _table(poetry, "group").values()
            if isinstance(group, dict) and not group.get("optional")
        ]
        names |= {normalize_name(name) for table in tables for name in table if name != "python"}
    elif lockfile == "pdm.lock":
        for specs in _table(_table(tool, "pdm"), "dev-dependencies").values():
            names |= _names(specs)
        for group in groups:
            names |= _group_names(groups, group)
    elif lockfile == "Pipfile.lock":
        pipfile = _read_toml(root / "Pipfile")
        for key in ("packages", "dev-packages"):
            names |= {normalize_name(name) for name in _table(pipfile, key)}
    else:
        dev = [root / rel for rel in _DEV_REQUIREMENTS if (root / rel).is_file()]
        has_project = (root / "pyproject.toml").is_file() or (root / "setup.py").is_file()
        if not has_project and (root / "requirements.txt").is_file():
            dev.insert(0, root / "requirements.txt")
        for path in dev:
            names |= _requirement_file_names(path, extras)
        if has_project and not dev:
            for extra in _TEST_EXTRAS:
                names |= _names(extras.get(extra))
    return names


def _install_command(
    root: Path,
    env: ProjectPython | None,
    *,
    groups: Sequence[str] = (),
    extras: Sequence[str] = (),
    deps: Sequence[str] = (),
) -> str:
    """Install dependency groups, extras and requirement lines into the project's environment."""

    pip = _pip_install(root, env)
    parts: list[str] = []
    if _setup_lockfile(root) == "uv.lock" and (groups or extras):
        options = [*(("--group", g) for g in groups), *(("--extra", e) for e in extras)]
        parts.append(shlex.join(["uv", "sync", *(word for pair in options for word in pair)]))
    else:
        if groups:
            parts.append(" ".join([pip, *(f"--group {shlex.quote(g)}" for g in groups)]))
        if extras:
            parts.append(f"{pip} -e {shlex.quote('.[' + ','.join(extras) + ']')}")
    if deps:
        words = [
            " ".join(map(shlex.quote, dep.split())) if dep.startswith("-") else shlex.quote(dep)
            for dep in deps
        ]
        parts.append(" ".join([pip, *words]))
    return " && ".join(parts)


def _first_lister(tables: Mapping[str, Any], name: str) -> str | None:
    """The first group or extra whose own entries name the package (not through another group)."""

    return next((str(key) for key, specs in tables.items() if name in _names(specs)), None)


def tool_setup_command(root: Path, tool: str, env: ProjectPython | None = None) -> str:
    """The command that installs ``tool`` into the project's environment, from where the
    project declares it. In this order:

    1. the project's own environment setup, when it installs the tool already
       (`setup_command`: its development requirements, default dependency groups, test extras);
    2. the version the tool's pre-commit mirror pins: ``pip install ruff==0.16.4`` for
       astral-sh/ruff-pre-commit at v0.16.4, or the tag of a frozen commit rev; for
       mirrors-mypy also the stub packages the hook adds;
    3. what the tox environment that runs the tool installs: ``uv sync --group mypy`` for a
       tox env with ``dependency_groups = mypy``, its extras or its deps;
    4. the first dependency group, extra or optional Poetry group that lists the tool;
    5. otherwise the tool by name, unpinned.

    ``env`` is the environment gate fast found: a pip install goes into that one. sdetkit
    prints this command and never runs it.
    """

    pyproject = _read_toml(root / "pyproject.toml")
    name = normalize_name(tool)
    if name in _setup_installs(root, pyproject):
        return setup_command(root)
    pip = _pip_install(root, env)
    pin = mirror_pin(root, tool)
    if pin is not None:
        return " ".join([pip, shlex.quote(f"{tool}=={pin.version}"), *map(shlex.quote, pin.stubs)])
    tox = tox_env_installs(root, tool)
    if tox is not None:
        return _install_command(
            root, env, groups=tox.dependency_groups, extras=tox.extras, deps=tox.deps
        )
    group = _first_lister(_table(pyproject, "dependency-groups"), name)
    if group is not None:
        return _install_command(root, env, groups=(group,))
    extra = _first_lister(_table(_table(pyproject, "project"), "optional-dependencies"), name)
    if extra is not None:
        return _install_command(root, env, extras=(extra,))
    if _setup_lockfile(root) == "poetry.lock":
        optional = {
            key: list(_table(group, "dependencies"))
            for key, group in _table(_table(_table(pyproject, "tool"), "poetry"), "group").items()
            if isinstance(group, dict) and group.get("optional")
        }
        poetry_group = _first_lister(optional, name)
        if poetry_group is not None:
            return shlex.join(["poetry", "install", "--with", poetry_group])
    return f"{pip} {shlex.quote(tool)}"


def missing_tool_setup(root: Path, tool: str, env: ProjectPython) -> str:
    """What makes ``tool`` run here: the project's environment first when there is none
    (SDETKit's own interpreter ran the tool), then the tool, from `tool_setup_command`."""

    install = tool_setup_command(root, tool, env)
    if not env.is_sdetkit:
        return install
    return merge_setup_commands([setup_command(root), install])


def reinstall_project_command(root: Path) -> str:
    """`setup_command`, rebuilding the project itself: after the git tags are fetched, the
    project's version must be computed again.

    pip rebuilds a local project on every install. uv keeps an editable build until one of its
    cache keys changes (pyproject.toml, setup.py and setup.cfg by default, not the git tags),
    so it needs ``--reinstall-package``.
    """

    command = setup_command(root)
    identity = project_identity(root)
    if command == _SETUP_COMMANDS["uv.lock"] and identity is not None:
        return shlex.join(["uv", "sync", "--reinstall-package", identity[0]])
    return command


# --- one command for several checks that could not run ---------------------------------------

_THEN = ", then: "
# Commands that bring the environment to what the project declares. A second one of a kind
# would undo the first (`uv sync` removes what an earlier `uv sync --group mypy` installed),
# so their options are merged into one.
_SYNCS = (("uv", "sync"), ("poetry", "install"), ("pdm", "install"), ("pipenv", "install"))


def _words(command: str) -> list[str]:
    try:
        return shlex.split(command)
    except ValueError:
        return command.split()


def _chain(command: str) -> list[str]:
    """The ``&&``-joined parts of a shell command, keeping a ``( ... )`` subshell and quotes whole."""

    parts: list[str] = []
    current: list[str] = []
    depth, quote, index = 0, "", 0
    while index < len(command):
        char = command[index]
        if quote:
            quote = "" if char == quote else quote
        elif char in "'\"":
            quote = char
        elif char == "(":
            depth += 1
        elif char == ")":
            depth = max(depth - 1, 0)
        elif depth == 0 and command.startswith("&&", index):
            parts.append("".join(current).strip())
            current = []
            index += 2
            continue
        current.append(char)
        index += 1
    parts.append("".join(current).strip())
    return [part for part in parts if part]


def _setup_rank(part: str) -> int:
    """0 changes the checkout (git fetch), 1 creates the environment, 2 syncs it or installs
    the project into it, 3 adds a package to it."""

    words = _words(part)
    if words[:1] == ["git"]:
        return 0
    if words[1:3] == ["-m", "venv"]:
        return 1
    syncs = tuple(words[:2]) in _SYNCS or ("pip" in words and "-e" in words)
    return 2 if syncs else 3


def _option_groups(words: Sequence[str]) -> list[tuple[str, ...]]:
    groups: list[tuple[str, ...]] = []
    index = 0
    while index < len(words):
        word = words[index]
        takes_value = word.startswith("-") and "=" not in word and index + 1 < len(words)
        if takes_value and not words[index + 1].startswith("-"):
            groups.append((word, words[index + 1]))
            index += 2
        else:
            groups.append((word,))
            index += 1
    return groups


def _merge_syncs(parts: Sequence[str]) -> list[str]:
    """One ``uv sync`` (``poetry install``...) with the options of each, where the first was."""

    merged: list[str | tuple[str, ...]] = []
    options: dict[tuple[str, ...], list[tuple[str, ...]]] = {}
    for part in parts:
        words = _words(part)
        family = tuple(words[:2])
        if family not in _SYNCS:
            merged.append(part)
            continue
        if family not in options:
            options[family] = []
            merged.append(family)
        for group in _option_groups(words[2:]):
            if group not in options[family]:
                options[family].append(group)
    return [
        part
        if isinstance(part, str)
        else shlex.join([*part, *(word for group in options[part] for word in group)])
        for part in merged
    ]


def merge_setup_commands(commands: Sequence[str], *, rerun: str = "") -> str:
    """One command that sets up what each of ``commands`` sets up, then runs the check again.

    Each command is its setup steps joined by ``&&``, ending with the rerun
    (``python -m sdetkit gate fast``); a manual step reads ``install go 1.23 or newer, then:
    ...``. Each setup step is kept once: steps that change the checkout first (the git fetch of
    a tagless clone, before any install builds the project), then the ones that create the
    environment, sync it (one ``uv sync`` with every option) or install the project, then the
    ones that add to it. The rerun comes once, at the end: ``rerun`` when given, else the
    commands' own. One command is returned as it is.
    """

    unique = list(dict.fromkeys(command.strip() for command in commands if command.strip()))
    if len(unique) <= 1:
        return unique[0] if unique else ""
    manual: list[str] = []
    steps: list[str] = []
    found_rerun = ""
    for command in unique:
        head, then, chain = command.rpartition(_THEN)
        if then and head not in manual:
            manual.append(head)
        parts = _chain(chain)
        if parts and parts[-1].startswith("python -m sdetkit "):
            own_rerun = parts.pop()
            found_rerun = found_rerun or own_rerun
        steps += [part for part in parts if part not in steps]
    ordered = sorted(_merge_syncs(steps), key=_setup_rank)
    final = rerun or found_rerun
    chain = " && ".join([*ordered, final] if final else ordered)
    if manual:
        return f"{', '.join(manual)}{_THEN}{chain}" if chain else ", ".join(manual)
    return chain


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


def missing_tool_problem(
    output: str, tool: str, executable: str, env: ProjectPython, install: str = ""
) -> str | None:
    """`python -m <tool>` failing because that interpreter does not have the tool.

    The reason names the interpreter that ran the tool, why that one ran it, and what
    installing the tool there would take: ``install``, the command (`missing_tool_setup`),
    when the caller has it.
    """

    if not re.search(rf"No module named '?{re.escape(tool)}'?\s*$", output, re.MULTILINE):
        return None
    command = f": {install}" if install else ""
    if env.is_sdetkit:
        return (
            f"{tool} is not installed in SDETKit's own interpreter ({executable}), which ran it "
            "because no environment of the project's own was found; create the project's "
            f"environment and install {tool} in it{command}"
        )
    if executable != env.executable:
        # The project has an environment without this tool, so SDETKit's own copy ran instead.
        return (
            f"{tool} is not installed in the project's environment ({env.executable}) or in "
            f"SDETKit's own interpreter ({executable}), which ran it instead; install {tool} in "
            f"the project's environment{command}"
        )
    return (
        f"{tool} is not installed in the project's environment ({executable}), which ran it; "
        f"install {tool} in the project's environment{command}"
    )


def uninstalled_tool_problem(tool: str, env: ProjectPython, install: str) -> str:
    """The project's environment was probed and has no ``tool``, so nothing ran it."""

    return (
        f"{tool} is not installed in the project environment ({env.executable}); "
        f"install {tool} in the project's environment: {install}"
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


# A frame of a traceback pytest prints: `tests/test_add.py:1: in <module>`.
_FRAME = re.compile(r"^(?P<path>\S[^\n]*?):\d+: in \S+", re.MULTILINE)
# Files that can say a module is written by the build (a setuptools-scm `version_file`).
_BUILD_FILES = ("pyproject.toml", "setup.cfg", "setup.py", "meson.build")


def _generated(root: Path, filename: str) -> bool:
    """The build or the repository's .gitignore names ``filename``: the install writes it."""

    for rel in _BUILD_FILES:
        try:
            if filename in (root / rel).read_text(encoding="utf-8"):
                return True
        except (OSError, UnicodeDecodeError):
            continue
    try:
        ignored = (root / ".gitignore").read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        return False
    for line in (line.strip() for line in ignored):
        if not line or line.startswith(("#", "!")):
            continue
        # `src/demo/_version.py`, `*_pb2.py`: the name part is what a module file matches.
        if fnmatch.fnmatch(filename, line.rstrip("/").rsplit("/", 1)[-1]):
            return True
    return False


# What says the build compiles extension modules. Their sources can live anywhere (a C file
# under csrc/, a Rust crate, a CMake target), so a module of the package that the checkout
# lacks may be one the install builds.
_EXTENSION_PROJECT_FILES = ("Cargo.toml", "CMakeLists.txt", "meson.build")
_EXTENSION_SETUP_CALLS = (
    "Extension(",
    "ext_modules",
    "cythonize(",
    "cffi_modules",
    "rust_extensions",
)
_EXTENSION_BUILDERS = frozenset(
    {
        "cffi",
        "cython",
        "maturin",
        "meson-python",
        "nanobind",
        "pybind11",
        "scikit-build",
        "scikit-build-core",
        "setuptools-rust",
    }
)
_EXTENSION_TOOL_TABLES = ("maturin", "meson-python", "scikit-build", "setuptools-rust")


def _builds_extensions(root: Path) -> bool:
    """The project's build compiles extension modules: setuptools ``ext_modules`` (C, Cython,
    pybind11), cffi, a Rust crate (maturin, setuptools-rust), CMake or Meson."""

    if any((root / name).is_file() for name in _EXTENSION_PROJECT_FILES):
        return True
    try:
        setup_py = (root / "setup.py").read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        setup_py = ""
    if any(call in setup_py for call in _EXTENSION_SETUP_CALLS):
        return True
    pyproject = _read_toml(root / "pyproject.toml")
    requires = _table(pyproject, "build-system").get("requires")
    builders = {
        requirement_name(spec)
        for spec in (requires if isinstance(requires, list) else [])
        if isinstance(spec, str)
    }
    tool = _table(pyproject, "tool")
    return bool(
        builders & _EXTENSION_BUILDERS
        or any(key in tool for key in _EXTENSION_TOOL_TABLES)
        or _table(tool, "setuptools").get("ext-modules")
    )


def _test_imports_what_the_project_lacks(output: str, root: Path, name: str) -> bool:
    """A test file imports ``name``, a module of the project's own package that nothing provides.

    Python names a submodule only once its package loaded, so the project was importable; the
    checkout has no source of the module of any kind beside the package (``.py``, ``.pyx``,
    ``.c``, a directory), no build file or .gitignore names it as written by the install (a
    ``_version.py``), and the build compiles no extension module (whose sources can live
    anywhere: an extension that is not built yet is the environment). The import is in a test
    file: when the package's own code imports the module, the install may build it. Then the
    test's import is wrong: a code failure.
    """

    parent, _, last = name.rpartition(".")
    if not parent:
        return False
    candidates = [base.joinpath(*parent.split(".")) for base in (root / "src", root)]
    package = next((path for path in candidates if path.is_dir()), None)
    if package is None or (package / last).exists() or any(package.glob(f"{last}.*")):
        return False
    if _generated(root, f"{last}.py") or _builds_extensions(root):
        return False
    error = output.find(f"No module named '{name}'")
    frames = list(_FRAME.finditer(output, 0, max(error, 0)))
    if not frames:
        return False
    importer = Path(frames[-1]["path"])
    if not importer.is_absolute():
        importer = root / importer
    try:
        importer.resolve().relative_to(root.resolve())
    except (OSError, ValueError):
        return False
    # pytest's own names for the files it collects.
    return importer.name == "conftest.py" or any(
        fnmatch.fnmatch(importer.name, pattern) for pattern in ("test_*.py", "*_test.py")
    )


def pytest_environment_problem(output: str, root: Path, env: ProjectPython) -> str | None:
    """Why pytest failing here says nothing about the code, or None when it might."""

    if code_failures(output):
        return None
    own = own_import_names(root)
    for name in _MISSING_MODULE.findall(output):
        top = name.split(".", 1)[0]
        if top in own:
            if _test_imports_what_the_project_lacks(output, root, name):
                continue  # the test's own import is wrong: that is the code's failure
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
