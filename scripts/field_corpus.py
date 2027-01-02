#!/usr/bin/env python3
"""Run sdetkit on real public repositories and compare its verdicts with the expected ones.

Each entry of tests/field_corpus/corpus.toml names a repository, a pinned commit, how the
project installs its development environment, and the verdict a careful engineer gives that
commit (``hand_checked``). For each entry this script:

1. fetches that commit, including its ancestors for full-history or version-tag entries;
2. installs the project the way it documents (a ``.venv`` of its own for Python, ``npm ci``
   for Node, nothing for Rust and Go);
3. runs ``sdetkit gate fast --format json --stable-json``, ``sdetkit doctor --format json``,
   ``sdetkit attack --format json`` and ``sdetkit attack --profile release --format json``
   in the clone, in that order, with the sdetkit of the interpreter that runs this script;
4. reduces the four reports to a small record: each verdict's decision and exit code, the
   steps and tools with their status, the skipped steps and the NOT_RUN reasons, doctor's
   findings counted by tool, kind and file, and for each attack every lane's status, why it
   did not run, and the rule ids of its findings;
5. compares the record with tests/field_corpus/expected/<name>.json.

A verdict in an expected record that is not the entry's hand-checked one is a known gap: the
entry says why in ``<block>_gap`` (``verdict_problems``), and ``--write-page`` puts the
verdicts, the matches and the gaps in docs/field-corpus.md.

A Python project installs with tests/field_corpus/constraints/<name>.txt as PIP_CONSTRAINT: the
``pip freeze`` of its .venv when its expected record was made. So a new release of one of its
dependencies does not change the record; ``--unpinned --update`` moves them forward on purpose.

Exit codes: 0 when every record matches, 1 when a record differs from its expected file (or
has none) or legacy evidence lacks its source, 2 when a record could not be made or an
update cannot be verified. Rerun without ``--from-raw`` to replace legacy evidence.
``--update`` writes the records as the expected files, and each Python entry's installed
versions as its constraints file, instead of comparing them.
"""

from __future__ import annotations

import argparse
import difflib
import hashlib
import json
import os
import re
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
import tomllib
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

# v2: the record holds the front door too (`attack` and `attack_release`).
SCHEMA_VERSION = "sdetkit.field_corpus.record.v2"
RUN_SCHEMA = "sdetkit.field_corpus.run.v1"
ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CORPUS = ROOT / "tests" / "field_corpus" / "corpus.toml"
DEFAULT_PAGE = ROOT / "docs" / "field-corpus.md"
DEFAULT_OUT_DIR = ROOT / "build" / "field-corpus"
DEFAULT_WORKDIR = Path(tempfile.gettempdir()) / "sdetkit-field-corpus"

ECOSYSTEM_LABELS = {
    "python": "Python",
    "node": "Node",
    "rust": "Rust",
    "go": "Go",
    "java": "Java",
    "cpp": "C++",
}
ECOSYSTEMS = tuple(ECOSYSTEM_LABELS)
DECISIONS = ("SHIP", "REVIEW", "NOT_RUN", "NO_SHIP")
# The verdict a careful engineer gives a commit. NOT_RUN is what sdetkit says when it could
# not check; a person who checked says one of these.
HAND_CHECKED = ("SHIP", "REVIEW", "NO_SHIP")
# The record's verdict blocks, and the command each one is the verdict of.
VERDICT_BLOCKS = (
    ("gate_fast", "gate fast"),
    ("doctor", "doctor"),
    ("attack", "attack"),
    ("attack_release", "attack --profile release"),
)
GAP_KEYS = tuple(f"{block}_gap" for block, _command in VERDICT_BLOCKS)
NAME_RE = re.compile(r"[a-z0-9][a-z0-9_.-]*")
COMMIT_RE = re.compile(r"[0-9a-f]{40}")
FETCH_ATTEMPTS = 3
INSTALL_TIMEOUT = 1800
# The decision of a record whose sdetkit command ran past its budget (SDETKIT_BUDGETS).
TIMEOUT = "TIMEOUT"
# Projects whose tests commit to a scratch repository need an identity; none is configured on
# a fresh runner, and the developer's own must not leak into a record.
FIXED_ENV = {
    "CI": "true",
    "GIT_AUTHOR_NAME": "field-corpus",
    "GIT_AUTHOR_EMAIL": "field-corpus@example.invalid",
    "GIT_COMMITTER_NAME": "field-corpus",
    "GIT_COMMITTER_EMAIL": "field-corpus@example.invalid",
    "GIT_TERMINAL_PROMPT": "0",
    "PIP_DISABLE_PIP_VERSION_CHECK": "1",
    "PIP_NO_INPUT": "1",
    "npm_config_audit": "false",
    "npm_config_fund": "false",
    "npm_config_update_notifier": "false",
}
# An interpreter or environment of the caller's would change which tools the project sees.
DROPPED_ENV = (
    "VIRTUAL_ENV",
    "PYTHONPATH",
    "PYTHONHOME",
    "PYTHONSTARTUP",
    "CONDA_PREFIX",
    "SDETKIT_ONLINE",
)


class CorpusError(Exception):
    """The corpus file is not usable, or a record could not be made."""


@dataclass(frozen=True)
class VersionTag:
    """Only this tag may determine the installed version, even if upstream adds tags."""

    name: str
    object: str


@dataclass(frozen=True)
class Entry:
    name: str
    url: str
    commit: str
    ecosystem: str
    install: tuple[str, ...] = ()
    env: Mapping[str, str] = field(default_factory=dict)
    hand_checked: str = ""
    """SHIP, REVIEW or NO_SHIP: the verdict a careful engineer gives this commit."""
    hand_checked_why: str = ""
    """One line: the project's own CI result at the commit, and what was verified."""
    gaps: Mapping[str, str] = field(default_factory=dict)
    """By verdict block: why sdetkit's decision is not the hand-checked one today."""
    version_tag: VersionTag | None = None
    full_history: bool = False
    online_advisories: bool = False


@dataclass(frozen=True)
class CommandResult:
    exit_code: int | None
    stdout: str
    stderr: str
    seconds: float
    timed_out: bool = False


# --- the corpus file ------------------------------------------------------------------------


def _one_line(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip()) and "\n" not in value


