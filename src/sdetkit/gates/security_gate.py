from __future__ import annotations

import argparse
import ast
import difflib
import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Any

from ..lockfiles import pinned_python_packages
from . import credential_values, python_http, python_review

SEVERITY_RANK = {"info": 1, "warn": 2, "error": 3}
# Findings have three levels, so `critical` fails on the highest one, as `high` does.
# A level above `error` would mean `--fail-on critical` could never fail.
FAIL_ON_TO_SEVERITY = {
    "none": 99,
    "low": 1,
    "medium": 2,
    "high": 3,
    "critical": 3,
    "warn": 2,
    "error": 3,
}
SEVERITY_TO_FAIL_LEVEL = {"info": 1, "warn": 2, "error": 3}
DEFAULT_ALLOWLIST_PATH = Path("tools/security_allowlist.json")
DEFAULT_BASELINE_PATH = Path("tools/security.baseline.json")
INLINE_ALLOW_PREFIX = "# sdetkit: allow-security"

SKIP_DIRS = {
    ".git",
    ".nox",
    ".venv",
    "__pycache__",
    "node_modules",
    "dist",
    "build",
    "site",
    ".mypy_cache",
    ".pytest_cache",
    ".sdetkit",
}
SKIP_PATH_PREFIXES = ("docs/artifacts/",)
TEXT_EXTENSIONS = {
    ".py",
    ".md",
    ".txt",
    ".json",
    ".yaml",
    ".yml",
    ".toml",
    ".ini",
    ".cfg",
    ".env",
    ".sh",
}
SUSPICIOUS_INPUT_NAMES = {"user_input", "input_path", "filename", "filepath", "user_path"}
PRINT_ALLOWED_MODULE_SUFFIXES = (
    "/cli.py",
    "/repo.py",
    "/patch.py",
    "/doctor.py",
    "/contributor_funnel.py",
    "/demo.py",
    "/docs_navigation.py",
    "/docs_qa.py",
    "/enterprise_readiness.py",
    "/first_contribution.py",
    "/github_actions_quickstart.py",
    "/gitlab_ci_quickstart.py",
    "/onboarding.py",
    "/checks/main.py",
)
PRINT_ALLOWED_PATHS = {
    "src/sdetkit/adoption.py",
    "src/sdetkit/community_activation.py",
    "src/sdetkit/contract.py",
    "src/sdetkit/core/core_preparse_dispatch.py",
    "src/sdetkit/external_contribution.py",
    "src/sdetkit/fit.py",
    "src/sdetkit/objection_handling.py",
    "src/sdetkit/onboarding_optimization.py",
    "src/sdetkit/proof.py",
    "src/sdetkit/quality_contribution_delta.py",
    "src/sdetkit/release_communications.py",
    "src/sdetkit/sdet_package.py",
    "src/sdetkit/test_bootstrap_contract.py",
    "src/sdetkit/test_bootstrap_validate.py",
    "src/sdetkit/triage_templates.py",
    "src/sdetkit/weekly_review.py",
}


@dataclass(frozen=True)
class Finding:
    rule_id: str
    severity: str
    path: str
    line: int
    column: int
    message: str
    suggestion: str = ""
    fingerprint: str = ""
    # Listed, not counted (False): no exit code, budget or policy count reads the finding.
    counted: bool = True
    # Evidence for attack. The standalone scan still counts the original finding.
    review_reason: str = ""


@dataclass(frozen=True)
class RuleMeta:
    rule_id: str
    severity: str
    title: str
    description: str


RULES: dict[str, RuleMeta] = {
    "SEC_DANGEROUS_EVAL": RuleMeta(
        "SEC_DANGEROUS_EVAL", "error", "Dangerous code execution", "Use of eval/exec/compile."
    ),
    "SEC_SUBPROCESS_SHELL_TRUE": RuleMeta(
        "SEC_SUBPROCESS_SHELL_TRUE",
        "error",
        "subprocess shell=True",
        "Avoid shell=True in subprocess calls.",
    ),
    "SEC_OS_SYSTEM": RuleMeta(
        "SEC_OS_SYSTEM",
        "error",
        "os.system invocation",
        "Avoid os.system; use subprocess with argument lists.",
    ),
    "SEC_INSECURE_DESERIALIZATION": RuleMeta(
        "SEC_INSECURE_DESERIALIZATION",
        "error",
        "Insecure deserialization",
        "Avoid pickle/dill for untrusted input.",
    ),
    "SEC_YAML_UNSAFE_LOAD": RuleMeta(
        "SEC_YAML_UNSAFE_LOAD",
        "error",
        "Unsafe YAML load",
        "Use yaml.safe_load instead of yaml.load.",
    ),
    "SEC_WEAK_HASH": RuleMeta(
        "SEC_WEAK_HASH",
        "warn",
        "Weak hash usage",
        "Avoid md5/sha1 for security-sensitive workflows.",
    ),
    "SEC_POTENTIAL_PATH_TRAVERSAL": RuleMeta(
        "SEC_POTENTIAL_PATH_TRAVERSAL",
        "warn",
        "Potential path traversal",
        "Use safe_path-style guard for user-controlled path segments.",
    ),
    "SEC_UNCONTROLLED_PATH_EXPRESSION": RuleMeta(
        "SEC_UNCONTROLLED_PATH_EXPRESSION",
        "error",
        "Uncontrolled data used in path expression",
        "Validate user-controlled path segments with safe_path before filesystem operations.",
    ),
    "SEC_EMPTY_EXCEPT": RuleMeta(
        "SEC_EMPTY_EXCEPT",
        "warn",
        "Empty except",
        "Catch concrete exceptions and avoid silent pass in except blocks.",
    ),
    "SEC_POTENTIAL_UNSAFE_WRITE": RuleMeta(
        "SEC_POTENTIAL_UNSAFE_WRITE",
        "warn",
        "Potential unsafe write",
        "Avoid absolute writes outside workspace allowlist.",
    ),
    "SEC_SECRET_PATTERN": RuleMeta(
        "SEC_SECRET_PATTERN",
        "error",
        "Secret-like pattern",
        "Potential credential or private key material detected.",
    ),
    "SEC_SECRET_IN_HISTORY": RuleMeta(
        "SEC_SECRET_IN_HISTORY",
        "error",
        "Secret in git history",
        "A credential was committed and is still in the history every clone has.",
    ),
    "SEC_TEST_FIXTURE_KEY": RuleMeta(
        "SEC_TEST_FIXTURE_KEY",
        "info",
        "Private key in a test directory",
        "A private key under a test directory is read as a test fixture: listed, not counted.",
    ),
    "SEC_TEST_FIXTURE_CREDENTIAL": RuleMeta(
        "SEC_TEST_FIXTURE_CREDENTIAL",
        "info",
        "Made-up credential in a test or docs file",
        "A word-like value for a credential name in a test directory or a docs file is read as "
        "made up for them: listed, not counted.",
    ),
    "SEC_FILE_NOT_PARSED": RuleMeta(
        "SEC_FILE_NOT_PARSED",
        "info",
        "Python file not read by the code rules",
        "A .py file that does not parse, or is not UTF-8 text: no code rule could read it. "
        "Listed, not counted.",
    ),
    "SEC_HIGH_ENTROPY_STRING": RuleMeta(
        "SEC_HIGH_ENTROPY_STRING",
        "warn",
        "High entropy string",
        "Potential token-like hardcoded value detected.",
    ),
    "SEC_NETWORK_TIMEOUT": RuleMeta(
        "SEC_NETWORK_TIMEOUT",
        "warn",
        "Network call missing timeout",
        "Set explicit timeout for requests/urllib calls.",
    ),
    "SEC_DEBUG_PRINT": RuleMeta(
        "SEC_DEBUG_PRINT", "info", "Debug print in src", "Avoid print() in src/ modules."
    ),
    "SEC_DEP_VULN": RuleMeta(
        "SEC_DEP_VULN",
        "error",
        "Dependency vulnerability",
        "Dependency version matches local vulnerability rule.",
    ),
}

# Exact vulnerable versions (a release written with or without trailing zeros: 5.3 is 5.3.0).
# Each entry is a version the advisory names as affected, never one it names as the fix.
OFFLINE_VULN_RULES: dict[str, dict[str, str]] = {
    "filelock": {
        "3.18.0": "CVE-2025-68146: TOCTOU race condition allows symlink attacks.",
        "3.18.1": "CVE-2026-22701: TOCTOU symlink vulnerability in SoftFileLock.",
    },
    "pyyaml": {
        # CVE-2020-14343 affects PyYAML before 5.4; 5.4 is the fix.
        "5.3": "CVE-2020-14343: arbitrary code execution through FullLoader (fixed in 5.4).",
        "5.3.1": "CVE-2020-14343: arbitrary code execution through FullLoader (fixed in 5.4).",
    },
    "jinja2": {
        # CVE-2019-10906 affects Jinja2 before 2.10.1.
        "2.10": "CVE-2019-10906: sandbox escape through str.format_map (fixed in 2.10.1).",
    },
}


def _release(version: str) -> tuple[int, ...] | str:
    """`version` as its release numbers without trailing zeros (5.3.0 and 5.3 are equal);
    the text itself when it is not plain numbers."""

    parts = version.strip().split(".")
    if not all(part.isdigit() for part in parts):
        return version.strip().lower()
    numbers = [int(part) for part in parts]
    while len(numbers) > 1 and numbers[-1] == 0:
        numbers.pop()
    return tuple(numbers)


@dataclass(frozen=True)
class CredentialShape:
    """A credential with a fixed shape: `label` names it in `repo check`, `message` here."""

    label: str
    message: str
    pattern: re.Pattern[str]


# The one catalogue of fixed-shape credentials: this gate and `repo check` both read it, in
# every text file. Matching one is a key, not a guess.
CREDENTIAL_SHAPES: tuple[CredentialShape, ...] = (
    CredentialShape(
        "aws_access_key", "Potential AWS access key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")
    ),
    CredentialShape(
        "aws_secret_key",
        "Potential AWS secret key",
        re.compile(r"(?i)aws(.{0,20})?(?:secret|access).{0,5}[=:].{0,5}[A-Za-z0-9/+=]{40}"),
    ),
    CredentialShape(
        "github_pat",
        "Potential GitHub token",
        re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9_]{20,}|github_pat_[A-Za-z0-9_]{22,})"),
    ),
    CredentialShape(
        "private_key_header",
        "Potential PEM private key",
        # RSA, EC, DSA, OpenSSH, encrypted PKCS#8 and plain PKCS#8 keys.
        re.compile(r"-----BEGIN (?:RSA |EC |DSA |OPENSSH |ENCRYPTED )?PRIVATE KEY-----"),
    ),
)


def credential_label(message: str) -> str:
    """The `repo check` label of the credential this gate reports as `message`."""

    return next(shape.label for shape in CREDENTIAL_SHAPES if shape.message == message)


SECRET_PATTERNS: list[tuple[str, re.Pattern[str], str]] = [
    *(("SEC_SECRET_PATTERN", shape.pattern, shape.message) for shape in CREDENTIAL_SHAPES),
    # The guesses by name. In Python, credential_values reads whether `value` is one.
    (
        "SEC_SECRET_PATTERN",
        re.compile(r"(?i)api[_-]?key\s*[:=]\s*(?P<quote>['\"]?)(?P<value>[A-Za-z0-9_\-]{8,})"),
        "Potential hardcoded API key",
    ),
    (
        "SEC_SECRET_PATTERN",
        re.compile(
            r"(?i)(token|secret|password)\s*[:=]\s*(?P<quote>['\"]?)(?P<value>[A-Za-z0-9_\-]{8,})"
        ),
        "Potential hardcoded credential",
    ),
]


# Credentials with a fixed shape: matching one is a key, not a guess. The secrets-only scan
# (run by `gate fast`, `doctor` and `polyglot`, where a finding fails the run) reads these
# alone; the name-based patterns above (`password = ...`) match ordinary code and docs.
EXACT_SECRET_MESSAGES = frozenset(shape.message for shape in CREDENTIAL_SHAPES)

