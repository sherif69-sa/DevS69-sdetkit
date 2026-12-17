"""How a repository itself runs a check, read from its pre-commit and tox configuration.

The gate prefers a repository's declared policy to SDETKit's defaults. When mypy is
configured without ``files`` the gate used to run ``mypy src``, a command some projects
never run (python-attrs/attrs type-checks only its ``.pyi`` stubs, from tox); and it ran
``ruff format --check`` over ``src`` and ``tests`` even when the repository's pre-commit
hook excludes a file (psf/requests excludes ``tests/test_lowlevel.py``). These helpers
recover the repository's own invocation instead, and where the repository gets a tool from:
the version its pre-commit mirror pins, and what the tox environment that runs it installs.
"""

from __future__ import annotations

import configparser
import re
import shlex
import subprocess
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .._toml import loads as _toml_loads
from ..lockfiles import normalize_name

PYTHON_SUFFIXES = (".py", ".pyi")
# mirrors-mypy runs with these arguments unless the hook sets its own.
MIRRORS_MYPY_DEFAULT_ARGS = ("--ignore-missing-imports", "--scroll-output")

_TOX_MYPY = re.compile(r"^(?:[\w.,{}!-]+:\s+)?(?:python\s+-m\s+)?mypy(?:\s+(?P<args>.*))?$")
_POSARGS = re.compile(r"\{posargs(?::(?P<default>[^}]*))?\}")


_KEY = re.compile(r"^(?P<indent>\s*)(?P<dash>-\s+)?(?P<key>[A-Za-z_][\w-]*):(?:\s+(?P<value>.*))?$")
_PRE_COMMIT_KEYS = {
    "files",
    "exclude",
    "args",
    "id",
    "entry",
    "pass_filenames",
    "additional_dependencies",
    # A repository entry's own keys: each hook carries them from the entry it belongs to.
    "repo",
    "rev",
}
_REPO_KEYS = ("repo", "rev", "frozen")
# `pre-commit autoupdate --freeze` pins a commit and keeps the tag it stands for in a comment.
_FROZEN = re.compile(r"#\s*frozen:\s*(?P<tag>\S+)")


def _unquote(text: str) -> str:
    text = text.strip()
    if len(text) >= 2 and text[0] == text[-1] == "'":
        return text[1:-1].replace("''", "'")
    if len(text) >= 2 and text[0] == text[-1] == '"':
        inner = text[1:-1]
        return re.sub(r'\\([\\"])', r"\1", inner)
    return text


def _strip_comment(text: str) -> str:
    quote = ""
    for index, char in enumerate(text):
        if quote:
            quote = "" if char == quote else quote
        elif char in "'\"":
            quote = char
        elif char == "#" and (index == 0 or text[index - 1].isspace()):
            return text[:index].rstrip()
    return text.rstrip()


def _flow_list(text: str) -> list[str]:
    """Split ``[a, 'b,c', "d"]`` on the commas that are outside quotes."""

    items: list[str] = []
    current, quote = "", ""
    for char in text.strip()[1:-1]:
        if quote:
            quote = "" if char == quote else quote
        elif char in "'\"":
            quote = char
        elif char == ",":
            items.append(current)
            current = ""
            continue
        current += char
    items.append(current)
    return [_unquote(item) for item in items if item.strip()]