def _entry(raw: Mapping[str, Any], index: int) -> Entry:
    where = f"repository {index + 1}"
    for key in ("name", "url", "commit", "ecosystem"):
        if not isinstance(raw.get(key), str) or not raw[key]:
            raise CorpusError(f"{where}: `{key}` must be a non-empty string")
    name, url, commit, ecosystem = raw["name"], raw["url"], raw["commit"], raw["ecosystem"]
    where = f"repository {name!r}"
    if not NAME_RE.fullmatch(name):
        raise CorpusError(f"{where}: name must match {NAME_RE.pattern}")
    if not url.startswith("https://"):
        raise CorpusError(f"{where}: url must start with https://")
    if not COMMIT_RE.fullmatch(commit):
        raise CorpusError(f"{where}: commit must be a full 40-character lowercase SHA")
    if ecosystem not in ECOSYSTEMS:
        raise CorpusError(f"{where}: ecosystem must be one of {', '.join(ECOSYSTEMS)}")
    install = raw.get("install", [])
    if not isinstance(install, list) or not all(isinstance(c, str) and c for c in install):
        raise CorpusError(f"{where}: install must be a list of commands")
    env = raw.get("env", {})
    if not isinstance(env, dict) or not all(
        isinstance(k, str) and isinstance(v, str) for k, v in env.items()
    ):
        raise CorpusError(f"{where}: env must be a table of strings")
    hand_checked = raw.get("hand_checked")
    if hand_checked not in HAND_CHECKED:
        raise CorpusError(f"{where}: hand_checked must be one of {', '.join(HAND_CHECKED)}")
    why = raw.get("hand_checked_why")
    if not _one_line(why):
        raise CorpusError(f"{where}: hand_checked_why must be one line of text")
    gaps = {}
    for (block, _command), key in zip(VERDICT_BLOCKS, GAP_KEYS, strict=True):
        if key in raw:
            if not _one_line(raw[key]):
                raise CorpusError(f"{where}: {key} must be one line of text")
            gaps[block] = str(raw[key])
    full_history = raw.get("full_history", False)
    if not isinstance(full_history, bool):
        raise CorpusError(f"{where}: full_history must be a boolean")
    version_tag = None
    if "version_tag" in raw:
        tag = raw["version_tag"]
        if (
            not isinstance(tag, dict)
            or set(tag) != {"name", "object"}
            or not isinstance(tag["name"], str)
            or not re.fullmatch(r"[A-Za-z0-9]+(?:[._-][A-Za-z0-9]+)*", tag["name"])
            or not isinstance(tag["object"], str)
            or not COMMIT_RE.fullmatch(tag["object"])
        ):
            raise CorpusError(f"{where}: version_tag needs a simple tag name and full object SHA")
        version_tag = VersionTag(tag["name"], tag["object"])
    known = {"name", "url", "commit", "ecosystem", "install", "env", "version_tag", "full_history"}
    online_advisories = raw.get("online_advisories", False)
    if not isinstance(online_advisories, bool):
        raise CorpusError(f"{where}: online_advisories must be a boolean")
    known.add("online_advisories")
    unknown = sorted(set(raw) - known - {"hand_checked", "hand_checked_why", *GAP_KEYS})
    if unknown:
        raise CorpusError(f"{where}: unknown keys {', '.join(unknown)}")
    return Entry(
        name,
        url,
        commit,
        ecosystem,
        tuple(install),
        dict(env),
        hand_checked,
        str(why),
        gaps,
        version_tag,
        full_history,
        online_advisories,
    )


def load_corpus(path: Path) -> list[Entry]:
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise CorpusError(f"cannot read {path}: {exc}") from exc
    raw_entries = data.get("repository")
    if not isinstance(raw_entries, list) or not raw_entries:
        raise CorpusError(f"{path}: no [[repository]] entries")
    entries = [_entry(raw, index) for index, raw in enumerate(raw_entries)]
    names = [entry.name for entry in entries]
    duplicates = sorted({name for name in names if names.count(name) > 1})
    if duplicates:
        raise CorpusError(f"{path}: duplicate names {', '.join(duplicates)}")
    return entries


def expected_path(corpus: Path, name: str) -> Path:
    return corpus.parent / "expected" / f"{name}.json"


def constraints_path(corpus: Path, name: str) -> Path:
    """The versions a Python entry's dependencies are held at (a pip constraints file)."""

    return corpus.parent / "constraints" / f"{name}.txt"


# --- running commands -------------------------------------------------------------------------


def corpus_env(entry: Entry, base: Mapping[str, str] | None = None) -> dict[str, str]:
    env = {k: v for k, v in (os.environ if base is None else base).items()}
    for key in DROPPED_ENV:
        env.pop(key, None)
    env.update(FIXED_ENV)
    env.update(entry.env)
    env.pop("SDETKIT_ONLINE", None)
    return env


def run_command(
    argv: Sequence[str], *, cwd: Path, env: Mapping[str, str], timeout: float
) -> CommandResult:
    """Run argv, killing its whole process tree if it runs past the timeout."""

    executable = argv[0]
    if not os.path.isabs(executable):
        # npm is npm.cmd on Windows, which CreateProcess does not find without its extension.
        executable = shutil.which(executable, path=env.get("PATH")) or executable
    started = time.monotonic()
    popen_kwargs: dict[str, Any] = {}
    if sys.platform != "win32":
        popen_kwargs["start_new_session"] = True
    try:
        proc = subprocess.Popen(
            [executable, *argv[1:]],
            cwd=cwd,
            env=dict(env),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            **popen_kwargs,
        )
    except OSError as exc:
        return CommandResult(None, "", f"{argv[0]}: {exc}", time.monotonic() - started)
    try:
        stdout, stderr = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        if sys.platform != "win32":
            os.killpg(proc.pid, signal.SIGKILL)
        else:
            proc.kill()
        stdout, stderr = proc.communicate()
        return CommandResult(None, stdout, stderr, time.monotonic() - started, timed_out=True)
    return CommandResult(proc.returncode, stdout, stderr, time.monotonic() - started)


def _check(result: CommandResult, what: str) -> None:
    if result.timed_out:
        raise CorpusError(f"{what}: timed out after {result.seconds:.0f}s")
    if result.exit_code != 0:
        tail = "\n".join((result.stdout + "\n" + result.stderr).strip().splitlines()[-30:])
        raise CorpusError(f"{what}: exit {result.exit_code}\n{tail}")


def write_text(path: Path, text: str) -> None:
    """UTF-8 with LF line ends on every platform, as git keeps the expected files."""

    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)


def _remove_tree(path: Path) -> None:
    def _writable_then_retry(func: Callable[..., Any], target: str, _exc: object) -> None:
        # git marks its pack files read-only, which Windows refuses to delete.
        os.chmod(target, stat.S_IWRITE)
        func(target)

    if sys.version_info >= (3, 12):
        shutil.rmtree(path, onexc=_writable_then_retry)
    else:
        shutil.rmtree(path, onerror=_writable_then_retry)


def fetch(entry: Entry, dest: Path, env: Mapping[str, str]) -> None:
    """Check out only the pin and any requested ancestry, never unrelated branches."""

    if dest.exists():
        _remove_tree(dest)
    dest.mkdir(parents=True)
    git = ["git", "-c", "init.defaultBranch=main", "-c", "advice.detachedHead=false", "-C"]
    git += [str(dest)]
    _check(run_command([*git, "init", "-q"], cwd=dest, env=env, timeout=60), "git init")
    tag = entry.version_tag
    fetch_argv = [*git, "fetch", "-q", "--no-tags"]
    if tag is None and not entry.full_history:
        fetch_argv.extend(["--depth", "1"])
    fetch_argv.extend([entry.url, entry.commit])
    if tag is not None:
        # Git describe needs the path back to the tag. Never import later tags or branches.
        ref = f"refs/tags/{tag.name}"
        fetch_argv.append(f"{ref}:{ref}")
    for attempt in range(1, FETCH_ATTEMPTS + 1):
        result = run_command(fetch_argv, cwd=dest, env=env, timeout=600)
        if result.exit_code == 0 or attempt == FETCH_ATTEMPTS:
            break
        # A dropped connection (git's "Error in the HTTP2 framing layer") is not the corpus's
        # finding: try again before failing the run.
        print(f"[{entry.name}] git fetch failed (exit {result.exit_code}), retrying", flush=True)
        time.sleep(10 * attempt)
    _check(result, "git fetch")
    if tag is not None:
        actual = run_command([*git, "rev-parse", "--verify", ref], cwd=dest, env=env, timeout=60)
        _check(actual, "git rev-parse tag")
        if actual.stdout.strip() != tag.object:
            raise CorpusError(f"{entry.name}: unexpected tag object for {tag.name}")
        ancestry = run_command(
            [*git, "merge-base", "--is-ancestor", ref, entry.commit], cwd=dest, env=env, timeout=60
        )
        _check(ancestry, f"{entry.name}: {tag.name} must be an ancestor of the pin")
    checkout = [*git, "checkout", "-q", "--detach", entry.commit]
    _check(run_command(checkout, cwd=dest, env=env, timeout=600), "git checkout")
    head = run_command([*git, "rev-parse", "HEAD"], cwd=dest, env=env, timeout=60)
    if head.stdout.strip() != entry.commit:
        raise CorpusError(f"fetched {head.stdout.strip() or 'nothing'}, not {entry.commit}")