# Directories that hold a project's tests. TLS and signing tests need a private key, and
# projects commit a throwaway one for them: requests keeps four under `tests/certs/`. A private
# key in a test directory is read as a test fixture, SEC_TEST_FIXTURE_KEY at info level: listed,
# not counted. Every other credential is counted wherever it is: a token in a test is as live as
# one anywhere else.
#
# Go's `testdata/`, Jest's `__tests__/` and `__fixtures__/`, and `test_data/` or `test-data/`
# mean tests wherever they are.
TEST_DATA_DIRECTORIES = frozenset(
    {"testdata", "test_data", "test-data", "__tests__", "__fixtures__"}
)
# `tests/` (Python, Rust), `test/` (JavaScript, Java's `src/test/`) and `spec/` (Ruby) also name
# other things: the `test` environment of a deployment (deploy/test/, k8s/overlays/test/,
# inventories/test/), whose keys are live. A directory with one of these names holds tests when
# it holds code, a file with one of CODE_SUFFIXES at any depth; an environment's holds
# configuration and keys.
TEST_CODE_DIRECTORIES = frozenset({"test", "tests", "spec", "specs"})
TEST_DIRECTORIES = TEST_DATA_DIRECTORIES | TEST_CODE_DIRECTORIES
CODE_SUFFIXES = frozenset(
    {
        ".py", ".js", ".mjs", ".cjs", ".jsx", ".ts", ".mts", ".cts", ".tsx", ".go", ".rs",
        ".java", ".kt", ".kts", ".scala", ".groovy", ".rb", ".cs", ".fs", ".php", ".swift",
        ".c", ".cc", ".cpp", ".h", ".hpp", ".m", ".ex", ".exs", ".erl", ".clj", ".dart", ".lua",
        ".jl", ".r", ".pl",
    }
)  # fmt: skip
_NOT_CODE_DIRECTORIES = frozenset(
    {".git", "node_modules", "target", ".venv", "venv", "__pycache__", "dist", "build", ".tox"}
)
_CODE_WALK_LIMIT = 20_000
_PRIVATE_KEY = next(shape for shape in CREDENTIAL_SHAPES if shape.label == "private_key_header")
# Rules a scan lists and nothing counts: no exit code, budget or policy count reads them.
NOT_COUNTED_RULES = frozenset(
    {"SEC_TEST_FIXTURE_KEY", "SEC_TEST_FIXTURE_CREDENTIAL", "SEC_FILE_NOT_PARSED"}
)
TEST_FIXTURE_KEY_MESSAGE = "Private key in a test directory, read as a test fixture"
TEST_FIXTURE_KEY_FIX = (
    "Nothing, if the tests made it for themselves. If it signs or serves anything outside the "
    "tests, remove it from the repository and replace it."
)
# A guess by name (`password = "..."`) whose value is word-like, in a test directory or a docs
# file: tests and docs make credentials up (`password123`, a placeholder token). A random-looking
# value stays a counted error everywhere: a machine made it, and it may be live.
MADE_UP_VALUE_MESSAGE = (
    "Made-up credential in a test or docs file: the value is word-like, not random"
)
MADE_UP_VALUE_FIX = (
    "Nothing, if the value was made up for the tests or docs; if it is real, remove it, "
    "rotate it, and load it from the environment."
)
# A random-looking value in a test or docs file stays counted: sdetkit cannot tell a key the
# tests made up from a live one pasted in. The fix says how to keep one the tests made up.
RANDOM_IN_TESTS_FIX = (
    "A random-looking value bound to a credential name, in a test or docs file: a machine made "
    "it, so it may be live. If it is real, remove it, rotate it, and load it from the "
    "environment. If it was made up, replace it with a word-like dummy (such as "
    "test-secret-key), or accept it with `# sdetkit: allow-security SEC_SECRET_PATTERN` on its "
    "line or an entry in tools/security_allowlist.json."
)
CREDENTIAL_BINDING_MESSAGE = "Potential hardcoded credential: a random-looking value bound to"
_GUESS_MESSAGES = frozenset({"Potential hardcoded API key", "Potential hardcoded credential"})


def _holds_code(directory: Path) -> bool:
    """Whether a directory holds a file with one of CODE_SUFFIXES, at any depth."""

    seen = 0
    for _here, folders, files in os.walk(directory):
        folders[:] = [name for name in folders if name not in _NOT_CODE_DIRECTORIES]
        for name in files:
            if os.path.splitext(name)[1].lower() in CODE_SUFFIXES:
                return True
            seen += 1
            if seen > _CODE_WALK_LIMIT:
                return False
    return False


class TestDirectories:
    """Which paths of one repository sit under a directory that holds tests, each directory read
    once: one of TEST_DATA_DIRECTORIES above the file, or one of TEST_CODE_DIRECTORIES that holds
    code. Names match whatever their case; the file's own name does not count (`tests.pem` at
    the root is not in a test directory). Without the repository's root, the directories cannot
    be read, and only TEST_DATA_DIRECTORIES count."""

    __test__ = False  # a reader of test directories, not a pytest test class

    def __init__(self, root: Path | None) -> None:
        self.root = root
        self._holds: dict[str, bool] = {}

    def __call__(self, rel_path: str) -> bool:
        parts = rel_path.split("/")[:-1]
        for depth, part in enumerate(parts, start=1):
            name = part.lower()
            if name in TEST_DATA_DIRECTORIES:
                return True
            if name in TEST_CODE_DIRECTORIES and self.root is not None:
                directory = "/".join(parts[:depth])
                if directory not in self._holds:
                    self._holds[directory] = _holds_code(self.root / directory)
                if self._holds[directory]:
                    return True
        return False


def in_test_directory(rel_path: str, root: Path | None = None) -> bool:
    """Whether a repository path (`/`-separated) sits under a directory that holds tests (see
    TestDirectories)."""

    return TestDirectories(root)(rel_path)


def _is_fixture_key(rel_path: str, message: str, tests: Callable[[str], bool]) -> bool:
    return message == _PRIVATE_KEY.message and tests(rel_path)


def fixture_keys(
    rel_path: str, text: str, tests: Callable[[str], bool] | None = None
) -> list[Finding]:
    """The private keys in one file under a test directory, as SEC_TEST_FIXTURE_KEY findings at
    info level. The credential scans (`exact_secrets`, the history scan) leave these keys out."""

    if not (tests or TestDirectories(None))(rel_path):
        return []
    return [
        Finding(
            rule_id="SEC_TEST_FIXTURE_KEY",
            severity=RULES["SEC_TEST_FIXTURE_KEY"].severity,
            path=rel_path,
            line=i,
            column=0,
            message=TEST_FIXTURE_KEY_MESSAGE,
            suggestion=TEST_FIXTURE_KEY_FIX,
            counted=False,
        )
        for i, line in enumerate(text.splitlines(), start=1)
        if _PRIVATE_KEY.pattern.search(line)
    ]


def fixture_keys_note(paths: Sequence[str]) -> str:
    """One line for the test fixture keys a scan left out of its count: the files that hold
    them, three named and the rest counted."""

    files = sorted(set(paths))
    named = ", ".join(files[:3]) + (f" and {len(files) - 3} more" if len(files) > 3 else "")
    return f"not counted, as test fixtures: the private keys in {named}"


def exact_secrets(rel_path: str, text: str, root: Path | None = None) -> list[Finding]:
    """The credentials with a fixed shape (AWS keys, GitHub tokens, private keys) in one file's
    text, as `security scan --secrets-only` reads them, less the private keys in a test
    directory of the repository at `root` (see TestDirectories)."""

    return _exact_secrets(rel_path, text, TestDirectories(root))


def _exact_secrets(
    rel_path: str, text: str, tests: Callable[[str], bool] | None = None
) -> list[Finding]:
    tests = tests or TestDirectories(None)
    findings: list[Finding] = []
    for i, line in enumerate(text.splitlines(), start=1):
        for rule_id, pattern, msg in SECRET_PATTERNS:
            if msg not in EXACT_SECRET_MESSAGES or not pattern.search(line):
                continue
            if _is_test_fixture_secret(rel_path, line) or _is_fixture_key(rel_path, msg, tests):
                continue
            findings.append(
                Finding(
                    rule_id=rule_id,
                    severity=RULES[rule_id].severity,
                    path=rel_path,
                    line=i,
                    column=0,
                    message=msg,
                )
            )
    return findings


class SecurityScanError(ValueError):
    pass


class _RuleVisitor(ast.NodeVisitor):
    def __init__(self, rel_path: str, lines: list[str]) -> None:
        self.rel_path = rel_path
        self.lines = lines
        self.findings: list[Finding] = []
        # Per scope, the names assigned from outside values (_outside_names).
        self._outside: list[set[str]] = [set()]

    def visit_Module(self, node: ast.Module) -> Any:
        self._outside = [_outside_names(node)]
        self.generic_visit(node)

    def _visit_scope(self, node: ast.AST) -> Any:
        self._outside.append(_outside_names(node))
        self.generic_visit(node)
        self._outside.pop()

    visit_FunctionDef = _visit_scope
    visit_AsyncFunctionDef = _visit_scope
    visit_Lambda = _visit_scope

    def _add(self, rule_id: str, node: ast.AST, message: str, suggestion: str = "") -> None:
        self.findings.append(
            Finding(
                rule_id=rule_id,
                severity=RULES[rule_id].severity,
                path=self.rel_path,
                line=getattr(node, "lineno", 1),
                column=getattr(node, "col_offset", 0),
                message=message,
                suggestion=suggestion,
            )
        )

    def _allow_print_for_module(self) -> bool:
        rel = self.rel_path.replace("\\", "/")
        if rel.startswith("src/sdetkit/cli/"):
            return True
        if rel.startswith("src/sdetkit/readiness/") or rel.startswith("src/sdetkit/evidence/"):
            return True
        basename = rel.rsplit("/", 1)[-1].removesuffix(".py")
        if basename.startswith("_"):
            return True
        if re.search(r"_\d+$", basename):
            return True
        if rel in PRINT_ALLOWED_PATHS:
            return True
        return rel.startswith("src/sdetkit/") and rel.endswith(PRINT_ALLOWED_MODULE_SUFFIXES)

    def visit_Call(self, node: ast.Call) -> Any:
        name = _call_name(node)
        if name in {"eval", "exec"}:
            self._add(
                "SEC_DANGEROUS_EVAL", node, f"Avoid {name}(); dynamic execution is dangerous."
            )
        if name == "os.system":
            self._add(
                "SEC_OS_SYSTEM", node, "os.system detected; use subprocess with argument list."
            )
        if name and name.startswith("subprocess.") and _kw_bool(node, "shell", True):
            self._add(
                "SEC_SUBPROCESS_SHELL_TRUE",
                node,
                "subprocess call uses shell=True.",
                suggestion="Set shell=False and pass command as a list.",
            )
        if (name in {"pickle.load", "pickle.loads"} or name.startswith("dill")) and not (
            _is_round_trip(node)
        ):
            self._add(
                "SEC_INSECURE_DESERIALIZATION",
                node,
                f"Insecure deserialization via {name}.",
            )
        if name == "yaml.load" and not _is_safe_yaml_loader(node):
            self._add(
                "SEC_YAML_UNSAFE_LOAD",
                node,
                "yaml.load used without SafeLoader/safe_load.",
                suggestion="Replace with yaml.safe_load(...).",
            )
        if name in {"hashlib.md5", "hashlib.sha1", "md5", "sha1"}:
            self._add("SEC_WEAK_HASH", node, f"Weak hash usage: {name}.")
        if (
            name
            and name.startswith("requests.")
            and name.split(".")[-1]
            in {
                "get",
                "post",
                "put",
                "patch",
                "delete",
                "head",
                "request",
            }
        ):
            if not _has_kw(node, "timeout"):
                self._add(
                    "SEC_NETWORK_TIMEOUT",
                    node,
                    f"{name} without timeout.",
                    suggestion="Add timeout=<seconds> argument.",
                )
        if name in {"urllib.request.urlopen", "urlopen"} and not _has_kw(node, "timeout"):
            self._add(
                "SEC_NETWORK_TIMEOUT",
                node,
                "urllib.request.urlopen without timeout.",
                suggestion="Add timeout=<seconds> argument.",
            )
        if name in {
            "os.path.join",
            "pathlib.Path",
            "Path",
            "pathlib.Path.joinpath",
            "Path.joinpath",
        }:
            if _looks_untrusted_path_args(node):
                self._add(
                    "SEC_POTENTIAL_PATH_TRAVERSAL",
                    node,
                    "Path join with potentially user-controlled segment.",
                    suggestion="Validate with safe_path before filesystem access.",
                )
        if _is_uncontrolled_path_read(node, self._outside[-1]):
            self._add(
                "SEC_UNCONTROLLED_PATH_EXPRESSION",
                node,
                "Filesystem read uses path derived from potentially uncontrolled input.",
                suggestion="Resolve through safe_path(root, user_path) before reading.",
            )
        if name == "open" and _is_write_mode_open(node):
            if _is_absolute_literal(node):
                self._add(
                    "SEC_POTENTIAL_UNSAFE_WRITE",
                    node,
                    "Write to absolute path detected.",
                    suggestion="Restrict writes to workspace or explicit allowlist.",
                )
        if (
            self.rel_path.startswith("src/")
            and name == "print"
            and not self._allow_print_for_module()
        ):
            self._add("SEC_DEBUG_PRINT", node, "print(...) found in src/.")
        self.generic_visit(node)

    def visit_Try(self, node: ast.Try) -> Any:
        for handler in node.handlers:
            if not isinstance(handler, ast.ExceptHandler):
                continue
            if handler.type is None or (
                isinstance(handler.type, ast.Name) and handler.type.id == "Exception"
            ):
                if len(handler.body) == 1 and isinstance(handler.body[0], ast.Pass):
                    self._add(
                        "SEC_EMPTY_EXCEPT",
                        handler,
                        "except block silently swallows errors via pass.",
                        suggestion="Catch precise exceptions and log or handle failure explicitly.",
                    )
        self.generic_visit(node)