def read_pre_commit(text: str) -> dict[str, Any]:
    """The parts of a pre-commit config the gate reads, without a YAML dependency.

    Returns the top-level ``files``/``exclude`` and a ``hooks`` list of dicts with each
    hook's ``id``, ``entry``, ``files``, ``exclude``, ``args``, ``pass_filenames`` and
    ``additional_dependencies``, and the ``repo`` and ``rev`` of the repository entry it
    belongs to (``frozen``: the tag a ``# frozen: v1.2`` comment beside a commit rev names).
    Block scalars (``|``, ``>``), flow and block lists, quoting and comments are handled;
    anything else is ignored.
    """

    lines = text.splitlines()
    top: dict[str, Any] = {}
    hooks: list[dict[str, Any]] = []
    # Each list item with the item it is nested in: a hook belongs to a repository entry.
    owners: list[tuple[dict[str, Any], dict[str, Any] | None]] = []
    open_items: list[tuple[int, dict[str, Any]]] = []
    item: dict[str, Any] | None = None
    item_col = -1
    index = 0
    while index < len(lines):
        raw = lines[index]
        index += 1
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        match = _KEY.match(_strip_comment(raw))
        if match is None:
            continue
        col = len(match["indent"]) + len(match["dash"] or "")
        key, value = match["key"], (match["value"] or "").strip()
        if match["dash"]:
            item = {}
            item_col = col
            hooks.append(item)
            while open_items and open_items[-1][0] >= col:
                open_items.pop()
            owners.append((item, open_items[-1][1] if open_items else None))
            open_items.append((col, item))
        elif col != item_col:
            item = None if col < item_col else item
        if value.startswith(("|", ">")):
            block: list[str] = []
            while index < len(lines) and (
                not lines[index].strip() or len(lines[index]) - len(lines[index].lstrip()) > col
            ):
                block.append(lines[index].strip())
                index += 1
            joiner = "\n" if value.startswith("|") else " "
            value_any: Any = joiner.join(block).strip()
        elif value.startswith("["):
            value_any = _flow_list(value)
        elif not value:
            values: list[str] = []
            while index < len(lines):
                nxt = _strip_comment(lines[index])
                stripped = nxt.strip()
                # A `- item` line is a list value; a `- key: value` line starts a mapping.
                if (
                    stripped.startswith("- ")
                    and len(nxt) - len(nxt.lstrip()) >= col
                    and _KEY.match(nxt) is None
                ):
                    values.append(_unquote(stripped[2:]))
                    index += 1
                    continue
                break
            value_any = values if values else None
        else:
            value_any = _unquote(value)
        if col == 0 and not match["dash"] and key in {"files", "exclude"}:
            top[key] = value_any
        elif item is not None and col == item_col and key in _PRE_COMMIT_KEYS:
            item[key] = value_any
            frozen = _FROZEN.search(raw) if key == "rev" else None
            if frozen is not None:
                item["frozen"] = frozen["tag"]
    for hook, owner in owners:
        if not isinstance(hook.get("id"), str):
            continue  # a repository entry, not a hook
        for key in _REPO_KEYS:
            hook.pop(key, None)
            if owner is not None and key in owner:
                hook[key] = owner[key]
    top["hooks"] = [hook for hook in hooks if isinstance(hook.get("id"), str)]
    return top


def _load_pre_commit(root: Path) -> dict[str, Any] | None:
    path = root / ".pre-commit-config.yaml"
    try:
        return read_pre_commit(path.read_text(encoding="utf-8")) if path.is_file() else None
    except (OSError, UnicodeDecodeError):
        return None


def pre_commit_hook(
    root: Path, hook_ids: set[str], *, runs: str | None = None
) -> dict[str, Any] | None:
    """The first hook in .pre-commit-config.yaml whose id is one of ``hook_ids``, or whose
    ``entry`` runs the tool ``runs`` (a local hook: ``entry: uv run mypy typer``)."""

    for hook in (_load_pre_commit(root) or {}).get("hooks") or []:
        if hook.get("id") in hook_ids or (runs and entry_args(hook, runs) is not None):
            return dict(hook)
    return None


# Commands that run the rest of their arguments in the project's environment.
_RUNNERS = {"uv", "poetry", "pdm", "hatch", "rye", "pipenv"}


