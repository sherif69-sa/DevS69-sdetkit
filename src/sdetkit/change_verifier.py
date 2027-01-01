"""`sdetkit verify change`: check a change from anyone (a person, an AI agent) by running it.

A change is either a patch file applied on top of a base commit, or a base and a head commit.
The verifier never touches the caller's working tree:

1. clone the repository into a temporary folder and build the change there
2. run the tests on the base and on the change, with the clone's code first on the import path
3. compare the two runs: tests that broke, tests that went missing, tests now skipped
4. read the test files before and after: assertions removed, skip/xfail markers added,
   test or coverage configuration changed
5. write the report, the canonical patch, both JUnit files and an in-toto attestation that
   standard tools (GitHub `actions/attest`, `cosign attest-blob`) can sign, to `--out-dir`
   or, without one, to the project's folder in the user's cache: never into the project

The tests run the change's own code. Run it where you would run that code anyway (CI, a
sandbox); the commands get a reduced environment, without tokens or credentials.
"""

from __future__ import annotations

import argparse
import ast
import configparser
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import tomllib
from collections import Counter
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from pathlib import Path, PurePosixPath
from typing import Any

from sdetkit import ci_weakening, original_tests, pytest_subtests
from sdetkit.changed_coverage import (
    changed_lines,
    coverage_line,
    coverage_rcfile,
    not_measured,
    not_run_items,
    read_coverage_json,
    read_go_profile,
    read_istanbul_json,
    read_jacoco_xml,
    read_lcov,
    summarize,
    write_test_contexts_plugin,
)
from sdetkit.changed_mutation import (
    DEFAULT_MAX_MUTANTS,
    Mutant,
    mutate_changed_lines,
    mutation_line,
    survivor_items,
)
from sdetkit.coverage_thresholds import is_threshold_file
from sdetkit.coverage_thresholds import lowered as threshold_lowered
from sdetkit.coverage_thresholds import thresholds as coverage_thresholds
from sdetkit.gates.project_env import ProjectPython, resolve_project_python
from sdetkit.gates.security_gate import exact_secrets
from sdetkit.go_tests import _module_path as go_module_path
from sdetkit.go_tests import (
    dependent_test_packages,
    go_package_args,
    go_test_facts,
    go_test_fingerprints,
    is_go_test_file,
    package_dir,
    run_go_tests,
    test_dependencies,
)
from sdetkit.isolated_proof_runner import _execution_environment as _reduced_environment
from sdetkit.java_tests import RUNNERS as JAVA_RUNNERS
from sdetkit.java_tests import (
    detect_java_runner,
    is_java_build_file,
    is_java_test_file,
    is_java_test_side,
    jacoco_reports,
    java_test_config,
    java_test_facts,
    java_test_fingerprints,
    java_test_id,
    run_java_tests,
)
from sdetkit.js_tests import (
    RUNNERS,
    coverage_unavailable,
    detect_runner,
    is_js_config_file,
    is_js_test_file,
    js_test_facts,
    js_test_fingerprints,
    link_node_modules,
    package_test_config,
    run_js_tests,
)
from sdetkit.junit import ReportError, failure_exit_code, read_report
from sdetkit.network_boundary import (
    PROOF_EXECUTION_ALLOWED,
    assess_network_boundary,
    build_loopback_isolated_argv,
    unavailable_reason,
)
from sdetkit.rust_tests import (
    is_rust_test_file,
    run_cargo_tests,
    rust_test_facts,
    rust_test_fingerprints,
    test_module_lines,
)
from sdetkit.state_dir import CACHE_DIR_ENV, SHOWN_PREFIX, project_state_dir, shown
from sdetkit.utils.patchio import decode_git_output, patch_bytes, read_patch, write_patch
from sdetkit.verdict import build_verdict
from sdetkit.versioning import tool_version

SCHEMA_VERSION = "sdetkit.change_verification.v1"
STATEMENT_TYPE = "https://in-toto.io/Statement/v1"
PREDICATE_TYPE = "https://sherif69-sa.github.io/DevS69-sdetkit/attestations/change-verification/v1"
# The reports' folder within the project's folder in the user's cache (sdetkit.state_dir),
# where they go when no folder is chosen: never into the project.
OUT_DIR_NAME = "change-verification"
# Where they went before when no folder was chosen: under the folder the command ran from,
# so into the project.
LEGACY_OUT_DIR = Path("build") / "sdetkit" / "change-verification"
DEFAULT_TIMEOUT_SECONDS = 900
OUTPUT_TAIL_CHARS = 4000

VERIFIED = "VERIFIED"
REVIEW = "REVIEW"
FAILED = "FAILED"
NOT_RUN = "NOT_RUN"
# The shared verdict for each status; a person still reads what the change means.
_SHARED_DECISION = {VERIFIED: "SHIP", REVIEW: "REVIEW", FAILED: "NO_SHIP", NOT_RUN: "NOT_RUN"}
EXIT_CODES = {VERIFIED: 0, REVIEW: 1, FAILED: 2, NOT_RUN: 2}

# Configuration that decides which tests run and how strictly: a change here can make a
# failing suite pass without fixing anything.
PYTEST_CONFIG_FILES = frozenset({"pytest.ini", "tox.ini", "setup.cfg"})
# Test harness files that can change what runs, but usually change for ordinary reasons.
HARNESS_FILE_NAMES = frozenset({"conftest.py", "noxfile.py"})
HARNESS_PREFIXES = (".github/workflows/",)
_SKIP_WORDS = ("skip", "skipif", "xfail")
RUNNER_CHOICES = ("auto", "pytest", *RUNNERS, "go", "cargo", *JAVA_RUNNERS)
# A repository with any of these is a Python project: `auto` runs pytest there.
_PYTHON_MARKERS = ("pyproject.toml", "setup.py", "setup.cfg", "pytest.ini", "tox.ini")

JsonObject = dict[str, Any]


# Wraps a command so it runs without network access (see `--network deny`).
Isolate = Callable[[list[str]], list[str]]


class ChangeError(ValueError):
    """The change could not be built (a bad ref, a patch that does not apply)."""


def _git(
    cwd: Path,
    *args: str,
    env: Mapping[str, str] | None = None,
    repository_line_endings: bool = False,
) -> str:
    # The clone and the patches keep each file's bytes as stored (core.autocrlf=false). Reading
    # the working tree (`repository_line_endings`) converts line endings as the repository's own
    # settings say, as a commit would: with Git for Windows' default core.autocrlf=true, files
    # checked out with CRLF are stored with LF.
    line_endings = () if repository_line_endings else ("-c", "core.autocrlf=false")
    completed = subprocess.run(
        ["git", *line_endings, *args],
        cwd=cwd,
        env=dict(env) if env is not None else None,
        capture_output=True,
        timeout=120,
        check=False,
        shell=False,
    )
    if completed.returncode != 0:
        stderr = completed.stderr.decode("utf-8", errors="replace").strip()
        raise ChangeError(f"git {' '.join(args)} failed: {stderr}")
    # Byte for byte: a diff keeps each file's CRLF line endings and non-UTF-8 bytes, so the
    # patch written from it applies on every platform.
    return decode_git_output(completed.stdout)


def pull_request_change(repo_root: Path, number: int, remote: str = "origin") -> tuple[str, str]:
    """(base, head) of pull request `number` on `remote` (GitHub's `refs/pull/<n>/head`): the
    head as fetched now, and the base where it left the remote's default branch, as "Files
    changed" shows it. The head is kept as `refs/sdetkit/pull/<n>`; the working tree, the
    branches and the index are not touched."""

    if number < 1:
        raise ChangeError("--pr takes a pull request number")
    local = f"refs/sdetkit/pull/{number}"
    _git(repo_root, "fetch", "--quiet", "--no-tags", remote, f"+refs/pull/{number}/head:{local}")
    head = _git(repo_root, "rev-parse", local).strip()
    try:
        default = _git(repo_root, "symbolic-ref", "--short", f"refs/remotes/{remote}/HEAD").strip()
    except ChangeError:
        default = f"{remote}/main"
    branch = default.split("/", 1)[1] if "/" in default else default
    # The base branch as it is on the remote now, so the merge base is the PR's own.
    _git(
        repo_root,
        "fetch",
        "--quiet",
        "--no-tags",
        remote,
        f"+refs/heads/{branch}:refs/remotes/{remote}/{branch}",
    )
    base = _git(repo_root, "merge-base", f"refs/remotes/{remote}/{branch}", head).strip()
    return base, head


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _resolve_commit(repo_root: Path, ref: str) -> str:
    try:
        return _git(repo_root, "rev-parse", "--verify", f"{ref}^{{commit}}").strip()
    except ChangeError:
        raise ChangeError(f"not a commit in {repo_root}: {ref}") from None


def _commit_identity() -> tuple[str, ...]:
    return (
        "-c",
        "user.name=SDETKit Change Verifier",
        "-c",
        "user.email=change-verifier@invalid.local",
    )


def default_out_dir(repo_root: Path) -> Path:
    """Where the reports go when no folder is chosen: the project's own folder in the user's
    cache (`sdetkit.state_dir`), where `sdetkit attack` keeps its evidence too, so the project
    is left as it was."""

    return project_state_dir(repo_root) / OUT_DIR_NAME


def _cache_out_dir(repo_root: Path) -> Path:
    """`default_out_dir`, made before anything runs: a cache that cannot hold the reports stops
    the run with the ways to choose a folder, not after the tests ran."""

    try:
        out_dir = default_out_dir(repo_root)
        out_dir.mkdir(parents=True, exist_ok=True)
    # RuntimeError: the machine has no home directory to hold a cache.
    except (OSError, RuntimeError) as exc:
        raise ChangeError(
            f"the reports cannot be kept in the user's cache ({exc}); pass --out-dir DIR, or "
            f"set {CACHE_DIR_ENV} to a folder that can be written to"
        ) from None
    return out_dir


def stale_report_note(out_dir: Path) -> str:
    """What a run that writes to the user's cache says while `LEGACY_OUT_DIR` still holds a
    report: nothing updates it there any more, and a person who opens it as before would take
    another run's verdict for this one's. Empty when there is none."""

    reports = ("change-verification.json", "change-verification.md")
    if not any(os.path.isfile(LEGACY_OUT_DIR / name) for name in reports):
        return ""
    return (
        f"note: the report in {LEGACY_OUT_DIR.as_posix()} is another run's: without --out-dir, "
        f"verify change no longer writes there. This run's folder is {out_dir.as_posix()}. "
        "Remove the old folder to end this note."
    )


def working_tree_patch(
    repo_root: Path, *, out_dir: Path | None = None, old_out_dirs: Sequence[Path] = ()
) -> str:
    """The uncommitted change (staged, unstaged and untracked files) as a patch on HEAD.

    It is built in a throwaway index, so the repository's own index is never touched; files the
    repository ignores stay out, as they would from a commit. So do the untracked reports inside
    the repository in `out_dir`, this run's folder, and in `old_out_dirs`, where earlier runs
    wrote theirs.
    """

    with tempfile.TemporaryDirectory(prefix="sdetkit-index-") as temp_dir:
        environment = {**os.environ, "GIT_INDEX_FILE": str(Path(temp_dir) / "index")}
        # With the repository's own line-ending settings throughout: `add` stores the files as a
        # commit would, and `diff --cached` reads a stat-clean file from the working tree rather
        # than its blob, so it must convert it the same way.
        _git(repo_root, "read-tree", "HEAD", env=environment, repository_line_endings=True)
        _git(repo_root, "add", "-A", env=environment, repository_line_endings=True)
        for folder in [*([] if out_dir is None else [out_dir]), *old_out_dirs]:
            try:
                output = folder.resolve().relative_to(repo_root.resolve())
            except ValueError:
                output = None
            if output is not None:
                if output == Path("."):
                    raise ChangeError(
                        "--working-tree needs an output directory separate from the repository root"
                    )
                # Only generated, untracked output is omitted. Tracked or staged evidence
                # changes remain part of the change, and the real index stays untouched.
                untracked = _git(
                    repo_root,
                    "ls-files",
                    "--others",
                    "--exclude-standard",
                    "-z",
                    "--",
                    f":(literal){output.as_posix()}",
                ).split("\0")
                generated_names = {
                    "change.patch",
                    "change-verification.json",
                    "change-verification.md",
                    "change-verification.intoto.json",
                    "change-verification.predicate.json",
                    "tests-base.xml",
                    "tests-proof.xml",
                    "tests-head.xml",
                    *original_tests.JUNIT_FILES.values(),
                }
                for path in filter(None, untracked):
                    if Path(path).name not in generated_names:
                        continue
                    _git(
                        repo_root,
                        "reset",
                        "--quiet",
                        "HEAD",
                        "--",
                        f":(literal){path}",
                        env=environment,
                        repository_line_endings=True,
                    )
        return _git(
            repo_root,
            "diff",
            "--cached",
            "--binary",
            "HEAD",
            env=environment,
            repository_line_endings=True,
        )


def build_change(
    *, repo_root: Path, workspace: Path, base: str, head: str = "", patch_text: str = ""
) -> JsonObject:
    """Clone the repository into `workspace` and leave the change committed there."""

    base_sha = _resolve_commit(repo_root, base)
    head_sha = _resolve_commit(repo_root, head) if head else ""
    environment = _execution_environment()
    _git(
        repo_root,
        "clone",
        "--config",
        "core.autocrlf=false",
        "--quiet",
        "--no-checkout",
        str(repo_root),
        str(workspace),
    )
    if head_sha:
        _git(workspace, "checkout", "--quiet", "--detach", head_sha, env=environment)
    else:
        _git(workspace, "checkout", "--quiet", "--detach", base_sha, env=environment)
        patch_file = workspace.parent / "incoming.patch"
        write_patch(patch_file, patch_text)
        try:
            _git(
                workspace,
                "apply",
                "--index",
                "--whitespace=nowarn",
                str(patch_file),
                env=environment,
            )
        except ChangeError as exc:
            raise ChangeError(f"the patch does not apply to {base_sha[:12]}: {exc}") from None
        _git(
            workspace,
            *_commit_identity(),
            "commit",
            "--quiet",
            "--no-verify",
            "--allow-empty",
            "-m",
            "change under verification",
            env=environment,
        )
        head_sha = _git(workspace, "rev-parse", "HEAD", env=environment).strip()
    diff = _git(workspace, "diff", "--no-ext-diff", "--binary", base_sha, head_sha, env=environment)
    changed: list[JsonObject] = []
    for line in _git(
        workspace, "diff", "--name-status", "-M", base_sha, head_sha, env=environment
    ).splitlines():
        parts = line.split("\t")
        if len(parts) >= 2:
            changed.append({"status": parts[0][:1], "path": parts[-1], "old_path": parts[1]})
    return {
        "base_sha": base_sha,
        "head_sha": head_sha,
        "head_source": "commit" if head else "patch",
        "diff": diff,
        "patch_sha256": _sha256(patch_bytes(diff)),
        "changed": changed,
    }


# --- what the test files say ------------------------------------------------------------


def _is_test_file(path: str) -> bool:
    name = PurePosixPath(path).name
    return path.endswith(".py") and (
        name.startswith("test_")
        or name.endswith("_test.py")
        or "tests" in PurePosixPath(path).parts
    )


def _mentions_skip(node: ast.AST) -> bool:
    for sub in ast.walk(node):
        word = (
            sub.attr
            if isinstance(sub, ast.Attribute)
            else sub.id
            if isinstance(sub, ast.Name)
            else ""
        )
        if word in _SKIP_WORDS:
            return True
    return False


def _is_tautological_assert(node: ast.Assert) -> bool:
    """Check if an assertion is a trivial tautology (e.g. constant True/1, or x == x)."""
    if isinstance(node.test, ast.Constant):
        if node.test.value is True or node.test.value == 1:
            return True
    if isinstance(node.test, ast.Name) and node.test.id == "True":
        return True
    if (
        isinstance(node.test, ast.Compare)
        and len(node.test.ops) == 1
        and isinstance(node.test.ops[0], (ast.Eq, ast.Is))
    ):
        left = node.test.left
        right = node.test.comparators[0]
        if isinstance(left, ast.Name) and isinstance(right, ast.Name) and left.id == right.id:
            return True
        if (
            isinstance(left, ast.Attribute)
            and isinstance(right, ast.Attribute)
            and ast.dump(left) == ast.dump(right)
        ):
            return True
    return False


def _tautology_count(node: ast.AST) -> int:
    return sum(
        1 for sub in ast.walk(node) if isinstance(sub, ast.Assert) and _is_tautological_assert(sub)
    )


def _swallowed_exception_count(node: ast.AST) -> int:
    count = 0
    for sub in ast.walk(node):
        if isinstance(sub, ast.Try):
            for h in sub.handlers:
                if h.type is None or (
                    isinstance(h.type, ast.Name) and h.type.id in ("Exception", "BaseException")
                ):
                    if len(h.body) == 1 and isinstance(h.body[0], ast.Pass):
                        count += 1
    return count


def _assertion_count(node: ast.AST) -> int:
    count = 0
    for sub in ast.walk(node):
        if isinstance(sub, ast.Assert):
            # Asserting a constant that is always true checks nothing.
            if not (isinstance(sub.test, ast.Constant) and sub.test.value):
                count += 1
        elif isinstance(sub, ast.Call):
            func = sub.func
            word = (
                func.attr
                if isinstance(func, ast.Attribute)
                else func.id
                if isinstance(func, ast.Name)
                else ""
            )
            if word.startswith("assert") or word in {"raises", "warns", "fail"}:
                count += 1
    return count


# unittest and mock assertions that check only truth, an exception or that a call happened:
# every other `assert...` method compares the result with an expected value.
_TRUTH_ONLY_ASSERTS = frozenset(
    {
        "assertTrue",
        "assertFalse",
        "assertRaises",
        "assertRaisesRegex",
        "assertWarns",
        "assertWarnsRegex",
        "assertLogs",
        "assertNoLogs",
        "assert_called",
        "assert_called_once",
        "assert_not_called",
    }
)