def _call_name(node: ast.Call) -> str:
    fn = node.func
    if isinstance(fn, ast.Name):
        return fn.id
    if isinstance(fn, ast.Attribute):
        parts = [fn.attr]
        value = fn.value
        while isinstance(value, ast.Attribute):
            parts.append(value.attr)
            value = value.value
        if isinstance(value, ast.Name):
            parts.append(value.id)
        return ".".join(reversed(parts))
    return ""


def _kw_bool(node: ast.Call, key: str, expected: bool) -> bool:
    for kw in node.keywords:
        if (
            kw.arg == key
            and isinstance(kw.value, ast.Constant)
            and isinstance(kw.value.value, bool)
        ):
            return kw.value.value is expected
    return False


def _has_kw(node: ast.Call, key: str) -> bool:
    return any(kw.arg == key for kw in node.keywords)


def _looks_untrusted_path_args(node: ast.Call) -> bool:
    for arg in node.args:
        if isinstance(arg, ast.Name) and arg.id.lower() in SUSPICIOUS_INPUT_NAMES:
            return True
        if isinstance(arg, ast.Constant) and isinstance(arg.value, str) and ".." in arg.value:
            return True
    return False


def _is_write_mode_open(node: ast.Call) -> bool:
    if (
        len(node.args) >= 2
        and isinstance(node.args[1], ast.Constant)
        and isinstance(node.args[1].value, str)
    ):
        mode = node.args[1].value
        return any(ch in mode for ch in ("w", "a", "x"))
    for kw in node.keywords:
        if (
            kw.arg == "mode"
            and isinstance(kw.value, ast.Constant)
            and isinstance(kw.value.value, str)
        ):
            return any(ch in kw.value.value for ch in ("w", "a", "x"))
    return False


def _is_absolute_literal(node: ast.Call) -> bool:
    if not node.args:
        return False
    first = node.args[0]
    if isinstance(first, ast.Constant) and isinstance(first.value, str):
        return first.value.startswith("/")
    return False


def _is_safe_yaml_loader(node: ast.Call) -> bool:
    for kw in node.keywords:
        if kw.arg != "Loader":
            continue
        if isinstance(kw.value, ast.Attribute) and kw.value.attr in {"SafeLoader", "CSafeLoader"}:
            return True
        if isinstance(kw.value, ast.Name) and kw.value.id in {"SafeLoader", "CSafeLoader"}:
            return True
    return False


def _dotted(expr: ast.AST) -> str:
    """`sys.argv`, `request.args.get`: the dotted name an expression spells, or ""."""

    parts: list[str] = []
    while isinstance(expr, ast.Attribute):
        parts.append(expr.attr)
        expr = expr.value
    if isinstance(expr, ast.Name):
        parts.append(expr.id)
        return ".".join(reversed(parts))
    return ""


def _from_request(name: str) -> bool:
    return name == "request" or name.startswith(("request.", "flask.request."))


def _is_outside_value(expr: ast.AST) -> bool:
    """A value a web request supplies: someone other than the person running the program.

    A command line, `input()` and the environment belong to that person, and a variable's
    name (`filename`) says nothing about where its value came from.
    """

    if isinstance(expr, ast.Call):
        return _from_request(_call_name(expr))
    if isinstance(expr, ast.Subscript):
        return _from_request(_dotted(expr.value))
    return _from_request(_dotted(expr))


_SCOPES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)


def _outside_names(scope: ast.AST) -> set[str]:
    """Names this scope assigns from an outside value, not counting nested scopes."""

    names: set[str] = set()
    pending = list(ast.iter_child_nodes(scope))
    while pending:
        node = pending.pop()
        if isinstance(node, _SCOPES):
            continue
        if isinstance(node, (ast.Assign, ast.AnnAssign)) and node.value is not None:
            if _is_outside_value(node.value):
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                names.update(t.id for t in targets if isinstance(t, ast.Name))
        pending.extend(ast.iter_child_nodes(node))
    return names


def _is_uncontrolled_path_read(node: ast.Call, outside: set[str]) -> bool:
    """`open()` or `Path()` on a value a web request supplies, directly or through a name
    this scope assigned from one.

    A path a function's caller passes in is not one: a library opening the file it is
    given does what it is for.
    """

    if _call_name(node) not in {"Path", "pathlib.Path", "open"} or not node.args:
        return False
    arg = node.args[0]
    while isinstance(arg, ast.Call) and _call_name(arg) in {
        "str",
        "Path",
        "pathlib.Path",
        "os.fspath",
    }:
        if not arg.args:
            return False
        arg = arg.args[0]
    if isinstance(arg, ast.Name) and arg.id in outside:
        return True
    return _is_outside_value(arg)


def _is_round_trip(node: ast.Call) -> bool:
    """`pickle.loads(pickle.dumps(x))`: the program's own object, never outside data."""

    return (
        bool(node.args)
        and isinstance(node.args[0], ast.Call)
        and (_call_name(node.args[0]) in {"pickle.dumps", "dumps"})
    )


def _should_scan_file(path: Path) -> bool:
    if path.suffix.lower() in TEXT_EXTENSIONS:
        return True
    return path.name in {".env", ".env.local", ".env.production"}


def _iter_files(root: Path) -> list[Path]:
    # Imported here: the detectors' package is heavy, and only the walk needs this rule.
    from ..adoption_surface.core import is_other_checkout, submodule_paths

    resolved_root = root.resolve(strict=True)
    submodules = submodule_paths(root)
    other_checkout: dict[str, bool] = {}

    def in_other_checkout(parts: tuple[str, ...]) -> bool:
        """Whether a folder above the file is another checkout (a git worktree or a nested
        clone), whose files are that checkout's, not this repository's."""
        for depth in range(1, len(parts)):
            folder = "/".join(parts[:depth])
            if folder not in other_checkout:
                other_checkout[folder] = is_other_checkout(str(root / folder), folder, submodules)
            if other_checkout[folder]:
                return True
        return False

    files: list[Path] = []
    for p in root.rglob("*"):
        if not p.is_file():
            continue
        try:
            resolved = p.resolve(strict=False)
        except OSError:
            continue
        if resolved != resolved_root and resolved_root not in resolved.parents:
            continue
        # Only directories inside the repo count: a checkout under /srv/build/ is still scanned.
        parts = p.relative_to(root).parts
        if any(part in SKIP_DIRS for part in parts) or in_other_checkout(parts):
            continue
        rel = p.relative_to(root).as_posix()
        if any(rel.startswith(prefix) for prefix in SKIP_PATH_PREFIXES):
            continue
        try:
            if p.stat().st_size > 1_000_000:
                continue
        except OSError:
            continue
        files.append(p)
    files.sort(key=lambda x: x.as_posix())
    return files


def _normalized_message(message: str) -> str:
    return re.sub(r"\s+", " ", message.strip()).lower()


def _fingerprint(
    rule_id: str, path: str, line: int, message: str, *, root: Path | None = None
) -> str:
    # `path` is repo-relative: read it from the scanned root, not the current directory.
    source = root / path if root is not None else Path(path)
    try:
        lines = source.read_text(encoding="utf-8", errors="replace").splitlines()
    except Exception:
        lines = []

    line_text = ""
    if 1 <= line <= len(lines):
        line_text = lines[line - 1].strip()

    scope = ""
    if lines and 1 <= line <= len(lines):
        for k in range(line - 2, -1, -1):
            s = lines[k].lstrip()
            if s.startswith("def ") or s.startswith("class "):
                scope = s.split("(", 1)[0].split(":", 1)[0].strip()
                break

    raw = f"{rule_id}\n{path}\n{scope}\n{line_text}\n{message}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


def _load_repo_allowlist(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise SecurityScanError(f"invalid allowlist JSON: {exc}") from exc
    if not isinstance(payload, dict) or not isinstance(payload.get("entries", []), list):
        raise SecurityScanError("allowlist file must be object with 'entries' list")
    entries = [item for item in payload["entries"] if isinstance(item, dict)]
    entries.sort(
        key=lambda x: (
            str(x.get("rule_id", "")),
            str(x.get("path", "")),
            int(x.get("line", 0) or 0),
        )
    )
    return entries


def _inline_allowed(lines: list[str], finding: Finding) -> bool:
    line_no = finding.line
    for idx in (line_no - 1, line_no - 2):
        if idx < 0 or idx >= len(lines):
            continue
        txt = lines[idx]
        if INLINE_ALLOW_PREFIX in txt:
            allow_rule = txt.split(INLINE_ALLOW_PREFIX, 1)[1].strip()
            if allow_rule == finding.rule_id:
                return True
    return False


def _repo_allowed(entries: list[dict[str, Any]], finding: Finding) -> bool:
    for item in entries:
        if str(item.get("rule_id", "")) != finding.rule_id:
            continue
        if str(item.get("path", "")) != finding.path:
            continue
        line = item.get("line")
        if isinstance(line, int) and line != finding.line:
            continue
        fp = item.get("fingerprint")
        if isinstance(fp, str) and fp and fp != finding.fingerprint:
            continue
        return True
    return False


def _looks_like_slug(token: str) -> bool:
    if len(token) < 20:
        return False
    if token.lower() != token:
        return False
    if "-" not in token:
        return False
    if re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+){2,}", token) is None:
        return False
    return True


def _looks_like_snake_identifier(token: str) -> bool:
    if len(token) < 20:
        return False
    # A name in one case: `snake_case`, or an `UPPER_SNAKE` constant name. Mixed case reads as a token.
    if token.upper() == token:
        token = token.lower()
    if token.lower() != token:
        return False
    if "_" not in token:
        return False
    parts = token.split("_")
    if len(parts) < 3:
        return False
    return all(
        len(part) >= 3 and re.fullmatch(r"[a-z][a-z0-9]*", part) is not None for part in parts
    )