def venv_python(venv: Path) -> Path:
    for relative in ("bin/python", "Scripts/python.exe"):
        candidate = venv / relative
        if candidate.is_file():
            return candidate
    raise CorpusError(f"no interpreter in {venv}")


CONSTRAINTS_HEADER = (
    "# The Python packages this corpus entry installs, at the versions its expected record was\n"
    "# made with: `pip freeze --all --exclude-editable` of the project's .venv. The install\n"
    "# reads it as PIP_CONSTRAINT, so a new release of a dependency changes nothing until\n"
    "# `scripts/field_corpus.py --only NAME --unpinned --update` rewrites it.\n"
)


def install(
    entry: Entry,
    clone: Path,
    env: Mapping[str, str],
    python: str,
    log: list[str],
    constraints: Path | None = None,
) -> str:
    """The project's development environment, as the project documents it.

    For a Python project, the versions of everything installed in its .venv (the text of a
    constraints file), held at those of ``constraints`` when it is given.
    """

    commands: list[list[str]] = []
    project_python = ""
    install_env = dict(env)
    if entry.ecosystem == "python":
        venv = clone / ".venv"
        # Only the runner's own environment may be ignored. An existing .venv belongs
        # to the project, even if it is a symlink. Python 3.13+ adds this ignore file
        # itself, but the corpus runs on 3.12 too.
        try:
            venv.mkdir()
            write_text(venv / ".gitignore", "*\n")
        except OSError as exc:
            raise CorpusError(f"{entry.name}: cannot create a fresh .venv: {exc}") from exc
        result = run_command(
            [python, "-m", "venv", str(venv)], cwd=clone, env=env, timeout=INSTALL_TIMEOUT
        )
        log.append(_log_block([python, "-m", "venv", str(venv)], result))
        _check(result, "python -m venv")
        project_python = str(venv_python(venv))
        if constraints is not None:
            # pip splits PIP_CONSTRAINT on whitespace, so a path with a space would be two
            # files; as a file: URI it is one.
            install_env["PIP_CONSTRAINT"] = constraints.resolve().as_uri()
        # A fresh venv's pip may predate --group (pip 25.1).
        commands.append([project_python, "-m", "pip", "install", "-q", "--upgrade", "pip"])
    for command in entry.install:
        argv = shlex.split(command)
        if "{python}" in argv and not project_python:
            raise CorpusError(f"{entry.name}: {{python}} is only defined for python entries")
        commands.append([project_python if token == "{python}" else token for token in argv])
    for argv in commands:
        result = run_command(argv, cwd=clone, env=install_env, timeout=INSTALL_TIMEOUT)
        log.append(_log_block(argv, result))
        _check(result, shlex.join(argv))
    if not project_python:
        return ""
    freeze = [project_python, "-m", "pip", "freeze", "--all", "--exclude-editable"]
    result = run_command(freeze, cwd=clone, env=env, timeout=300)
    _check(result, "pip freeze")
    return CONSTRAINTS_HEADER + "".join(sorted(result.stdout.splitlines(keepends=True)))


def _log_block(argv: Sequence[str], result: CommandResult) -> str:
    status = "timed out" if result.timed_out else f"exit {result.exit_code}"
    return (
        f"$ {shlex.join(argv)}\n# {status} in {result.seconds:.1f}s\n"
        f"{result.stdout}{result.stderr}\n"
    )


# --- reducing the reports ---------------------------------------------------------------------


# What a record says for each machine path a report may quote, first token first when two
# roles share a path. Only specific paths: a prefix such as /usr would also rewrite /usr/local.
PATH_TOKENS = (
    ("repo", "<repo>"),
    # Any interpreter, resolved: a venv's python links to the one that made it, and the
    # workflow's sdetkit runs in that same interpreter while a local one runs in a venv.
    ("python", "<python>"),
    ("sdetkit_python", "<sdetkit-python>"),
    ("home", "~"),
)


def _spellings(path: Path) -> list[str]:
    return sorted({str(path), path.as_posix()})


def machine_paths(clone: Path, python: str) -> dict[str, list[str]]:
    """The paths of this run, by role, as a report may spell them.

    Kept in raw/<name>.run.json, so ``--from-raw`` on another machine reads them, and a change
    to the tokens applies to records made from an earlier run's reports.
    """

    sdetkit_python = Path(sys.executable)
    return {
        "repo": _spellings(clone) + _spellings(clone.resolve()),
        "python": _spellings(Path(python).resolve()) + _spellings(sdetkit_python.resolve()),
        "sdetkit_python": _spellings(sdetkit_python),
        "home": _spellings(Path.home()) + _spellings(Path.home().resolve()),
    }


# What a record says for each toolchain version a report may quote: the flakiness lane names
# this machine's Node when it is too old to shuffle `node --test`. The version moves with the
# runner image (the workflow sets up Node 22, not a patch release), not with sdetkit.
VERSION_TOKENS = (("node", "<node-version>"),)


def machine_versions(env: Mapping[str, str]) -> dict[str, list[str]]:
    """The versions of this run's toolchains (VERSION_TOKENS), as `TOOL --version` prints them.

    Kept in raw/<name>.run.json beside the paths, for the same reason."""

    versions: dict[str, list[str]] = {}
    for tool, _token in VERSION_TOKENS:
        if not shutil.which(tool, path=env.get("PATH")):
            continue
        result = run_command([tool, "--version"], cwd=Path.cwd(), env=env, timeout=60)
        if result.exit_code == 0 and result.stdout.strip():
            versions[tool] = [result.stdout.strip()]
    return versions


def normalizer(
    paths: Mapping[str, Sequence[str]], versions: Mapping[str, Sequence[str]] | None = None
) -> Callable[[str], str]:
    """Replace each machine path with its role's token (PATH_TOKENS) and each toolchain version
    with its tool's (VERSION_TOKENS), the longest first, so a clone inside the home directory
    reads <repo>, not ~/...."""

    forms: dict[str, str] = {}
    for role, token in PATH_TOKENS:
        for text in paths.get(role, ()):
            if len(text) > 1:
                forms.setdefault(text, token)
    for tool, token in VERSION_TOKENS:
        for text in (versions or {}).get(tool, ()):
            if len(text) > 1:
                forms.setdefault(text, token)
    ordered = sorted(forms.items(), key=lambda item: len(item[0]), reverse=True)

    def normalize(text: str) -> str:
        for form, token in ordered:
            text = text.replace(form, token)
        return text

    return normalize


def _mapping(value: object) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _sequence(value: object) -> Sequence[Any]:
    return value if isinstance(value, list) else []


def _reasons(verdict: Mapping[str, Any], normalize: Callable[[str], str]) -> list[str]:
    if verdict.get("decision") != "NOT_RUN":
        return []
    return [normalize(str(reason)) for reason in _sequence(verdict.get("reasons"))]