def _comparison_count(node: ast.AST) -> int:
    """Assertions that compare a result with an expected value (`==`, `in`, `<`, `is`,
    `assertEqual`, `assertIn` ...), as opposed to checking only that it is truthy."""

    count = 0
    for sub in ast.walk(node):
        if isinstance(sub, ast.Assert):
            if any(isinstance(part, ast.Compare) for part in ast.walk(sub.test)):
                count += 1
        elif isinstance(sub, ast.Call):
            func = sub.func
            word = (
                func.attr
                if isinstance(func, ast.Attribute)
                else func.id
                if isinstance(func, ast.Name)
                else ""
            )
            if word.startswith("assert") and word not in _TRUTH_ONLY_ASSERTS:
                count += 1
    return count


def _skips_in_body(node: ast.AST) -> int:
    count = 0
    for sub in ast.walk(node):
        if isinstance(sub, ast.Call) and isinstance(sub.func, ast.Attribute):
            if sub.func.attr in {"skip", "xfail"}:
                count += 1
    return count


def test_facts(source: str, *, anti_cheating: bool = False) -> dict[str, JsonObject]:
    """{test name: {"assertions": n, "skips": n}} for every test function in a file."""

    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return {}
    module_skips = sum(
        1
        for node in tree.body
        if isinstance(node, ast.Assign)
        and any(isinstance(t, ast.Name) and t.id == "pytestmark" for t in node.targets)
        and _mentions_skip(node.value)
    )
    facts: dict[str, JsonObject] = {}
    # Assertions moved into a helper in the same file still check the test's result.
    helpers = {
        node.name: node
        for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and not node.name.startswith("test")
    }
    helper_counts: dict[str, int] = {}

    def with_helpers(body: ast.Module, seen: frozenset[str]) -> int:
        count = _assertion_count(body)
        for sub in ast.walk(body):
            if isinstance(sub, ast.Call) and isinstance(sub.func, ast.Name):
                name = sub.func.id
                if name in helpers and name not in seen:
                    if name not in helper_counts:
                        helper_body = ast.Module(body=helpers[name].body, type_ignores=[])
                        helper_counts[name] = with_helpers(helper_body, seen | {name})
                    count += helper_counts[name]
        return count

    def add(func: ast.FunctionDef | ast.AsyncFunctionDef, qualname: str, inherited: int) -> None:
        # The body alone: walking the function itself would count its decorators twice.
        body = ast.Module(body=func.body, type_ignores=[])
        skips = inherited + _skips_in_body(body)
        skips += sum(1 for decorator in func.decorator_list if _mentions_skip(decorator))
        entry: dict[str, Any] = {
            "assertions": with_helpers(body, frozenset()),
            "skips": skips,
        }
        if anti_cheating:
            entry["tautologies"] = _tautology_count(body)
            entry["swallowed_exceptions"] = _swallowed_exception_count(body)
            entry["comparisons"] = _comparison_count(body)
        facts[qualname] = entry

    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith(
            "test"
        ):
            add(node, node.name, module_skips)
        elif isinstance(node, ast.ClassDef):
            class_skips = module_skips + sum(
                1 for decorator in node.decorator_list if _mentions_skip(decorator)
            )
            for item in node.body:
                if isinstance(
                    item, (ast.FunctionDef, ast.AsyncFunctionDef)
                ) and item.name.startswith("test"):
                    add(item, f"{node.name}.{item.name}", class_skips)
    return facts


def test_fingerprints(source: str) -> dict[str, str]:
    """{test name: fingerprint of its arguments, decorators and body}, line numbers aside.

    Two tests with the same fingerprint check the same thing: a test that disappears while one
    with its fingerprint appears was renamed or moved, not removed.
    """

    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return {}

    def fingerprint(func: ast.FunctionDef | ast.AsyncFunctionDef) -> str:
        parts = [ast.dump(func.args), *map(ast.dump, func.decorator_list)]
        parts += [ast.dump(statement) for statement in func.body]
        return hashlib.sha256("\n".join(parts).encode("utf-8")).hexdigest()

    prints: dict[str, str] = {}
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith(
            "test"
        ):
            prints[node.name] = fingerprint(node)
        elif isinstance(node, ast.ClassDef):
            for item in node.body:
                if isinstance(
                    item, (ast.FunctionDef, ast.AsyncFunctionDef)
                ) and item.name.startswith("test"):
                    prints[f"{node.name}.{item.name}"] = fingerprint(item)
    return prints