def entry_args(hook: dict[str, Any], tool: str) -> tuple[str, ...] | None:
    """The arguments a hook's ``entry`` gives ``tool``: ``("typer",)`` for ``uv run mypy
    typer``. None when the entry does not run ``tool`` itself (a shell, a daemon, another tool).
    """

    entry = hook.get("entry")
    if not isinstance(entry, str):
        return None
    try:
        words = shlex.split(entry)
    except ValueError:
        return None
    return _tool_args(words, tool)


def _tool_args(words: Sequence[str], tool: str) -> tuple[str, ...] | None:
    """The arguments ``words`` give ``tool``, through a runner (`uv run`) or `python -m`; None
    when the command runs something else."""

    words = list(words)
    if len(words) >= 2 and words[0] in _RUNNERS and words[1] == "run":
        words = words[2:]
        while words and words[0].startswith("-"):  # `uv run --frozen mypy`
            words = words[1:]
    if len(words) >= 3 and Path(words[0]).name.startswith("python") and words[1] == "-m":
        words = words[2:]
    if words and Path(words[0]).name in {tool, f"{tool}.exe"}:
        return tuple(words[1:])
    return None


def _tracked_files(root: Path) -> list[str] | None:
    try:
        proc = subprocess.run(
            ["git", "ls-files", "-z"], cwd=root, capture_output=True, timeout=60, check=False
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    return [name for name in proc.stdout.decode("utf-8", "replace").split("\0") if name]


def _matches(pattern: Any, path: str, *, default: bool) -> bool:
    if not isinstance(pattern, str) or not pattern:
        return default
    try:
        return re.search(pattern, path) is not None
    except re.error:
        return default


def pre_commit_files(root: Path, hook: dict[str, Any]) -> tuple[str, ...] | None:
    """The Python files pre-commit would pass to ``hook`` on ``pre-commit run --all-files``.

    Applies the top-level and the hook's ``files``/``exclude`` regular expressions to the
    tracked files, as pre-commit does. Returns None outside a git repository.
    """

    tracked = _tracked_files(root)
    if tracked is None:
        return None
    top = _load_pre_commit(root) or {}
    selected = [
        path
        for path in tracked
        if path.endswith(PYTHON_SUFFIXES)
        and (root / path).is_file()
        and _matches(top.get("files"), path, default=True)
        and not _matches(top.get("exclude"), path, default=False)
        and _matches(hook.get("files"), path, default=True)
        and not _matches(hook.get("exclude"), path, default=False)
    ]
    return tuple(sorted(selected))


def passes_filenames(hook: dict[str, Any]) -> bool:
    """False when the hook runs its command as is (``pass_filenames: false``)."""

    return str(hook.get("pass_filenames", True)).strip().lower() not in {"false", "no", "off"}


def narrows_files(root: Path, hook: dict[str, Any]) -> bool:
    """Whether pre-commit selects a subset of files for this hook (files/exclude anywhere)."""

    top = _load_pre_commit(root) or {}
    return any(table.get(key) for table in (top, hook) for key in ("files", "exclude"))


def hook_args(hook: dict[str, Any], default: tuple[str, ...]) -> tuple[str, ...]:
    args = hook.get("args")
    if isinstance(args, list) and all(isinstance(arg, str) for arg in args):
        return tuple(args)
    return default


def tox_mypy_commands(root: Path) -> list[tuple[str, ...]]:
    """Each distinct ``mypy ...`` command in tox.ini's ``commands``, in order, as arguments."""

    path = root / "tox.ini"
    if not path.is_file():
        return []
    parser = configparser.RawConfigParser()
    try:
        parser.read(path, encoding="utf-8")
    except (configparser.Error, UnicodeDecodeError):
        return []
    found: list[tuple[str, ...]] = []
    for section in parser.sections():
        if not section.startswith("testenv") or not parser.has_option(section, "commands"):
            continue
        for line in parser.get(section, "commands").splitlines():
            match = _TOX_MYPY.match(line.strip())
            if match is None:
                continue
            text = _POSARGS.sub(lambda m: m.group("default") or "", match.group("args") or "")
            if "{" in text:
                continue
            try:
                args = tuple(shlex.split(text))
            except ValueError:
                continue
            if args not in found:
                found.append(args)
    return found


# --- where the repository gets a tool from -------------------------------------------------


@dataclass(frozen=True)
class MirrorPin:
    """The version of a tool the repository's pre-commit mirror hook pins, and the stub
    packages (``types-*``, ``*-stubs``) the hook installs beside it."""

    version: str
    stubs: tuple[str, ...] = ()


# Each tool's own pre-commit mirror, by its GitHub owner and name: its rev is the tool's
# release. ruff's mirror moved from charliermarsh to astral-sh; GitHub redirects the old name.
_MIRRORS = {
    "ruff": frozenset({"astral-sh/ruff-pre-commit", "charliermarsh/ruff-pre-commit"}),
    "mypy": frozenset({"pre-commit/mirrors-mypy"}),
}
_RELEASE = re.compile(r"^v?(?P<version>\d+(?:\.\d+)+(?:(?:a|b|rc)\d+)?)$")
_REQUIREMENT_NAME = re.compile(r"^\s*(?P<name>[A-Za-z0-9][A-Za-z0-9._-]*)")


def _repository_slug(url: object) -> str:
    """``owner/name`` of a git URL (https or scp-like), lower-cased; the text itself otherwise."""

    text = str(url or "").strip().rstrip("/").lower().removesuffix(".git")
    parts = [part for part in re.split(r"[/:]", text) if part]
    return "/".join(parts[-2:]) if len(parts) >= 2 else text


def requirement_name(requirement: str) -> str | None:
    """The normalized name a requirement installs (``Ruff>=0.5`` gives ``ruff``)."""

    found = _REQUIREMENT_NAME.match(requirement)
    return normalize_name(found["name"]) if found else None


def _is_stub_package(requirement: str) -> bool:
    name = requirement_name(requirement) or ""
    return name.startswith("types-") or name.endswith("-stubs")


def mirror_pin(root: Path, tool: str) -> MirrorPin | None:
    """The version of ``tool`` the repository's pre-commit mirror pins: ``v0.16.4`` from
    astral-sh/ruff-pre-commit gives ruff 0.16.4, and a commit rev frozen by
    ``pre-commit autoupdate --freeze`` gives the tag in its ``# frozen:`` comment. None when no
    mirror of the tool is configured, or its rev names no release."""

    mirrors = _MIRRORS.get(tool)
    if not mirrors:
        return None
    for hook in (_load_pre_commit(root) or {}).get("hooks") or []:
        if _repository_slug(hook.get("repo")) not in mirrors:
            continue
        found = _RELEASE.match(str(hook.get("rev") or "")) or _RELEASE.match(
            str(hook.get("frozen") or "")
        )
        if found is None:
            continue  # a commit with no tag beside it: the version is unknown
        deps = hook.get("additional_dependencies")
        stubs = tuple(
            dep.strip()
            for dep in (deps if isinstance(deps, list) else [])
            if isinstance(dep, str) and _is_stub_package(dep)
        )
        return MirrorPin(found["version"], stubs)
    return None


@dataclass(frozen=True)
class ToxInstall:
    """What a tox environment installs before it runs its commands."""

    env: str
    dependency_groups: tuple[str, ...] = ()
    extras: tuple[str, ...] = ()
    deps: tuple[str, ...] = ()


# A tox line that applies only to some environments: `mypy: mypy typing_tests` runs in the
# environments whose names have the factor `mypy` (`3.12-mypy`). `a,b:` is either factor,
# `a-b:` both, `!a:` not `a`.
_TOX_CONDITION = re.compile(r"^(?P<condition>[\w.,!-]+):\s+(?P<rest>\S.*)$")
# tox's names for the environment's interpreter, as a command's first word.
_TOX_PYTHON = {"{envpython}", "{env_python}", "{envbindir}/python", "{env_bin_dir}/python"}
# tox drops everything from a `#` on (`ruff==0.5  # the linter`); `\#` is a literal `#`.
_TOX_COMMENT = re.compile(r"\s*(?<!\\)#.*")


def _tox_lines(text: str) -> list[str]:
    """The lines of a tox.ini value, with `\\` continuations joined and comments left out,
    whole-line ones and the ones after a value, as tox reads them."""

    lines: list[str] = []
    pending = ""
    for raw in text.splitlines():
        raw = _TOX_COMMENT.sub("", raw).replace("\\#", "#")
        line = f"{pending} {raw.strip()}".strip() if pending else raw.strip()
        pending = ""
        if line.endswith("\\"):
            pending = line[:-1].rstrip()
            continue
        if line and not line.startswith("#"):
            lines.append(line)
    if pending:
        lines.append(pending)
    return lines


def _tox_condition(line: str) -> tuple[str, str]:
    found = _TOX_CONDITION.match(line)
    return (found["condition"], found["rest"]) if found else ("", line)


def _tox_applies(condition: str, factors: set[str]) -> bool:
    if not condition:
        return True
    return any(
        all(
            (factor[1:] not in factors) if factor.startswith("!") else (factor in factors)
            for factor in alternative.split("-")
            if factor
        )
        for alternative in condition.split(",")
        if alternative
    )


def _tox_factors(condition: str) -> set[str]:
    """The factors an environment needs for a line with this condition to apply to it."""

    first = condition.split(",")[0]
    return {factor for factor in first.split("-") if factor and not factor.startswith("!")}


def _tox_runs(words: Sequence[str], tool: str) -> bool:
    words = list(words)
    # `- mypy src` ignores the exit code, `! mypy` inverts it: the command is the rest.
    if words and words[0][:1] in {"-", "!"}:
        rest = words[0].lstrip("-!")
        words = [rest, *words[1:]] if rest else words[1:]
    if words and words[0] in _TOX_PYTHON:
        words[0] = "python"
    return _tool_args(words, tool) is not None


def _tox_items(values: Sequence[str], *, whole_lines: bool) -> tuple[str, ...]:
    items: list[str] = []
    for value in values:
        value = value.replace("{toxinidir}", ".").replace("{tox_root}", ".")
        for item in [value] if whole_lines else re.split(r"[,\s]+", value):
            # A substitution sdetkit cannot resolve (`{[testenv]deps}`) is left out, not guessed.
            if item and "{" not in item and item not in items:
                items.append(item)
    return tuple(items)


def _ini_value(parser: configparser.RawConfigParser, section: str, key: str) -> str:
    """A testenv setting, or the one it inherits from [testenv]."""

    for name in (section, "testenv"):
        if parser.has_option(name, key):
            return parser.get(name, key)
    return ""


def _ini_values(
    parser: configparser.RawConfigParser, section: str, key: str, factors: set[str]
) -> list[str]:
    """The lines of a testenv setting that apply to an environment with these factors."""

    lines = map(_tox_condition, _tox_lines(_ini_value(parser, section, key)))
    return [value for condition, value in lines if _tox_applies(condition, factors)]


def _ini_installs(text: str, tool: str) -> ToxInstall | None:
    parser = configparser.RawConfigParser(strict=False)
    try:
        parser.read_string(text)
    except (configparser.Error, ValueError):
        return None
    sections = [s for s in parser.sections() if s == "testenv" or s.startswith("testenv:")]
    for section in sections:
        name = section.partition(":")[2].strip()
        named = set(name.split("-")) if name else set()
        for line in _tox_lines(_ini_value(parser, section, "commands")):
            condition, command = _tox_condition(line)
            if name and not _tox_applies(condition, named):
                continue
            # [testenv] runs a `mypy:` line in the environments with the factor mypy.
            factors = named if name else _tox_factors(condition)
            try:
                words = shlex.split(command)
            except ValueError:
                continue
            if not _tox_runs(words, tool):
                continue
            groups = _ini_values(parser, section, "dependency_groups", factors)
            extras = _ini_values(parser, section, "extras", factors)
            deps = _ini_values(parser, section, "deps", factors)
            found = ToxInstall(
                env=name or condition or "testenv",
                dependency_groups=_tox_items(groups, whole_lines=False),
                extras=_tox_items(extras, whole_lines=False),
                deps=_tox_items(deps, whole_lines=True),
            )
            if found.dependency_groups or found.extras or found.deps:
                return found
    return None


def _strings(value: object) -> list[str]:
    return [item for item in value if isinstance(item, str)] if isinstance(value, list) else []


def _toml_setting(table: Mapping[str, Any], base: Mapping[str, Any], key: str) -> list[str]:
    """A tox TOML env setting as strings, or the one it inherits from ``env_run_base``."""

    return _strings(table[key] if key in table else base.get(key))


def _toml_installs(config: Mapping[str, Any], tool: str) -> ToxInstall | None:
    """The same from tox's TOML form: ``env_run_base`` and the ``env`` tables that inherit it."""

    raw_base = config.get("env_run_base")
    base: Mapping[str, Any] = raw_base if isinstance(raw_base, dict) else {}
    raw_envs = config.get("env")
    envs: Mapping[str, Any] = raw_envs if isinstance(raw_envs, dict) else {}
    candidates = [
        ("env_run_base", base),
        *((str(n), t) for n, t in envs.items() if isinstance(t, dict)),
    ]
    for name, table in candidates:
        commands = table["commands"] if "commands" in table else base.get("commands")
        if not any(
            _tox_runs(_strings(command), tool)
            for command in (commands if isinstance(commands, list) else [])
        ):
            continue
        groups = _toml_setting(table, base, "dependency_groups")
        found = ToxInstall(
            env=name,
            dependency_groups=_tox_items(groups, whole_lines=False),
            extras=_tox_items(_toml_setting(table, base, "extras"), whole_lines=False),
            deps=_tox_items(_toml_setting(table, base, "deps"), whole_lines=True),
        )
        if found.dependency_groups or found.extras or found.deps:
            return found
    return None


def _read_toml(path: Path) -> dict[str, Any] | None:
    try:
        return _toml_loads(path.read_text(encoding="utf-8")) if path.is_file() else None
    except (OSError, UnicodeDecodeError, ValueError):
        return None


def _tox_config(root: Path) -> str | Mapping[str, Any] | None:
    """The configuration tox itself would read: tox.ini, then pyproject.toml's [tool.tox]
    (its ``legacy_tox_ini`` text or its tables), then tox.toml. Text is the INI form."""

    try:
        if (root / "tox.ini").is_file():
            return (root / "tox.ini").read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    pyproject = _read_toml(root / "pyproject.toml") or {}
    tool = pyproject.get("tool")
    tox = tool.get("tox") if isinstance(tool, dict) else None
    if isinstance(tox, dict):
        legacy = tox.get("legacy_tox_ini")
        return legacy if isinstance(legacy, str) else tox
    return _read_toml(root / "tox.toml")


def tox_env_installs(root: Path, tool: str) -> ToxInstall | None:
    """What the first tox environment whose commands run ``tool`` installs for it: its
    ``dependency_groups``, ``extras`` and ``deps``, for that environment's factors.

    python-attrs/attrs runs mypy only in tox's ``mypy`` factor (``mypy: mypy typing_tests``),
    which installs the ``mypy`` dependency group (``mypy: mypy``); its default dev group has
    no mypy. None when no environment runs the tool, or the ones that do install nothing.
    """

    config = _tox_config(root)
    if isinstance(config, str):
        return _ini_installs(config, tool)
    if config is not None:
        return _toml_installs(config, tool)
    return None