def _suite_counts(step: Mapping[str, Any]) -> dict[str, int]:
    """Keep reduced selections visible even if they still give the same verdict."""
    suite = str(step.get("id", ""))
    kind = tuple(suite.split(":", 2)[:2])
    if kind not in (("tests", "java"), ("tests", "cpp")):
        return {}
    # Matrix planning runs without the wheel. Match the gate's own runner rules
    # only when reducing a real report. A second runner can follow Maven.
    try:
        from sdetkit.suite_readers import CTestResults, MavenTests
    except ImportError as exc:
        raise CorpusError("Install the SDETKit wheel to validate suite counts.") from exc

    key, reader = (
        ("maven_tests_executed", MavenTests)
        if kind[1] == "java"
        else ("ctest_tests_executed", CTestResults)
    )
    chain = step.get("chain", [])
    if not isinstance(chain, list):
        raise CorpusError(f"{suite}: invalid command chain")
    commands = [step.get("cmd"), *(_mapping(part).get("cmd") for part in chain)]
    if any(
        not isinstance(cmd, list)
        or not cmd
        or not all(isinstance(arg, str) for arg in cmd)
        or not cmd[0]
        for cmd in commands
    ):
        raise CorpusError(f"{suite}: missing or invalid test command")
    if not any(reader.applies(cmd) for cmd in commands):
        return {}
    count = step.get(key)
    if type(count) is not int or count < 1:
        raise CorpusError(f"{suite}: expected a positive {key} count. Rerun gate fast.")
    return {key: count}


def reduce_gate_fast(
    payload: Mapping[str, Any] | None, exit_code: int | None, normalize: Callable[[str], str]
) -> dict[str, Any]:
    """Decision, exit code, each step's command and status, the skipped steps and the NOT_RUN
    reasons. The command shows what a passing step checked: ruff on `src tests` and ruff on
    `.` both pass on a project whose package sits at the root."""

    if payload is None:
        return {"exit_code": exit_code, "decision": "NO_REPORT"}
    verdict = _mapping(payload.get("verdict"))
    steps = []
    for raw_step in _sequence(payload.get("steps")):
        step = _mapping(raw_step)
        if step.get("environment_problem"):
            status = "not_run"
        elif step.get("ok") and step.get("review"):
            status = "review"
        else:
            status = "passed" if step.get("ok") else "failed"
        item: dict[str, Any] = {"id": str(step.get("id", "")), "status": status}
        if status in {"passed", "review"}:
            item.update(_suite_counts(step))
        command = step.get("cmd")
        if isinstance(command, list) and command:
            item["cmd"] = normalize(" ".join(str(part) for part in command))
        if step.get("working_directory"):
            item["working_directory"] = str(step["working_directory"])
        steps.append(item)
    return {
        "exit_code": exit_code,
        "decision": str(verdict.get("decision") or "NO_VERDICT"),
        "steps": steps,
        "failed_steps": [str(step) for step in _sequence(payload.get("failed_steps"))],
        "skipped_steps": [
            {
                "id": str(_mapping(item).get("id", "")),
                "reason": normalize(str(_mapping(item).get("reason", ""))),
            }
            for item in _sequence(payload.get("skipped_steps"))
        ],
        "not_run_reasons": _reasons(verdict, normalize),
    }


def reduce_doctor(
    payload: Mapping[str, Any] | None, exit_code: int | None, normalize: Callable[[str], str]
) -> dict[str, Any]:
    """Decision, exit code, each tool's command and status, the failed checkup checks, the
    NOT_RUN reasons and the findings counted by tool, kind and file."""

    if payload is None:
        return {"exit_code": exit_code, "decision": "NO_REPORT"}
    verdict = _mapping(payload.get("verdict"))
    tools = []
    for raw_run in _sequence(payload.get("tool_runs")):
        run = _mapping(raw_run)
        item: dict[str, Any] = {
            "tool": str(run.get("tool", "")),
            "status": str(run.get("status", "")),
            # False when the project does not use the tool: its absence fails nothing.
            "applies": bool(run.get("applies", True)),
        }
        commands = [run.get("command"), *_sequence(run.get("more_commands"))]
        joined = [
            normalize(" ".join(str(part) for part in command))
            for command in commands
            if isinstance(command, list) and command
        ]
        if joined:
            item["cmd"] = joined[0] if len(joined) == 1 else joined
        if run.get("working_directory"):
            item["working_directory"] = str(run["working_directory"])
        if run.get("status") == "not_run":
            item["reason"] = normalize(str(run.get("reason", "")))
        tools.append(item)
    counts: Counter[tuple[str, str, str]] = Counter()
    for raw_finding in _sequence(payload.get("findings")):
        finding = _mapping(raw_finding)
        location = _mapping(finding.get("location"))
        counts[
            (
                str(finding.get("tool", "")),
                str(finding.get("kind", "")),
                normalize(str(location.get("file") or "")),
            )
        ] += 1
    return {
        "exit_code": exit_code,
        "decision": str(verdict.get("decision") or "NO_VERDICT"),
        "tool_runs": tools,
        "failed_checks": sorted(str(check) for check in _sequence(payload.get("failed_checks"))),
        "not_run_reasons": _reasons(verdict, normalize),
        "findings": [
            {"tool": tool, "kind": kind, "file": file, "count": count}
            for (tool, kind, file), count in sorted(counts.items())
        ],
    }


# Worst first, as the front door ranks them (sdetkit.lanes.SEVERITIES).
_SEVERITIES = ("blocker", "major", "minor")


def _severity_rank(severity: str) -> int:
    return _SEVERITIES.index(severity) if severity in _SEVERITIES else len(_SEVERITIES)


def reduce_attack(
    payload: Mapping[str, Any] | None, exit_code: int | None, normalize: Callable[[str], str]
) -> dict[str, Any]:
    """Decision, exit code and profile; each lane that ran or could not run, with its status,
    why it did not run, and the rule ids of its findings, each at the worst severity any of
    its findings has; and the lanes that did not apply.

    How many findings a rule has, what they say and where, and how long a lane took are left
    out: they change without the verdict changing, and the raw report keeps them."""

    if payload is None:
        return {"exit_code": exit_code, "decision": "NO_REPORT"}
    lanes = []
    for raw_lane in _sequence(payload.get("lanes")):
        lane = _mapping(raw_lane)
        worst: dict[str, str] = {}
        for raw_finding in _sequence(lane.get("findings")):
            finding = _mapping(raw_finding)
            rule, severity = str(finding.get("rule_id", "")), str(finding.get("severity", ""))
            if rule not in worst or _severity_rank(severity) < _severity_rank(worst[rule]):
                worst[rule] = severity
        item: dict[str, Any] = {
            "lane": str(lane.get("lane", "")),
            "status": str(lane.get("status", "")),
        }
        if lane.get("status") == "not_run":
            item["not_run_reason"] = normalize(str(lane.get("not_run_reason") or ""))
        item["findings"] = [{"rule_id": rule, "severity": worst[rule]} for rule in sorted(worst)]
        lanes.append(item)
    return {
        "exit_code": exit_code,
        "decision": str(payload.get("decision") or "NO_VERDICT"),
        "profile": str(payload.get("profile") or ""),
        "lanes": lanes,
        "not_applicable": [str(lane) for lane in _sequence(payload.get("not_applicable"))],
    }


