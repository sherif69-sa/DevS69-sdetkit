#!/usr/bin/env python3
"""Run sdetkit on real public repositories and compare its verdicts with the expected ones.

Each entry of tests/field_corpus/corpus.toml names a repository, a pinned commit and how the
project installs its development environment. For each entry this script:

1. fetches that one commit into a work directory (no history);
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

A Python project installs with tests/field_corpus/constraints/<name>.txt as PIP_CONSTRAINT: the
``pip freeze`` of its .venv when its expected record was made. So a new release of one of its
dependencies does not change the record; ``--unpinned --update`` moves them forward on purpose.

Exit codes: 0 when every record matches, 1 when a record differs from its expected file (or
has none), 2 when a record could not be made (usage error, fetch or install failure).
``--update`` writes the records as the expected files, and each Python entry's installed
versions as its constraints file, instead of comparing them.
"""

from __future__ import annotations

import argparse
import difflib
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
ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CORPUS = ROOT / "tests" / "field_corpus" / "corpus.toml"
DEFAULT_OUT_DIR = ROOT / "build" / "field-corpus"
DEFAULT_WORKDIR = Path(tempfile.gettempdir()) / "sdetkit-field-corpus"

ECOSYSTEMS = ("python", "node", "rust", "go")
NAME_RE = re.compile(r"[a-z0-9][a-z0-9_.-]*")
COMMIT_RE = re.compile(r"[0-9a-f]{40}")
FETCH_ATTEMPTS = 3
INSTALL_TIMEOUT = 1800
SDETKIT_TIMEOUT = 2700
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
DROPPED_ENV = ("VIRTUAL_ENV", "PYTHONPATH", "PYTHONHOME", "PYTHONSTARTUP", "CONDA_PREFIX")


class CorpusError(Exception):
    """The corpus file is not usable, or a record could not be made."""


@dataclass(frozen=True)
class Entry:
    name: str
    url: str
    commit: str
    ecosystem: str
    install: tuple[str, ...] = ()
    env: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class CommandResult:
    exit_code: int | None
    stdout: str
    stderr: str
    seconds: float
    timed_out: bool = False


# --- the corpus file ------------------------------------------------------------------------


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
    unknown = sorted(set(raw) - {"name", "url", "commit", "ecosystem", "install", "env"})
    if unknown:
        raise CorpusError(f"{where}: unknown keys {', '.join(unknown)}")
    return Entry(name, url, commit, ecosystem, tuple(install), dict(env))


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
    """The pinned commit alone, checked out in dest."""

    if dest.exists():
        _remove_tree(dest)
    dest.mkdir(parents=True)
    git = ["git", "-c", "init.defaultBranch=main", "-c", "advice.detachedHead=false", "-C"]
    git += [str(dest)]
    _check(run_command([*git, "init", "-q"], cwd=dest, env=env, timeout=60), "git init")
    fetch_argv = [*git, "fetch", "-q", "--depth", "1", "--no-tags", entry.url, entry.commit]
    for attempt in range(1, FETCH_ATTEMPTS + 1):
        result = run_command(fetch_argv, cwd=dest, env=env, timeout=600)
        if result.exit_code == 0 or attempt == FETCH_ATTEMPTS:
            break
        # A dropped connection (git's "Error in the HTTP2 framing layer") is not the corpus's
        # finding: try again before failing the run.
        print(f"[{entry.name}] git fetch failed (exit {result.exit_code}), retrying", flush=True)
        time.sleep(10 * attempt)
    _check(result, "git fetch")
    checkout = [*git, "checkout", "-q", "--detach", "FETCH_HEAD"]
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


def normalizer(paths: Mapping[str, Sequence[str]]) -> Callable[[str], str]:
    """Replace each machine path with its role's token (PATH_TOKENS), the longest path first,
    so a clone inside the home directory reads <repo>, not ~/...."""

    forms: dict[str, str] = {}
    for role, token in PATH_TOKENS:
        for text in paths.get(role, ()):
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
        else:
            status = "passed" if step.get("ok") else "failed"
        item = {"id": str(step.get("id", "")), "status": status}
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


# In this order: the front door runs on the clone as gate fast and doctor left it.
SDETKIT_RUNS = (
    ("gate-fast", ("gate", "fast", "--format", "json", "--stable-json")),
    ("doctor", ("doctor", "--format", "json")),
    ("attack", ("attack", "--format", "json")),
    ("attack-release", ("attack", "--profile", "release", "--format", "json")),
)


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

    Beside them, raw/<name>.run.json keeps each exit code, how long each run took and the
    paths the reports may quote, so the record can be made again (``--from-raw``) on another
    machine. A Python project's installed versions go to out_dir/constraints/<name>.txt.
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
    install_log: list[str] = []
    held = " at the versions of its constraints file" if constraints else ""
    print(f"[{entry.name}] installing ({entry.ecosystem}){held}", flush=True)
    try:
        frozen = install(entry, clone, env, python, install_log, constraints)
    finally:
        write_text(log_dir / f"{entry.name}.install.log", "".join(install_log))
    if frozen:
        write_text(frozen_file, frozen)

    exit_codes: dict[str, int | None] = {}
    seconds: dict[str, float] = {}
    for label, args in SDETKIT_RUNS:
        raw_path = raw_dir / f"{entry.name}.{label}.json"
        raw_path.unlink(missing_ok=True)
        argv = [sdetkit_python, "-m", "sdetkit", *args, "--out", str(raw_path)]
        print(f"[{entry.name}] sdetkit {' '.join(args)}", flush=True)
        result = run_command(argv, cwd=clone, env=env, timeout=SDETKIT_TIMEOUT)
        write_text(log_dir / f"{entry.name}.{label}.log", _log_block(argv, result))
        if result.timed_out:
            raise CorpusError(f"sdetkit {' '.join(args)}: timed out after {result.seconds:.0f}s")
        if not raw_path.is_file() and result.stdout.strip():
            write_text(raw_path, result.stdout)
        exit_codes[label] = result.exit_code
        seconds[label] = round(result.seconds, 1)
        print(f"[{entry.name}]   exit {result.exit_code} in {result.seconds:.0f}s", flush=True)

    run = {"exit_codes": exit_codes, "seconds": seconds, "paths": machine_paths(clone, python)}
    write_text(run_file, json.dumps(run, indent=2) + "\n")