def _looks_like_uuid(token: str) -> bool:
    t = token
    if t.startswith("urn:uuid:"):
        t = t[len("urn:uuid:") :]
    return (
        re.fullmatch(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", t) is not None
    )


def _looks_like_hex_digest(token: str) -> bool:
    n = len(token)
    if n not in {24, 32, 40, 48, 56, 64}:
        return False
    return re.fullmatch(r"[0-9a-f]+", token) is not None


# The base64 length of each digest a Subresource Integrity value names, padding included.
_SRI_LENGTHS = {"sha1": 28, "sha256": 44, "sha384": 64, "sha512": 88}


def _looks_like_sri_digest(token: str) -> bool:
    """An `integrity` value such as ``sha512-<base64>``: npm, yarn and pnpm lockfiles hold one
    per package, and HTML pins scripts with them. A digest of a published file, not a secret."""

    algorithm, _, digest = token.partition("-")
    length = _SRI_LENGTHS.get(algorithm)
    return (
        length is not None
        and len(digest) == length
        and re.fullmatch(r"[A-Za-z0-9+/]+={0,2}", digest) is not None
    )


def _looks_like_boolean_assignment(token: str) -> bool:
    return re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=(?:true|false)", token, re.IGNORECASE) is not None


def _looks_like_word_assignment(token: str) -> bool:
    """``name=WORD`` text such as ``latest_decision=NOT_RUN``; real tokens carry digits."""

    return re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=[A-Za-z_]+", token) is not None


def _looks_like_path(token: str) -> bool:
    if "/" not in token:
        return False
    if token.startswith(("docs/", "src/", "tools/", ".sdetkit/")):
        return True
    if "docs/artifacts/" in token:
        return True
    if re.fullmatch(r"[A-Za-z0-9._/-]+", token) is None:
        return False
    parts = [p for p in token.split("/") if p]
    if not parts:
        return False
    return all(re.fullmatch(r"[A-Za-z0-9._-]+", part) is not None for part in parts)


HISTORY_FIX = (
    "Rotate this credential now: every clone of the repository has it. Then remove it from "
    "history (for example with git filter-repo) or, once it is rotated, allowlist the finding."
)
# A line can hold a fixed-shape credential only if it holds one of these; the rest of the
# history is skipped without a regex.
_HISTORY_PREFILTER = re.compile(r"AKIA|gh[pousr]_|github_pat_|PRIVATE KEY|(?i:aws)")
_HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")

# What the history scan read (`HistoryRead.status`).
HISTORY_READ = "read"
HISTORY_NOT_READ = "not_read"
HISTORY_NO_REPOSITORY = "no_repository"
UNSHALLOW = "git fetch --unshallow"
_INSTALL_GIT = "Install git, or put it on PATH: https://git-scm.com/downloads"
_FIX_GIT = "Fix what git reports, then run the scan again."
# git names the command that fixes some failures on a line of its own, such as
# `git config --global --add safe.directory <path>` for a repository another user owns.
_GIT_ADVICE = re.compile(r"git [a-z]")
_SAFE_DIRECTORY = "git config --global --add safe.directory "


@dataclass(frozen=True)
class HistoryRead:
    """What the history scan read of the git history, and, when not all of it, why not.

    ``status`` is `read` (every commit), `not_read` (none, or only the commits a shallow clone
    holds) or `no_repository` (no git repository holds the root: there is no history to read).
    """

    status: str
    commits: int = 0
    """The commits read."""
    reason: str | None = None
    evidence: str | None = None
    command: str | None = None
    """The git command whose answer, or failure, is the evidence."""
    setup_command: str | None = None
    """What makes the whole history readable."""


def _as_typed(command: Sequence[str]) -> str:
    """A git command as a person types it: `git`, not the path where it was found."""

    return " ".join(["git", *command[1:]])


def _commits(count: int) -> str:
    return f"{count} commit" if count == 1 else f"{count} commits"


def _git_failed(
    command: Sequence[str], rc: int | None, stderr: str, commits: int = 0
) -> HistoryRead:
    """The history was not read because a git command failed: git's own words, from its first
    `fatal:` or `error:` line, and the command git names to fix it, or the generic fix."""

    lines = [line.strip() for line in stderr.splitlines() if line.strip()]
    first = next((i for i, line in enumerate(lines) if line.startswith(("fatal:", "error:"))), 0)
    said = lines[first:] or [f"git exited {rc} without a message"]
    advice = next((line for line in lines if _GIT_ADVICE.match(line)), _FIX_GIT)
    folder = advice.removeprefix(_SAFE_DIRECTORY)
    quoted = folder.startswith(("'", '"'))
    if folder != advice and not quoted and any(char.isspace() for char in folder):
        # git quotes a folder with a space itself; a git older than that prints it as it is.
        advice = f'{_SAFE_DIRECTORY}"{folder}"'
    exited = "could not run" if rc is None else f"exited {rc}"
    return HistoryRead(
        HISTORY_NOT_READ,
        commits=commits,
        reason=f"history not read: {said[0]}",
        evidence=f"{_as_typed(command)} {exited}: {' '.join(said)}"[:1000],
        command=_as_typed(command),
        setup_command=advice,
    )


def _is_shallow(git: str, root: Path) -> bool | HistoryRead:
    """Whether the clone at ``root`` is shallow, or why git could not say."""

    question = [git, "rev-parse", "--is-shallow-repository"]
    try:
        answer = subprocess.run(question, cwd=root, capture_output=True, encoding="utf-8",
                                errors="replace", timeout=120, check=False)  # fmt: skip
    except (OSError, subprocess.TimeoutExpired) as exc:
        return _git_failed(question, None, str(exc))
    if answer.returncode != 0:
        return _git_failed(question, answer.returncode, answer.stderr)
    said = answer.stdout.strip()
    if said not in ("true", "false"):
        return HistoryRead(
            HISTORY_NOT_READ,
            reason="history not read: git could not say whether this is a shallow clone",
            evidence=f"{_as_typed(question)} printed {said!r}, not true or false: git 2.15 "
            "and later answer it",
            command=_as_typed(question),
            setup_command=_INSTALL_GIT,
        )
    return said == "true"


def scan_git_history(
    root: Path, *, allowlist_path: Path | None = None
) -> tuple[list[Finding], HistoryRead]:
    """Fixed-shape credentials that a commit added and the working tree no longer holds, and
    what the scan read of the history.

    Deleting a committed key does not remove it: every clone keeps the commit. Each credential
    is reported once, at the commit that added it, by path and line in that commit; the secret
    itself is never printed. A credential still in the file is left to the file scan.

    The history reads `read` only when git read every commit. A shallow clone (actions/checkout
    fetches one commit by default) has its commits read, and reads `not_read`, with
    `git fetch --unshallow` to read the rest. So does a repository with no git to read it, and
    every git failure (a repository git refuses to read, a partial clone that cannot fetch what
    it lacks), with git's message: an unread history is never "no secrets in history". A root
    inside a repository (a folder of a monorepo) has the history of its own files read, with
    paths from the root. Only a root that no repository holds has no history to read
    (`no_repository`).
    """

    resolved = root.resolve()
    holder = next((folder for folder in (resolved, *resolved.parents)
                   if (folder / ".git").exists()), None)  # fmt: skip
    if holder is None:
        return [], HistoryRead(
            HISTORY_NO_REPOSITORY,
            reason="not in a git repository: there is no history to read",
        )
    git = shutil.which("git")
    if git is None:
        return [], HistoryRead(
            HISTORY_NOT_READ,
            reason="history not read: git was not found on PATH",
            evidence=f"{holder} is a git repository (it has a .git), and no git is on PATH",
            command="git",
            setup_command=_INSTALL_GIT,
        )
    shallow = _is_shallow(git, root)
    if isinstance(shallow, HistoryRead):
        return [], shallow
    tests = TestDirectories(root)
    # The diff's shape is fixed here, whatever the person's git settings: `diff.noprefix` or
    # their own prefixes would hide every path, and `log.showRoot=false` the first commit's diff
    # (and a shallow clone's oldest), so the scan would read "read" and see nothing. --relative
    # keeps a folder inside a repository to its own files, with paths from the folder.
    command = [git, "-c", "core.quotepath=off", "log", "--all", "--no-color", "--no-ext-diff",
               "--no-renames", "--unified=0", "-p", "--root", "--relative", "--src-prefix=a/",
               "--dst-prefix=b/", "--format=commit:%H"]  # fmt: skip
    found: dict[tuple[str, str, str], tuple[str, int]] = {}
    commit, path, line_no, commits = "", "", 0, 0
    # git's messages go to a file: a pipe nobody reads while the history streams could fill up
    # and stop git.
    with tempfile.TemporaryFile() as messages:
        try:
            with subprocess.Popen(command, cwd=root, stdout=subprocess.PIPE,
                                  stderr=messages) as proc:  # fmt: skip
                assert proc.stdout is not None
                for raw in proc.stdout:
                    text = raw.decode("utf-8", errors="replace").rstrip("\r\n")
                    if text.startswith("commit:"):
                        commit, path = text[7:], ""
                        commits += 1
                    elif text.startswith("+++ "):
                        path = text[6:] if text.startswith("+++ b/") else ""
                    elif text.startswith("@@"):
                        match = _HUNK.match(text)
                        line_no = int(match.group(1)) if match else 0
                    elif text.startswith("+") and path:
                        added = text[1:]
                        if _HISTORY_PREFILTER.search(added):
                            for finding in _exact_secrets(path, added, tests):
                                # Newest first: the last commit seen is the one that added it.
                                found[(path, added.strip(), finding.message)] = (commit, line_no)
                        line_no += 1
        except OSError as exc:
            return [], _git_failed(command, None, str(exc))
        messages.seek(0)
        stderr = messages.read().decode("utf-8", errors="replace")
    if proc.returncode != 0:
        # What git printed before it failed is still history: its keys are reported below.
        history = _git_failed(command, proc.returncode, stderr, commits)
    elif shallow:
        question = _as_typed([git, "rev-parse", "--is-shallow-repository"])
        history = HistoryRead(
            HISTORY_NOT_READ,
            commits=commits,
            reason="history not read: shallow clone",
            evidence=f"{question} printed true: the scan read the {_commits(commits)} this "
            "clone holds, not the commits before them",
            command=question,
            setup_command=UNSHALLOW,
        )
    else:
        history = HistoryRead(HISTORY_READ, commits=commits)
    allow_entries = _load_repo_allowlist(allowlist_path or DEFAULT_ALLOWLIST_PATH)
    findings: list[Finding] = []
    for (rel, added, message), (sha, line) in sorted(found.items()):
        current = root / rel
        try:
            still_there = added in {x.strip() for x in current.read_text(
                encoding="utf-8", errors="replace").splitlines()}  # fmt: skip
        except OSError:
            still_there = False
        if still_there:
            continue  # the file scan reports it where it is now
        digest = hashlib.sha256(added.encode("utf-8")).hexdigest()
        finding = Finding(
            rule_id="SEC_SECRET_IN_HISTORY",
            severity=RULES["SEC_SECRET_IN_HISTORY"].severity,
            path=rel,
            line=line,
            column=0,
            message=f"{message} in git history: added in commit {sha[:12]}, deleted since",
            suggestion=HISTORY_FIX,
            fingerprint=hashlib.sha256(
                f"SEC_SECRET_IN_HISTORY\n{rel}\n{sha}\n{digest}".encode()
            ).hexdigest()[:24],
        )
        if not _repo_allowed(allow_entries, finding):
            findings.append(finding)
    return findings, history


# --- JavaScript and TypeScript code -------------------------------------------------------
# The Python rules, under the same ids, read in the masked source (comments and strings blanked,
# offsets kept), so a word in a comment or a string is not code.
_JS_EVAL = re.compile(r"(?<![\w$.])eval\s*\(|(?<![\w$.])new\s+Function\s*\(")
_JS_CHILD_PROCESS = r"""['"](?:node:)?child_process['"]"""
# `const { exec, execSync: run } = require('child_process')` / `import { exec } from '...'`.
_JS_NAMED = re.compile(
    r"(?:const|let|var|import)\s*\{(?P<names>[^}]*)\}\s*(?:=\s*require\s*\(\s*|from\s*)"
    + _JS_CHILD_PROCESS
)
# `const cp = require('child_process')` / `import cp from` / `import * as cp from '...'`.
_JS_MODULE = re.compile(
    r"(?:(?:const|let|var)\s+(?P<a>[\w$]+)\s*=\s*require\s*\(\s*"
    r"|import\s+(?:\*\s+as\s+)?(?P<b>[\w$]+)\s+from\s*)" + _JS_CHILD_PROCESS
)
_JS_ALWAYS_SHELL = ("exec", "execSync")
_JS_SHELL_OPTION = ("spawn", "spawnSync", "execFile", "execFileSync")
_JS_SHELL_TRUE = re.compile(r"\bshell\s*:\s*(?!false\b)(?:true|['\"`])")
JS_CODE_SUFFIXES = (".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".mts", ".cts")


def _js_bindings(source: str) -> tuple[dict[str, str], set[str]]:
    """The names bound to child_process functions ({local: function}) and module variables."""

    functions: dict[str, str] = {}
    for match in _JS_NAMED.finditer(source):
        for part in match.group("names").split(","):
            name, _, alias = part.partition(":") if ":" in part else part.partition(" as ")
            name, alias = name.strip(), (alias.strip() or name.strip())
            if name in _JS_ALWAYS_SHELL + _JS_SHELL_OPTION and alias:
                functions[alias] = name
    modules = {m.group("a") or m.group("b") for m in _JS_MODULE.finditer(source)}
    return functions, {m for m in modules if m}


def _js_call_arguments(masked: str, open_paren: int) -> str:
    depth = 0
    for index in range(open_paren, len(masked)):
        if masked[index] in "([{":
            depth += 1
        elif masked[index] in ")]}":
            depth -= 1
            if depth == 0:
                return masked[open_paren : index + 1]
    return masked[open_paren:]


def _scan_js_code(rel_path: str, source: str) -> list[Finding]:
    from ..js_tests import mask

    masked = mask(source)

    def finding(rule_id: str, offset: int, message: str) -> Finding:
        return Finding(
            rule_id=rule_id,
            severity=RULES[rule_id].severity,
            path=rel_path,
            line=masked.count("\n", 0, offset) + 1,
            column=offset - (masked.rfind("\n", 0, offset) + 1),
            message=message,
        )

    findings = [
        finding("SEC_DANGEROUS_EVAL", m.start(), "eval() or new Function() runs a string as code.")
        for m in _JS_EVAL.finditer(masked)
    ]
    functions, modules = _js_bindings(source)
    callers = [(re.escape(local), name) for local, name in functions.items()]
    pattern_parts = [rf"(?<![\w$.])(?P<f{i}>{local})\s*\(" for i, (local, _) in enumerate(callers)]
    if modules:
        names = "|".join(re.escape(m) for m in sorted(modules))
        functions_alt = "|".join(_JS_ALWAYS_SHELL + _JS_SHELL_OPTION)
        pattern_parts.append(rf"(?<![\w$.])(?:{names})\s*\.\s*(?P<member>{functions_alt})\s*\(")
    if pattern_parts:
        for m in re.finditer("|".join(pattern_parts), masked):
            called = (
                m.group("member")
                if modules and m.groupdict().get("member")
                else next(callers[i][1] for i in range(len(callers)) if m.group(f"f{i}"))
            )
            if called in _JS_ALWAYS_SHELL:
                message = (f"child_process.{called} runs the command through a shell; use "
                           "execFile or spawn with an argument list.")  # fmt: skip
            else:
                arguments = _js_call_arguments(source, m.end() - 1)
                if not _JS_SHELL_TRUE.search(arguments):
                    continue
                message = (
                    f"child_process.{called} with shell: true runs the command through a shell."
                )
            findings.append(finding("SEC_SUBPROCESS_SHELL_TRUE", m.start(), message))
    return findings


# --- Go, Rust and Java: a shell given a command string ---------------------------------
# These start a process with an argument list; a shell given a command string (`sh -c cmd`)
# turns that string back into shell code: the same rule as Python's shell=True.
_SHELLS = frozenset({"sh", "bash", "zsh", "dash", "ksh", "fish", "cmd", "cmd.exe",
                     "powershell", "powershell.exe", "pwsh"})  # fmt: skip
_COMMAND_FLAGS = frozenset({"-c", "/c", "/C", "/k", "/K", "-Command", "-command"})
_SHELL_CALLS = {
    ".go": re.compile(r"\bexec\s*\.\s*Command(?:Context)?\s*\("),
    ".rs": re.compile(r"\bCommand\s*::\s*new\s*\("),
    ".java": re.compile(r"\bnew\s+ProcessBuilder\s*\(|\.\s*exec\s*\("),
}
_GO_LITERAL = re.compile(r'"((?:\\.|[^"\\\n])*)"|`([^`]*)`')
_LITERAL = re.compile(r'"((?:\\.|[^"\\\n])*)"')
_SHELL_STRING = re.compile(r"^\s*(?:/(?:usr/)?bin/)?(?:sh|bash|zsh)\s+-c\b")
SHELL_CODE_SUFFIXES = tuple(_SHELL_CALLS)


def _span(masked: str, start: int, rust: bool) -> int:
    """Where the call starting at `start` ends: its closing parenthesis, or for Rust the end of
    the statement (`Command::new("sh").arg("-c")` chains the arguments)."""

    depth = 0
    for index in range(start, len(masked)):
        char = masked[index]
        if char in "([{":
            depth += 1
        elif char in ")]}":
            depth -= 1
            if depth == 0 and not rust:
                return index + 1
            if depth < 0:
                return index
        elif char == ";" and depth == 0 and rust:
            return index
    return len(masked)


def _scan_shell_calls(rel_path: str, source: str, suffix: str) -> list[Finding]:
    from ..go_tests import mask as go_mask
    from ..java_tests import mask as java_mask
    from ..rust_tests import mask as rust_mask

    masked = {".go": go_mask, ".rs": rust_mask, ".java": java_mask}[suffix](source)
    literal = _GO_LITERAL if suffix == ".go" else _LITERAL
    findings: list[Finding] = []
    for match in _SHELL_CALLS[suffix].finditer(masked):
        end = _span(masked, match.end() - 1, suffix == ".rs")
        values = [m.group(1) if m.group(1) is not None else (m.group(m.lastindex or 1) or "")
                  for m in literal.finditer(source, match.end() - 1, end)]  # fmt: skip
        if not values:
            continue
        shell = values[0].rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
        command_string = shell.lower() in _SHELLS and any(v in _COMMAND_FLAGS for v in values[1:4])
        # Runtime.exec("sh -c ...") splits the string on spaces: sh runs the rest.
        command_string = command_string or (
            suffix == ".java" and bool(_SHELL_STRING.match(values[0]))
        )
        if not command_string:
            continue
        findings.append(
            Finding(
                rule_id="SEC_SUBPROCESS_SHELL_TRUE",
                severity=RULES["SEC_SUBPROCESS_SHELL_TRUE"].severity,
                path=rel_path,
                line=masked.count("\n", 0, match.start()) + 1,
                column=match.start() - (masked.rfind("\n", 0, match.start()) + 1),
                message=f"A shell ({values[0]}) is given a command string to run: whatever the "
                "string holds runs as shell code. Start the program with its arguments as a list.",
            )
        )
    return findings


def _is_test_fixture_secret(rel_path: str, line: str) -> bool:
    # The two words sdetkit's own tests mark a planted credential with. (The set also held
    # "dummy" and "example", which never matched: they were compared with the upper-cased line.)
    if not rel_path.startswith("tests/"):
        return False
    upper_line = line.upper()
    return any(token in upper_line for token in ("TOPSECRET", "SHOULD_NOT_LEAK"))


def _scan_text_patterns(
    rel_path: str, text: str, tests: Callable[[str], bool] | None = None
) -> list[Finding]:
    tests = tests or TestDirectories(None)
    findings: list[Finding] = []
    lines = text.splitlines()
    for i, line in enumerate(lines, start=1):
        for rule_id, pattern, msg in SECRET_PATTERNS:
            if pattern.search(line):
                if _is_test_fixture_secret(rel_path, line) or _is_fixture_key(rel_path, msg, tests):
                    continue
                findings.append(
                    Finding(
                        rule_id=rule_id,
                        severity=RULES[rule_id].severity,
                        path=rel_path,
                        line=i,
                        column=0,
                        message=msg,
                    )
                )
        # quoted token-like strings
        for match in re.finditer(r"['\"]([A-Za-z0-9+/=_\-]{20,})['\"]", line):
            token = match.group(1)
            if any(ch.isspace() for ch in token):
                continue
            if _looks_like_path(token):
                continue
            if _looks_like_slug(token):
                continue
            if _looks_like_snake_identifier(token):
                continue
            if _looks_like_uuid(token):
                continue
            if _looks_like_hex_digest(token) or _looks_like_sri_digest(token):
                continue
            if _looks_like_boolean_assignment(token) or _looks_like_word_assignment(token):
                continue
            if _entropy(token) >= 4.0 and not token.isdigit():
                findings.append(
                    Finding(
                        rule_id="SEC_HIGH_ENTROPY_STRING",
                        severity=RULES["SEC_HIGH_ENTROPY_STRING"].severity,
                        path=rel_path,
                        line=i,
                        column=match.start(1),
                        message="High-entropy string literal detected.",
                    )
                )
    return findings


# The name-based guesses, by message: credential_values reads what each one found.
_GUESS_PATTERNS = {
    msg: pattern for _rule, pattern, msg in SECRET_PATTERNS if msg in _GUESS_MESSAGES
}


def _made_up(finding: Finding) -> Finding:
    return Finding(
        rule_id="SEC_TEST_FIXTURE_CREDENTIAL",
        severity=RULES["SEC_TEST_FIXTURE_CREDENTIAL"].severity,
        path=finding.path,
        line=finding.line,
        column=0,
        message=MADE_UP_VALUE_MESSAGE,
        suggestion=MADE_UP_VALUE_FIX,
        counted=False,
    )


def _scan_credentials(
    rel_path: str, text: str, tests: Callable[[str], bool], tree: ast.Module | None = None
) -> list[Finding]:
    """The line reading of a file the guesses read (see _should_scan_file), each guess by name
    read for its value.

    - A guess stays when credential_values keeps its value: every guess on a line of text, and
      in Python the ones the code binds to a literal or a comment or string holds (see
      credential_values.PythonBlock.kept). The rest (a name, a call, an annotation, prose) go.
    - In a test directory or a docs location (never a named env file), a guess whose values are
      all word-like is SEC_TEST_FIXTURE_CREDENTIAL: listed, not counted. A random-looking one
      stays a counted error, with a fix that says how to keep it if the tests made it up.
    - A credential-named variable or key bound to a random-looking literal is a credential too
      (`SECRET_KEY = "..."`, `client_secret: ...`), once per line.

    `tree` is the parsed .py file when the caller has it. Fixed shapes and the quoted-token
    heuristic are read as before.
    """

    reading = credential_values.FileReading(rel_path, text, tree)
    env = credential_values.env_file(rel_path)
    made_up = not env and (tests(rel_path) or credential_values.docs_location(rel_path))
    findings: list[Finding] = []
    for finding in _scan_text_patterns(rel_path, text, tests):
        pattern = _GUESS_PATTERNS.get(finding.message)
        if pattern is None:
            findings.append(finding)
            continue
        values = reading.kept_values(finding.line, pattern)
        if not values:
            continue  # a name, a call, an annotation or prose: no value
        if not made_up:
            findings.append(finding)
        elif any(credential_values.looks_random(value) for value in values):
            findings.append(replace(finding, suggestion=RANDOM_IN_TESTS_FIX))
        else:
            findings.append(_made_up(finding))

    counted_lines = {f.line for f in findings if f.rule_id == "SEC_SECRET_PATTERN"}
    for binding in reading.bindings():
        if (
            binding.line in counted_lines
            or not credential_values.credential_name(binding.name)
            or not credential_values.secret_literal(binding.value)
            or _is_test_fixture_secret(rel_path, reading.lines[binding.line - 1])
        ):
            continue
        counted_lines.add(binding.line)
        findings.append(
            Finding(
                rule_id="SEC_SECRET_PATTERN",
                severity=RULES["SEC_SECRET_PATTERN"].severity,
                path=rel_path,
                line=binding.line,
                column=0,
                message=f"{CREDENTIAL_BINDING_MESSAGE} {binding.name}",
                suggestion=RANDOM_IN_TESTS_FIX if made_up else "",
            )
        )
    # One finding a line: a made-up value next to a counted credential is not listed again.
    listed: set[int] = set()
    kept: list[Finding] = []
    for finding in findings:
        if finding.rule_id == "SEC_TEST_FIXTURE_CREDENTIAL":
            if finding.line in counted_lines or finding.line in listed:
                continue
            listed.add(finding.line)
        kept.append(finding)
    return kept


def _not_parsed(rel_path: str, line: int, message: str, suggestion: str) -> Finding:
    return Finding(
        rule_id="SEC_FILE_NOT_PARSED",
        severity=RULES["SEC_FILE_NOT_PARSED"].severity,
        path=rel_path,
        line=max(line, 1),
        column=0,
        message=message,
        suggestion=suggestion,
        counted=False,
    )


def _syntax_error(rel_path: str, exc: Exception) -> Finding:
    """A .py file that does not parse: no code rule reads it, so the scan says so."""

    line = getattr(exc, "lineno", None) or 1
    detail = str(getattr(exc, "msg", "") or type(exc).__name__)
    # The parser's hint can quote the source ("Did you mean print(...)?"): leave it out.
    detail = detail.split(" Did you mean", 1)[0].split("\n", 1)[0][:80]
    detail = detail.encode("ascii", "backslashreplace").decode("ascii")
    version = f"{sys.version_info.major}.{sys.version_info.minor}"
    return _not_parsed(
        rel_path,
        line,
        f"Not read by the code rules: the file does not parse (line {line}: {detail})",
        f"The scan parsed it with Python {version}. If the file is a template or needs a newer "
        "Python, nothing; otherwise fix the syntax error, and the code rules read it again.",
    )


def _entropy(text: str) -> float:
    if not text:
        return 0.0
    counts: dict[str, int] = {}
    for ch in text:
        counts[ch] = counts.get(ch, 0) + 1
    total = len(text)
    return -sum((v / total) * math.log2(v / total) for v in counts.values())


def scan_repo(
    root: Path, *, allowlist_path: Path | None = None, secrets_only: bool = False
) -> list[Finding]:
    """Every finding in the repository's files; with ``secrets_only``, its credentials only.

    The secrets-only scan reads the fixed-shape credential patterns alone (no Python rules, no
    name-based guesses), so it is quick enough for `gate fast` and `doctor` to run on every
    call, and a finding is a key, not a variable called `password`.
    """

    allow_entries = _load_repo_allowlist(allowlist_path or DEFAULT_ALLOWLIST_PATH)
    tests = TestDirectories(root)
    findings: list[Finding] = []
    for file_path in _iter_files(root):
        rel = file_path.relative_to(root).as_posix()
        # A .py file no rule can read is listed (SEC_FILE_NOT_PARSED), not passed in silence.
        python = file_path.suffix == ".py" and not secrets_only
        file_findings: list[Finding] = []
        try:
            # utf-8-sig: a leading byte order mark (editors on Windows write one) is no text;
            # Python runs such a file, and ast.parse() of text that holds it would refuse it.
            text = file_path.read_text(encoding="utf-8-sig")
        except (UnicodeDecodeError, OSError) as exc:
            if not python:
                continue  # not text
            text = ""
            if isinstance(exc, UnicodeDecodeError):
                reason = "the file is not UTF-8 text"
                fix = "Save it as UTF-8, Python's source encoding, and the scan reads it."
            else:
                reason = f"the file could not be read ({type(exc).__name__})"
                fix = "Make the file readable, and the scan reads it."
            file_findings.append(_not_parsed(rel, 1, f"Not read by any rule: {reason}", fix))
        if "\x00" in text:
            if not python:
                continue  # a binary file that happens to decode
            text = ""
            file_findings.append(
                _not_parsed(
                    rel,
                    1,
                    "Not read by any rule: the file holds a NUL byte, which Python source cannot",
                    "If the file is data, give it a name that does not end in .py.",
                )
            )
        lines = text.splitlines()
        tree: ast.Module | None = None
        if python and not file_findings:
            try:
                tree = ast.parse(text)
            except (SyntaxError, ValueError, RecursionError) as exc:
                file_findings.append(_syntax_error(rel, exc))
            if tree is not None:
                visitor = _RuleVisitor(rel, lines)
                visitor.visit(tree)
                review = {}
                if any(f.rule_id in python_review.REASONS for f in visitor.findings):
                    review = python_review.contexts(tree, tests=tests(rel), root=root, rel=rel)
                if any((f.rule_id, f.severity) in python_http.MINOR for f in visitor.findings):
                    test_module = tests(rel) and (
                        file_path.name.startswith("test_") or file_path.name.endswith("_test.py")
                    )
                    review.update(python_http.contexts(tree, tests=test_module))
                for item in visitor.findings:
                    context = review.get((item.line, item.column))
                    file_findings.append(replace(item, review_reason=context) if context else item)
        if file_path.suffix in JS_CODE_SUFFIXES and not secrets_only:
            file_findings.extend(_scan_js_code(rel, text))
        if file_path.suffix in SHELL_CODE_SUFFIXES and not secrets_only:
            file_findings.extend(_scan_shell_calls(rel, text, file_path.suffix))
        # Fixed-shape credentials are read in every text file; the name-based guesses and
        # the quoted-token heuristic only in the file types they were written for.
        if secrets_only or not _should_scan_file(file_path):
            file_findings.extend(_exact_secrets(rel, text, tests))
        else:
            file_findings.extend(_scan_credentials(rel, text, tests, tree))
        # The private keys the credential scans leave out as test fixtures, listed at info.
        file_findings.extend(fixture_keys(rel, text, tests))

        for finding in file_findings:
            with_fp = Finding(
                **{
                    **asdict(finding),
                    "fingerprint": _fingerprint(
                        finding.rule_id, finding.path, finding.line, finding.message, root=root
                    ),
                    "counted": finding.counted and finding.rule_id not in NOT_COUNTED_RULES,
                }
            )
            if _inline_allowed(lines, with_fp):
                continue
            if _repo_allowed(allow_entries, with_fp):
                continue
            if any(
                _inline_allowed(lines, before) or _repo_allowed(allow_entries, before)
                for before in _as_reported_before(with_fp, root)
            ):
                continue
            file_line = lines[with_fp.line - 1] if 0 < with_fp.line <= len(lines) else ""
            if with_fp.rule_id == "SEC_WEAK_HASH" and INLINE_ALLOW_PREFIX in file_line:
                continue
            findings.append(with_fp)

    findings.sort(key=lambda x: (x.path, x.line, x.column, x.rule_id, x.message))
    return findings


# What a listed finding was reported as before the scan read it apart: a test fixture key and a
# made-up credential were SEC_SECRET_PATTERN errors, with one of these messages.
_REPORTED_BEFORE = {
    "SEC_TEST_FIXTURE_KEY": (_PRIVATE_KEY.message,),
    "SEC_TEST_FIXTURE_CREDENTIAL": tuple(sorted(_GUESS_MESSAGES)),
}


def _as_reported_before(finding: Finding, root: Path) -> list[Finding]:
    """A listed finding as the scan reported it before it read test fixtures and made-up
    credentials apart, a SEC_SECRET_PATTERN error: an allow comment or allowlist entry made for
    that still covers it. A made-up credential was either guess, so both are candidates; other
    findings have no earlier form."""

    return [
        Finding(
            **{
                **asdict(finding),
                "rule_id": "SEC_SECRET_PATTERN",
                "severity": RULES["SEC_SECRET_PATTERN"].severity,
                "message": message,
                "fingerprint": _fingerprint(
                    "SEC_SECRET_PATTERN", finding.path, finding.line, message, root=root
                ),
                "counted": True,
            }
        )
        for message in _REPORTED_BEFORE.get(finding.rule_id, ())
    ]


def _scan_dependency_vulns_offline(root: Path) -> list[Finding]:
    findings: list[Finding] = []
    for pin in pinned_python_packages(root):
        advisories = OFFLINE_VULN_RULES.get(pin.name, {})
        for vulnerable, reason in sorted(advisories.items()):
            # Exact versions: a prefix match read the fixed pyyaml 5.4 and jinja2 2.10.1 as
            # vulnerable.
            if _release(pin.version) == _release(vulnerable):
                findings.append(
                    Finding(
                        rule_id="SEC_DEP_VULN",
                        severity="error",
                        path=pin.path,
                        line=pin.line,
                        column=1,
                        message=f"{pin.name}=={pin.version} matches offline vulnerability rule ({reason})",
                        suggestion="Upgrade to a patched dependency version.",
                        fingerprint=_fingerprint(
                            "SEC_DEP_VULN",
                            pin.path,
                            pin.line,
                            f"{pin.name}=={pin.version}|{reason}",
                            root=root,
                        ),
                    )
                )
    findings.sort(key=lambda x: (x.path, x.line, x.rule_id, x.message))
    return findings


def _generate_sbom_cyclonedx(root: Path) -> dict[str, Any]:
    components: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for pin in pinned_python_packages(root):
        key = (pin.name, pin.version)
        if key in seen:
            continue
        seen.add(key)
        components.append(
            {
                "bom-ref": f"pkg:pypi/{pin.name}@{pin.version}",
                "type": "library",
                "name": pin.name,
                "version": pin.version,
                "purl": f"pkg:pypi/{pin.name}@{pin.version}",
            }
        )
    components.sort(key=lambda x: (str(x["name"]), str(x["version"])))
    serial = hashlib.sha256(root.as_posix().encode("utf-8")).hexdigest()
    return {
        "bomFormat": "CycloneDX",
        "specVersion": "1.5",
        "version": 1,
        "serialNumber": f"urn:uuid:{serial[:8]}-{serial[8:12]}-{serial[12:16]}-{serial[16:20]}-{serial[20:32]}",
        "metadata": {"component": {"name": root.name or "repository", "type": "application"}},
        "components": components,
    }


def _maybe_online_dep_scan(root: Path, sbom: dict[str, Any]) -> list[Finding]:
    """Known vulnerabilities of every pinned dependency, from OSV (`--online` only)."""

    from .. import osv

    try:
        packages = osv.gather(root)
        pairs = osv.lookup(packages)
        sbom["metadata"]["properties"] = [
            {"name": osv.INVENTORY_PROPERTY, "value": osv.inventory_digest(packages)}
        ]
    except (osv.OsvError, osv.InvalidCoordinate) as exc:
        raise SecurityScanError(f"online dependency scan failed: {exc}") from exc
    findings: list[Finding] = []
    for package, advisory in pairs:
        fixed = ", ".join(advisory.fixed)
        findings.append(
            Finding(
                rule_id="SEC_DEP_VULN",
                severity=osv.severity(advisory),
                path=package.file,
                line=package.line,
                column=1,
                message=osv.describe(package, advisory),
                suggestion=f"Upgrade {package.name} to {fixed}."
                if fixed
                else f"Upgrade {package.name} past the affected versions ({advisory.id}).",
                fingerprint=hashlib.sha256(
                    f"SEC_DEP_VULN\n{package.file}\n{package.name}\n{package.version}\n{advisory.id}".encode()
                ).hexdigest()[:24],
            )
        )
    return findings


def run_security_scan(
    root: Path,
    *,
    allowlist_path: Path,
    online: bool,
    sbom_output: Path | None,
) -> tuple[list[Finding], dict[str, Any]]:
    findings = scan_repo(root, allowlist_path=allowlist_path)
    sbom = _generate_sbom_cyclonedx(root)
    # A remote miss or lower severity cannot remove a locally confirmed blocker.
    external = _maybe_online_dep_scan(root, sbom) if online else []
    findings.extend(external)
    reported = {(hit.path, hit.line) for hit in external if hit.severity == "error"}
    findings.extend(
        hit for hit in _scan_dependency_vulns_offline(root) if (hit.path, hit.line) not in reported
    )
    findings.sort(key=lambda x: (x.path, x.line, x.column, x.rule_id, x.message))
    if sbom_output is not None:
        sbom_output.parent.mkdir(parents=True, exist_ok=True)
        sbom_output.write_text(
            json.dumps(sbom, ensure_ascii=True, sort_keys=True, indent=2) + "\n", encoding="utf-8"
        )
    return findings, sbom


def _finding_payload(finding: Finding) -> dict[str, Any]:
    data = asdict(finding)
    if not finding.review_reason:
        del data["review_reason"]
    return data


def _to_json_payload(
    findings: list[Finding],
    *,
    new_only: list[Finding] | None = None,
    sbom: dict[str, Any] | None = None,
    history: HistoryRead | None = None,
) -> dict[str, Any]:
    counts = {"info": 0, "warn": 0, "error": 0}
    for f in findings:
        counts[f.severity] += 1
    payload = {
        "version": 1,
        "counts": counts,
        "findings": [_finding_payload(x) for x in findings],
        "new_findings": [_finding_payload(x) for x in findings]
        if new_only is None
        else [_finding_payload(x) for x in new_only],
    }
    if sbom is not None:
        payload["sbom"] = sbom
    if history is not None:
        payload["history"] = asdict(history)
    return payload


_SEVERITY_ORDER = {"error": 0, "warn": 1, "info": 2}


def _history_lines(history: HistoryRead) -> list[str]:
    if history.status == HISTORY_READ:
        return [f"history: read {_commits(history.commits)}"]
    if history.status == HISTORY_NO_REPOSITORY:
        return [f"history: {history.reason}"]
    return [str(history.reason), f"  to read it: {history.setup_command}"]


def _to_text(
    findings: list[Finding], *, sbom_components: int = 0, history: HistoryRead | None = None
) -> str:
    counts = {"info": 0, "warn": 0, "error": 0}
    for f in findings:
        counts[f.severity] += 1
    lines = [
        f"security scan: total={len(findings)} error={counts['error']} warn={counts['warn']} info={counts['info']}",
        f"sbom components: {sbom_components}",
        *(_history_lines(history) if history is not None else []),
        "top findings:",
    ]
    # The counted ones first: fifteen test fixture keys must not hide the key that failed.
    ordered = sorted(findings, key=lambda f: (not f.counted, _SEVERITY_ORDER.get(f.severity, 3)))
    for item in ordered[:15]:
        listed = "" if item.counted else " (not counted)"
        lines.append(
            f"- [{item.severity}] {item.rule_id} {item.path}:{item.line} {item.message}{listed}"
        )
    if not findings:
        lines.append("- none")
    return "\n".join(lines) + "\n"


def _to_sarif(findings: list[Finding], *, history: HistoryRead | None = None) -> dict[str, Any]:
    rules = []
    for rid in sorted({f.rule_id for f in findings}):
        meta = RULES[rid]
        rules.append(
            {
                "id": rid,
                "name": meta.title,
                "shortDescription": {"text": meta.title},
                "fullDescription": {"text": meta.description},
                "help": {
                    "text": f"{meta.description} Fix guidance: review the finding and apply the suggested remediation."
                },
                "defaultConfiguration": {
                    "level": {"info": "note", "warn": "warning", "error": "error"}[meta.severity]
                },
            }
        )
    results = []
    for f in findings:
        results.append(
            {
                "ruleId": f.rule_id,
                "level": {"info": "note", "warn": "warning", "error": "error"}[f.severity],
                "message": {"text": f.message},
                "fingerprints": {"primaryLocationLineHash": f.fingerprint},
                "locations": [
                    {
                        "physicalLocation": {
                            "artifactLocation": {"uri": f.path},
                            "region": {"startLine": f.line, "startColumn": max(f.column, 1)},
                        }
                    }
                ],
            }
        )
    run: dict[str, Any] = {
        "tool": {"driver": {"name": "sdetkit-security-gate", "rules": rules}},
        "results": results,
    }
    if history is not None and history.status == HISTORY_NOT_READ:
        # The scan ran, but part of what it covers did not: code scanning shows it on the
        # tool's status page.
        note = f"{history.reason}. To read it: {history.setup_command}"
        run["invocations"] = [
            {
                "executionSuccessful": True,
                "toolExecutionNotifications": [{"level": "warning", "message": {"text": note}}],
            }
        ]
    return {
        "$schema": "https://json.schemastore.org/sarif-2.1.0.json",
        "version": "2.1.0",
        "runs": [run],
    }


def _write_output(text: str, output: str | None) -> None:
    if output:
        path = Path(output)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    else:
        sys.stdout.write(text)


def _severity_trips(findings: list[Finding], threshold: str) -> bool:
    """Whether a counted finding is at or above `--fail-on`: a listed one (counted: false)
    never trips it, whatever its level."""

    if threshold == "none":
        return False
    gate = FAIL_ON_TO_SEVERITY[threshold]
    return any(f.counted and SEVERITY_TO_FAIL_LEVEL[f.severity] >= gate for f in findings)


def _parse_rule_budgets(items: list[str]) -> dict[str, int]:
    budgets: dict[str, int] = {}
    for raw in items:
        if "=" not in raw:
            raise SecurityScanError(f"invalid --max-rule value (expected RULE=COUNT): {raw}")
        rid, count_text = raw.split("=", 1)
        rid = rid.strip()
        if rid not in RULES:
            raise SecurityScanError(f"unknown rule in --max-rule: {rid}")
        try:
            count = int(count_text.strip())
        except ValueError as exc:
            raise SecurityScanError(f"invalid count in --max-rule: {raw}") from exc
        if count < 0:
            raise SecurityScanError(f"--max-rule count must be >= 0: {raw}")
        budgets[rid] = count
    return budgets


def _budget(value: str) -> int | None:
    """An `enforce` limit: a count, or `none` for no limit (the findings are still counted)."""

    if value.strip().lower() == "none":
        return None
    return int(value)


def _enforce_budgets(
    findings: list[Finding],
    *,
    max_total: int | None,
    max_info: int | None,
    max_warn: int | None,
    max_error: int | None,
    rule_budgets: dict[str, int],
) -> tuple[dict[str, Any], bool]:
    # A listed finding (counted: false) is in no budget: `not_counted` reports how many there are.
    counted = [item for item in findings if item.counted]
    sev_counts = {"info": 0, "warn": 0, "error": 0}
    rule_counts: dict[str, int] = {}
    for item in counted:
        sev_counts[item.severity] += 1
        rule_counts[item.rule_id] = rule_counts.get(item.rule_id, 0) + 1

    limits = {
        "total": max_total,
        "info": max_info,
        "warn": max_warn,
        "error": max_error,
    }
    exceeded: list[dict[str, Any]] = []

    total = len(counted)
    if max_total is not None and total > max_total:
        exceeded.append({"metric": "total", "count": total, "limit": max_total})
    for sev in ("info", "warn", "error"):
        lim = limits[sev]
        count = sev_counts[sev]
        if lim is not None and count > lim:
            exceeded.append({"metric": sev, "count": count, "limit": lim})

    exceeded_rules: list[dict[str, Any]] = []
    for rid, lim in sorted(rule_budgets.items()):
        count = rule_counts.get(rid, 0)
        if count > lim:
            exceeded_rules.append({"rule_id": rid, "count": count, "limit": lim})

    ok = not exceeded and not exceeded_rules
    payload: dict[str, Any] = {
        "ok": ok,
        "counts": {"total": total, **sev_counts},
        "not_counted": len(findings) - total,
        "limits": {k: v for k, v in limits.items() if v is not None},
        "rule_limits": rule_budgets,
        "exceeded": exceeded,
        "exceeded_rules": exceeded_rules,
    }
    return payload, ok


def _load_baseline(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("entries"), list):
        raise SecurityScanError("baseline must be JSON object containing entries[]")
    entries = [x for x in data["entries"] if isinstance(x, dict)]
    entries.sort(
        key=lambda x: (
            str(x.get("path", "")),
            str(x.get("rule_id", "")),
            str(x.get("fingerprint", "")),
        )
    )
    return entries


def _load_scan_json(path: Path) -> tuple[list[Finding], dict[str, Any] | None]:
    if not path.exists():
        raise SecurityScanError(f"scan json not found: {path.as_posix()}")
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise SecurityScanError(f"invalid scan json: {exc}") from exc
    if not isinstance(payload, dict) or not isinstance(payload.get("findings"), list):
        raise SecurityScanError("scan json must be object with findings[]")

    findings: list[Finding] = []
    for item in payload["findings"]:
        if not isinstance(item, dict):
            continue
        rid = str(item.get("rule_id", ""))
        sev = str(item.get("severity", ""))
        if rid not in RULES or sev not in SEVERITY_RANK:
            continue
        try:
            line = int(item.get("line", 0) or 0)
        except Exception:
            line = 0
        try:
            column = int(item.get("column", 0) or 0)
        except Exception:
            column = 0
        findings.append(
            Finding(
                rule_id=rid,
                severity=sev,
                path=str(item.get("path", "")),
                line=line,
                column=column,
                message=str(item.get("message", "")),
                suggestion=str(item.get("suggestion", "")),
                fingerprint=str(item.get("fingerprint", "")),
                # Only an explicit `false` is not counted: a scan written before the flag
                # existed counts every finding, as it did then.
                counted=item.get("counted", True) is not False,
            )
        )

    findings.sort(key=lambda x: (x.path, x.line, x.column, x.rule_id, x.message))
    sbom = payload.get("sbom") if isinstance(payload.get("sbom"), dict) else None
    return findings, sbom


def _make_baseline_entries(findings: list[Finding]) -> list[dict[str, Any]]:
    entries = [
        {
            "rule_id": f.rule_id,
            "severity": f.severity,
            "path": f.path,
            "line": f.line,
            "fingerprint": f.fingerprint,
            "message": _normalized_message(f.message)[:120],
        }
        for f in findings
    ]
    entries.sort(key=lambda x: (x["path"], x["rule_id"], x["line"], x["fingerprint"]))
    return entries


def _filter_new(findings: list[Finding], baseline_entries: list[dict[str, Any]]) -> list[Finding]:
    known = {
        (
            str(x.get("rule_id", "")),
            str(x.get("path", "")),
            str(x.get("fingerprint", "")),
        )
        for x in baseline_entries
    }
    return [f for f in findings if (f.rule_id, f.path, f.fingerprint) not in known]


def _render(
    findings: list[Finding],
    fmt: str,
    *,
    new_only: list[Finding] | None = None,
    sbom: dict[str, Any] | None = None,
    include_info: bool = True,
    history: HistoryRead | None = None,
) -> str:
    if fmt == "text":
        target = findings if new_only is None else new_only
        components = len(sbom.get("components", [])) if isinstance(sbom, dict) else 0
        return _to_text(target, sbom_components=components, history=history)
    if fmt == "json":
        return (
            json.dumps(
                _to_json_payload(findings, new_only=new_only, sbom=sbom, history=history),
                ensure_ascii=True,
                sort_keys=True,
                indent=2,
            )
            + "\n"
        )
    if fmt == "sarif":
        target = findings if new_only is None else new_only
        if not include_info:
            target = [item for item in target if item.severity != "info"]
        sarif = _to_sarif(target, history=history)
        return json.dumps(sarif, ensure_ascii=True, sort_keys=True, indent=2) + "\n"
    raise SecurityScanError(f"unsupported format: {fmt}")


def _line_starts(data: bytes) -> list[int]:
    """Byte offset where each line starts (ast column offsets count UTF-8 bytes)."""
    starts = [0]
    for line in data.splitlines(keepends=True):
        starts.append(starts[-1] + len(line))
    return starts


def _byte_offset(starts: list[int], lineno: object, col: object) -> int | None:
    if not isinstance(lineno, int) or not isinstance(col, int):
        return None
    if not 0 < lineno < len(starts) or col < 0 or col > starts[lineno] - starts[lineno - 1]:
        return None
    return starts[lineno - 1] + col


def _apply_byte_edits(text: str, data: bytes, edits: list[tuple[int, int, bytes]]) -> str:
    """Apply (start, end, replacement) edits; keep the original if the result no longer parses."""
    if not edits:
        return text
    patched = data
    for start, end, replacement in sorted(edits, key=lambda item: item[0], reverse=True):
        patched = patched[:start] + replacement + patched[end:]
    out = patched.decode("utf-8")
    try:
        ast.parse(out)
    except SyntaxError:
        return text
    return out


def _rewrite_yaml_safe_load(text: str) -> str:
    """yaml.load(x) -> yaml.safe_load(x); calls that already pass a Loader are left alone."""
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return text
    data = text.encode("utf-8")
    starts = _line_starts(data)
    edits: list[tuple[int, int, bytes]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if not (
            isinstance(func, ast.Attribute)
            and isinstance(func.value, ast.Name)
            and func.value.id == "yaml"
            and func.attr == "load"
        ):
            continue
        if len(node.args) != 1 or node.keywords:
            continue
        end = _byte_offset(starts, func.end_lineno, func.end_col_offset)
        if end is None or data[end - 4 : end] != b"load":
            continue
        edits.append((end - 4, end, b"safe_load"))
    return _apply_byte_edits(text, data, edits)


def _fix_yaml_safe_load(path: Path) -> bool:
    text = path.read_text(encoding="utf-8")
    out = _rewrite_yaml_safe_load(text)
    if out != text:
        path.write_text(out, encoding="utf-8")
        return True
    return False


# Folders that hold installed packages, whatever environment holds them.
_INSTALLED_PACKAGE_DIRS = frozenset({"site-packages", "dist-packages"})


def _installed_code(path: Path, root: Path, envs: dict[Path, bool]) -> bool:
    """Whether `path` is code someone installed, not the project's own: it lies in a
    `site-packages` folder, or in a virtual environment (a folder that holds `pyvenv.cfg`),
    such as `venv/` or `.tox/py312/`. `security fix` never rewrites it. ``envs`` caches which
    folders are environments."""

    parts = path.relative_to(root).parts[:-1]
    if any(part.lower() in _INSTALLED_PACKAGE_DIRS for part in parts):
        return True
    folder = root
    for part in parts:
        folder = folder / part
        if folder not in envs:
            envs[folder] = (folder / "pyvenv.cfg").is_file()
        if envs[folder]:
            return True
    return False


# A program name the shell passes on as it is: no space, quote, variable, glob, redirection,
# `~` or `NAME=value` for the shell to act on.
_PLAIN_PROGRAM = re.compile(r"[\w.+/\\:@-]+")


def _command_runs_without_shell(node: ast.Call) -> bool:
    """Whether a subprocess call still runs its program once `shell=True` goes: the command
    (the first argument, or `args=`) is a list or tuple written out in the call whose first
    item is a plain program name, and there is no `executable=`, which names the shell while
    the shell is on and the program once it is off.

    A command in a string, or one built at run time, needs the shell to split it: on POSIX,
    without the shell the whole string is the name of a program that does not exist, and the
    call raises FileNotFoundError."""

    command = node.args[0] if node.args else None
    if command is None:
        command = next((kw.value for kw in node.keywords if kw.arg == "args"), None)
    if not isinstance(command, (ast.List, ast.Tuple)) or not command.elts:
        return False
    if any(isinstance(item, ast.Starred) for item in command.elts):
        return False
    if any(kw.arg == "executable" for kw in node.keywords):
        return False
    first = command.elts[0]
    return (
        isinstance(first, ast.Constant)
        and isinstance(first.value, str)
        and _PLAIN_PROGRAM.fullmatch(first.value) is not None
    )


def _rewrite_subprocess_shell(
    text: str,
    rel_path: str = "",
    *,
    root: Path | None = None,
    allow_entries: list[dict[str, Any]] | None = None,
) -> tuple[str, list[int]]:
    """`shell=True` -> `shell=False` in the subprocess calls `security scan` flags
    (SEC_SUBPROCESS_SHELL_TRUE) whose command runs without the shell
    (_command_runs_without_shell), and the lines of the flagged calls left for a person.

    A call the allow comment or the allowlist allows is left alone and not listed: that is how
    a project keeps a call on the shell on purpose, such as `npm` on Windows, which is
    `npm.cmd` there and which only the shell finds."""

    try:
        tree = ast.parse(text)
    except SyntaxError:
        return text, []
    lines = text.splitlines()
    visitor = _RuleVisitor(rel_path, lines)
    visitor.visit(tree)
    flagged: set[tuple[int, int]] = set()
    for finding in visitor.findings:
        if finding.rule_id != "SEC_SUBPROCESS_SHELL_TRUE":
            continue
        fingerprint = _fingerprint(
            finding.rule_id, finding.path, finding.line, finding.message, root=root
        )
        with_fp = Finding(**{**asdict(finding), "fingerprint": fingerprint})
        if _inline_allowed(lines, with_fp) or _repo_allowed(allow_entries or [], with_fp):
            continue
        flagged.add((finding.line, finding.column))

    data = text.encode("utf-8")
    starts = _line_starts(data)
    edits: list[tuple[int, int, bytes]] = []
    left: list[int] = []
    for node in ast.walk(tree):
        # The call the scan reported, by the scan's own test (_RuleVisitor.visit_Call): a call
        # chained after it starts at the same place, as `.decode()` does in
        # `subprocess.check_output(cmd, shell=True).decode()`, and is not a subprocess call.
        if (
            not isinstance(node, ast.Call)
            or (node.lineno, node.col_offset) not in flagged
            or not _call_name(node).startswith("subprocess.")
            or not _kw_bool(node, "shell", True)
        ):
            continue
        shell = next(
            kw.value
            for kw in node.keywords
            if kw.arg == "shell" and isinstance(kw.value, ast.Constant) and kw.value.value is True
        )
        start = _byte_offset(starts, shell.lineno, shell.col_offset)
        end = _byte_offset(starts, shell.end_lineno, shell.end_col_offset)
        if (
            not _command_runs_without_shell(node)
            or start is None
            or end is None
            or data[start:end] != b"True"
        ):
            left.append(node.lineno)
            continue
        edits.append((start, end, b"False"))
    return _apply_byte_edits(text, data, edits), sorted(left)


def _inject_requests_timeout(text: str, timeout: int) -> str:
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return text

    request_methods = {"get", "post", "put", "patch", "delete", "head", "request"}

    data = text.encode("utf-8")
    starts = _line_starts(data)
    edits: list[tuple[int, int, bytes]] = []

    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if not (
            isinstance(func, ast.Attribute)
            and isinstance(func.value, ast.Name)
            and func.value.id == "requests"
            and func.attr in request_methods
        ):
            continue
        if any(k.arg == "timeout" for k in node.keywords if k.arg):
            continue

        start = _byte_offset(
            starts, getattr(node, "lineno", None), getattr(node, "col_offset", None)
        )
        end = _byte_offset(
            starts, getattr(node, "end_lineno", None), getattr(node, "end_col_offset", None)
        )
        if start is None or end is None or end <= start or data[end - 1 : end] != b")":
            continue

        arguments: list[ast.expr | ast.keyword] = [*node.args, *node.keywords]
        if any(isinstance(arg, ast.GeneratorExp) for arg in node.args):
            continue  # requests.get(x for x in y) cannot take another argument
        if not arguments:
            edits.append((end - 1, end - 1, f"timeout={timeout}".encode()))
            continue
        # Insert right after the last argument, so a trailing comma or a multi-line call
        # stays valid: f(a,\n b,\n) -> f(a,\n b, timeout=N,\n).
        last = max(arguments, key=lambda arg: (arg.end_lineno or 0, arg.end_col_offset or 0))
        insert_at = _byte_offset(starts, last.end_lineno, last.end_col_offset)
        if insert_at is None or not start < insert_at < end:
            continue
        edits.append((insert_at, insert_at, f", timeout={timeout}".encode()))

    return _apply_byte_edits(text, data, edits)


def _fix_requests_timeout(path: Path, timeout: int) -> bool:
    text = path.read_text(encoding="utf-8")
    out = _inject_requests_timeout(text, timeout)
    if out != text:
        path.write_text(out, encoding="utf-8")
        return True
    return False


def _run_ruff_fix(root: Path) -> tuple[bool, str]:
    if not shutil.which("ruff"):
        return False, "ruff not available; skipped"
    proc = subprocess.run(
        [sys.executable, "-m", "ruff", "check", str(root), "--fix"], capture_output=True, text=True
    )
    return proc.returncode == 0, (proc.stdout + proc.stderr).strip()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="sdetkit security")
    sub = parser.add_subparsers(dest="cmd", required=True)

    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--root", default=".")
    common.add_argument("--allowlist", default=str(DEFAULT_ALLOWLIST_PATH))
    common.add_argument("--format", choices=["text", "json", "sarif"], default="text")
    common.add_argument("--output", "--out", default=None)
    common.add_argument(
        "--fail-on",
        choices=["none", "low", "medium", "high", "critical", "warn", "error"],
        default="medium",
    )
    common.add_argument(
        "--online",
        action="store_true",
        help="Look up every pinned dependency's known vulnerabilities in OSV (osv.dev): Python, "
        "npm, Go, Rust and Maven. Without it the scan makes no network request.",
    )
    common.add_argument("--sbom-output", default=None, help="Write CycloneDX SBOM JSON to file")

    scan = sub.add_parser("scan", parents=[common])
    scan.add_argument(
        "--secrets-only",
        action="store_true",
        help="Look for credentials with a fixed shape only (AWS keys, GitHub tokens, private "
        "keys): no code rules, no name-based guesses, no dependency checks.",
    )
    scan.add_argument(
        "--history",
        action="store_true",
        help="Also read the git history for fixed-shape credentials that a commit added and "
        "the files no longer hold: a deleted key is still in every clone. The report says what "
        "it read: on a shallow clone, or when git fails, 'history not read' with the reason "
        "and the command that fixes it.",
    )
    scan.add_argument(
        "--include-info",
        action="store_true",
        help="Include info-level findings when rendering SARIF output.",
    )
    rpt = sub.add_parser("report", parents=[common])
    rpt.add_argument("--scan-json", default=None)
    rpt.add_argument(
        "--include-info",
        action="store_true",
        help="Include info-level findings when rendering SARIF output.",
    )

    chk = sub.add_parser("check", parents=[common])
    chk.add_argument("--baseline", default=str(DEFAULT_BASELINE_PATH))
    chk.add_argument("--scan-json", default=None)

    chk.add_argument(
        "--include-info",
        action="store_true",
        help="Include info-level findings in new_findings and SARIF/text summaries.",
    )

    enf = sub.add_parser("enforce", parents=[common])
    enf.add_argument("--scan-json", default=None)
    budget = "Most findings allowed; `none` counts them without a limit"
    enf.add_argument("--max-total", type=_budget, default=None, help=budget)
    enf.add_argument("--max-info", type=_budget, default=0, help=f"{budget} (default 0)")
    enf.add_argument("--max-warn", type=_budget, default=None, help=f"{budget} (default none)")
    enf.add_argument("--max-error", type=_budget, default=0, help=f"{budget} (default 0)")
    enf.add_argument(
        "--max-rule",
        action="append",
        default=[],
        metavar="RULE=COUNT",
        help="Per-rule budget (repeatable), e.g. --max-rule SEC_OS_SYSTEM=0",
    )
    base = sub.add_parser("baseline", parents=[common])
    base.add_argument(
        "--include-info",
        action="store_true",
        help="Include info-level findings in baseline entries.",
    )
    fixp = sub.add_parser(
        "fix",
        description="Preview, or with --apply write, three rewrites in the project's .py files "
        "under --root (never in a virtual environment or site-packages): yaml.load(x) -> "
        "yaml.safe_load(x); timeout=N on a requests call without one; shell=False in a "
        "subprocess call whose command is a list or tuple written in the call that starts "
        "with a program name. The other subprocess calls the scan flags for shell=True are "
        "listed for a person.",
    )
    fixp.add_argument("--root", default=".")
    fixp.add_argument(
        "--allowlist",
        default=str(DEFAULT_ALLOWLIST_PATH),
        help="Subprocess calls this allowlist allows stay on the shell (default: %(default)s)",
    )
    fixp.add_argument(
        "--timeout", type=int, default=10, help="The N in timeout=N (default: %(default)s)"
    )
    fixp.add_argument(
        "--dry-run", action="store_true", default=True, help="Preview only (the default)"
    )
    fixp.add_argument("--apply", action="store_true", help="Write the rewrites to the files")
    fixp.add_argument(
        "--run-ruff",
        action="store_true",
        help="With --apply, also run `ruff check --fix` on --root",
    )

    ns = parser.parse_args(argv)
    try:
        root = Path(ns.root).resolve()
        allowlist = Path(ns.allowlist)
        findings: list[Finding] = []
        sbom: dict[str, Any] | None = None

        if ns.cmd == "baseline":
            findings, _ = run_security_scan(
                root,
                allowlist_path=allowlist,
                online=bool(getattr(ns, "online", False)),
                sbom_output=None,
            )
            baseline_findings = (
                findings if ns.include_info else [f for f in findings if f.severity != "info"]
            )
            entries = _make_baseline_entries(baseline_findings)
            baseline_payload = {"version": 1, "entries": entries}
            if not ns.output:
                raise SecurityScanError("baseline requires --output <path>")
            output = Path(ns.output)
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_text(
                json.dumps(baseline_payload, ensure_ascii=True, sort_keys=True, indent=2) + "\n",
                encoding="utf-8",
            )
            sys.stdout.write(f"baseline written: {output.as_posix()} ({len(entries)} entries)\n")
            return 0

        if ns.cmd == "fix":
            changed = 0
            previews: list[str] = []
            left: list[str] = []
            should_apply = bool(ns.apply)
            allow_entries = _load_repo_allowlist(allowlist)
            envs: dict[Path, bool] = {}
            for py_file in [p for p in _iter_files(root) if p.suffix == ".py"]:
                if _installed_code(py_file, root, envs):
                    continue
                before = py_file.read_text(encoding="utf-8")
                rel = py_file.relative_to(root).as_posix()
                # One result per file, so the preview is what --apply writes. The shell rewrite
                # goes first: the allowlist's fingerprints read the file as it is on disk.
                candidate, shell_left = _rewrite_subprocess_shell(
                    before, rel, root=root, allow_entries=allow_entries
                )
                left.extend(f"{rel}:{line}" for line in shell_left)
                candidate = _rewrite_yaml_safe_load(candidate)
                candidate = _inject_requests_timeout(candidate, ns.timeout)
                if candidate == before:
                    continue
                changed += 1
                if should_apply:
                    py_file.write_text(candidate, encoding="utf-8")
                    continue
                previews.append(
                    "\n".join(
                        difflib.unified_diff(
                            before.splitlines(),
                            candidate.splitlines(),
                            fromfile=f"a/{rel}",
                            tofile=f"b/{rel}",
                            lineterm="",
                        )
                    )
                )
            if ns.run_ruff and should_apply:
                ok, msg = _run_ruff_fix(root)
                status = "ruff-fix applied" if ok else "ruff-fix had issues"
                sys.stdout.write(f"{status}: {msg}\n")
            elif ns.run_ruff:
                sys.stdout.write("ruff-fix not run: `ruff check --fix` writes files; add --apply\n")
            if should_apply:
                sys.stdout.write(f"security fix complete; files changed: {changed}\n")
            else:
                sys.stdout.write("security fix dry-run (safe deterministic fixes only)\n")
                if previews:
                    sys.stdout.write("\n".join(previews[:5]) + "\n")
                sys.stdout.write(
                    "notes: nothing was written; --apply writes these changes. Subprocess calls "
                    "go off the shell only where the command is a list that starts with a "
                    "program name.\n"
                )
                sys.stdout.write(f"security fix complete; candidate files: {changed}\n")
            if left:
                sys.stdout.write(
                    "needs a person: these subprocess calls stay on the shell. Their command is "
                    "not a list that starts with a program name (or they set executable=), so "
                    "shell=False alone could break them: on Linux and macOS, without the shell, "
                    "a command in a string is the name of a program. Pass each command as a "
                    "list, program first, then drop shell=True:\n"
                    + "".join(f"  {item}\n" for item in left)
                )
            return 0

        sbom_output = Path(ns.sbom_output) if getattr(ns, "sbom_output", None) else None
        scan_json = getattr(ns, "scan_json", None)
        if scan_json:
            findings, sbom = _load_scan_json(Path(scan_json))
            if sbom_output is not None and isinstance(sbom, dict):
                sbom_output.parent.mkdir(parents=True, exist_ok=True)
                sbom_output.write_text(
                    json.dumps(sbom, ensure_ascii=True, sort_keys=True, indent=2) + "\n",
                    encoding="utf-8",
                )
        elif getattr(ns, "secrets_only", False):
            findings, sbom = scan_repo(root, allowlist_path=allowlist, secrets_only=True), None
        else:
            findings, sbom = run_security_scan(
                root,
                allowlist_path=allowlist,
                online=bool(getattr(ns, "online", False)),
                sbom_output=sbom_output,
            )
        history: HistoryRead | None = None
        if getattr(ns, "history", False):
            in_history, history = scan_git_history(root, allowlist_path=allowlist)
            findings = [*findings, *in_history]

        if ns.cmd == "check":
            baseline_path = Path(ns.baseline)
            if baseline_path.exists():
                baseline_entries = _load_baseline(baseline_path)
                new_findings = _filter_new(findings, baseline_entries)
            else:
                new_findings = findings
            if not ns.include_info:
                new_findings = [f for f in new_findings if f.severity != "info"]
            rendered = _render(
                findings,
                ns.format,
                new_only=new_findings,
                sbom=sbom,
                include_info=ns.include_info,
            )
            _write_output(rendered, ns.output)
            return 1 if _severity_trips(new_findings, ns.fail_on) else 0

        if ns.cmd == "enforce":
            thresholds = [ns.max_total, ns.max_info, ns.max_warn, ns.max_error]
            if any(v is not None and v < 0 for v in thresholds):
                raise SecurityScanError("enforce thresholds must be >= 0")
            rule_budgets = _parse_rule_budgets(ns.max_rule)
            payload, ok = _enforce_budgets(
                findings,
                max_total=ns.max_total,
                max_info=ns.max_info,
                max_warn=ns.max_warn,
                max_error=ns.max_error,
                rule_budgets=rule_budgets,
            )
            if ns.format == "json":
                rendered = json.dumps(payload, ensure_ascii=True, sort_keys=True, indent=2) + "\n"
            else:
                lines = [
                    (
                        "security enforce: "
                        f"ok={payload['ok']} total={payload['counts']['total']} "
                        f"error={payload['counts']['error']} warn={payload['counts']['warn']} info={payload['counts']['info']}"
                        f" not_counted={payload['not_counted']}"
                    )
                ]
                if payload["exceeded"]:
                    lines.append("threshold breaches:")
                    for item in payload["exceeded"]:
                        lines.append(
                            f"- {item['metric']}: count={item['count']} limit={item['limit']}"
                        )
                if payload["exceeded_rules"]:
                    lines.append("rule breaches:")
                    for item in payload["exceeded_rules"]:
                        lines.append(
                            f"- {item['rule_id']}: count={item['count']} limit={item['limit']}"
                        )
                if not payload["exceeded"] and not payload["exceeded_rules"]:
                    lines.append("- all budgets satisfied")
                rendered = "\n".join(lines) + "\n"
            _write_output(rendered, ns.output)
            return 0 if ok else 1

        if ns.cmd == "report":
            rendered = _render(findings, ns.format, sbom=sbom, include_info=ns.include_info)
            _write_output(rendered, ns.output)
            return 0

        rendered = _render(
            findings, ns.format, sbom=sbom, include_info=ns.include_info, history=history
        )
        _write_output(rendered, ns.output)
        return 1 if _severity_trips(findings, ns.fail_on) else 0
    except SecurityScanError as exc:
        sys.stderr.write(str(exc) + "\n")
        return 2
    except OSError as exc:
        sys.stderr.write(str(exc) + "\n")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