def make_record(
    entry: Entry,
    gate: dict[str, Any],
    doctor: dict[str, Any],
    attack: dict[str, Any],
    attack_release: dict[str, Any],
) -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "name": entry.name,
        "repository": entry.url,
        "commit": entry.commit,
        "gate_fast": gate,
        "doctor": doctor,
        "attack": attack,
        "attack_release": attack_release,
    }


def render(record: Mapping[str, Any]) -> str:
    return json.dumps(record, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def diff(expected_text: str | None, actual_text: str, name: str) -> list[str]:
    """The unified diff from the expected file to the record; empty when they match."""

    if expected_text == actual_text:
        return []
    return list(
        difflib.unified_diff(
            (expected_text or "").splitlines(keepends=True),
            actual_text.splitlines(keepends=True),
            fromfile=f"expected/{name}.json" if expected_text is not None else "/dev/null",
            tofile=f"actual/{name}.json",
        )
    )


# --- one entry --------------------------------------------------------------------------------


def _read_report(path: Path) -> dict[str, Any] | None:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return payload if isinstance(payload, dict) else None


def _source(entry: Entry) -> dict[str, str]:
    # Changing the human assessment should never require new test execution. Changing
    # the checkout or installation should. Keep environment values out of the receipt.
    tag = entry.version_tag
    setup = {
        "ecosystem": entry.ecosystem,
        "full_history": entry.full_history,
        "version_tag": [tag.name, tag.object] if tag else None,
        "install": entry.install,
        "env": entry.env,
        **({"online_advisories": True} if entry.online_advisories else {}),
    }
    return {
        "name": entry.name,
        "repository": entry.url,
        "commit": entry.commit,
        "setup_sha256": hashlib.sha256(render(setup).encode()).hexdigest(),
    }


def _digest(data: bytes | None) -> str | None:
    return hashlib.sha256(data).hexdigest() if data is not None else None


def _read_bytes(path: Path) -> bytes | None:
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise CorpusError(f"cannot read {path.name}: {exc}. Rerun without --from-raw.") from exc


def trial_args(entry: Entry, label: str, args: tuple[str, ...]) -> tuple[str, ...]:
    """Only the named release trial may submit this project's pins to OSV."""
    if label == "attack-release" and entry.online_advisories:
        return (*args, "--online-advisories")
    return args


# In this order: the front door runs on the clone as gate fast and doctor left it.
SDETKIT_RUNS = (
    ("gate-fast", ("gate", "fast", "--format", "json", "--stable-json")),
    ("doctor", ("doctor", "--format", "json")),
    ("attack", ("attack", "--format", "json")),
    ("attack-release", ("attack", "--profile", "release", "--format", "json")),
)
# How long each command may run, in seconds, besides the time the commands before it did not
# use. The four together never run longer than the sum, which with the job's setup, the fetch
# and the install fits in the corpus job's timeout-minutes (tests/test_field_corpus.py holds
# that), so a command still running at its budget is a TIMEOUT in its record, never a job
# cancelled before the record is made. The front door runs a project's tests several times: one
# attack takes 30 minutes on click and 20 to 40 on typer, and a slow runner takes 1.7 to 1.8
# times as long as a fast one.
SDETKIT_BUDGETS = {"gate-fast": 900, "doctor": 900, "attack": 2400, "attack-release": 2400}


def run_entry(
    entry: Entry,
    *,
    workdir: Path,
    out_dir: Path,
    sdetkit_python: str,
    python: str,
    constraints: Path | None = None,
) -> None:
    """Fetch, install and run sdetkit on one entry, leaving the raw reports in out_dir/raw.

    Beside them, raw/<name>.run.json keeps each exit code, how long each run took, the runs
    stopped at their budget and when, and the paths and toolchain versions the reports may
    quote, so the record can be made again (``--from-raw``) on another machine. A Python
    project's installed versions go to out_dir/constraints/<name>.txt.
    """

    clone = workdir / entry.name
    env = corpus_env(entry)
    raw_dir, log_dir = out_dir / "raw", out_dir / "logs"
    frozen_file = out_dir / "constraints" / f"{entry.name}.txt"
    for directory in (raw_dir, log_dir, frozen_file.parent):
        directory.mkdir(parents=True, exist_ok=True)
    run_file = raw_dir / f"{entry.name}.run.json"
    run_file.unlink(missing_ok=True)
    frozen_file.unlink(missing_ok=True)

    print(f"[{entry.name}] fetching {entry.url} at {entry.commit}", flush=True)
    fetch(entry, clone, env)
    input_hash = _digest(_read_bytes(constraints)) if constraints else None
    install_log: list[str] = []
    held = " at the versions of its constraints file" if constraints else ""
    print(f"[{entry.name}] installing ({entry.ecosystem}){held}", flush=True)
    try:
        frozen = install(entry, clone, env, python, install_log, constraints)
    finally:
        write_text(log_dir / f"{entry.name}.install.log", "".join(install_log))
    if frozen:
        write_text(frozen_file, frozen)

    if entry.ecosystem == "python":
        # A project's tests can invoke console scripts (e.g. pytest-mypy-plugins runs
        # mypy by name). Keep sdetkit on its own interpreter and give tests their tools.
        scripts = venv_python(clone / ".venv").parent.absolute()
        env["PATH"] = os.pathsep.join([str(scripts), env.get("PATH", os.defpath)])

    report_hashes: dict[str, str | None] = {}
    exit_codes: dict[str, int | None] = {}
    seconds: dict[str, float] = {}
    timeouts: dict[str, int] = {}
    # What the commands so far left of their budgets: the next command may use it too.
    unused = 0.0
    for label, args in SDETKIT_RUNS:
        args = trial_args(entry, label, args)
        raw_path = raw_dir / f"{entry.name}.{label}.json"
        raw_path.unlink(missing_ok=True)
        argv = [sdetkit_python, "-m", "sdetkit", *args, "--out", str(raw_path)]
        budget = SDETKIT_BUDGETS[label] + unused
        print(f"[{entry.name}] sdetkit {' '.join(args)}", flush=True)
        result = run_command(argv, cwd=clone, env=env, timeout=budget)
        write_text(log_dir / f"{entry.name}.{label}.log", _log_block(argv, result))
        exit_codes[label] = result.exit_code
        seconds[label] = round(result.seconds, 1)
        unused = max(0.0, budget - result.seconds)
        if result.timed_out:
            # Whatever a stopped run left is not its report: the record says TIMEOUT, and the
            # commands after it still run.
            raw_path.unlink(missing_ok=True)
            report_hashes[label] = None
            timeouts[label] = round(budget)
            print(f"[{entry.name}]   timed out: stopped at {budget:.0f}s", flush=True)
            continue
        if not raw_path.is_file() and result.stdout.strip():
            write_text(raw_path, result.stdout)
        report_hashes[label] = _digest(_read_bytes(raw_path))
        print(f"[{entry.name}]   exit {result.exit_code} in {result.seconds:.0f}s", flush=True)

    run = {
        "schema_version": RUN_SCHEMA,
        "source": _source(entry),
        "report_sha256": report_hashes,
        "input_constraints_sha256": input_hash,
        "constraints_sha256": _digest(frozen.encode() if frozen else None),
        "exit_codes": exit_codes,
        "seconds": seconds,
        "timeouts": timeouts,
        "paths": machine_paths(clone, python),
        "versions": machine_versions(env),
    }
    write_text(run_file, json.dumps(run, indent=2) + "\n")


def reduce_entry(entry: Entry, out_dir: Path) -> dict[str, Any]:
    """Reduce only the reports captured for this exact entry."""
    return _replay(entry, out_dir)[0]


def _advisories_ran(report: Mapping[str, Any]) -> bool:
    """A requested lookup needs evidence even when another lane already blocked release."""
    security = [
        row
        for row in _sequence(report.get("lanes"))
        if _mapping(row).get("lane") == "code_security"
    ]
    if len(security) != 1:
        return False
    runs = _sequence(security[0].get("tool_runs"))
    if len(runs) != 1:
        return False
    run = _mapping(runs[0])
    command = _sequence(run.get("command"))
    digest = run.get("osv_inventory_sha256")
    return (
        type(run.get("rc")) is int
        and run["rc"] == 0
        and any(command[i : i + 2] == ["security", "scan"] for i in range(len(command) - 1))
        and "--online" in command
        and isinstance(digest, str)
        and re.fullmatch(r"[a-f0-9]{64}", digest) is not None
        # No batch request is sent for an empty coordinate list.
        and digest != _digest(b"[]")
    )


def _supports_ship(label: str, report: Mapping[str, Any]) -> bool:
    """A successful process and intact bytes alone do not establish a passing run."""
    if label == "gate-fast":
        steps = _sequence(report.get("steps"))
        return (
            bool(steps)
            and report.get("profile") == "fast"
            and report.get("gate_profile") == "strict"
            and report.get("ok") is True
            and not report.get("failed_steps")
            and all(
                isinstance(step, dict)
                and step.get("id")
                and step.get("ok") is True
                and type(step.get("rc")) is int
                and step.get("rc") == 0
                and not (step.get("review") or step.get("environment_problem"))
                for step in steps
            )
        )
    if label == "doctor":
        tools = [_mapping(tool) for tool in _sequence(report.get("tool_runs"))]
        applicable = [tool for tool in tools if tool.get("applies") is not False]
        return (
            bool(applicable)
            and report.get("ok") is True
            and not report.get("failed_checks")
            and all(tool.get("tool") and tool.get("status") == "passed" for tool in applicable)
        )
    # Listing the matrix happens before the wheel is installed. Use its lane
    # contract only when checking attack reports, before reduction drops tool runs.
    try:
        from sdetkit.lanes import validate_lane
    except ImportError as exc:
        raise CorpusError("Install the SDETKit wheel to validate attack evidence.") from exc

    lanes = _sequence(report.get("lanes"))
    if not lanes or report.get("not_tested") or report.get("skipped"):
        return False
    seen: set[str] = set()
    for lane in lanes:
        if not isinstance(lane, dict) or lane.get("status") != "passed":
            return False
        name = lane.get("lane")
        if not isinstance(name, str) or name in seen or lane.get("not_run_reason"):
            return False
        if validate_lane(lane):
            return False
        # A tool can legitimately return nonzero, for example when exercising
        # an error path. A timeout or missing command cannot count as a run.
        for run in lane["tool_runs"]:
            if (
                type(run["rc"]) is not int
                or not isinstance(run["command"], list)
                or not run["command"]
            ):
                return False
        seen.add(name)
    return True


def _replay(
    entry: Entry, out_dir: Path, *, held: Path | None = None
) -> tuple[dict[str, Any], str | None]:
    # Verify the bytes we actually parse or promote. A receipt detects stale or mixed
    # files, but its producer must still be trusted independently.
    raw_dir = out_dir / "raw"
    run_file = raw_dir / f"{entry.name}.run.json"

    def invalid(reason: str) -> CorpusError:
        return CorpusError(f"{entry.name}: {reason}. Rerun without --from-raw.")

    try:
        run = json.loads(run_file.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise invalid(f"no run to reduce ({run_file}): {exc}") from exc
    if not isinstance(run, dict):
        raise invalid("invalid run manifest")
    legacy = "schema_version" not in run and "source" not in run
    hashes = run.get("report_sha256")
    exit_codes = run.get("exit_codes")
    timeouts = run.get("timeouts", {})
    labels = {key for key, _ in SDETKIT_RUNS}
    if not isinstance(exit_codes, dict) or not isinstance(timeouts, dict):
        raise invalid("missing or invalid command results")
    frozen = None
    if not legacy:
        if run.get("schema_version") != RUN_SCHEMA or run.get("source") != _source(entry):
            raise invalid("run source differs from the selected repository, commit or setup")
        if (
            not isinstance(hashes, dict)
            or set(hashes) != labels
            or set(exit_codes) != labels
            or not set(timeouts) <= labels
        ):
            raise invalid("incomplete command inventory")
        data = _read_bytes(out_dir / "constraints" / f"{entry.name}.txt")
        if "constraints_sha256" not in run or run["constraints_sha256"] != _digest(data):
            raise invalid("missing or changed dependency constraints")
        if "input_constraints_sha256" not in run:
            raise invalid("missing installation metadata")
        if entry.ecosystem == "python" and not data:
            raise invalid("missing installed Python constraints")
        if held is not None:
            # A first run may have no input. It cannot replace newly added pins.
            # An already applied update has the recorded output as its new input.
            current = _digest(_read_bytes(held))
            if current not in (run["input_constraints_sha256"], run["constraints_sha256"]):
                raise invalid("installation constraints changed since the run")
        if data is not None:
            try:
                frozen = data.decode("utf-8")
            except UnicodeError as exc:
                raise invalid("invalid dependency constraints") from exc

    def strings(key: str) -> dict[str, list[str]]:
        return {
            str(name): [str(text) for text in _sequence(texts)]
            for name, texts in _mapping(run.get(key)).items()
        }

    normalize = normalizer(strings("paths"), strings("versions"))
    reducers: dict[str, Callable[..., dict[str, Any]]] = {
        "gate-fast": reduce_gate_fast,
        "doctor": reduce_doctor,
        "attack": reduce_attack,
        "attack-release": reduce_attack,
    }
    blocks: dict[str, dict[str, Any]] = {}
    for label, _args in SDETKIT_RUNS:
        data = _read_bytes(raw_dir / f"{entry.name}.{label}.json")
        if not legacy and hashes[label] != _digest(data):
            raise invalid(f"missing or changed {label} report")
        if label in timeouts:
            if data is not None or exit_codes.get(label) is not None:
                raise invalid(f"contradictory {label} timeout")
            # The command's own budget: when it was stopped (raw/<name>.run.json) depends on how
            # long the commands before it took.
            budget = SDETKIT_BUDGETS[label]
            blocks[label] = {"exit_code": None, "decision": TIMEOUT, "budget_seconds": budget}
            continue
        if not legacy and (not data or type(exit_codes[label]) is not int):
            raise invalid(f"missing {label} report or exit code")
        try:
            report = json.loads(data) if data else None
        except ValueError as exc:
            raise invalid(f"invalid {label} report") from exc
        if data and not isinstance(report, dict):
            raise invalid(f"invalid {label} report")
        block = reducers[label](report, exit_codes.get(label), normalize)
        if not legacy:
            if block["decision"] not in DECISIONS:
                raise invalid(f"no valid decision for {label}")
            if (
                label == "attack-release"
                and entry.online_advisories
                and not _advisories_ran(report)
            ):
                raise invalid("missing or inconsistent advisory scan evidence for attack-release")
            if block["decision"] == "SHIP" and exit_codes[label] != 0:
                raise invalid(f"{label} reports SHIP with exit {exit_codes[label]}")
            if block["decision"] == "SHIP" and not _supports_ship(label, report):
                raise invalid(f"{label} reports SHIP without passing checks")
            if label in ("attack", "attack-release"):
                profile = "release" if label == "attack-release" else "default"
                if block["profile"] != profile:
                    raise invalid(f"expected the {profile} profile for {label}")
        blocks[label] = block
    record = make_record(
        entry, blocks["gate-fast"], blocks["doctor"], blocks["attack"], blocks["attack-release"]
    )
    if legacy:
        # Older artifacts can still explain what ran. They cannot attest a source revision.
        record["commit"] = record["repository"] = None
    return record, frozen


# --- the hand-checked verdicts and the page ---------------------------------------------------


def verdict_problems(entry: Entry, record: Mapping[str, Any]) -> list[str]:
    """Every way the record's verdicts and the entry's hand-checked verdict disagree without
    the entry saying so; empty when each verdict is the hand-checked one or a declared gap.

    A gap whose verdict now matches is a problem too: it is removed with the fix, so the list
    of gaps only shrinks when sdetkit got something right. A command stopped at its budget
    (TIMEOUT) is a verdict that differs like any other; a missing report is never one."""

    problems: list[str] = []
    for block, command in VERDICT_BLOCKS:
        verdict = record.get(block)
        if not isinstance(verdict, Mapping):
            problems.append(f"{entry.name}: the record has no {command} verdict (no {block} block)")
            continue
        decision = verdict.get("decision")
        if decision not in (*DECISIONS, TIMEOUT):
            problems.append(f"{entry.name}: the record has no {command} verdict ({decision})")
            continue
        gap = entry.gaps.get(block)
        if decision != entry.hand_checked and not gap:
            problems.append(
                f"{entry.name}: {command} reads {decision} and the hand-checked verdict is "
                f"{entry.hand_checked}: fix sdetkit, or say why in {block}_gap"
            )
        elif decision == entry.hand_checked and gap:
            problems.append(
                f"{entry.name}: {block}_gap is stale: {command} now reads the hand-checked "
                f"{decision}; remove the gap"
            )
    return problems


PAGE_START = "<!-- field-corpus:verdicts:start -->"
PAGE_END = "<!-- field-corpus:verdicts:end -->"


def _decision(record: Mapping[str, Any], block: str) -> str:
    return str(_mapping(record.get(block)).get("decision"))


def _attack_matches(entry: Entry, record: Mapping[str, Any]) -> str:
    default = _decision(record, "attack") == entry.hand_checked
    release = _decision(record, "attack_release") == entry.hand_checked
    if default and release:
        return "yes"
    if default:
        return "default profile only"
    return "release profile only" if release else "no"


def render_verdicts(corpus: Path) -> str:
    """The verdict table of docs/field-corpus.md, the count of entries attack matches, each
    gap and each hand-checked verdict's evidence: all from the corpus file and the expected
    records, so the page cannot say more than they do."""

    entries = load_corpus(corpus)
    records: dict[str, Mapping[str, Any]] = {}
    for entry in entries:
        expected = _read_report(expected_path(corpus, entry.name))
        if expected is None:
            raise CorpusError(f"no expected record for {entry.name}")
        records[entry.name] = expected
    commands = [command for _block, command in VERDICT_BLOCKS]
    lines = [
        f"| Repository | Ecosystem | Hand-checked | {' | '.join(commands)} | attack matches |",
        f"| --- | --- | --- |{' --- |' * len(commands)} --- |",
    ]
    gaps = []
    for entry in entries:
        record = records[entry.name]
        link = entry.url.removeprefix("https://").removeprefix("github.com/")
        decisions = [f"`{_decision(record, block)}`" for block, _command in VERDICT_BLOCKS]
        lines.append(
            f"| [{link}]({entry.url}) | {ECOSYSTEM_LABELS[entry.ecosystem]} "
            f"| `{entry.hand_checked}` | {' | '.join(decisions)} "
            f"| {_attack_matches(entry, record)} |"
        )
        for block, command in VERDICT_BLOCKS:
            decision = _decision(record, block)
            if decision != entry.hand_checked:
                why = entry.gaps.get(block) or "no gap declared"
                gaps.append(
                    f"- **{entry.name}**, `{command}` reads `{decision}`, hand-checked "
                    f"`{entry.hand_checked}`. {why[:1].upper()}{why[1:]}"
                )
    total = len(entries)
    matched = {
        block: sum(_decision(records[e.name], block) == e.hand_checked for e in entries)
        for block in ("attack", "attack_release")
    }
    lines += [
        "",
        f"`attack` gives the hand-checked verdict on {matched['attack']} of {total} entries, "
        f"and `attack --profile release` on {matched['attack_release']} of {total}.",
        "",
    ]
    if gaps:
        lines += [
            "Each verdict that is not the hand-checked one is a known gap, declared in "
            "`corpus.toml`:",
            "",
            *gaps,
        ]
    else:
        lines.append("Every verdict is the hand-checked one: no gap is declared.")
    lines += ["", "The hand-checked verdicts and their evidence:", ""]
    lines += [f"- **{e.name}**: `{e.hand_checked}`. {e.hand_checked_why}" for e in entries]
    return "\n".join(lines) + "\n"


def with_verdicts(page: str, block: str) -> str:
    """The page with what is between its two markers replaced by ``block``."""

    start, end = page.find(PAGE_START), page.find(PAGE_END)
    if start < 0 or end < start:
        raise CorpusError(f"the page has no {PAGE_START} ... {PAGE_END} block")
    return f"{page[: start + len(PAGE_START)]}\n\n{block}\n{page[end:]}"


# --- the command line -------------------------------------------------------------------------


def _summary_row(
    entry: Entry,
    record: Mapping[str, Any] | None,
    outcome: str,
    seconds: Mapping[str, float] | None = None,
) -> str:
    """One row of the job summary: each verdict, its exit code and how long its run took."""

    if record is None:
        return f"| {entry.name} | {entry.hand_checked} |{' |' * len(VERDICT_BLOCKS)} {outcome} |"
    cells = []
    for block, _command in VERDICT_BLOCKS:
        verdict = _mapping(record.get(block))
        # The run's label in SDETKIT_RUNS: gate_fast is gate-fast.
        took = (seconds or {}).get(block.replace("_", "-"))
        if verdict.get("decision") == TIMEOUT:
            stopped = took if isinstance(took, int | float) else verdict.get("budget_seconds")
            at = f"{stopped:.0f} s" if isinstance(stopped, int | float) else "its budget"
            cells.append(f"{TIMEOUT} (stopped at {at})")
            continue
        took_text = f", {took:.0f} s" if isinstance(took, int | float) else ""
        cells.append(f"{verdict.get('decision')} (exit {verdict.get('exit_code')}{took_text})")
    return f"| {entry.name} | {entry.hand_checked} | {' | '.join(cells)} | {outcome} |"


def _run_seconds(out_dir: Path, name: str) -> dict[str, float]:
    """How long each sdetkit run of the entry took, from raw/<name>.run.json."""

    try:
        run = json.loads((out_dir / "raw" / f"{name}.run.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {
        str(label): float(value)
        for label, value in _mapping(_mapping(run).get("seconds")).items()
        if isinstance(value, int | float)
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="field_corpus.py",
        description="Run sdetkit gate fast, doctor, attack and attack --profile release on the "
        "field corpus and compare the reduced results with the expected files.",
    )
    parser.add_argument("--corpus", type=Path, default=DEFAULT_CORPUS)
    parser.add_argument(
        "--only",
        action="append",
        default=[],
        metavar="NAME",
        help="Run this entry only (repeatable). Default: every entry.",
    )
    parser.add_argument(
        "--update",
        action="store_true",
        help="Write the records as the expected files instead of comparing.",
    )
    parser.add_argument(
        "--unpinned",
        action="store_true",
        help="Install each Python project without its constraints file, so its dependencies "
        "resolve to their newest versions (with --update, this records them).",
    )
    parser.add_argument(
        "--workdir",
        type=Path,
        default=DEFAULT_WORKDIR,
        help=f"Where the clones go; each run replaces them (default: {DEFAULT_WORKDIR}).",
    )
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=DEFAULT_OUT_DIR,
        help="Where the records, the raw reports, the logs and any diffs go.",
    )
    parser.add_argument(
        "--python",
        default=sys.executable,
        help="The interpreter that creates each Python project's .venv (default: this one).",
    )
    parser.add_argument(
        "--from-raw",
        action="store_true",
        help="Make the records from the raw reports an earlier run left in --out-dir (such as "
        "a workflow run's artifact). Only reports bound to this checkout and setup can "
        "match or update expectations. Older artifacts are diagnostic only.",
    )
    parser.add_argument(
        "--list-json",
        action="store_true",
        help="Print the entry names as a JSON list (for a CI matrix) and exit.",
    )
    parser.add_argument(
        "--write-page",
        action="store_true",
        help="Rewrite the verdict table of --page from the corpus file and the expected "
        "records, and exit. Nothing is fetched or run.",
    )
    parser.add_argument(
        "--page",
        type=Path,
        default=DEFAULT_PAGE,
        help="The page whose verdict table --write-page rewrites (default: docs/field-corpus.md).",
    )
    return parser


def _overlaps_reference(corpus: Path, out_dir: Path, entry: Entry) -> bool:
    # A live run clears its previous freeze before installing. Replay writes the
    # reduced record before comparison. Neither output may alias a reviewed input.
    for output, reference in (
        (out_dir / "constraints" / f"{entry.name}.txt", constraints_path(corpus, entry.name)),
        (out_dir / "records" / f"{entry.name}.json", expected_path(corpus, entry.name)),
    ):
        if output.resolve() == reference.resolve() or (
            output.exists() and reference.exists() and output.samefile(reference)
        ):
            return True
    return False


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        entries = load_corpus(args.corpus)
    except CorpusError as exc:
        print(f"field_corpus: {exc}", file=sys.stderr)
        return 2
    if args.list_json:
        print(json.dumps([entry.name for entry in entries]))
        return 0
    if args.write_page:
        try:
            page = args.page.read_text(encoding="utf-8")
            updated = with_verdicts(page, render_verdicts(args.corpus))
        except (OSError, CorpusError) as exc:
            print(f"field_corpus: {args.page}: {exc}", file=sys.stderr)
            return 2
        if updated != page:
            write_text(args.page, updated)
            print(f"wrote {args.page}")
        return 0
    unknown = sorted(set(args.only) - {entry.name for entry in entries})
    if unknown:
        print(f"field_corpus: not in the corpus: {', '.join(unknown)}", file=sys.stderr)
        return 2
    selected = [entry for entry in entries if not args.only or entry.name in args.only]

    out_dir: Path = args.out_dir.resolve()
    workdir: Path = args.workdir.resolve()
    if workdir == ROOT or ROOT in workdir.parents:
        # A clone inside this checkout would be part of sdetkit's own lint and test runs.
        print("field_corpus: --workdir must be outside this repository", file=sys.stderr)
        return 2
    if any(_overlaps_reference(args.corpus, out_dir, entry) for entry in selected):
        print(
            "field_corpus: --out-dir must keep records and constraints separate from the reviewed files",
            file=sys.stderr,
        )
        return 2
    (out_dir / "records").mkdir(parents=True, exist_ok=True)
    if not args.from_raw:
        workdir.mkdir(parents=True, exist_ok=True)

    differs, failed, unverified = [], [], []
    rows = []
    for entry in selected:
        held = constraints_path(args.corpus, entry.name)
        try:
            if not args.from_raw:
                run_entry(
                    entry,
                    workdir=workdir,
                    out_dir=out_dir,
                    sdetkit_python=sys.executable,
                    python=args.python,
                    constraints=held if held.is_file() and not args.unpinned else None,
                )
            # Only a live, deliberately unpinned install may refresh unrelated pins.
            refresh = args.unpinned and not args.from_raw
            record, frozen = _replay(entry, out_dir, held=None if refresh else held)
            if record["commit"] is None:
                message = "Unverified legacy evidence. Rerun without --from-raw."
                if args.update:
                    raise CorpusError(message)
                print(f"[{entry.name}] {message}", file=sys.stderr)
                diagnostic = out_dir / "records" / f"{entry.name}.json"
                if not diagnostic.exists():
                    write_text(diagnostic, render(record))
                unverified.append(entry.name)
                rows.append(_summary_row(entry, None, "unverified"))
                continue
        except CorpusError as exc:
            print(f"[{entry.name}] could not make a record: {exc}", file=sys.stderr)
            failed.append(entry.name)
            rows.append(_summary_row(entry, None, "no record"))
            continue
        actual = render(record)
        seconds = _run_seconds(out_dir, entry.name)
        write_text(out_dir / "records" / f"{entry.name}.json", actual)
        expected_file = expected_path(args.corpus, entry.name)
        expected = expected_file.read_text(encoding="utf-8") if expected_file.is_file() else None
        if args.update:
            changed = expected != actual
            if changed:
                expected_file.parent.mkdir(parents=True, exist_ok=True)
                write_text(expected_file, actual)
                print(f"[{entry.name}] wrote {expected_file}")
            if entry.ecosystem == "python" and frozen is not None:
                if not held.is_file() or held.read_text(encoding="utf-8") != frozen:
                    held.parent.mkdir(parents=True, exist_ok=True)
                    write_text(held, frozen)
                    print(f"[{entry.name}] wrote {held}")
                    changed = True
            rows.append(_summary_row(entry, record, "updated" if changed else "same", seconds))
            continue
        changes = diff(expected, actual, entry.name)
        if changes:
            differs.append(entry.name)
            write_text(out_dir / f"{entry.name}.diff", "".join(changes))
            print(f"[{entry.name}] differs from its expected file:")
            sys.stdout.writelines(changes)
            rows.append(_summary_row(entry, record, "**differs**", seconds))
        else:
            print(f"[{entry.name}] matches its expected file")
            rows.append(_summary_row(entry, record, "matches", seconds))

    summary = "\n".join(
        [
            "### SDETKit field corpus",
            "",
            "| Repository | Hand-checked "
            f"| {' | '.join(command for _block, command in VERDICT_BLOCKS)} | Result |",
            f"| --- | --- |{' --- |' * len(VERDICT_BLOCKS)} --- |",
            *rows,
            "",
        ]
    )
    write_text(out_dir / "summary.md", summary)
    step_summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if step_summary:
        with open(step_summary, "a", encoding="utf-8") as handle:
            handle.write(summary + "\n")

    if failed:
        print(f"field_corpus: no record for {', '.join(failed)}", file=sys.stderr)
        return 2
    if differs:
        print(
            f"field_corpus: {', '.join(differs)} differ from the expected files. If the change "
            "is intended, run with --update and commit the expected files.",
            file=sys.stderr,
        )
        return 1
    return 1 if unverified else 0


if __name__ == "__main__":
    raise SystemExit(main())