def reduce_entry(entry: Entry, out_dir: Path) -> dict[str, Any]:
    """The record of one entry, from the raw reports its run left in out_dir/raw."""

    raw_dir = out_dir / "raw"
    run_file = raw_dir / f"{entry.name}.run.json"
    try:
        run = json.loads(run_file.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise CorpusError(f"no run to reduce ({run_file}): {exc}") from exc
    exit_codes = _mapping(run.get("exit_codes"))
    paths = {
        str(role): [str(text) for text in _sequence(texts)]
        for role, texts in _mapping(run.get("paths")).items()
    }
    normalize = normalizer(paths)
    reports = {
        label: _read_report(raw_dir / f"{entry.name}.{label}.json") for label, _args in SDETKIT_RUNS
    }
    return make_record(
        entry,
        reduce_gate_fast(reports["gate-fast"], exit_codes.get("gate-fast"), normalize),
        reduce_doctor(reports["doctor"], exit_codes.get("doctor"), normalize),
        reduce_attack(reports["attack"], exit_codes.get("attack"), normalize),
        reduce_attack(reports["attack-release"], exit_codes.get("attack-release"), normalize),
    )


# --- the command line -------------------------------------------------------------------------


# The record's verdict blocks, and the command each one is the verdict of.
VERDICT_BLOCKS = (
    ("gate_fast", "gate fast"),
    ("doctor", "doctor"),
    ("attack", "attack"),
    ("attack_release", "attack --profile release"),
)


def _summary_row(name: str, record: Mapping[str, Any] | None, outcome: str) -> str:
    if record is None:
        return f"| {name} |{' |' * len(VERDICT_BLOCKS)} {outcome} |"
    cells = []
    for block, _command in VERDICT_BLOCKS:
        verdict = _mapping(record.get(block))
        cells.append(f"{verdict.get('decision')} (exit {verdict.get('exit_code')})")
    return f"| {name} | {' | '.join(cells)} | {outcome} |"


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
        "a workflow run's artifact), without fetching, installing or running anything.",
    )
    parser.add_argument(
        "--list-json",
        action="store_true",
        help="Print the entry names as a JSON list (for a CI matrix) and exit.",
    )
    return parser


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
    (out_dir / "records").mkdir(parents=True, exist_ok=True)
    if not args.from_raw:
        workdir.mkdir(parents=True, exist_ok=True)

    differs, failed = [], []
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
            record = reduce_entry(entry, out_dir)
        except CorpusError as exc:
            print(f"[{entry.name}] could not make a record: {exc}", file=sys.stderr)
            failed.append(entry.name)
            rows.append(_summary_row(entry.name, None, "no record"))
            continue
        actual = render(record)
        write_text(out_dir / "records" / f"{entry.name}.json", actual)
        expected_file = expected_path(args.corpus, entry.name)
        expected = expected_file.read_text(encoding="utf-8") if expected_file.is_file() else None
        if args.update:
            changed = expected != actual
            if changed:
                expected_file.parent.mkdir(parents=True, exist_ok=True)
                write_text(expected_file, actual)
                print(f"[{entry.name}] wrote {expected_file}")
            frozen_file = out_dir / "constraints" / f"{entry.name}.txt"
            if entry.ecosystem == "python" and frozen_file.is_file():
                frozen = frozen_file.read_text(encoding="utf-8")
                if not held.is_file() or held.read_text(encoding="utf-8") != frozen:
                    held.parent.mkdir(parents=True, exist_ok=True)
                    write_text(held, frozen)
                    print(f"[{entry.name}] wrote {held}")
                    changed = True
            rows.append(_summary_row(entry.name, record, "updated" if changed else "same"))
            continue
        changes = diff(expected, actual, entry.name)
        if changes:
            differs.append(entry.name)
            write_text(out_dir / f"{entry.name}.diff", "".join(changes))
            print(f"[{entry.name}] differs from its expected file:")
            sys.stdout.writelines(changes)
            rows.append(_summary_row(entry.name, record, "**differs**"))
        else:
            print(f"[{entry.name}] matches its expected file")
            rows.append(_summary_row(entry.name, record, "matches"))

    summary = "\n".join(
        [
            "### SDETKit field corpus",
            "",
            f"| Repository | {' | '.join(command for _block, command in VERDICT_BLOCKS)} "
            "| Result |",
            f"| --- |{' --- |' * len(VERDICT_BLOCKS)} --- |",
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
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