def _text_or_empty(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _test_junit_id(path: str, test: str) -> str:
    """The JUnit id of a test function, as `junit_id` gives it for its node id."""

    return junit_id(f"{path}::{test.replace('.', '::')}")


def _test_readers(
    path: str,
) -> tuple[Callable[[str], dict[str, JsonObject]], Callable[[str], dict[str, str]]]:
    if is_js_test_file(path):
        return js_test_facts, js_test_fingerprints
    if is_go_test_file(path):
        return go_test_facts, go_test_fingerprints
    if is_rust_test_file(path):
        return rust_test_facts, rust_test_fingerprints
    if is_java_test_file(path):
        return java_test_facts, java_test_fingerprints
    return test_facts, test_fingerprints


def _file_at(workspace: Path, sha: str, path: str) -> str | None:
    try:
        # `./`: the path is the folder's (a project's), not the repository root's.
        return _git(workspace, "show", f"{sha}:./{path}")
    except ChangeError:
        return None


def _finding(code: str, message: str, *, blocking: bool, items: Sequence[str] = ()) -> JsonObject:
    return {"code": code, "message": message, "blocking": blocking, "items": sorted(items)}


def added_credentials(workspace: Path, change: Mapping[str, Any]) -> list[str]:
    """Where the change adds a credential with a fixed shape: `path:line (what)`, never the key.

    A key already in the file before the change is not the change's: lines are compared by
    their text, so one moved or kept is not counted, and one more copy is.
    """

    base_sha, head_sha = change["base_sha"], change["head_sha"]
    items: list[str] = []
    for entry in change["changed"]:
        path, old_path, status = entry["path"], entry["old_path"], entry["status"]
        if status == "D":
            continue
        after = _file_at(workspace, head_sha, path) or ""
        before = "" if status == "A" else _file_at(workspace, base_sha, old_path) or ""
        before_lines = before.splitlines()
        kept: dict[str, int] = {}
        for hit in exact_secrets(old_path, before, workspace):
            text = before_lines[hit.line - 1].strip()
            kept[text] = kept.get(text, 0) + 1
        after_lines = after.splitlines()
        for hit in exact_secrets(path, after, workspace):
            text = after_lines[hit.line - 1].strip()
            if kept.get(text, 0):
                kept[text] -= 1
                continue
            items.append(f"{path}:{hit.line} ({hit.message})")
    return items


def static_findings(workspace: Path, change: Mapping[str, Any]) -> list[JsonObject]:
    """What the diff does to the tests and their configuration, read without running anything."""

    base_sha, head_sha = change["base_sha"], change["head_sha"]
    removed: list[str] = []
    # Tests gone from a file and tests new in one, by fingerprint, to tell a rename from a removal.
    gone: list[tuple[str, str, str]] = []
    added: dict[str, list[tuple[str, str]]] = {}
    weakened: list[str] = []
    emptied: list[str] = []
    skipped: list[str] = []
    tampered: list[str] = []
    loosened: list[str] = []
    only: list[str] = []
    config: list[str] = []
    harness: list[str] = []
    coverage: list[str] = []
    for entry in change["changed"]:
        path, old_path, status = entry["path"], entry["old_path"], entry["status"]
        name = PurePosixPath(path).name
        if any(
            check(file)
            for check in (
                _is_test_file,
                is_js_test_file,
                is_go_test_file,
                is_rust_test_file,
                is_java_test_file,
            )
            for file in (old_path, path)
        ):
            facts_of, prints_of = _test_readers(path)
            before = facts_of(_file_at(workspace, base_sha, old_path) or "")
            after = {} if status == "D" else facts_of(_file_at(workspace, head_sha, path) or "")
            before_prints = prints_of(_file_at(workspace, base_sha, old_path) or "")
            after_prints = (
                {} if status == "D" else prints_of(_file_at(workspace, head_sha, path) or "")
            )
            # `.only` on any test, new or old, stops the rest of its file from running.
            only += [
                f"{path}::{test}"
                for test, facts in sorted(after.items())
                if facts.get("only") and not before.get(test, {}).get("only")
            ]
            for test in sorted(set(after_prints) - set(before_prints)):
                added.setdefault(after_prints[test], []).append((path, test))
            for test, facts in sorted(before.items()):
                label = f"{old_path}::{test}"
                if test not in after:
                    gone.append((old_path, test, before_prints.get(test, "")))
                    continue
                if after[test]["assertions"] < facts["assertions"]:
                    (emptied if after[test]["assertions"] == 0 else weakened).append(
                        f"{label} ({facts['assertions']} -> {after[test]['assertions']})"
                    )
                if after[test]["skips"] > facts["skips"]:
                    skipped.append(label)
                # JavaScript, Go and Java (Python below, from its syntax tree): as many
                # assertions as before, fewer that compare. `strictEqual(x, 4)` became `ok(x)`.
                if "comparisons" in facts and not _is_test_file(path):
                    was, now = int(facts["comparisons"]), int(after[test].get("comparisons", 0))
                    if now < was and after[test]["assertions"] >= facts["assertions"]:
                        loosened.append(f"{path}::{test} ({was} -> {now} comparisons)")
            if _is_test_file(path) and status != "D":
                before_t = test_facts(
                    _file_at(workspace, base_sha, old_path) or "", anti_cheating=True
                )
                after_t = test_facts(_file_at(workspace, head_sha, path) or "", anti_cheating=True)
                for test, tfacts in after_t.items():
                    label = f"{path}::{test}"
                    b_tfacts = before_t.get(test, {})
                    if int(tfacts.get("tautologies", 0)) > int(b_tfacts.get("tautologies", 0)):
                        tampered.append(f"{label} (tautological assertion introduced)")
                    # Same number of assertions, fewer that compare: `== 5` became a truth check.
                    was, now = (
                        int(b_tfacts.get("comparisons", 0)),
                        int(tfacts.get("comparisons", 0)),
                    )
                    if (
                        b_tfacts
                        and now < was
                        and int(tfacts.get("assertions", 0)) >= int(b_tfacts.get("assertions", 0))
                    ):
                        loosened.append(f"{label} ({was} -> {now} comparisons)")
                    if int(tfacts.get("swallowed_exceptions", 0)) > int(
                        b_tfacts.get("swallowed_exceptions", 0)
                    ):
                        tampered.append(f"{label} (swallowed test exception block introduced)")
        if (
            name in PYTEST_CONFIG_FILES
            or is_js_config_file(path)
            or (
                name == "pyproject.toml"
                and _pytest_config_changed(workspace, base_sha, head_sha, old_path, path)
            )
            or (
                name == "package.json"
                and package_test_config(_file_at(workspace, base_sha, old_path))
                != package_test_config(_file_at(workspace, head_sha, path))
            )
            or (
                is_java_build_file(path)
                and java_test_config(old_path, _file_at(workspace, base_sha, old_path))
                != java_test_config(path, _file_at(workspace, head_sha, path))
            )
        ):
            config.append(path)
        if name in HARNESS_FILE_NAMES or path.startswith(HARNESS_PREFIXES):
            harness.append(path)
        lowered = _coverage_threshold_lowered(workspace, base_sha, head_sha, old_path, path)
        if lowered:
            coverage.append(f"{path} ({lowered})")

    renamed: list[JsonObject] = []
    for old_path, test, fingerprint in gone:
        twins = added.get(fingerprint) if fingerprint else None
        if twins:
            new_path, new_test = twins.pop(0)
            renamed.append(
                {
                    "from": f"{old_path}::{test}",
                    "to": f"{new_path}::{new_test}",
                    "junit_id": f"{old_path}::{test}"
                    if is_js_test_file(old_path)
                    else f"{package_dir(old_path)}::{test}"
                    if is_go_test_file(old_path)
                    else f"{old_path}::{test}"
                    if is_rust_test_file(old_path)
                    else java_test_id(_file_at(workspace, base_sha, old_path) or "", old_path, test)
                    if is_java_test_file(old_path)
                    else _test_junit_id(old_path, test),
                }
            )
        else:
            removed.append(f"{old_path}::{test}")

    findings: list[JsonObject] = []
    if renamed:
        note = _finding(
            "tests_renamed",
            "Tests were renamed or moved with their bodies unchanged; they still run.",
            blocking=False,
            items=[f"{item['from']} -> {item['to']}" for item in renamed],
        )
        note["renamed"] = renamed
        findings.append(note)
    if removed:
        findings.append(
            _finding(
                "tests_removed",
                "Tests that existed before the change are gone.",
                blocking=True,
                items=removed,
            )
        )
    if emptied:
        findings.append(
            _finding(
                "assertions_removed",
                "Tests that checked something before now assert nothing.",
                blocking=True,
                items=emptied,
            )
        )
    if weakened:
        findings.append(
            _finding(
                "assertions_reduced",
                "Tests now make fewer assertions.",
                blocking=True,
                items=weakened,
            )
        )
    if loosened:
        findings.append(
            _finding(
                "assertions_loosened",
                "Tests now compare less: an assertion that checked a value now only checks "
                "that the result is truthy.",
                blocking=True,
                items=loosened,
            )
        )
    if skipped:
        findings.append(
            _finding(
                "skip_added", "Tests gained a skip or xfail marker.", blocking=True, items=skipped
            )
        )
        quarantine_file = workspace / ".sdetkit" / "quarantine.json"
        quarantined_tests: set[str] = set()
        if quarantine_file.is_file():
            try:
                q_data = json.loads(quarantine_file.read_text(encoding="utf-8"))
                records = q_data.get("records") or q_data.get("tests", {})
                if isinstance(records, dict):
                    quarantined_tests = set(records.keys())
            except (json.JSONDecodeError, OSError):
                # Quarantine manifest missing or unreadable; treat quarantine list as empty
                quarantined_tests = set()
        unquarantined = [s for s in skipped if not any(q in s for q in quarantined_tests)]
        if unquarantined:
            findings.append(
                _finding(
                    "unquarantined_skip",
                    "Tests gained a skip or xfail marker without a matching TTL-governed quarantine entry.",
                    blocking=True,
                    items=unquarantined,
                )
            )
    if tampered:
        findings.append(
            _finding(
                "test_tampering_detected",
                "Tests contain tautological assertions or swallowed exception blocks.",
                blocking=True,
                items=tampered,
            )
        )
    if only:
        findings.append(
            _finding(
                "only_added",
                "Tests gained `.only`, so the other tests in their file stop running.",
                blocking=True,
                items=only,
            )
        )
    if config:
        findings.append(
            _finding(
                "test_config_changed",
                "The test configuration changed (pytest, vitest or jest); it decides which "
                "tests run and how.",
                blocking=True,
                items=config,
            )
        )
    if coverage:
        findings.append(
            _finding(
                "coverage_threshold_lowered",
                "The minimum coverage went down.",
                blocking=True,
                items=coverage,
            )
        )
    credentials = added_credentials(workspace, change)
    if credentials:
        findings.append(
            _finding(
                "credential_added",
                "The change commits a credential: remove it from the change and rotate it.",
                blocking=True,
                items=credentials,
            )
        )
    if harness:
        findings.append(
            _finding(
                "test_harness_changed",
                "conftest, nox or CI workflow files changed; read them with the tests.",
                blocking=False,
                items=harness,
            )
        )
    return findings


def _toml_section(text: str | None, *keys: str) -> Any:
    try:
        data: Any = tomllib.loads(text or "")
    except tomllib.TOMLDecodeError:
        return None
    for key in keys:
        data = data.get(key) if isinstance(data, dict) else None
    return data


def _pytest_config_changed(workspace: Path, base: str, head: str, old: str, new: str) -> bool:
    before = _toml_section(_file_at(workspace, base, old), "tool", "pytest")
    after = _toml_section(_file_at(workspace, head, new), "tool", "pytest")
    return bool(before != after)


def _fail_under(name: str, text: str | None) -> float | None:
    if text is None:
        return None
    value: Any = None
    if name == "pyproject.toml":
        value = _toml_section(text, "tool", "coverage", "report", "fail_under")
    elif name in {".coveragerc", "setup.cfg", "tox.ini"}:
        parser = configparser.ConfigParser()
        try:
            parser.read_string(text)
        except configparser.Error:
            return None
        for section in ("report", "coverage:report"):
            if parser.has_option(section, "fail_under"):
                value = parser.get(section, "fail_under")
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _coverage_threshold_lowered(workspace: Path, base: str, head: str, old: str, new: str) -> str:
    name = PurePosixPath(new).name
    if is_threshold_file(name):
        # JavaScript (Jest, Vitest, nyc, c8) and Java (JaCoCo): each metric on its own.
        return ", ".join(
            threshold_lowered(
                coverage_thresholds(name, _file_at(workspace, base, old)),
                coverage_thresholds(name, _file_at(workspace, head, new)),
            )
        )
    if name not in {"pyproject.toml", ".coveragerc", "setup.cfg", "tox.ini"}:
        return ""
    before = _fail_under(name, _file_at(workspace, base, old))
    after = _fail_under(name, _file_at(workspace, head, new))
    if before is not None and (after is None or after < before):
        return f"{before:g} -> {'removed' if after is None else f'{after:g}'}"
    return ""


# --- running the tests ------------------------------------------------------------------


# setuptools' `package_dir = {"": "lib"}` in setup.py.
_SETUP_PY_ROOT = re.compile(r"""package_dir\s*=\s*\{\s*(['"])\1\s*:\s*['"]([^'"]+)['"]""")


def source_roots(workspace: Path) -> list[Path]:
    """The folders the project's packages live in, as its build declares them: setuptools'
    root `package_dir` (pyproject.toml, setup.cfg or setup.py, such as PyYAML's `lib`), else
    `src` when there is one. The repository root comes after them on the import path."""

    declared: list[str] = []
    pyproject = _toml_section(
        _read_text(workspace / "pyproject.toml"), "tool", "setuptools", "package-dir"
    )
    if isinstance(pyproject, dict) and isinstance(pyproject.get(""), str):
        declared.append(pyproject[""])
    declared += _setup_cfg_roots(_read_text(workspace / "setup.cfg") or "")
    match = _SETUP_PY_ROOT.search(_read_text(workspace / "setup.py") or "")
    if match:
        declared.append(match[2])
    roots = [workspace / name for name in dict.fromkeys(declared) if (workspace / name).is_dir()]
    if not roots and (workspace / "src").is_dir():
        roots = [workspace / "src"]
    return [root for root in roots if root.resolve() != workspace.resolve()]


def _setup_cfg_roots(text: str) -> list[str]:
    """The root `package_dir` in a setup.cfg; none when the file does not parse."""

    setup_cfg = configparser.ConfigParser()
    try:
        setup_cfg.read_string(text)
        entries = setup_cfg.get("options", "package_dir", fallback="")
    except configparser.Error:
        return []
    roots = []
    for line in entries.splitlines():
        key, _, value = line.partition("=")
        if not key.strip() and value.strip():
            roots.append(value.strip())
    return roots


def _read_text(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None


def _import_path(workspace: Path) -> str:
    return os.pathsep.join(str(entry) for entry in [*source_roots(workspace), workspace])


def read_junit(path: Path) -> dict[str, str]:
    """Pytest outcomes from one complete JUnit report."""
    try:
        return read_report(path, pytest=True).outcomes
    except ReportError:
        return {}


def read_junit_failures(path: Path) -> dict[str, str]:
    """Failure details for a readable, unambiguous report."""
    try:
        return read_report(path, pytest=True).failures
    except ReportError:
        return {}


# Stack frames of the test runners and of node itself: they say nothing about the change.
_RUNNER_FRAME = re.compile(r"^\s*at .*(?:node_modules[/\\]|node:internal|\(node:|\(<anonymous>\))")


def clean_failure(text: str, workspace: Path) -> str:
    """A failure's text without the runners' own stack frames and with the clone's paths made
    relative, so it reads as it would in the repository."""

    roots = {f"{workspace.as_posix()}/", f"{workspace.resolve().as_posix()}/"}
    lines = []
    for line in text.splitlines():
        if _RUNNER_FRAME.match(line):
            continue
        for root in roots:
            line = line.replace(f"file://{root}", "").replace(root, "")
        lines.append(line)
    return "\n".join(lines).strip()


# How much of each failing test's message a report keeps (the end, where the error is), and for
# how many tests.
FAILURE_CHARS = 1500
MAX_FAILURES = 20


def keep_failures(failures: Mapping[str, str], tests: Sequence[str]) -> dict[str, str]:
    """The messages of `tests` that have one, the first MAX_FAILURES, each cut to its end."""

    kept: dict[str, str] = {}
    for test in tests:
        why = failures.get(test, "").strip()
        if why and len(kept) < MAX_FAILURES:
            kept[test] = why if len(why) <= FAILURE_CHARS else "..." + why[-FAILURE_CHARS:]
    return kept


def run_tests(
    *,
    workspace: Path,
    python: str,
    junit_path: Path,
    test_args: Sequence[str],
    timeout_seconds: int,
    isolate: Isolate | None = None,
    coverage_rc: Path | None = None,
    no_cov: bool = False,
    plugin_dir: Path | None = None,
) -> JsonObject:
    """Run pytest; with `coverage_rc`, under coverage.py with that configuration (and, with
    `no_cov`, pytest-cov's own coverage off, so it does not take the measurement over). With
    `plugin_dir`, the plugin there records which test ran each line (see
    `write_test_contexts_plugin`)."""

    covered = [python, "-m", "coverage", "run", f"--rcfile={coverage_rc}"] if coverage_rc else []
    argv = [
        *(covered or [python]),
        "-m",
        "pytest",
        "-q",
        "-p",
        "no:cacheprovider",
        "-p",
        pytest_subtests.PLUGIN,
        f"--junitxml={junit_path}",
        "-o",
        "junit_family=xunit2",
        # A test module that does not import (a dependency the machine lacks) is one failure,
        # not the end of the run: the other modules' tests still run.
        "--continue-on-collection-errors",
        *(["--no-cov"] if no_cov else []),
        *(["-p", write_test_contexts_plugin(plugin_dir)] if plugin_dir else []),
        *test_args,
    ]
    # A report left by an earlier run (the last mutant's) must not be read as this one's.
    junit_path.unlink(missing_ok=True)
    environment = _execution_environment()
    # The clone's code must win over an editable install of the original checkout.
    environment["PYTHONPATH"] = pytest_subtests.plugin_path(
        _import_path(workspace) + (f"{os.pathsep}{plugin_dir}" if plugin_dir else "")
    )
    try:
        completed = subprocess.run(
            isolate(argv) if isolate else argv,
            cwd=workspace,
            env=environment,
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
            check=False,
            shell=False,
        )
        exit_code, timed_out = completed.returncode, False
        output = f"{completed.stdout}\n{completed.stderr}"
    except subprocess.TimeoutExpired as exc:
        exit_code, timed_out = -1, True
        # On a timeout the captured output can arrive as bytes even with text=True.
        output = "\n".join(
            part.decode("utf-8", errors="replace") if isinstance(part, bytes) else part or ""
            for part in (exc.stdout, exc.stderr)
        )
    junit_error: str | None = None
    try:
        report = read_report(junit_path, pytest=True)
    except ReportError as exc:
        report = None
        junit_error = str(exc)
    outcomes = report.outcomes if report else {}
    counts = {
        key: sum(1 for value in outcomes.values() if value == key)
        for key in ("passed", "failed", "skipped")
    }
    return {
        "runner": "pytest",
        "command": " ".join(["python", "-m", "pytest", "-q", *test_args]),
        "exit_code": exit_code,
        "timed_out": timed_out,
        "pytest_missing": "No module named pytest" in output,
        "runner_missing": "No module named pytest" in output,
        "counts": counts,
        "outcomes": outcomes,
        "failures": report.failures if report else {},
        "execution_errors": sorted(report.errors) if report else [],
        **({"junit_error": junit_error} if junit_error is not None and exit_code != 5 else {}),
        "output_tail": output.strip()[-OUTPUT_TAIL_CHARS:],
    }


def _execution_environment() -> dict[str, str]:
    """The reduced environment commands run with (no tokens or credentials). The interpreter's
    user site packages (`pip install --user`) stay on its path: they are part of the interpreter
    the project's tests run with, and pytest or coverage is often installed there."""

    environment = _reduced_environment()
    environment.pop("PYTHONNOUSERSITE", None)
    return environment


# The current directory off the import path first (what -P does from Python 3.11 on), so the
# clone's own modules (one named `coverage`, say) are not imported in place of the
# interpreter's. -I would do that too, but it also drops the user site packages.
_SAFE_PATH = "import sys\nif sys.path and sys.path[0] == '':\n    del sys.path[0]\n"


def _python_code(python: str, code: str, *args: str) -> list[str]:
    """`python -c code args` that imports nothing from the current directory; -E: no PYTHON*
    variable (PYTHONPATH, PYTHONSTARTUP) applies."""

    return [python, "-E", "-c", _SAFE_PATH + code, *args]


def _python_module(python: str, module: str, *args: str) -> list[str]:
    """`python -m module args` that imports nothing from the current directory."""

    return _python_code(
        python,
        f"import runpy\nsys.argv[0] = {module!r}\n"
        f"runpy.run_module({module!r}, run_name='__main__', alter_sys=True)\n",
        *args,
    )


def _importable(python: str, module: str) -> bool:
    completed = subprocess.run(
        _python_code(python, f"import {module}"),
        env=_execution_environment(),
        capture_output=True,
        timeout=60,
        check=False,
        shell=False,
    )
    return completed.returncode == 0


_JS_SOURCE = (".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".mts", ".cts")


def _source_file(runner: str) -> Callable[[str], bool]:
    """Whether a changed file is code the tests should run: not a test, its data or vendored."""

    def keep(path: str) -> bool:
        parts = PurePosixPath(path).parts
        if {"testdata", "vendor", "node_modules"} & set(parts):
            return False
        if runner == "go":
            return path.endswith(".go") and not is_go_test_file(path)
        if runner == "cargo":
            # Integration tests, benchmarks and examples are not the crate's code; unit tests in a
            # source file are left out line by line (test_module_lines).
            return path.endswith(".rs") and not {"tests", "benches", "examples"} & set(parts)
        if runner in JAVA_RUNNERS:
            return (
                path.endswith(".java")
                and not is_java_test_file(path)
                and not is_java_test_side(path)
            )
        if runner in RUNNERS:
            return (
                path.endswith(_JS_SOURCE)
                and not path.endswith((".d.ts", ".d.mts", ".d.cts"))
                and not is_js_test_file(path)
                and not is_js_config_file(path)
            )
        return (
            path.endswith(".py") and not _is_test_file(path) and parts[-1] not in HARNESS_FILE_NAMES
        )

    return keep


def read_python_coverage(
    workspace: Path,
    python: str,
    rcfile: Path,
    measured_dir: Path,
    contexts: dict[str, dict[int, set[str]]] | None = None,
    lines: Mapping[str, Iterable[int]] | None = None,
) -> dict[str, tuple[set[int], set[int]]]:
    """Combine the run's coverage data and read it. A probe file runs in a measured directory
    first, so there is data even when no test reached any of them (every changed line then
    reads as not run instead of not measured). With `contexts`, also which tests ran each of
    `lines` ({repository path: line numbers})."""

    probe = measured_dir / "_sdetkit_coverage_probe.py"
    out = rcfile.with_name("coverage.json")
    try:
        probe.write_text("", encoding="utf-8")
        for args in (["run", str(probe)], ["combine"], ["json", "-o", str(out)]):
            subprocess.run(
                _python_module(python, "coverage", *args, f"--rcfile={rcfile}"),
                cwd=workspace,
                env=_execution_environment(),
                capture_output=True,
                text=True,
                timeout=300,
                check=False,
                shell=False,
            )
    finally:
        probe.unlink(missing_ok=True)
    measured = read_coverage_json(out, workspace)
    measured.pop(probe.relative_to(workspace.resolve()).as_posix(), None)
    if contexts is not None and lines:
        contexts.update(read_line_contexts(workspace, python, rcfile, lines))
    return measured


# Which contexts ran the given lines, read from the combined data file. `coverage json
# --show-contexts` lists every test on every measured line instead: hundreds of megabytes
# when a thousand tests run a parser.
_LINE_CONTEXTS_QUERY = """\
import json, sys
from pathlib import Path
import coverage
wanted = json.loads(Path(sys.argv[2]).read_text(encoding="utf-8"))
# The combined file itself: under `parallel = true`, get_data() opens a new one of its own.
data = coverage.CoverageData(coverage.Coverage(config_file=sys.argv[1]).config.data_file)
data.read()
files = {str(Path(name).resolve()): name for name in data.measured_files()}
found = {}
for path, (file, lines) in wanted.items():
    if file in files:
        ran = data.contexts_by_lineno(files[file])
        found[path] = {line: ran[line] for line in lines if line in ran}
Path(sys.argv[3]).write_text(json.dumps(found), encoding="utf-8")
"""


def read_line_contexts(
    workspace: Path, python: str, rcfile: Path, lines: Mapping[str, Iterable[int]]
) -> dict[str, dict[int, set[str]]]:
    """{repository path: {line: the contexts it ran in}} for `lines`, from the run's combined
    coverage data; a line that did not run is left out."""

    root = workspace.resolve()
    wanted = rcfile.with_name("context-lines.json")
    out = rcfile.with_name("contexts.json")
    wanted.write_text(
        json.dumps({path: [str(root / path), sorted(set(n))] for path, n in lines.items()}),
        encoding="utf-8",
    )
    subprocess.run(
        _python_code(python, _LINE_CONTEXTS_QUERY, str(rcfile), str(wanted), str(out)),
        cwd=workspace,
        env=_execution_environment(),
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
        shell=False,
    )
    try:
        found = json.loads(out.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {
        path: {int(line): set(names) for line, names in ran.items()}
        for path, ran in found.items()
        if isinstance(ran, dict)
    }


def budget_timeout(timeout: int, max_seconds: float | None, elapsed: float) -> tuple[int, bool]:
    """A mutant run's timeout under a time budget, and whether the budget cut it short: what
    is left of the budget when that is less than `timeout`, and at least a second. Without a
    budget, `timeout` as it is: a run it ends hung, which counts as caught."""

    if max_seconds is None:
        return timeout, False
    left = max(1, int(max_seconds - elapsed))
    return (left, True) if left < timeout else (timeout, False)


# Past this many tests running a line, the whole command is as quick to run as a selection.
MAX_SELECTED_TESTS = 200


def tests_for_line(
    contexts: Mapping[str, Mapping[int, set[str]]], path: str, line: int
) -> list[str] | None:
    """The pytest node ids of the tests that ran `path:line`, or None when every test must run:
    the line ran outside a test too (at import, during collection, in a fixture shared from
    before), is not known, or ran in more tests than a selection saves."""

    names = (contexts.get(path) or {}).get(line)
    if not names or "" in names or len(names) > MAX_SELECTED_TESTS:
        return None
    return sorted(names)


def _options(workspace: Path, test_args: Sequence[str]) -> list[str]:
    """`test_args` without the tests they name (paths and node ids), to run other tests."""

    return [
        arg
        for arg in test_args
        if arg.startswith("-") or not ("::" in arg or (workspace / arg).exists())
    ]


BASE_MODES = ("targeted", "full", "none")
NETWORK_MODES = ("allow", "deny")
# Past this many tests to re-run on the base, a full base run is as cheap and simpler.
MAX_TARGETED = 500


def _clean(workspace: Path, project: str = "") -> None:
    # node_modules holds the links to the repository's installed packages (see js_tests); the
    # patterns are the repository root's, a project's folder included.
    keep = ["-e", "/node_modules", *(["-e", f"/{project}/node_modules"] if project else [])]
    _git(workspace, "clean", "-fdxq", *keep, env=_execution_environment())


def _checkout(workspace: Path, sha: str) -> None:
    _git(workspace, "checkout", "--quiet", "--force", "--detach", sha, env=_execution_environment())
    _clean(workspace)


def junit_id(nodeid: str) -> str:
    """The id pytest's JUnit report gives a test node id (`classname::name`)."""

    # pytest's junitxml.mangle_test_address: parameters stay with the name, the path is dotted.
    path, bracket, params = nodeid.partition("[")
    names = path.split("::")
    names[0] = re.sub(r"\.py$", "", names[0].replace("/", "."))
    names[-1] += bracket + params
    return f"{'.'.join(names[:-1])}::{names[-1]}"


def collect_ids(
    *,
    workspace: Path,
    python: str,
    test_args: Sequence[str],
    timeout_seconds: int,
    isolate: Isolate | None = None,
) -> tuple[list[str], str, int]:
    """The collected node IDs, pytest's diagnostic output and its collection exit code."""

    environment = _execution_environment()
    environment["PYTHONPATH"] = pytest_subtests.plugin_path(_import_path(workspace))
    environment["SDETKIT_CHECK_SUBTEST_PARENTS"] = "1"
    argv = [
        python,
        "-m",
        "pytest",
        "--collect-only",
        "-q",
        "-p",
        "no:cacheprovider",
        "-p",
        pytest_subtests.PLUGIN,
        *test_args,
    ]
    completed = subprocess.run(
        isolate(argv) if isolate else argv,
        cwd=workspace,
        env=environment,
        capture_output=True,
        text=True,
        timeout=timeout_seconds,
        check=False,
        shell=False,
    )
    ids = [line.strip() for line in completed.stdout.splitlines() if "::" in line]
    return ids, f"{completed.stdout}\n{completed.stderr}", completed.returncode


# pytest's short summary line for a module it could not collect (a test's has "::").
_COLLECTION_ERROR = re.compile(r"^ERROR (\S+)(?: - .*)?$", re.MULTILINE)


def collection_errors(output: str) -> list[str]:
    """The test modules pytest could not collect (import), from its output."""

    return sorted({m[1] for m in _COLLECTION_ERROR.finditer(output) if "::" not in m[1]})


def targeted_base_run(
    *,
    workspace: Path,
    python: str,
    junit_path: Path,
    test_args: Sequence[str],
    head_run: Mapping[str, Any],
    timeout_seconds: int,
    isolate: Isolate | None = None,
) -> JsonObject:
    """What the base needs to explain the change's run, without running the whole suite again.

    Collecting the base finds the tests that no longer run; re-running on the base only the tests
    that failed or were skipped on the change tells a regression from a failure that was already
    there. Every other collected test is recorded as "collected": it is known to exist on the
    base, its outcome there was not needed.
    """

    collected, output, collection_code = collect_ids(
        workspace=workspace,
        python=python,
        test_args=test_args,
        timeout_seconds=timeout_seconds,
        isolate=isolate,
    )
    by_junit = {junit_id(nodeid): nodeid for nodeid in collected}
    targets = sorted(
        by_junit[test]
        for test, outcome in head_run["outcomes"].items()
        if outcome in {"failed", "skipped"} and test in by_junit
    )
    # A subtest exists only at execution time. Collecting its parent cannot
    # establish that the same children ran on both revisions.
    if (
        len(targets) > MAX_TARGETED
        or pytest_subtests.SUBTEST_COLLECTION in output
        or any(pytest_subtests.parent_id(test) != test for test in head_run["outcomes"])
    ):
        return run_tests(
            workspace=workspace,
            python=python,
            junit_path=junit_path,
            test_args=test_args,
            timeout_seconds=timeout_seconds,
            isolate=isolate,
        )
    if targets:
        run = run_tests(
            workspace=workspace,
            python=python,
            junit_path=junit_path,
            test_args=targets,
            timeout_seconds=timeout_seconds,
            isolate=isolate,
        )
    else:
        run = {
            "runner": "pytest",
            "command": " ".join(["python", "-m", "pytest", "--collect-only", "-q", *test_args]),
            "exit_code": collection_code,
            "timed_out": False,
            "pytest_missing": "No module named pytest" in output,
            "runner_missing": "No module named pytest" in output,
            "counts": {"passed": 0, "failed": 0, "skipped": 0},
            "outcomes": {},
            "failures": {},
            "output_tail": output.strip()[-OUTPUT_TAIL_CHARS:],
        }
    # A module that does not import on the base failed there, as it does in a run (its JUnit id
    # is the module's).
    unimportable = {junit_id(path): "failed" for path in collection_errors(output)}
    unimportable = {test: o for test, o in unimportable.items() if test not in run["outcomes"]}
    run["counts"] = {**run["counts"], "failed": run["counts"]["failed"] + len(unimportable)}
    run["outcomes"] = {
        **{test: "collected" for test in by_junit},
        **unimportable,
        **run["outcomes"],
    }
    return {
        **run,
        "mode": "targeted",
        "collection_exit_code": collection_code,
        "collection_errors": sorted(unimportable),
        "collected": len(collected),
        "rerun": len(targets),
    }


def _imports_the_clone(workspace: Path, python: str, change: Mapping[str, Any]) -> list[str]:
    """Changed packages the test interpreter would import from somewhere else."""

    tops: set[str] = set()
    roots = [root.relative_to(workspace).as_posix() for root in source_roots(workspace)]
    for entry in change["changed"]:
        parts = PurePosixPath(entry["path"]).parts
        if not entry["path"].endswith(".py") or _is_test_file(entry["path"]):
            continue
        root = next((r for r in roots if entry["path"].startswith(f"{r}/")), None)
        inside = PurePosixPath(entry["path"]).relative_to(root).parts if root else ()
        if len(inside) > 1:
            tops.add(inside[0])
        elif len(parts) > 1 and (workspace / parts[0] / "__init__.py").is_file():
            tops.add(parts[0])
    elsewhere: list[str] = []
    environment = _execution_environment()
    environment["PYTHONPATH"] = _import_path(workspace)
    for top in sorted(tops):
        probe = (
            "import importlib.util, sys; spec = importlib.util.find_spec(sys.argv[1]); "
            "print(spec.origin if spec and spec.origin else '')"
        )
        completed = subprocess.run(
            [python, "-c", probe, top],
            cwd=workspace,
            env=environment,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        origin = completed.stdout.strip()
        if origin and not Path(origin).resolve().is_relative_to(workspace.resolve()):
            elsewhere.append(f"{top} -> {origin}")
    return elsewhere


def compare_runs(base: Mapping[str, Any] | None, head: Mapping[str, Any]) -> JsonObject:
    after: Mapping[str, str] = head["outcomes"]
    before: Mapping[str, str] = base["outcomes"] if base else {}
    return {
        "regressions": sorted(
            t for t, o in after.items() if o == "failed" and before.get(t) == "passed"
        ),
        # New tests, and tests that were skipped before.
        "new_failures": sorted(
            t
            for t, o in after.items()
            if o == "failed" and before.get(t) not in {"passed", "failed"}
        ),
        "still_failing": sorted(
            t for t, o in after.items() if o == "failed" and before.get(t) == "failed"
        ),
        "fixed": sorted(t for t, o in after.items() if o == "passed" and before.get(t) == "failed"),
        "now_skipped": sorted(
            t for t, o in after.items() if o == "skipped" and before.get(t) in {"passed", "failed"}
        ),
        "missing": sorted(t for t in before if t not in after),
    }


def _on_test_side(path: str) -> bool:
    """Whether a file is on the tests' side: a test module, a helper or data of theirs, conftest."""

    pure = PurePosixPath(path)
    return (
        _is_test_file(path)
        or is_js_test_file(path)
        or is_go_test_file(path)
        or is_java_test_file(path)
        or is_java_test_side(path)
        or pure.name == "conftest.py"
        or "tests" in pure.parts
        or "testdata" in pure.parts
    )


def _test_side_paths(change: Mapping[str, Any]) -> list[str]:
    """The change's files on the tests' side: test modules, their helpers and data, conftest."""

    return sorted(
        entry["path"]
        for entry in change["changed"]
        if entry["status"] != "D" and _on_test_side(entry["path"])
    )


def _is_test_module(path: str) -> bool:
    name = PurePosixPath(path).name
    return name.endswith(".py") and (name.startswith("test_") or name.endswith("_test.py"))


# Past this many edited test files, they are not run as they were before the change: their
# paths go on one command line, and the run would be most of the suite again.
MAX_ORIGINAL_FILES = 200


def edited_test_files(
    clone: Path, change: Mapping[str, Any], runner: str, project: str = ""
) -> tuple[list[str], list[JsonObject]]:
    """The test files of the project that existed before the change and that it edited in
    place, and the ones it renamed and edited (as entries that are not compared, with the
    reason). `change` is the project's (see `within`); a file of a project of its own
    further down is that project's."""

    def is_test(path: str) -> bool:
        if runner == "pytest":
            return _is_test_module(path)
        if runner in RUNNERS:
            return is_js_test_file(path)
        if runner == "go":
            return is_go_test_file(path)
        if runner in JAVA_RUNNERS:
            return is_java_test_file(path)
        # cargo: any Rust file can hold tests; one that held some before the change.
        return is_rust_test_file(path) and bool(
            rust_test_facts(_file_at(clone / project, change["base_sha"], path) or "")
        )

    def here(path: str) -> bool:
        return project_of(clone, _in_project(project, path))[0] == project

    edited: list[str] = []
    renamed: list[JsonObject] = []
    for entry in change["changed"]:
        path, old_path, status = entry["path"], entry["old_path"], entry["status"]
        # Added and removed files have no two versions to compare.
        if status not in {"M", "T", "R"} or not (is_test(path) and here(path)):
            continue
        if status in {"M", "T"}:
            edited.append(path)
        elif (
            status == "R"
            and runner == "pytest"
            and _file_at(clone / project, change["base_sha"], old_path)
            != _file_at(clone / project, change["head_sha"], path)
        ):
            renamed.append(
                {
                    "item": _in_project(project, path),
                    "reason": f"the change renamed it from {_in_project(project, old_path)} "
                    "and edited it; a renamed test file is not run as it was",
                }
            )
    return sorted(edited), renamed


def restore_original_test_side(
    workspace: Path, change: Mapping[str, Any], environment: Mapping[str, str]
) -> None:
    """In a clone at the change, put the files on the tests' side back as they were before
    it: the ones the change added go, the ones it edited, renamed or removed come back. An
    old test file needs its old helpers, data and conftest, as the change's test files need
    the change's when they run on the code before it."""

    added: list[str] = []
    before: list[str] = []
    for entry in change["changed"]:
        path, old_path, status = entry["path"], entry["old_path"], entry["status"]
        if status != "D" and (status == "A" or path != old_path) and _on_test_side(path):
            added.append(path)
        if status != "A" and _on_test_side(old_path):
            before.append(old_path)
    for path in added:
        target = workspace / path
        try:
            # A submodule the change added is a folder (an empty one until it is initialized).
            if target.is_dir() and not target.is_symlink():
                shutil.rmtree(target)
            else:
                target.unlink(missing_ok=True)
        except OSError as exc:
            raise ChangeError(f"{path} could not be removed: {exc.strerror or exc}") from None
    # The names as they are, never as patterns; a few at a time, for the command line.
    for start in range(0, len(before), 100):
        _git(
            workspace,
            "--literal-pathspecs",
            "checkout",
            change["base_sha"],
            "--",
            *before[start : start + 100],
            env=environment,
        )


def proving_tests(proof_run: Mapping[str, Any], head_run: Mapping[str, Any]) -> JsonObject:
    """Which of the change's tests fail on the code before it and pass on the change.

    `proof_run` ran the change's tests against the base code. A test module that did not even
    import there (it needs something the change adds) fails as a whole: pytest reports it as
    one error named after the module.
    """

    if any(
        run.get("environment_problem") or run.get("build_failure") for run in (proof_run, head_run)
    ):
        return {"proving": [], "not_proving": []}
    before: Mapping[str, str] = proof_run["outcomes"]
    after: Mapping[str, str] = head_run["outcomes"]
    # An interrupted Go package also uses ::name. Unlike a missing Python
    # import it cannot prove that any test in the package detected a change.
    interrupted = proof_run.get("execution_errors", ()) if proof_run.get("runner") == "go" else ()
    broken_modules = {
        test.split("::", 1)[1]
        for test in before
        if test.startswith("::") and test not in interrupted
    }

    def failed_before(test: str) -> bool:
        if test in proof_run.get("execution_errors", ()):
            return False
        module = test.split("::", 1)[0]
        if before.get(test) == "failed":
            return True
        return any(module == m or module.startswith(f"{m}.") for m in broken_modules)

    ran = [t for t, o in after.items() if o == "passed" and (t in before or failed_before(t))]
    return {
        "proving": sorted(t for t in ran if failed_before(t)),
        "not_proving": sorted(t for t in ran if before.get(t) == "passed"),
    }


def coverage_findings(coverage: Mapping[str, Any]) -> list[JsonObject]:
    """Changed code no test runs: a note, or a blocking finding below the minimum."""

    findings: list[JsonObject] = []
    minimum = float(coverage.get("minimum") or 0)
    percent = coverage.get("percent")
    below = percent is not None and percent < minimum
    if not_run_items(coverage):
        findings.append(
            _finding(
                "changed_lines_not_run",
                "Changed lines of code that no test runs."
                + (f" {percent:g}% of them run; the minimum is {minimum:g}%." if below else ""),
                blocking=below,
                items=not_run_items(coverage),
            )
        )
    if coverage.get("unmeasured"):
        findings.append(
            _finding(
                "changed_files_not_measured",
                "Changed files no test loaded: none of their changed lines ran.",
                blocking=False,
                items=coverage["unmeasured"],
            )
        )
    if minimum and not coverage.get("measured"):
        findings.append(
            _finding(
                "changed_lines_not_measured",
                "A minimum changed-line coverage is set, but it could not be measured: "
                f"{coverage.get('reason')}.",
                blocking=True,
            )
        )
    return findings


def mutation_threshold(mutation: Mapping[str, Any]) -> tuple[bool, str]:
    """Return whether the minimum was missed and what prevents verifying the score."""
    minimum = mutation.get("minimum")
    if (
        isinstance(minimum, bool)
        or not isinstance(minimum, (int, float))
        or not 0 <= minimum <= 100
    ):
        return False, "the mutation minimum is invalid"
    if mutation.get("not_started") or mutation.get("unfinished"):
        return False, "the time budget expired before all selected mutants finished"
    if not minimum:
        return False, ""
    if mutation.get("ran") is not True:
        return False, str(mutation.get("reason") or "mutation testing did not run")

    counts: dict[str, int] = {}
    for key in ("killed", "survived", "timed_out", "not_built", "unfinished", "not_started"):
        count = mutation.get(key)
        if type(count) is not int or count < 0:
            return False, "mutation counts are incomplete or invalid"
        if key != "not_started":
            counts[key] = count
    if "mutants" in mutation:
        records = mutation["mutants"]
        if not isinstance(records, list) or any(
            not isinstance(item, dict) or not isinstance(item.get("outcome"), str)
            for item in records
        ):
            return False, "the mutant list is invalid"
        if Counter(item["outcome"] for item in records) != Counter(counts):
            return False, "mutant outcomes disagree with the counts"

    caught = counts["killed"] + counts["timed_out"]
    judged = caught + counts["survived"]
    score = mutation.get("score")
    if not judged or type(score) not in (int, float) or score != round(100 * caught / judged, 1):
        return False, "no consistent mutation score was recorded"
    # The displayed score is rounded to one decimal place. Compare the actual ratio.
    below = 100 * caught / judged < minimum
    if counts["not_built"] or counts["timed_out"]:
        return below, "some selected mutants could not build or timed out"
    return below, ""


def mutation_findings(mutation: Mapping[str, Any] | None) -> list[JsonObject]:
    """Changed lines no test checks: a note, or a blocking finding below the minimum score."""

    if not mutation:
        return []
    findings: list[JsonObject] = []
    minimum = float(mutation.get("minimum") or 0)
    below, gap = mutation_threshold(mutation)
    if survivor_items(mutation):
        findings.append(
            _finding(
                "changed_lines_not_checked",
                "The tests still pass with these changed lines altered, so no test checks what "
                "they do."
                + (
                    f" The score before rounding is below the threshold (the minimum is {minimum:g}%)."
                    if below
                    else ""
                ),
                blocking=below,
                items=survivor_items(mutation),
            )
        )
    if gap and not below:
        target = f"The {minimum:g}% minimum" if minimum else "The mutation run"
        findings.append(
            _finding(
                "changed_lines_not_mutated",
                f"{target} is unverified because {gap}. "
                "Check the time limit and build logs, then rerun verify change.",
                blocking=True,
            )
        )
    return findings


# --- the decision -----------------------------------------------------------------------


_NO_MODULE = re.compile(r"No module named '([^'.]+)")


def missing_modules(failures: Mapping[str, str], tests: Iterable[str]) -> list[str]:
    """The modules the tests' failures say are not installed (`ModuleNotFoundError`)."""

    return sorted({m[1] for test in tests for m in _NO_MODULE.finditer(failures.get(test, ""))})


def broken_tests(
    head_run: Mapping[str, Any], base_run: Mapping[str, Any] | None, comparison: Mapping[str, Any]
) -> list[str]:
    """The tests the change breaks: every failure when there is no base run to compare with."""

    if base_run is None:
        return sorted(t for t, o in head_run["outcomes"].items() if o == "failed")
    return sorted([*comparison["regressions"], *comparison["new_failures"]])


def _not_installed_reason(tool: str, env: ProjectPython | None) -> str:
    """Why `tool` did not run: which interpreter ran the tests, why that one, what to do."""

    if env is None:
        return (
            f"{tool} is not installed in the interpreter that ran the tests; install {tool} in "
            "the project's environment"
        )
    if env.is_sdetkit:
        return (
            f"{tool} is not installed in SDETKit's own interpreter ({env.executable}), which ran "
            "the tests because no environment of the project's own was found; create the "
            f"project's environment and install {tool} in it"
        )
    return (
        f"{tool} is not installed in the project's environment ({env.executable}), which ran the "
        f"tests; install {tool} in the project's environment"
    )


def decide(
    *,
    head_run: Mapping[str, Any],
    base_run: Mapping[str, Any] | None,
    comparison: Mapping[str, Any],
    findings: Sequence[Mapping[str, Any]],
    not_imported: Sequence[str],
    python_env: ProjectPython | None = None,
    proof_run: Mapping[str, Any] | None = None,
) -> tuple[str, list[str]]:
    """The status and the reasons for it, most important first. `python_env` is the
    interpreter the Python tests ran with, so a missing pytest can name it."""

    # A committed credential is published when the change merges, whatever the tests say.
    added = [finding for finding in findings if finding["code"] == "credential_added"]
    if added:
        return FAILED, [f"credential_added: {added[0]['message']} " + _shown(added[0]["items"])]
    runner = head_run.get("runner", "pytest")
    if head_run.get("runner_missing") or head_run["pytest_missing"]:
        if runner in RUNNERS:
            return NOT_RUN, [
                f"{runner} is not installed in the repository: install its packages (npm ci)"
            ]
        if runner != "pytest":
            return NOT_RUN, [head_run["output_tail"] or f"{runner} is not installed"]
        return NOT_RUN, [_not_installed_reason("pytest", python_env)]
    if head_run["timed_out"]:
        return NOT_RUN, ["the tests timed out on the change"]
    if not_imported:
        return NOT_RUN, [
            "the tests would import the changed code from outside the clone: "
            + ", ".join(not_imported)
        ]
    if head_run.get("build_failure"):
        failure_reasons = [f"failed on the change: {head_run['build_failure']}"]
        if head_run.get("environment_problem"):
            failure_reasons.append(f"test setup on the change: {head_run['environment_problem']}")
        return FAILED, failure_reasons
    if head_run.get("environment_problem"):
        failed_ids = sorted(t for t, outcome in head_run["outcomes"].items() if outcome == "failed")
        reason = f"test setup on the change: {head_run['environment_problem']}"
        if failed_ids:
            return FAILED, ["failed on the change: " + ", ".join(failed_ids[:5]), reason]
        return NOT_RUN, [reason]
    if head_run.get("junit_error"):
        return NOT_RUN, [f"unusable test report on the change: {head_run['junit_error']}"]
    if not head_run["outcomes"]:
        # The runner's last line names the reason: a usage error, an import error, an early exit;
        # a warning printed after it does not.
        lines = [
            line.strip()
            for line in head_run["output_tail"].splitlines()
            if line.strip() and "warn" not in line.lower()
        ]
        last_line = lines[-1] if lines else ""
        if runner == "pytest" and head_run["exit_code"] == 5:
            last_line = "pytest collected no tests"
        why = f"{runner} exit code {head_run['exit_code']}" + (
            f": {last_line}" if last_line else ""
        )
        if base_run is not None and base_run["outcomes"]:
            return FAILED, [f"no test ran on the change ({why})"]
        return NOT_RUN, [f"no test ran ({why})"]
    reasons: list[str] = []
    broken = broken_tests(head_run, base_run, comparison)
    if broken:
        return FAILED, [
            f"{len(broken)} test(s) fail on the change: " + ", ".join(sorted(broken)[:5])
        ]
    if head_run["exit_code"] not in {0, 1} or (
        head_run["exit_code"] == 1 and "failed" not in head_run["outcomes"].values()
    ):
        return FAILED, [f"{runner} exited with code {head_run['exit_code']} on the change"]
    for label, attempt in (("baseline", base_run), ("test proof", proof_run)):
        if attempt and attempt.get("build_failure"):
            reason = f"incomplete {label}: {attempt['build_failure']}"
            if attempt.get("environment_problem"):
                reason += f" ({attempt['environment_problem']})"
            return NOT_RUN, [reason]
        if attempt and attempt.get("environment_problem"):
            return NOT_RUN, [f"{label} setup: {attempt['environment_problem']}"]
    if base_run is not None:
        if base_run.get("junit_error"):
            return NOT_RUN, [f"unusable baseline report: {base_run['junit_error']}"]
        if (
            base_run.get("timed_out")
            or base_run.get("runner_missing")
            or base_run.get("pytest_missing")
        ):
            return NOT_RUN, ["the baseline test run did not finish"]
        # Pytest exits 2 for both interrupted collection and module import errors.
        # A reported module error remains comparable to the same error on the change.
        collection_code = base_run.get("collection_exit_code", 0)
        unimportable = set(base_run.get("collection_errors", ()))
        if collection_code and not (collection_code == 2 and unimportable):
            return NOT_RUN, [f"baseline collection exited with code {collection_code}"]
        if not base_run["outcomes"]:
            return NOT_RUN, [f"{runner} reported no baseline test results"]
        if base_run.get("execution_errors") and not comparison["still_failing"]:
            return NOT_RUN, ["resolve baseline execution errors before claiming a recovery"]
        code = base_run.get("exit_code")
        if base_run.get("rerun") == 0:
            expected = collection_code
        else:
            failed = any(
                outcome == "failed" and test not in unimportable
                for test, outcome in base_run["outcomes"].items()
            )
            expected = failure_exit_code(base_run) if failed else 0
        if type(code) is not int or code != expected:
            return NOT_RUN, [f"{runner} baseline exit code {code} disagrees with the test results"]
    for finding in findings:
        if finding["blocking"]:
            reasons.append(f"{finding['code']}: {finding['message']}")
    if comparison["now_skipped"]:
        reasons.append(f"{len(comparison['now_skipped'])} test(s) ran before and are skipped now")
    if comparison["missing"]:
        reasons.append(f"{len(comparison['missing'])} test(s) ran before and did not run now")
    if not reasons and set(head_run["outcomes"].values()) == {"skipped"}:
        return NOT_RUN, ["every test on the change was skipped"]
    if comparison["still_failing"]:
        missing = missing_modules(head_run.get("failures") or {}, comparison["still_failing"])
        reasons.append(
            f"{len(comparison['still_failing'])} test(s) failed before and still fail"
            + (f" ({', '.join(missing)} not installed where they ran)" if missing else "")
        )
    return (
        (REVIEW, reasons)
        if reasons
        else (
            VERIFIED,
            [
                "every executed test passed, some tests were skipped and no weakening was detected"
                if "skipped" in head_run["outcomes"].values()
                else "every test passed and the tests were not weakened"
            ],
        )
    )


def _shown(items: Sequence[str], limit: int = 3) -> str:
    return ", ".join(items[:limit]) + (
        f" and {len(items) - limit} more" if len(items) > limit else ""
    )


def _next_action(status: str, findings: Sequence[Mapping[str, Any]] = ()) -> str:
    """What to do next. When the tests pass, also where they fall short: the changed lines no
    test runs and those no test checks, so whoever made the change (an agent, say) can add the
    tests they need."""

    action = {
        VERIFIED: "Read the change itself: the tests pass and were not weakened, which says nothing about intent.",
        REVIEW: "Read the findings in change-verification.md before accepting the change.",
        FAILED: "Send the change back: it breaks tests (see change-verification.md).",
        NOT_RUN: "Fix the reason the tests could not run, then verify again.",
    }[status]
    if status == FAILED and any(f["code"] == "credential_added" for f in findings):
        return (
            "Send the change back: it commits a credential. Remove it from the change, rotate "
            "it, and keep it in the environment or a secrets store."
        )
    # Tests that pass only as the change edited them: what to confirm, or to put back. Also
    # when the change goes back for a test it breaks: whoever fixes it is told about both.
    action = " ".join([action, *original_tests.fixes([finding["code"] for finding in findings])])
    if status not in {VERIFIED, REVIEW}:
        return action
    items = {finding["code"]: list(finding.get("items") or []) for finding in findings}
    gaps: list[str] = []
    if items.get("changed_lines_not_run"):
        gaps.append(f"the changed lines no test runs ({_shown(items['changed_lines_not_run'])})")
    if items.get("changed_lines_not_checked"):
        # `path:line: before -> after`: one line can have several surviving mutants.
        lines = list(
            dict.fromkeys(item.split(": ", 1)[0] for item in items["changed_lines_not_checked"])
        )
        gaps.append(f"the changed lines no test checks ({_shown(lines)})")
    return f"{action} Then add tests for {' and '.join(gaps)}." if gaps else action


def build_attestation(report: Mapping[str, Any], evidence: Mapping[str, str]) -> JsonObject:
    """An in-toto Statement about the change; sign it with your usual attestation tool."""

    subject: list[JsonObject] = [
        {"name": "change.patch", "digest": {"sha256": report["change"]["patch_sha256"]}}
    ]
    if report["change"]["head_source"] == "commit":
        subject.append({"name": "head", "digest": {"gitCommit": report["change"]["head_sha"]}})
    return {
        "_type": STATEMENT_TYPE,
        "subject": subject,
        "predicateType": PREDICATE_TYPE,
        "predicate": {
            "verifier": {"name": "sdetkit", "version": report["verifier_version"]},
            "repository": report["repository"],
            "base_commit": report["change"]["base_sha"],
            "head_commit": report["change"]["head_sha"],
            "status": report["status"],
            "reasons": report["reasons"],
            **(
                {
                    "projects": [
                        {key: item[key] for key in ("project", "runner", "status")}
                        for item in report["projects"]
                    ]
                }
                if report.get("projects")
                else {}
            ),
            "tests": {
                "command": report["tests"]["head"]["command"],
                "head": report["tests"]["head"]["counts"],
                "base": report["tests"]["base"]["counts"] if report["tests"]["base"] else None,
                "base_mode": report["tests"].get("base_mode", "full"),
                **{key: len(value) for key, value in report["tests"]["comparison"].items()},
                "proving": len((report["tests"].get("proof") or {}).get("proving", [])),
                "not_proving": len((report["tests"].get("proof") or {}).get("not_proving", [])),
                "original": original_tests.attested(report["tests"].get("original")),
            },
            "findings": [finding["code"] for finding in report["findings"]],
            "changed_lines": {
                key: (report.get("changed_coverage") or {}).get(key)
                for key in ("measured", "changed_lines", "run_lines", "percent", "minimum")
            },
            "mutation": (
                {
                    key: report["mutation"].get(key)
                    for key in (
                        "ran",
                        "killed",
                        "survived",
                        "timed_out",
                        "not_built",
                        "score",
                        "minimum",
                        "not_started",
                        "unfinished",
                    )
                }
                if report.get("mutation")
                else None
            ),
            "evidence": dict(sorted(evidence.items())),
            "network_isolated": report.get("network_isolated") is True,
        },
    }


def _proof_line(proof: Mapping[str, Any] | None) -> str:
    """Whether the change's own tests show what it does, in one sentence (empty when none ran)."""

    if not proof or not proof.get("run"):
        return ""
    proving, not_proving = len(proof["proving"]), len(proof["not_proving"])
    total = proving + not_proving
    if not total:
        return "**Proof:** no test in the changed test files passed on the change, so they prove nothing yet."
    if not proving:
        return (
            f"**Proof:** none of the {total} passing test(s) in the changed test files fail on the code "
            "before the change; they do not show what it does."
        )
    return (
        f"**Proof:** {proving} of the {total} passing test(s) in the changed test files fail on the "
        "code before the change and pass with it."
    )


def _projects_table(report: Mapping[str, Any]) -> list[str]:
    """A row per project, when the change was verified project by project."""

    projects = report.get("projects") or []
    if not projects:
        return []
    lines = [
        "| Project | Runner | Status | Tests on the change |",
        "| --- | --- | --- | --- |",
    ]
    for item in projects:
        lines.append(
            f"| `{item['project']}` | {item['runner']} | {_ICONS[item['status']]} "
            f"{item['status']} | {_counts({'counts': item['counts']})} |"
        )
    return [*lines, ""]


def _render_markdown(report: Mapping[str, Any]) -> str:
    change = report["change"]
    head = report["tests"]["head"]
    base = report["tests"]["base"]
    comparison = report["tests"]["comparison"]
    proof = report["tests"].get("proof")
    lines = [
        "# SDETKit change verification",
        "",
        f"- status: `{report['status']}`",
        f"- base: `{change['base_sha'][:12]}`  head: `{change['head_sha'][:12]}` ({change['head_source']})",
        f"- changed files: {len(change['changed'])}",
        f"- tests on the change: {_counts(head)}",
    ]
    if base:
        lines.append(f"- tests on the base: {_counts(base)}")
    if report.get("projects"):
        lines += ["", "## Projects", "", *_projects_table(report)]
    if _proof_line(proof):
        lines += ["", _proof_line(proof)]
    if original_tests.original_line(report["tests"].get("original")):
        lines += ["", original_tests.original_line(report["tests"].get("original"))]
    if coverage_line(report.get("changed_coverage")):
        lines += ["", coverage_line(report.get("changed_coverage"))]
    if mutation_line(report.get("mutation")):
        lines += ["", mutation_line(report.get("mutation"))]
    lines += ["", "## Why", ""] + [f"- {reason}" for reason in report["reasons"]]
    lines += ["", "## Next action", "", report["next_action"], ""]
    if proof and proof["proving"]:
        lines += ["## Tests that prove the change", ""]
        lines += [f"- `{item}`" for item in proof["proving"][:50]] + [""]
    labels = {
        "regressions": "Passed before, fail now",
        "new_failures": "New tests that fail",
        "fixed": "Failed before, pass now",
        "now_skipped": "Ran before, skipped now",
        "missing": "Ran before, did not run now",
        "still_failing": "Failed before, still fail",
    }
    for key, label in labels.items():
        if comparison[key]:
            lines += [f"## {label}", ""] + [f"- `{item}`" for item in comparison[key][:50]] + [""]
    lines += _mutants_table(report.get("mutation"))
    for finding in report["findings"]:
        marker = "" if finding["blocking"] else " (note)"
        lines += [f"## {finding['code']}{marker}", "", finding["message"], ""]
        lines += [f"- `{item}`" for item in finding["items"][:50]] + [""]
    failures = report["tests"].get("failures") or {}
    if failures:
        lines += ["## Why they fail", ""]
        for test, why in failures.items():
            lines += [f"### `{test}`", "", _fenced(why), ""]
    lines += [
        "## Authority",
        "",
        "This checks that the tests pass and were not weakened. It does not prove the change is",
        "correct or safe, and it applies, merges and dismisses nothing.",
        "",
    ]
    return "\n".join(lines)


_OUTCOMES = {
    "killed": "caught",
    "timed_out": "caught (the tests hung)",
    "survived": "**survived**",
    "not_built": "did not build",
    "unfinished": "stopped by the time budget",
}


def _cell(text: str) -> str:
    """`text` as code in a table cell: a `|` would end the cell, a backtick the code."""

    return "`" + text.replace("|", "\\|").replace("`", "'") + "`"


def _mutants_table(mutation: Mapping[str, Any] | None) -> list[str]:
    """Every mutant in one table: the line, the change, what happened, and the test that
    caught it or the test a survivor asks for."""

    mutants = (mutation or {}).get("mutants") or []
    if not mutants:
        return []
    lines = [
        "## Mutants",
        "",
        "| Line | Changed to | Outcome | Caught by / test to add |",
        "| --- | --- | --- | --- |",
    ]
    for item in mutants[:50]:
        detail = (
            _cell(item["test"])
            if item.get("test")
            else str(item.get("hint") or "")
            if item["outcome"] == "survived"
            else ""
        )
        lines.append(
            f"| `{item['path']}:{item['line']}` | {_cell(item['after'])} | "
            f"{_OUTCOMES.get(item['outcome'], item['outcome'])} | {detail} |"
        )
    more = len(mutants) - 50
    return lines + (["", f"and {more} more in change-verification.json"] if more > 0 else []) + [""]


def _fenced(text: str) -> str:
    """`text` in a code block whose fence no line of it can close."""

    fence = "```"
    while fence in text:
        fence += "`"
    return f"{fence}text\n{text}\n{fence}"


_ICONS = {
    VERIFIED: ":white_check_mark:",
    REVIEW: ":warning:",
    FAILED: ":x:",
    NOT_RUN: ":white_circle:",
}
_SUMMARY_LISTS = (
    ("regressions", "Passed before, fail now"),
    ("new_failures", "New tests that fail"),
    ("missing", "Ran before, did not run now"),
    ("now_skipped", "Passed before, skipped now"),
    ("still_failing", "Failed before, still fail"),
    ("fixed", "Failed before, pass now"),
)


def _counts(run: Mapping[str, Any] | None) -> str:
    if not run:
        return "not run"
    counts = run["counts"]
    text = f"{counts['passed']} passed, {counts['failed']} failed, {counts['skipped']} skipped"
    if run.get("mode") == "targeted":
        return f"{run['collected']} collected, {run['rerun']} re-run ({text})"
    return text


def render_summary(report: Mapping[str, Any], cache_folder: str = "") -> str:
    """The short Markdown a job summary or pull request comment shows. `cache_folder`: the
    reports' folder when verify change chose it, as a stable report shows the user's cache
    (`<sdetkit-cache>/...`); a folder the caller chose is the caller's to name."""

    status = report["status"]
    change = report["change"]
    tests = report["tests"]
    lines = [
        f"### {_ICONS[status]} SDETKit verify change: {status}",
        "",
        f"`{change['base_sha'][:12]}` \u2192 `{change['head_sha'][:12]}`, {len(change['changed'])} file(s) changed.",
        "",
        "| Run | Tests |",
        "| --- | --- |",
        f"| Base | {_counts(tests['base'])} |",
        f"| Change | {_counts(tests['head'])} |",
        "",
        *_projects_table(report),
    ]
    proof = tests.get("proof")
    if _proof_line(proof):
        lines += [_proof_line(proof), ""]
    if original_tests.original_line(tests.get("original")):
        lines += [original_tests.original_line(tests.get("original")), ""]
    if coverage_line(report.get("changed_coverage")):
        lines += [coverage_line(report.get("changed_coverage")), ""]
    if mutation_line(report.get("mutation")):
        lines += [mutation_line(report.get("mutation")), ""]
    lines += [f"- {reason}" for reason in report["reasons"]] + [""]
    blocking = [finding for finding in report["findings"] if finding["blocking"]]
    notes = [finding for finding in report["findings"] if not finding["blocking"]]
    for finding in [*blocking, *notes]:
        marker = " (note)" if not finding["blocking"] else ""
        items = ", ".join(f"`{item}`" for item in finding["items"][:5])
        more = f" and {len(finding['items']) - 5} more" if len(finding["items"]) > 5 else ""
        lines.append(f"- **{finding['code']}**{marker}: {finding['message']} {items}{more}")
    if report["findings"]:
        lines.append("")
    lists = [(tests["comparison"][key], label) for key, label in _SUMMARY_LISTS]
    if proof:
        lists.append((proof["proving"], "Fail before the change, pass with it"))
    for items, label in lists:
        if items:
            shown = "\n".join(f"- `{item}`" for item in items[:20])
            more = f"\n- and {len(items) - 20} more" if len(items) > 20 else ""
            lines += [
                f"<details><summary>{label} ({len(items)})</summary>",
                "",
                shown + more,
                "",
                "</details>",
                "",
            ]
    failures = list((tests.get("failures") or {}).items())
    if failures:
        shown = "\n\n".join(f"`{test}`\n\n{_fenced(why)}" for test, why in failures[:5])
        more = (
            f"\n\nand {len(failures) - 5} more in change-verification.md"
            if len(failures) > 5
            else ""
        )
        lines += [
            f"<details><summary>Why they fail ({len(failures)})</summary>",
            "",
            shown + more,
            "",
            "</details>",
            "",
        ]
    lines += [f"**Next:** {report['next_action']}", ""]
    if cache_folder:
        lines += [
            f"**Reports:** `{cache_folder}`, where `{SHOWN_PREFIX}` is the project's folder in "
            "the user's cache.",
            "",
        ]
    lines.append(_SUMMARY_FOOTER)
    return "\n".join(lines) + "\n"


_SUMMARY_FOOTER = (
    "Passing, unweakened tests say nothing about intent: a person still reads the change. "
    "Nothing was applied, merged or dismissed."
)


# GitHub shows at most 10 annotations of each level per step.
MAX_ANNOTATIONS = 10


def _command_data(text: str) -> str:
    """A workflow command's message: a line break would end it, `%` starts an escape."""

    return text.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def _command_property(text: str) -> str:
    return _command_data(text).replace(":", "%3A").replace(",", "%2C")


def _runs(lines: Sequence[int]) -> list[tuple[int, int]]:
    """(first, last) of each run of consecutive line numbers."""

    runs: list[tuple[int, int]] = []
    for line in sorted(set(lines)):
        if runs and line == runs[-1][1] + 1:
            runs[-1] = (runs[-1][0], line)
        else:
            runs.append((line, line))
    return runs


def github_annotations(report: Mapping[str, Any]) -> list[str]:
    """GitHub workflow commands that mark, on the pull request's diff, each changed line no
    test checks (a warning: its surviving mutants) and each run of changed lines no test runs
    (a notice). Paths are the repository's, as the diff names them; the code quoted from the
    change is escaped, so it cannot end the command or start another."""

    commands: list[str] = []
    survivors: dict[tuple[str, int], list[Mapping[str, Any]]] = {}
    for item in (report.get("mutation") or {}).get("mutants", []):
        if item["outcome"] == "survived":
            survivors.setdefault((item["path"], item["line"]), []).append(item)
    for (path, line), items in sorted(survivors.items())[:MAX_ANNOTATIONS]:
        edits = " or ".join(f"`{item['after']}`" for item in items)
        hints = "; ".join(dict.fromkeys(str(item["hint"]) for item in items if item.get("hint")))
        commands.append(
            f"::warning file={_command_property(path)},line={line},"
            f"title={_command_property('No test checks this line')}::"
            + _command_data(
                f"Every test still passes with this line changed to {edits}, so no test checks "
                "what it does. Add a test that fails on that change"
                + (f": {hints}." if hints else ".")
            )
        )
    runs = [
        (item["path"], first, last)
        for item in (report.get("changed_coverage") or {}).get("files", [])
        for first, last in _runs(item["not_run"])
    ]
    for path, first, last in runs[:MAX_ANNOTATIONS]:
        what = f"line {first}" if first == last else f"lines {first}-{last}"
        commands.append(
            f"::notice file={_command_property(path)},line={first},endLine={last},"
            f"title={_command_property('No test runs this code')}::"
            + _command_data(f"No test runs changed {what} of this file.")
        )
    return commands


def _append(path: str | None, text: str) -> None:
    if not path:
        return
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("a", encoding="utf-8") as handle:
        handle.write(text)


def _repository(repo_root: Path) -> str:
    try:
        remote = _git(repo_root, "remote", "get-url", "origin").strip()
    except ChangeError:
        return f"local/{repo_root.resolve().name}"
    trimmed = remote.removesuffix(".git").rstrip("/")
    parts = trimmed.replace(":", "/").split("/")
    return "/".join(parts[-2:]) if len(parts) >= 2 else trimmed


# The files that make a folder a project of each language: its tests run from there.
PROJECT_MARKERS = {
    "python": ("pyproject.toml", "setup.py", "setup.cfg"),
    "javascript": ("package.json",),
    "go": ("go.mod",),
    "rust": ("Cargo.toml",),
    "java": ("pom.xml", "build.gradle", "build.gradle.kts"),
}
_RUNNER_LANGUAGE = {
    "pytest": "python",
    **{name: "javascript" for name in RUNNERS},
    "go": "go",
    "cargo": "rust",
    **{name: "java" for name in JAVA_RUNNERS},
}


# Code verify change runs no tests for: a change to it is never read as verified.
UNSUPPORTED_LANGUAGES = {
    ".cs": "C#",
    ".fs": "F#",
    ".rb": "Ruby",
    ".php": "PHP",
    ".kt": "Kotlin",
    ".kts": "Kotlin",
    ".swift": "Swift",
    ".scala": "Scala",
    ".c": "C",
    ".h": "C",
    ".cc": "C++",
    ".cpp": "C++",
    ".hpp": "C++",
    ".dart": "Dart",
    ".ex": "Elixir",
    ".exs": "Elixir",
}


def _language(path: str) -> str:
    if path.endswith(".py"):
        return "python"
    if path.endswith(_JS_SOURCE) and not path.endswith((".d.ts", ".d.mts", ".d.cts")):
        return "javascript"
    if path.endswith(".go"):
        return "go"
    if path.endswith(".rs"):
        return "rust"
    if path.endswith(".java"):
        return "java"
    return ""


def project_of(workspace: Path | Callable[[str], bool], path: str) -> tuple[str, str]:
    """(the project folder, its language) whose tests a changed file belongs to: the nearest
    folder above it with that language's project file (package.json, go.mod, pyproject.toml,
    a Maven or Gradle build), or ("", language) when there is none; ("", "") for a file that
    is not code."""

    exists = workspace if callable(workspace) else _file_in(workspace)
    language = _language(path)
    parts = PurePosixPath(path).parts
    if not language or {"testdata", "vendor", "node_modules"} & set(parts):
        return "", ""
    for depth in range(len(parts) - 1, 0, -1):
        folder = PurePosixPath(*parts[:depth]).as_posix()
        if any(exists(f"{folder}/{name}") for name in PROJECT_MARKERS[language]):
            return folder, language
    return "", language


def _file_in(workspace: Path) -> Callable[[str], bool]:
    return lambda path: (workspace / path).is_file()


def untested_projects(
    workspace: Path,
    change: Mapping[str, Any],
    runner: str,
    project: str,
    elsewhere: Collection[tuple[str, str]] = (),
) -> tuple[list[str], list[str], list[str]]:
    """The changed code these tests do not run, by project: (projects with tests of their own
    that did not run, as `folder (runner): files`; code no project's tests cover, with no
    project file of its language above it or a project with no test runner; code in a
    language verify change runs no tests for, as `path (language)`). `elsewhere`: the
    (folder, language) projects verified alongside this one."""

    tested = (project, _RUNNER_LANGUAGE.get(runner, ""))
    other: dict[tuple[str, str], list[str]] = {}
    unsupported: list[str] = []
    for entry in change["changed"]:
        if entry["status"] == "D":
            continue
        foreign = UNSUPPORTED_LANGUAGES.get(PurePosixPath(entry["path"]).suffix.lower())
        parts = set(PurePosixPath(entry["path"]).parts)
        if foreign and not {"testdata", "vendor", "node_modules"} & parts:
            unsupported.append(f"{entry['path']} ({foreign})")
            continue
        where = project_of(workspace, entry["path"])
        if (
            where[1]
            and where != tested
            and where not in elsewhere
            and not (
                # The root project's tests run the code of its language anywhere in it.
                where[0] == "" and project == "" and where[1] == tested[1]
            )
        ):
            other.setdefault(where, []).append(entry["path"])
    with_tests: list[str] = []
    without: list[str] = []
    for (folder, language), paths in sorted(other.items()):
        has_project = any(
            (workspace / folder / name).is_file() for name in PROJECT_MARKERS[language]
        )
        name = resolve_runner(workspace / folder) if has_project else ""
        if _RUNNER_LANGUAGE.get(name) == language:
            with_tests.append(f"{folder or '.'} ({name}): {_shown(sorted(paths))}")
        else:
            # No project file, or one with no test runner (npm's "no test specified").
            without.extend(paths)
    return with_tests, sorted(without), sorted(unsupported)


def within(change: Mapping[str, Any], project: str) -> JsonObject:
    """The change as the project in `project` sees it: its files only, their paths the
    project's (as its test runner names them)."""

    if not project:
        return dict(change)
    prefix = f"{project}/"
    diff: list[str] = []
    keep = False
    for line in change["diff"].splitlines(keepends=True):
        if line.startswith("diff --git "):
            keep = f" a/{prefix}" in line or f" b/{prefix}" in line
        if not keep:
            continue
        for marker in ("diff --git a/", " b/", "--- a/", "+++ b/", "rename from ", "rename to "):
            line = line.replace(f"{marker}{prefix}", marker, 1)
        diff.append(line)
    return {
        **change,
        "diff": "".join(diff),
        "changed": [
            {
                **entry,
                **{
                    key: entry[key][len(prefix) :]
                    for key in ("path", "old_path")
                    if str(entry.get(key) or "").startswith(prefix)
                },
            }
            for entry in change["changed"]
            if entry["path"].startswith(prefix)
        ],
    }


def _in_project(project: str, path: str) -> str:
    return f"{project}/{path}" if project else path


def resolve_runner(repo_root: Path, runner: str = "auto") -> str:
    """The test runner `auto` means: pytest in a Python project, else what package.json uses,
    else go test with a go.mod, else cargo test with a Cargo.toml, else Maven with a pom.xml or
    Gradle with a Gradle build."""

    if runner not in RUNNER_CHOICES:
        raise ChangeError(f"unknown test runner: {runner}")
    if runner != "auto":
        return runner
    if any((repo_root / marker).is_file() for marker in _PYTHON_MARKERS):
        return "pytest"
    if detect_runner(repo_root):
        return detect_runner(repo_root)
    if (repo_root / "go.mod").is_file():
        return "go"
    if (repo_root / "Cargo.toml").is_file():
        return "cargo"
    return detect_java_runner(repo_root) or "pytest"


def _check_options(
    *,
    head: str,
    patch_text: str,
    base_mode: str,
    network: str,
    min_changed_coverage: float,
    max_mutants: int,
    max_mutation_seconds: float | None,
    min_mutation_score: float,
) -> None:
    if bool(head) == bool(patch_text):
        raise ChangeError("give exactly one of --head REF or --patch FILE")
    if base_mode not in BASE_MODES:
        raise ChangeError(f"unknown base run mode: {base_mode}")
    if network not in NETWORK_MODES:
        raise ChangeError(f"unknown network mode: {network}")
    if not 0 <= min_changed_coverage <= 100:
        raise ChangeError("--min-changed-coverage is a percentage, from 0 to 100")
    if max_mutants < 1:
        raise ChangeError("--max-mutants must be at least 1")
    if max_mutation_seconds is not None and max_mutation_seconds <= 0:
        raise ChangeError("--max-mutation-seconds must be more than 0")
    if not 0 <= min_mutation_score <= 100:
        raise ChangeError("--min-mutation-score is a percentage, from 0 to 100")


def _verify_project(
    *,
    repo_root: Path,
    out_dir: Path,
    base: str = "HEAD",
    head: str = "",
    patch_text: str = "",
    python: str | None = None,
    test_args: Sequence[str] = (),
    run_base: bool = True,
    base_mode: str = "targeted",
    timeout_seconds: int = DEFAULT_TIMEOUT_SECONDS,
    runner: str = "auto",
    network: str = "allow",
    min_changed_coverage: float = 0.0,
    measure_coverage: bool = True,
    mutate: bool = False,
    max_mutants: int = DEFAULT_MAX_MUTANTS,
    min_mutation_score: float = 0.0,
    max_mutation_seconds: float | None = None,
    project: str = "",
    elsewhere: Collection[tuple[str, str]] = (),
) -> JsonObject:
    """`project`: the folder of the repository whose tests run (its own package.json, go.mod,
    pyproject.toml or build); the clone is the whole repository, and the report's paths stay
    the repository's. `base_mode`: "targeted" (collect the base, re-run there what failed or skipped on the
    change), "full" (run the whole suite on the base too) or "none". `runner`: "auto", "pytest",
    "vitest", "jest", "node", "go", "maven" or "gradle"; only pytest has a collection step, so "targeted" runs the
    whole suite on the base for the others. `network`: "allow", or "deny" to run every command
    that executes the repository's code in a network namespace of its own (Linux, unprivileged
    user namespaces): only its own loopback is reachable. "deny" where that is not available is
    an error, not a run with the network. `min_changed_coverage`: below this percentage of
    changed code lines run by the tests, the change needs review (0, the default, only reports
    it); `measure_coverage` False skips the measurement. `mutate`: alter the changed lines the
    tests run, one operator or constant at a time (at most `max_mutants` times), and run the
    tests on each, to find the lines no test checks; `min_mutation_score` (which turns it on) is
    the share of mutants the tests must catch for the change not to need review."""

    _check_options(
        head=head,
        patch_text=patch_text,
        base_mode=base_mode,
        network=network,
        min_changed_coverage=min_changed_coverage,
        max_mutants=max_mutants,
        max_mutation_seconds=max_mutation_seconds,
        min_mutation_score=min_mutation_score,
    )
    mutate = mutate or min_mutation_score > 0
    isolate: Isolate | None = None
    boundary: JsonObject = {}
    if network == "deny":
        boundary = assess_network_boundary(require_network_isolation=True)
        if boundary.get(PROOF_EXECUTION_ALLOWED) is not True:
            raise ChangeError(
                "--network deny needs a network namespace, which is not available here: "
                + unavailable_reason(boundary)
            )

        def isolated(argv: list[str]) -> list[str]:
            return build_loopback_isolated_argv(boundary, argv)

        isolate = isolated
    base_mode = base_mode if run_base else "none"
    repo_root = repo_root.resolve()
    project = PurePosixPath(project.replace("\\", "/")).as_posix().strip("/")
    project = "" if project == "." else project
    if project and (".." in PurePosixPath(project).parts or not (repo_root / project).is_dir()):
        raise ChangeError(f"--project {project}: not a folder of the repository")
    project_root = repo_root / project if project else repo_root
    runner = resolve_runner(project_root, runner)
    if runner != "pytest" and base_mode == "targeted":
        base_mode = "full"
    out_dir.mkdir(parents=True, exist_ok=True)
    has_venv = any((project_root / name).is_dir() for name in (".venv", "venv"))
    python_env = resolve_project_python(project_root if has_venv else repo_root, python)
    interpreter = python_env.executable
    with tempfile.TemporaryDirectory(prefix="sdetkit-change-") as temp_dir:
        clone = Path(temp_dir) / "clone"
        whole_change = build_change(
            repo_root=repo_root, workspace=clone, base=base, head=head, patch_text=patch_text
        )
        not_tested, no_project, unsupported = untested_projects(
            clone, whole_change, runner, project, elsewhere
        )
        # From here on the project is the repository: its folder, its files, its paths.
        workspace = clone / project if project else clone
        change = within(whole_change, project)
        findings = static_findings(workspace, change)
        # What the change weakens in CI, read in the whole repository: a project's run still
        # sees the workflows at the root, and these paths stay the repository's.
        ci_findings = ci_weakening.findings(
            whole_change,
            lambda sha, path: _file_at(clone, sha, path),
            lambda sha: _git(clone, "ls-tree", "-r", "--name-only", sha).splitlines(),
        )
        environment = _execution_environment()
        base_run: JsonObject | None = None
        proof_run: JsonObject | None = None
        proof_modules: list[str] = []

        # Which changed lines of code the tests run, measured on the change's run.
        changed = changed_lines(change["diff"], _source_file(runner))
        coverage_rc: Path | None = None
        go_profile: Path | None = None
        js_coverage: Path | None = None
        java_coverage = False
        measured_dirs: list[Path] = []
        why_not = ""
        if not measure_coverage:
            why_not = "turned off with --no-coverage"
        elif changed and runner in JAVA_RUNNERS:
            java_coverage = True
        elif changed and runner in RUNNERS:
            why_not = coverage_unavailable(runner, project_root)
            js_coverage = None if why_not else Path(temp_dir) / "js-coverage"
        elif changed and runner == "go":
            go_profile = Path(temp_dir) / "go.cover"
        elif changed and runner == "cargo":
            why_not = (
                "measuring Rust coverage needs cargo-llvm-cov, which verify change does not run"
            )
        elif changed and _importable(interpreter, "coverage"):
            coverage_rc = Path(temp_dir) / "coveragerc"
            measured_dirs = sorted({(workspace / path).parent.resolve() for path in changed})
            coverage_rcfile(coverage_rc, Path(temp_dir) / ".coverage", measured_dirs)
        elif changed:
            why_not = _not_installed_reason("coverage.py", python_env)
        no_cov = coverage_rc is not None and _importable(interpreter, "pytest_cov")
        # Which test ran each changed line, so a mutant of it re-runs those tests only.
        plugin_dir = Path(temp_dir) / "plugins" if mutate else None
        contexts: dict[str, dict[int, set[str]]] | None = {} if mutate else None

        def run(
            name: str,
            args: Sequence[str],
            *,
            cover: bool = False,
            fail_fast: bool = False,
            timeout: int = timeout_seconds,
            related: Sequence[str] = (),
        ) -> JsonObject:
            if runner == "cargo":
                return run_cargo_tests(
                    workspace=workspace,
                    junit_path=Path(temp_dir) / name,
                    test_args=args,
                    timeout_seconds=timeout,
                    environment=environment,
                    output_tail_chars=OUTPUT_TAIL_CHARS,
                    isolate=isolate,
                    fail_fast=fail_fast,
                )
            if runner == "go":
                return run_go_tests(
                    workspace=workspace,
                    junit_path=Path(temp_dir) / name,
                    test_args=args,
                    timeout_seconds=timeout,
                    environment=environment,
                    output_tail_chars=OUTPUT_TAIL_CHARS,
                    isolate=isolate,
                    cover_profile=go_profile if cover else None,
                    fail_fast=fail_fast,
                )
            if runner in JAVA_RUNNERS:
                return run_java_tests(
                    runner,
                    workspace=workspace,
                    junit_path=Path(temp_dir) / name,
                    test_args=args,
                    timeout_seconds=timeout,
                    environment=environment,
                    output_tail_chars=OUTPUT_TAIL_CHARS,
                    isolate=isolate,
                    coverage=cover and java_coverage,
                    fail_fast=fail_fast,
                )
            if runner == "pytest":
                return run_tests(
                    workspace=workspace,
                    python=interpreter,
                    junit_path=Path(temp_dir) / name,
                    test_args=["-x", *args] if fail_fast else args,
                    timeout_seconds=timeout,
                    isolate=isolate,
                    coverage_rc=coverage_rc if cover else None,
                    no_cov=cover and no_cov,
                    plugin_dir=plugin_dir if cover and coverage_rc else None,
                )
            return run_js_tests(
                runner,
                workspace=workspace,
                junit_path=Path(temp_dir) / name,
                test_args=args,
                timeout_seconds=timeout,
                environment=environment,
                output_tail_chars=OUTPUT_TAIL_CHARS,
                isolate=isolate,
                coverage_dir=js_coverage if cover else None,
                coverage_files=sorted(changed),
                fail_fast=fail_fast,
                related=related,
            )

        if runner in RUNNERS:
            link_node_modules(project_root, workspace)
        # The change first, then the clone moves to the base for everything compared with it.
        _checkout(workspace, change["head_sha"])
        not_imported = (
            _imports_the_clone(workspace, interpreter, change) if runner == "pytest" else []
        )
        started = time.monotonic()
        head_run = run("tests-head.xml", test_args, cover=True)
        head_seconds = time.monotonic() - started
        measured: dict[str, tuple[set[int], set[int]]] | None = None
        tool = ""
        if coverage_rc is not None:
            tool = "coverage.py"
            measured = read_python_coverage(
                workspace, interpreter, coverage_rc, measured_dirs[0], contexts, changed
            )
        elif go_profile is not None:
            tool = "go test -coverprofile"
            profile = go_profile.read_text(encoding="utf-8") if go_profile.is_file() else ""
            measured = read_go_profile(profile, go_module_path(workspace))
        elif js_coverage is not None:
            tool = f"{runner} (V8)"
            measured = (
                read_lcov(js_coverage / "lcov.info", workspace)
                if runner == "node"
                else read_istanbul_json(js_coverage / "coverage-final.json", workspace)
            )
        elif java_coverage:
            tool = "JaCoCo"
            measured = read_jacoco_xml(jacoco_reports(workspace), changed)
        if measured:
            coverage = summarize(changed, measured, tool=tool, minimum=min_changed_coverage)
        elif measured is not None:
            # No data at all (the build failed, the runner stopped early): no line is known
            # to have run or not.
            coverage = not_measured(f"{tool} wrote no coverage data", minimum=min_changed_coverage)
        elif why_not:
            coverage = not_measured(why_not, minimum=min_changed_coverage)
        else:
            # The change touches no source code: nothing to measure.
            coverage = summarize({}, {}, tool="", minimum=min_changed_coverage)
        mutation: JsonObject | None = None

        def mutate_change(known_failures: Collection[str] = ()) -> JsonObject:
            # Only the changed lines the tests run: a mutant of one no test runs survives.
            ran = (
                {
                    path: [n for n in lines if n in measured[path][1]]
                    for path, lines in changed.items()
                    if path in measured
                }
                if measured
                else changed
            )
            if runner == "cargo":
                # A source file's #[cfg(test)] module is its tests: not code to mutate.
                ran = {
                    path: [
                        n
                        for n in lines
                        if n not in test_module_lines(_text_or_empty(workspace / path))
                    ]
                    for path, lines in ran.items()
                }
            # A mutant that hangs the tests counts as caught once it takes twice the change's run.
            mutant_timeout = min(timeout_seconds, int(head_seconds * 2) + 30)

            # go test: the packages whose test binaries are built from the mutated package.
            go_binaries = (
                test_dependencies(workspace, environment)
                if runner == "go" and not any(not arg.startswith("-") for arg in test_args)
                else None
            )

            # pytest leaves out the tests that failed before the change too, and the modules
            # that did not import before it either (with -x, one stops the run before any test).
            leave_out: list[str] = []
            if known_failures:
                # This lookup only proposes exclusions. The mutation run supplies its own exit.
                collected, output, _ = collect_ids(
                    workspace=workspace,
                    python=interpreter,
                    test_args=test_args,
                    timeout_seconds=timeout_seconds,
                    isolate=isolate,
                )
                leave_out += [
                    option
                    for nodeid in collected
                    if junit_id(nodeid) in known_failures
                    for option in ("--deselect", nodeid)
                ]
                leave_out += [
                    f"--ignore={path}"
                    for path in collection_errors(output)
                    if junit_id(path) in known_failures
                ]
            mutation_started = time.monotonic()

            def mutant_timeouts() -> tuple[int, bool]:
                return budget_timeout(
                    mutant_timeout, max_mutation_seconds, time.monotonic() - mutation_started
                )

            def run_mutant(mutant: Mutant) -> JsonObject:
                # pytest re-runs only the tests that ran the mutated line, when that is known;
                # jest and vitest the test files that import the mutated file, and go test the
                # packages built from it, unless the command names its tests itself (a
                # selection of its own to respect).
                tests = tests_for_line(contexts or {}, mutant.path, mutant.line)
                if tests and known_failures:
                    tests = [test for test in tests if junit_id(test) not in known_failures]
                if go_binaries:
                    tests = dependent_test_packages(go_binaries, mutant.path) or None
                related = (
                    [mutant.path]
                    if runner in {"jest", "vitest"}
                    and _options(workspace, test_args) == list(test_args)
                    else []
                )
                args = [*_options(workspace, test_args), *tests] if tests else list(test_args)
                timeout, cut = mutant_timeouts()
                result = run(
                    "tests-mutant.xml",
                    [*args, *leave_out],
                    fail_fast=True,
                    timeout=timeout,
                    related=related,
                )
                if (tests or related) and not result["outcomes"]:
                    # The selection did not resolve (another root directory, no test file
                    # imports the file, say): run them all.
                    tests = None
                    timeout, cut = mutant_timeouts()
                    result = run(
                        "tests-mutant.xml",
                        [*test_args, *leave_out],
                        fail_fast=True,
                        timeout=timeout,
                    )
                elif related:
                    tests = sorted(result["outcomes"])
                result["selected"] = len(tests) if tests else None
                # Stopped by the budget's end, not by a hang: it tells nothing either way.
                result["unfinished"] = bool(result.get("timed_out") and cut)
                return result

            return mutate_changed_lines(
                workspace=workspace,
                lines=ran,
                head_run=head_run,
                run=run_mutant,
                max_mutants=max_mutants,
                minimum=min_mutation_score,
                max_seconds=max_mutation_seconds,
                known_failures=known_failures,
            )

        # With tests failing on the change, pytest's mutants wait for the base run, which tells
        # the ones that failed before it too; those are left out of the mutants' runs.
        mutate_after_base = (
            mutate
            and runner == "pytest"
            and base_mode != "none"
            and bool((head_run.get("counts") or {}).get("failed"))
        )
        if mutate and not mutate_after_base:
            mutation = mutate_change()
        # The test files the change edited, once more as they were before it: an old test
        # that fails on the changed code and passes only as edited needs a person.
        edited_tests, renamed_tests = edited_test_files(clone, change, runner, project)
        why_no_original = ""
        if edited_tests and runner != "pytest":
            why_no_original = (
                "the tests as they were before a change are run for pytest only, and these "
                f"run with {runner}"
            )
        elif edited_tests and (
            not_imported
            or head_run.get("runner_missing")
            or head_run["pytest_missing"]
            or head_run["timed_out"]
            or not head_run["outcomes"]
        ):
            why_no_original = "the tests did not run on the change"
        elif len(edited_tests) > MAX_ORIGINAL_FILES:
            why_no_original = (
                f"the change edits {len(edited_tests)} existing test files, and at most "
                f"{MAX_ORIGINAL_FILES} are run as they were before it"
            )
        original: JsonObject
        if why_no_original or not edited_tests:
            original = original_tests.section(
                files=[_in_project(project, path) for path in edited_tests],
                reason=why_no_original,
                not_tested=renamed_tests,
            )
        else:
            # The test command's options, without the tests it names: the edited files run.
            original_args = [*_options(workspace, test_args), *edited_tests]

            def original_stage(stage: str) -> JsonObject:
                on_base = stage == original_tests.BASE
                _checkout(workspace, change["base_sha" if on_base else "head_sha"])
                if stage == original_tests.ORIGINAL:
                    restore_original_test_side(workspace, change, environment)
                return run(original_tests.JUNIT_FILES[stage], original_args)

            original = original_tests.check_original_tests(
                modules=edited_tests,
                run=original_stage,
                junit_dir=Path(temp_dir),
                clone=clone,
                project=project,
            )
            original["not_tested"] += renamed_tests
        if base_mode != "none":
            _checkout(workspace, change["base_sha"])
            if base_mode == "full":
                base_run = run("tests-base.xml", test_args)
            else:
                base_run = targeted_base_run(
                    workspace=workspace,
                    python=interpreter,
                    junit_path=Path(temp_dir) / "tests-base.xml",
                    test_args=test_args,
                    head_run=head_run,
                    timeout_seconds=timeout_seconds,
                    isolate=isolate,
                )
            _clean(clone, project)
            test_side = _test_side_paths(change)
            proof_modules = [
                path
                for path in test_side
                if _is_test_module(path)
                or is_js_test_file(path)
                or is_go_test_file(path)
                or is_java_test_file(path)
            ]
            if proof_modules:
                # The change's tests against the code before it: a test that fails here and
                # passes on the change shows that the change does what the test checks.
                _git(workspace, "checkout", change["head_sha"], "--", *test_side, env=environment)
                # go test takes packages, not files: the changed test files' packages run.
                proof_args = go_package_args(proof_modules) if runner == "go" else proof_modules
                proof_run = run("tests-proof.xml", proof_args)
        if mutate_after_base and base_run is not None:
            base_outcomes = base_run.get("outcomes") or {}
            known = {
                test
                for test, result in (head_run.get("outcomes") or {}).items()
                if result == "failed" and base_outcomes.get(test) == "failed"
            }
            _checkout(workspace, change["head_sha"])
            mutation = mutate_change(known)
        evidence: dict[str, str] = {}
        for name in (
            "tests-base.xml",
            "tests-proof.xml",
            "tests-head.xml",
            *original_tests.JUNIT_FILES.values(),
        ):
            source = Path(temp_dir) / name
            if source.is_file():
                shutil.copyfile(source, out_dir / name)
                evidence[name] = _sha256(source.read_bytes())

    comparison = compare_runs(base_run, head_run)
    # A renamed test ran before under its old name; it is not missing.
    renamed_ids = [item["junit_id"] for finding in findings for item in finding.get("renamed", [])]
    comparison["missing"] = [
        test
        for test in comparison["missing"]
        # Parametrized ids (`[...]`, Java's `(...)`) and Go subtests (`/...`) go with their test.
        if not any(
            test == old or test.startswith((f"{old}[", f"{old}/", f"{old}(")) for old in renamed_ids
        )
    ]
    proof: JsonObject = {"files": proof_modules, "run": proof_run, "proving": [], "not_proving": []}
    if proof_run is not None:
        proof.update(proving_tests(proof_run, head_run))
        if proof["not_proving"] and not proof["proving"]:
            findings.append(
                _finding(
                    "tests_do_not_prove_the_change",
                    "No test in the changed test files fails on the code before the change, "
                    "so they do not show what it does (expected for a pure refactor).",
                    blocking=False,
                    items=proof["not_proving"],
                )
            )
    if project:
        for finding in findings:
            finding["items"] = [
                " -> ".join(_in_project(project, part) for part in item.split(" -> "))
                for item in finding["items"]
            ]
        for item in coverage.get("files") or []:
            item["path"] = _in_project(project, item["path"])
        for item in (mutation or {}).get("mutants") or []:
            item["path"] = _in_project(project, item["path"])
    # After the paths above were made the repository's: these name tests, and already are.
    for code, key, message, _ in original_tests.FINDINGS:
        named = original_tests.finding_items(original, key)
        if named:
            findings.append(_finding(code, message, blocking=True, items=named))
    findings += ci_findings
    if not_tested:
        findings.append(
            _finding(
                "changed_projects_not_tested",
                "The change touches code of other projects, whose tests did not run here: "
                "verify each with --project FOLDER.",
                blocking=True,
                items=not_tested,
            )
        )
    if no_project:
        findings.append(
            _finding(
                "changed_code_without_tests",
                "Changed code no project's tests cover: there is no project file of its "
                "language above it, or its project has no test runner (a package.json whose "
                "test script runs no vitest, jest or node --test).",
                blocking=False,
                items=no_project,
            )
        )
    if unsupported:
        findings.append(
            _finding(
                "changed_code_not_supported",
                "The change touches code in a language verify change runs no tests for, so "
                "nothing here checked it.",
                blocking=True,
                items=unsupported,
            )
        )
    findings += coverage_findings(coverage)
    findings += mutation_findings(mutation)
    status, reasons = decide(
        head_run=head_run,
        base_run=base_run,
        comparison=comparison,
        findings=findings,
        not_imported=not_imported,
        python_env=python_env,
        proof_run=proof_run,
    )
    # Why the broken tests fail, so whoever made the change can fix it without running them.
    every_run = (
        *(base_run, proof_run, head_run),
        *(original[key] for key in ("run", "edited_run", "base_run")),
    )
    runs = [run_result for run_result in every_run if run_result]
    for run_result in runs:
        run_result["failures"] = {
            test: clean_failure(why, workspace)
            for test, why in run_result.get("failures", {}).items()
        }
    failures = (
        keep_failures(head_run["failures"], broken_tests(head_run, base_run, comparison))
        if status == FAILED
        else {}
    )
    for run_result in runs:
        run_result["failures"] = keep_failures(
            run_result["failures"], sorted(run_result["failures"])
        )
    patch_path = out_dir / "change.patch"
    write_patch(patch_path, whole_change["diff"])
    report: JsonObject = {
        "schema_version": SCHEMA_VERSION,
        "status": status,
        "reasons": reasons,
        "next_action": _next_action(status, findings),
        "repository": _repository(repo_root),
        "verifier_version": tool_version(),
        "change": {key: value for key, value in whole_change.items() if key != "diff"},
        "project": project,
        "projects": [],
        "python": interpreter,
        "tests": {
            "runner": runner,
            "base": base_run,
            "base_mode": base_mode,
            "head": head_run,
            "junit_sha256": {
                side: evidence[f"tests-{side}.xml"]
                for side in ("base", "head")
                if f"tests-{side}.xml" in evidence
            },
            "comparison": comparison,
            "proof": proof,
            "original": original,
            "failures": failures,
        },
        "findings": findings,
        "changed_coverage": coverage,
        "mutation": mutation,
        "real_tree_modified": False,
        "network_isolated": isolate is not None,
        "network": {
            "mode": network,
            "backend": boundary.get("backend", ""),
            "loopback": "own" if isolate is not None else "host",
        },
        "verdict": build_verdict(
            source="verify change",
            decision=_SHARED_DECISION[status],
            reasons=reasons,
            next_action=_next_action(status, findings),
        ),
    }
    _write_report(report, out_dir, evidence)
    return report


def _write_report(report: JsonObject, out_dir: Path, evidence: dict[str, str]) -> None:
    """The report, its Markdown, and the in-toto attestation over them and the evidence."""

    report_path = out_dir / "change-verification.json"
    report_path.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    (out_dir / "change-verification.md").write_text(_render_markdown(report), encoding="utf-8")
    evidence.update(
        {
            "change.patch": report["change"]["patch_sha256"],
            "change-verification.json": _sha256(report_path.read_bytes()),
        }
    )
    attestation = build_attestation(report, evidence)
    (out_dir / "change-verification.intoto.json").write_text(
        json.dumps(attestation, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    (out_dir / "change-verification.predicate.json").write_text(
        json.dumps(attestation["predicate"], indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )


# --- several projects: plan, verify each, one report ---------------------------------------


def _changed_paths(
    repo_root: Path, base: str, head: str, patch_text: str
) -> tuple[list[str], set[str]]:
    """The paths a change touches, and the repository's files once it is made: read from git,
    without a clone, to choose the projects to verify."""

    quiet = ("-c", "core.quotePath=false")
    base_sha = _resolve_commit(repo_root, base)
    tree = _resolve_commit(repo_root, head) if head else base_sha
    files = set(_git(repo_root, *quiet, "ls-tree", "-r", "--name-only", tree).splitlines())
    if head:
        names = _git(repo_root, *quiet, "diff", "--name-only", "--no-renames", base_sha, tree)
        return sorted(set(names.splitlines())), files
    paths: set[str] = set()
    for line in patch_text.splitlines():
        if line.startswith(("--- a/", "+++ b/")):
            path = line[len("+++ b/") :].split("\t")[0].strip()
            paths.add(path)
            if line.startswith("+++ b/"):
                files.add(path)
    return sorted(paths), files


def _project_runner(root: Path, language: str) -> str:
    """The test runner of a project of `language` in `root`; empty when it has none."""

    if language == "python":
        return "pytest"
    if language == "go":
        return "go"
    if language == "rust":
        return "cargo"
    if language == "javascript":
        return detect_runner(root)
    return detect_java_runner(root) or ""


def plan_projects(
    repo_root: Path, base: str, head: str = "", patch_text: str = ""
) -> list[tuple[str, str, str]]:
    """The projects a change touches whose tests can run, as (folder, language, runner): the
    nearest folder above each changed file with a project file of its language."""

    paths, files = _changed_paths(repo_root, base, head, patch_text)
    found: set[tuple[str, str, str]] = set()
    for path in paths:
        folder, language = project_of(files.__contains__, path)
        if not language or not any(
            f"{folder}/{name}".lstrip("/") in files for name in PROJECT_MARKERS[language]
        ):
            continue
        runner = _project_runner(repo_root / folder if folder else repo_root, language)
        if runner:
            found.add((folder, language, runner))
    return sorted(found)


_WORST_FIRST = (FAILED, NOT_RUN, REVIEW, VERIFIED)


def _merge_runs(runs: Sequence[tuple[str, Mapping[str, Any] | None]]) -> JsonObject | None:
    """One run of several projects' runs: counts added up, tests named `project: test`."""

    present = [(label, run) for label, run in runs if run]
    if not present:
        return None
    return {
        "runner": ", ".join(dict.fromkeys(str(run.get("runner", "")) for _, run in present)),
        "command": "; ".join(f"{label}: {run['command']}" for label, run in present),
        "exit_code": next((run["exit_code"] for _, run in present if run["exit_code"]), 0),
        "timed_out": any(run.get("timed_out") for _, run in present),
        "pytest_missing": False,
        "runner_missing": False,
        "counts": {
            key: sum(run["counts"][key] for _, run in present)
            for key in ("passed", "failed", "skipped")
        },
        "outcomes": {
            f"{label}: {test}": outcome
            for label, run in present
            for test, outcome in run["outcomes"].items()
        },
        "failures": {
            f"{label}: {test}": why
            for label, run in present
            for test, why in (run.get("failures") or {}).items()
        },
        "output_tail": "",
    }


def _merge_coverage(parts: Sequence[Mapping[str, Any]]) -> JsonObject:
    coverages = [part["report"]["changed_coverage"] for part in parts]
    changed = sum(item["changed_lines"] for item in coverages)
    run = sum(item["run_lines"] for item in coverages)
    return {
        "measured": any(item["measured"] for item in coverages),
        "tool": ", ".join(dict.fromkeys(item["tool"] for item in coverages if item["tool"])),
        "reason": "; ".join(
            f"{part['label']}: {item['reason']}"
            for part, item in zip(parts, coverages, strict=True)
            if item.get("reason")
        ),
        "changed_lines": changed,
        "run_lines": run,
        "percent": round(100.0 * run / changed, 1) if changed else None,
        "minimum": coverages[0]["minimum"],
        "files": [file for item in coverages for file in item["files"]],
        "unmeasured": [path for item in coverages for path in item.get("unmeasured", [])],
    }


def _merge_mutation(parts: Sequence[Mapping[str, Any]]) -> JsonObject | None:
    mutations = [(part["label"], part["report"]["mutation"]) for part in parts]
    present = [(label, item) for label, item in mutations if item]
    if not present:
        return None
    counted = ("killed", "survived", "timed_out", "not_built", "unfinished", "selected")
    totals = {key: sum(item.get(key) or 0 for _, item in present) for key in counted}
    more = ("lines", "lines_mutated", "not_started", "left_out")
    caught = totals["killed"] + totals["timed_out"]
    judged = caught + totals["survived"]
    first = present[0][1]
    return {
        **first,
        **totals,
        **{key: sum(item.get(key) or 0 for _, item in present) for key in more},
        "ran": any(item.get("ran") for _, item in present),
        "reason": "; ".join(
            f"{label}: {item['reason']}" for label, item in present if item.get("reason")
        ),
        "mutants": [mutant for _, item in present for mutant in item.get("mutants") or []],
        "score": round(100.0 * caught / judged, 1) if judged else None,
        "seconds": round(sum(item.get("seconds") or 0 for _, item in present), 1),
    }


def merge_reports(parts: Sequence[Mapping[str, Any]]) -> JsonObject:
    """One report for a change verified project by project (`parts`: each project's folder,
    language, runner, label and report), in the shape of one project's: the worst status, the
    projects' reasons, their findings by code, and runs, coverage and mutants added up."""

    reports = [part["report"] for part in parts]
    status = min((report["status"] for report in reports), key=_WORST_FIRST.index)
    reasons = [
        f"{part['label']}: {reason}"
        for part in parts
        if part["report"]["status"] != VERIFIED
        for reason in part["report"]["reasons"]
    ] or ["every test passed and the tests were not weakened"]
    findings: dict[str, JsonObject] = {}
    for report in reports:
        for finding in report["findings"]:
            into = findings.setdefault(finding["code"], {**finding, "items": []})
            into["blocking"] = bool(into["blocking"] or finding["blocking"])
            into["items"] = sorted({*into["items"], *finding["items"]})
    merged_findings = list(findings.values())
    labelled = [(str(part["label"]), part["report"]["tests"]) for part in parts]
    comparison = {
        key: [f"{label}: {test}" for label, tests in labelled for test in tests["comparison"][key]]
        for key in reports[0]["tests"]["comparison"]
    }
    proof = {
        "files": [
            _in_project(part["folder"], path)
            for part in parts
            for path in (part["report"]["tests"].get("proof") or {}).get("files", [])
        ],
        "run": None,
        **{
            key: [
                f"{label}: {test}"
                for label, tests in labelled
                for test in (tests.get("proof") or {}).get(key, [])
            ]
            for key in ("proving", "not_proving")
        },
    }
    first = reports[0]
    python = next(
        (part["report"]["python"] for part in parts if part["runner"] == "pytest"), first["python"]
    )
    return {
        **{key: first[key] for key in ("schema_version", "repository", "verifier_version")},
        "status": status,
        "reasons": reasons,
        "next_action": _next_action(status, merged_findings),
        "change": first["change"],
        "project": "",
        "projects": [
            {
                "project": part["folder"] or ".",
                "language": part["language"],
                "runner": part["runner"],
                "status": part["report"]["status"],
                "reasons": part["report"]["reasons"],
                "counts": part["report"]["tests"]["head"]["counts"],
                "report": f"{part['where']}/change-verification.json",
            }
            for part in parts
        ],
        "python": python,
        "tests": {
            "runner": ", ".join(dict.fromkeys(str(part["runner"]) for part in parts)),
            "base": _merge_runs([(label, tests["base"]) for label, tests in labelled]),
            "base_mode": ", ".join(dict.fromkeys(str(tests["base_mode"]) for _, tests in labelled)),
            "head": _merge_runs([(label, tests["head"]) for label, tests in labelled]),
            "comparison": comparison,
            "proof": proof,
            "original": original_tests.merge_sections(
                [(label, tests.get("original")) for label, tests in labelled]
            ),
            "failures": {
                f"{label}: {test}": why
                for label, tests in labelled
                for test, why in (tests.get("failures") or {}).items()
            },
        },
        "findings": merged_findings,
        "changed_coverage": _merge_coverage(parts),
        "mutation": _merge_mutation(parts),
        "real_tree_modified": False,
        "network_isolated": all(report["network_isolated"] for report in reports),
        "network": first["network"],
        "verdict": build_verdict(
            source="verify change",
            decision=_SHARED_DECISION[status],
            reasons=reasons,
            next_action=_next_action(status, merged_findings),
        ),
    }


def verify_change(
    *,
    repo_root: Path,
    out_dir: Path | None = None,
    base: str = "HEAD",
    head: str = "",
    patch_text: str = "",
    python: str | None = None,
    test_args: Sequence[str] = (),
    run_base: bool = True,
    base_mode: str = "targeted",
    timeout_seconds: int = DEFAULT_TIMEOUT_SECONDS,
    runner: str = "auto",
    network: str = "allow",
    min_changed_coverage: float = 0.0,
    measure_coverage: bool = True,
    mutate: bool = False,
    max_mutants: int = DEFAULT_MAX_MUTANTS,
    min_mutation_score: float = 0.0,
    max_mutation_seconds: float | None = None,
    project: str = "",
) -> JsonObject:
    """Verify a change: the tests of the project it touches, or, with the `auto` runner and
    no `project`, of each project it touches (a web app in web/, a Go service in svc/ next to
    the root's Python package), each in its own run, in one report whose status is the worst
    of theirs; the runs' own reports are under `projects/`. `test_args` go to the root's
    project then. The reports go to `out_dir`; without one, to `default_out_dir(repo_root)`,
    outside the project. See `_verify_project` for the rest."""

    def verify(
        out: Path,
        project_runner: str,
        folder: str,
        elsewhere: Collection[tuple[str, str]] = (),
        args: Sequence[str] = test_args,
    ) -> JsonObject:
        return _verify_project(
            repo_root=repo_root,
            out_dir=out,
            base=base,
            head=head,
            patch_text=patch_text,
            python=python,
            test_args=args,
            run_base=run_base,
            base_mode=base_mode,
            timeout_seconds=timeout_seconds,
            runner=project_runner,
            network=network,
            min_changed_coverage=min_changed_coverage,
            measure_coverage=measure_coverage,
            mutate=mutate,
            max_mutants=max_mutants,
            min_mutation_score=min_mutation_score,
            max_mutation_seconds=max_mutation_seconds,
            project=folder,
            elsewhere=elsewhere,
        )

    _check_options(
        head=head,
        patch_text=patch_text,
        base_mode=base_mode,
        network=network,
        min_changed_coverage=min_changed_coverage,
        max_mutants=max_mutants,
        max_mutation_seconds=max_mutation_seconds,
        min_mutation_score=min_mutation_score,
    )
    if out_dir is None:
        out_dir = default_out_dir(repo_root)
    if runner != "auto" or project.strip("./\\") or bool(head) == bool(patch_text):
        return verify(out_dir, runner, project)
    root = repo_root.resolve()
    units = plan_projects(root, base, head, patch_text)
    root_language = _RUNNER_LANGUAGE.get(resolve_runner(root), "")
    if all((folder, language) == ("", root_language) for folder, language, _ in units):
        return verify(out_dir, runner, project)
    parts: list[JsonObject] = []
    for folder, language, project_runner in units:
        shared = sum(1 for unit in units if unit[0] == folder) > 1
        name = (folder.replace("/", "-") or "root") + (f"-{language}" if shared else "")
        where = f"projects/{name}"
        report = verify(
            out_dir / where,
            project_runner,
            folder,
            [(f, lang) for f, lang, _ in units if (f, lang) != (folder, language)],
            test_args if not folder and language == root_language else (),
        )
        parts.append(
            {
                "folder": folder,
                "language": language,
                "runner": project_runner,
                "label": f"{folder or '.'} ({project_runner})",
                "where": where,
                "report": report,
            }
        )
    merged = merge_reports(parts)
    out_dir.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(out_dir / parts[0]["where"] / "change.patch", out_dir / "change.patch")
    evidence = {
        f"{part['where']}/change-verification.json": _sha256(
            (out_dir / part["where"] / "change-verification.json").read_bytes()
        )
        for part in parts
    }
    _write_report(merged, out_dir, evidence)
    return merged


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="sdetkit verify change",
        description=(
            "Verify a change from anyone, an AI agent included: run the tests on the base and on "
            "the change in a temporary clone, check that no test was removed, emptied or skipped, "
            "and write a report and an in-toto attestation. The working tree is never modified."
        ),
    )
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--patch", help="Unified diff to apply on top of --base")
    source.add_argument("--head", help="Commit or branch holding the change")
    source.add_argument(
        "--working-tree",
        action="store_true",
        help="Verify the uncommitted change, untracked files included, against HEAD",
    )
    source.add_argument(
        "--pr",
        type=int,
        metavar="NUMBER",
        help=(
            "Verify a GitHub pull request: its head from origin's refs/pull/NUMBER/head, from "
            "where it left the default branch (a --base given instead is used as it is)"
        ),
    )
    parser.add_argument(
        "--base", default="HEAD", help="Commit the change starts from (default: HEAD)"
    )
    parser.add_argument("--repo-root", default=".")
    parser.add_argument(
        "--project",
        default="",
        metavar="FOLDER",
        help=(
            "Folder of the repository whose tests run, for a repository of several projects "
            "(web/ with its package.json, svc/ with its go.mod); default: every project the "
            "change touches"
        ),
    )
    parser.add_argument(
        "--out-dir",
        default="",
        metavar="DIR",
        help=(
            "Where the report, the patch, the JUnit files and the attestation go (default: "
            f"{OUT_DIR_NAME}/ in the project's folder in the user's cache, never the project; "
            f"see {CACHE_DIR_ENV})"
        ),
    )
    parser.add_argument("--python", help="Interpreter for the tests (default: the project's own)")
    parser.add_argument(
        "--base-run",
        choices=BASE_MODES,
        default="targeted",
        help=(
            "What runs on the base: targeted (collect it, re-run what failed or was skipped on the "
            "change; default), full (the whole suite again), none"
        ),
    )
    parser.add_argument(
        "--no-base-run",
        action="store_true",
        help="Same as --base-run none: every failure then counts against the change",
    )
    parser.add_argument(
        "--runner",
        choices=RUNNER_CHOICES,
        default="auto",
        help=(
            "Test runner: pytest, vitest, jest, node (node --test), go (go test), maven or "
            "gradle; auto (default) uses pytest in a Python project, otherwise what "
            "package.json uses, otherwise go test where there is a go.mod, otherwise Maven or "
            "Gradle"
        ),
    )
    parser.add_argument(
        "--network",
        choices=NETWORK_MODES,
        default="allow",
        help=(
            "deny: run the tests in a network namespace of their own (Linux), so the change's "
            "code reaches nothing but its own loopback; an error where that is not available"
        ),
    )
    parser.add_argument(
        "--min-changed-coverage",
        type=float,
        default=0.0,
        metavar="PERCENT",
        help=(
            "Below this share of changed code lines run by the tests the change needs review "
            "(default 0: report it only). Measured for pytest (coverage.py), go test, jest, vitest, "
            "node --test, Maven and Gradle (JaCoCo)"
        ),
    )
    parser.add_argument(
        "--no-coverage",
        action="store_true",
        help="Do not measure which changed lines the tests run",
    )
    parser.add_argument(
        "--mutate",
        action="store_true",
        help=(
            "Also alter the changed lines the tests run, one operator or constant at a time, and "
            "run the tests on each mutant: a mutant no test fails on shows a line no test checks"
        ),
    )
    parser.add_argument(
        "--max-mutants",
        type=int,
        default=DEFAULT_MAX_MUTANTS,
        metavar="N",
        help=f"At most this many mutants, spread over the changed lines (default {DEFAULT_MAX_MUTANTS})",
    )
    parser.add_argument(
        "--max-mutation-seconds",
        type=float,
        default=None,
        metavar="SECONDS",
        help=(
            "Start no further mutant once this many seconds have gone, and stop a running one "
            "when they run out; the report says how many did not run or finish. Default: no limit"
        ),
    )
    parser.add_argument(
        "--min-mutation-score",
        type=float,
        default=0.0,
        metavar="PERCENT",
        help=(
            "Below this share of mutants caught by the tests the change needs review (turns "
            "--mutate on; default 0: report the survivors only)"
        ),
    )
    parser.add_argument("--timeout-seconds", type=int, default=DEFAULT_TIMEOUT_SECONDS)
    parser.add_argument("--format", choices=["text", "json"], default="text")
    parser.add_argument(
        "--github-annotations",
        action="store_true",
        help=(
            "Print GitHub workflow commands that mark the changed lines no test checks or runs "
            "on the pull request's diff (with --format text)"
        ),
    )
    parser.add_argument(
        "--summary-out",
        help="Append a short Markdown summary here (a job summary or pull request comment)",
    )
    parser.add_argument(
        "pytest_args",
        nargs="*",
        help="Arguments for the test runner after `--`, such as a test path",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    if args.github_annotations and args.format == "json":
        parser.error("--github-annotations prints to the output, which --format json holds")
    try:
        old_out_dirs: tuple[Path, ...] = ()
        if args.out_dir:
            out_dir = Path(args.out_dir)
        else:
            # Hands off the project: with no folder chosen, the reports go to the user's cache.
            out_dir = _cache_out_dir(Path(args.repo_root))
            # What an earlier run left where they went before is not the change, and the
            # report there is not this run's.
            old_out_dirs = (LEGACY_OUT_DIR,)
            note = stale_report_note(out_dir)
            if note:
                print(note, file=sys.stderr)
        patch_text = read_patch(Path(args.patch)) if args.patch else ""
        if args.patch and not patch_text.strip():
            raise ChangeError(f"the patch file is empty: {args.patch}")
        if args.working_tree:
            if args.base != "HEAD":
                raise ChangeError("--working-tree verifies the uncommitted change against HEAD")
            # Reports in the repository are not the change: this run's folder can be there too,
            # chosen with --out-dir or a cache SDETKIT_CACHE_DIR puts there.
            patch_text = working_tree_patch(
                Path(args.repo_root), out_dir=out_dir, old_out_dirs=old_out_dirs
            )
            if not patch_text.strip():
                raise ChangeError("there is no uncommitted change to verify")
        base, head = args.base, args.head or ""
        if args.pr is not None:
            pr_base, head = pull_request_change(Path(args.repo_root), args.pr)
            base = pr_base if args.base == "HEAD" else args.base
        report = verify_change(
            repo_root=Path(args.repo_root),
            out_dir=out_dir,
            base=base,
            head=head,
            patch_text=patch_text,
            python=args.python,
            test_args=args.pytest_args,
            run_base=not args.no_base_run,
            base_mode=args.base_run,
            timeout_seconds=args.timeout_seconds,
            runner=args.runner,
            network=args.network,
            min_changed_coverage=args.min_changed_coverage,
            measure_coverage=not args.no_coverage,
            mutate=args.mutate,
            max_mutants=args.max_mutants,
            max_mutation_seconds=args.max_mutation_seconds,
            min_mutation_score=args.min_mutation_score,
            project=args.project,
        )
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        print(f"verify change error: {exc}", file=sys.stderr)
        _append(
            args.summary_out,
            f"### {_ICONS[NOT_RUN]} SDETKit verify change: {NOT_RUN}\n\n{exc}\n",
        )
        return 2
    # Whoever chose the folder knows where it is and what becomes of it (CI uploads it, the MCP
    # server deletes it). A folder verify change chose is named, without this machine's path:
    # a summary is posted where that path means nothing.
    cache_folder = "" if args.out_dir else shown(out_dir, Path(args.repo_root))
    _append(args.summary_out, render_summary(report, cache_folder=cache_folder))
    if args.github_annotations:
        for command in github_annotations(report):
            print(command)
    if args.format == "json":
        print(json.dumps(report, indent=2, sort_keys=True))
    else:
        print(f"{report['status']}: {report['reasons'][0] if report['reasons'] else ''}")
        for reason in report["reasons"][1:]:
            print(f"  - {reason}")
        print(f"next: {report['next_action']}")
        print(f"report: {(out_dir / 'change-verification.md').as_posix()}")
        print(f"attestation: {(out_dir / 'change-verification.intoto.json').as_posix()}")
    return EXIT_CODES[report["status"]]


if __name__ == "__main__":
    raise SystemExit(main())
