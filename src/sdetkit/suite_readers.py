"""Read what a repository's own non-Python test suite printed, as doctor findings.

`sdetkit doctor` runs each JavaScript/TypeScript, Go and Rust suite the repository model names
(the commands `gate fast` runs) and reads the runner's own output:

- `node --test`, whose TAP output (what it prints when not on a terminal) gives each failing test
  its file and line, the error, and what an assertion expected and got;
- `cargo test`: each failing test, where it panicked and the panic message, and each compile
  error with its place;
- `go test`: each failing test and subtest, with the file and line it reported, and each compile
  error of a package that did not build;
- Maven Surefire, including failures ignored by the build and missing test totals;
- TypeScript's `tsc` (often part of `npm test`): each error, as a type finding.

A suite that failed without anything here to read is one finding quoting the end of its output.
A suite that could not run (its tool missing, its dependencies not installed, a toolchain too old
for the project) is not a finding at all: `suite_setup_problem` and `suite_environment_problem`
say why, and doctor reports the suite as not run.
"""

from __future__ import annotations

import json
import re
import shlex
import tempfile
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path, PurePosixPath

from . import go_tests, java_tests
from ._toml import loads as _toml_loads
from .adoption_surface.cpp import configure_directory, verified_ctest_paths
from .findings import Comparison, Finding, relative_path, source_line
from .repo_model import RepoModel, TestSuite

_MAX_OUTPUT_LINES = 20

# --- node --test (TAP) -------------------------------------------------------------------------

_TAP_SUBTEST = re.compile(r"^(?P<indent> *)# Subtest: (?P<name>.*)$")
_TAP_NOT_OK = re.compile(r"^(?P<indent> *)not ok \d+ - (?P<name>.*?)(?: # (?:SKIP|TODO).*)?$")
_TAP_RESULT = re.compile(r"^(?P<indent> *)(?:not )?ok \d+ - ")
_TAP_KEY = re.compile(r"^(?P<indent> *)(?P<key>[A-Za-z_]+):(?: (?P<value>.*))?$")
# A frame of a stack: `name (file:///path/to/file.js:6:12)` or a bare `file:///path:6:12`.
_FRAME = re.compile(
    r"\(?(?:file://)?(?P<path>/?[^\s()]+?\.[cm]?[jt]sx?):(?P<line>\d+):(?P<col>\d+)\)?"
)
_NODE_ERROR_LINE = re.compile(r"^# (?P<error>(?:\w+)?Error\b.*)$")
# The spec reporter, node's default from Node 23 (and on a terminal before): a tree of results
# marked with U+25B6 (a suite), U+2716 (failed), U+2714 (passed) or U+FE63 (skipped), the counts
# after U+2139, then a `failing tests:` section with each failure's place, error and stack.
_SPEC_LINE = re.compile(
    r"^(?P<indent> *)(?P<mark>[▶✖✔﹣]) (?P<name>.+?)(?: \([\d.]+m?s\))?"
    r"(?P<directive> # (?:SKIP|TODO)\b.*)?$"
)
_SPEC_SUITE, _SPEC_FAILED = "▶", "✖"
_SPEC_COUNT = re.compile(r"^ℹ (?P<key>\w+) (?P<value>\d+)$")
_SPEC_FAILING = "✖ failing tests:"
_SPEC_AT = re.compile(r"^test at (?P<location>.+:\d+:\d+)$")
_SPEC_ERROR = re.compile(
    r"^(?P<name>[A-Za-z_$][\w$]*)(?: \[(?P<code>[A-Z0-9_]+)\])?: (?P<message>.*)$"
)
_SPEC_PROP = re.compile(r"^  (?P<key>\w+): (?P<value>.*?),?$")
# Colours a CI system can force (FORCE_COLOR) on output that is not a terminal.
_ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")

# --- cargo test ---------------------------------------------------------------------------------

_CARGO_BLOCK = re.compile(r"^---- (?P<name>\S+) stdout ----$")
# Rust 1.73 and later: `thread 'x' panicked at src/lib.rs:12:9:` and the message on the next lines;
# recent Rust names the thread's id too (`thread 'x' (1234) panicked at ...`).
_CARGO_PANIC = re.compile(
    r"^thread '(?P<thread>[^']*)'(?: \(\d+\))? panicked at "
    r"(?P<path>[^\s:]+\.rs):(?P<line>\d+):(?P<col>\d+):$"
)
# Before 1.73: `thread 'x' panicked at 'message', src/lib.rs:12:9`.
_CARGO_PANIC_OLD = re.compile(
    r"^thread '(?P<thread>[^']*)' panicked at '(?P<message>.*)', "
    r"(?P<path>[^\s:]+\.rs):(?P<line>\d+):(?P<col>\d+)$",
    re.S,
)
_RUST_ERROR = re.compile(r"^error(?:\[(?P<code>E\d+)\])?: (?P<message>.+)$")
_RUST_ARROW = re.compile(r"^\s*--> (?P<path>[^\s:]+\.rs):(?P<line>\d+):(?P<col>\d+)$")
_CARGO_RESULT = re.compile(r"^test result: \w+\. (?P<passed>\d+) passed; (?P<failed>\d+) failed")

# --- go test ------------------------------------------------------------------------------------

_GO_FAIL = re.compile(r"^(?P<indent> *)--- FAIL: (?P<name>\S+) \([\d.]+s\)$")
_GO_MESSAGE = re.compile(r"^ *(?P<file>[\w.-]+\.go):(?P<line>\d+): ?(?P<message>.*)$")
_GO_PACKAGE_FAIL = re.compile(
    r"^FAIL\s+(?P<package>\S+)(?:\s+[\d.]+s|\s+\[build failed\]|\s+\[setup failed\])"
)
_GO_PACKAGE_OK = re.compile(r"^ok\s+(?P<package>\S+)\s")
_GO_BUILD_HEADER = re.compile(r"^# (?P<package>\S+)")
_GO_PANIC = re.compile(r"^panic: (?P<message>.+?)(?: \[recovered\])?$")
# A frame of a goroutine trace: an absolute path (`C:/...` on Windows) and the line.
_GO_FRAME = re.compile(r"^\t(?P<path>(?:[A-Za-z]:)?/\S+\.go):(?P<line>\d+)(?: \+0x[0-9a-f]+)?$")

# --- tsc ----------------------------------------------------------------------------------------

_TSC_ERROR = re.compile(
    r"^(?P<path>[^\s(:][^():]*\.(?:[cm]?tsx?|[cm]?jsx?))"
    r"(?:\((?P<line>\d+),(?P<col>\d+)\)|:(?P<line2>\d+):(?P<col2>\d+)) ?[-:] ?"
    r"error (?P<code>TS\d+): (?P<message>.+)$"
)

# --- environment --------------------------------------------------------------------------------

# What a shell prints when a command is missing: `sh: 1: jest: not found` (npm scripts),
# `bash: jest: command not found`, and cmd.exe's `'jest' is not recognized as ...`.
_NOT_FOUND = re.compile(
    r"^(?:/bin/)?(?:sh|bash|dash|zsh)(?:: line \d+)?: (?:\d+: )?(?P<exe>[\w.@/+-]+): "
    r"(?:command )?not found\s*$"
    r"|^'(?P<win>[^']+)' is not recognized as an internal or external command",
    re.M,
)
_CARGO_TOO_OLD = re.compile(
    r"feature `[\w-]+` is required|requires rustc [\d.]+ or newer|"
    r"is not supported by this version of Cargo|this version of Cargo is older than"
)
_CARGO_DOWNLOAD = re.compile(
    r"failed to download|Unable to update registry|failed to get `[^`]+` as a dependency|"
    r"Could not resolve host|failed to fetch"
)
_GO_TOO_OLD = re.compile(r"go\.mod requires go >= (?P<want>[\d.]+) \(running go (?P<have>[\d.]+)")
_GO_DOWNLOAD = re.compile(
    r"dial tcp|proxy\.golang\.org.*(?:timeout|refused|no such host)|i/o timeout"
)
_CARGO_VERSION = re.compile(r"Cargo \((?P<version>[\d.]+)\)|cargo (?P<v2>[\d.]+)")
# A flag the CI passes that this toolchain refuses: rustc names it under the error it gives (an
# unknown, renamed or removed lint, an unknown lint tool). Under a warning it refused nothing, and
# rustc names the flag the same way under an error of the code that breaks the lint it sets
# (`-D clippy::unwrap_used`): only an error about the lint name itself is a refusal.
_RUST_DIAGNOSTIC = re.compile(r"^(?P<level>error|warning)(?:\[E\d+\])?: (?P<message>.+)$")
_FROM_COMMAND_LINE = re.compile(r"^\s*= note: requested on the command line with `(?P<flag>[^`]+)`")
_REFUSED_LINT = re.compile(
    r"^(?:unknown lint(?: tool)?: |lint `[^`]+` has been (?:renamed|removed))"
)
# What cargo and rustc print after the errors: not errors of their own.
_RUST_SUMMARY = re.compile(r"^(?:aborting due to|could not compile|test failed|build failed)")
# The tests ran, so the build took every flag: what they printed is about the code.
_RUST_TESTS_RAN = re.compile(r"^(?:running \d+ tests?$|test result: )", re.M)
# cargo's usage line, which it prints under an argument it does not take.
_CARGO_USAGE = re.compile(r"^Usage: cargo ", re.M)
# Code, or a flag, that only a nightly toolchain takes.
_NIGHTLY_ONLY = re.compile(
    r"`#!\[feature\]` may not be used on the \w+ release channel|"
    r"the option `Z` is only accepted on the nightly compiler|"
    r"the `-Z` flag is only accepted on the nightly channel of Cargo"
)
# An argument of the CI's that this cargo (or its clippy) does not take.
_CARGO_UNEXPECTED = re.compile(
    r"^error: (?:unexpected argument '(?P<arg>[^']+)' found|"
    r"Found argument '(?P<old>[^']+)' which wasn't expected)",
    re.M,
)
# Maven and Gradle could not reach the repository for a plugin, a dependency or the Gradle
# distribution. Only network failures: an artifact the repository does not have ("Could not
# find artifact") is the project's problem, and stays a finding.
_JVM_DOWNLOAD = re.compile(
    r"Could not transfer artifact|in offline mode and the artifact|"
    r"No cached version of \S+ available for offline mode|Could not (?:GET|HEAD) '|"
    r"UnknownHostException|Could not resolve host|Name or service not known|"
    r"Temporary failure in name resolution|Network is unreachable|Connection refused|"
    r"Connect to \S+ failed"
)
# Tests that ran, or code that did not compile: a finding, whatever else was printed.
_JVM_RAN = re.compile(
    r"Tests run: \d+|COMPILATION ERROR|There are test failures|There were failing tests|"
    r"Compilation failed|\d+ tests completed"
)

_JS_LOCKFILES = (
    ("pnpm-lock.yaml", "pnpm install --frozen-lockfile"),
    ("yarn.lock", "yarn install --frozen-lockfile"),
    ("bun.lockb", "bun install"),
    ("bun.lock", "bun install"),
    ("package-lock.json", "npm ci"),
    ("npm-shrinkwrap.json", "npm ci"),
)


@dataclass(frozen=True)
class SetupProblem:
    reason: str
    next_command: str


@dataclass
class SuiteResult:
    findings: list[Finding] = field(default_factory=list)
    summary: str = ""
    # The run failed and nothing in its output could be read: one finding quotes its end.
    unreadable: bool = False


def workdir(root: Path, suite: TestSuite) -> Path:
    return root / suite.working_directory


def suite_setup_problem(root: Path, suite: TestSuite) -> SetupProblem | None:
    """Why the suite cannot run yet, seen before running it: a JavaScript workspace whose
    dependencies are not installed would fail every test on a missing module."""

    if suite.ecosystem != "javascript_typescript":
        return None
    wd = workdir(root, suite)
    try:
        package = json.loads((wd / "package.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(package, dict):
        return None
    declared = any(
        isinstance(package.get(key), dict) and package[key]
        for key in ("dependencies", "devDependencies", "optionalDependencies")
    )
    if not declared:
        return None
    # Workspaces hoist node_modules to the repository root (or any folder between).
    for folder in (wd, *wd.parents):
        if (folder / "node_modules").is_dir():
            return None
        if folder == root:
            break
    install = _js_install(root, wd)
    where = "" if suite.working_directory == "." else f" in {suite.working_directory}"
    return SetupProblem(
        reason=f"the JavaScript dependencies are not installed{where} (no node_modules)",
        next_command=f"{_in(suite, install)} && python -m sdetkit doctor",
    )


def _js_install(root: Path, wd: Path) -> str:
    for folder in (wd, *wd.parents):
        for name, command in _JS_LOCKFILES:
            if (folder / name).is_file():
                return command
        if folder == root:
            break
    return "npm install"


def _in(suite: TestSuite, command: str) -> str:
    """`command` run in the suite's folder, as a shell command typed at the repository root."""

    if suite.working_directory == ".":
        return command
    return f"(cd {shlex.quote(suite.working_directory)} && {command})"


def suite_environment_problem(
    output: str,
    suite: TestSuite,
    exit_code: int | None,
    root: Path,
    *,
    rerun: str = "python -m sdetkit doctor",
) -> SetupProblem | None:
    """Why a failed run says nothing about the code: the runner or a tool it calls is missing,
    the toolchain is too old for the project, or the dependencies could not be downloaded.
    Each next command ends with `rerun`, the check to run again once that is fixed."""

    missing = _NOT_FOUND.search(output)
    if exit_code == 127 or missing:
        exe = (missing.group("exe") or missing.group("win")) if missing else ""
        exe = exe or (suite.argv()[-1][0] if suite.argv() else "a command")
        if suite.ecosystem == "javascript_typescript":
            install = _in(suite, _js_install(root, workdir(root, suite)))
            return SetupProblem(
                reason=f"{exe} is not installed (the project's dependencies provide it)",
                next_command=f"{install} && {rerun}",
            )
        return SetupProblem(
            reason=f"{exe} is not installed",
            next_command=f"install {exe}, then: {rerun}",
        )
    if suite.ecosystem == "rust":
        refused = rust_toolchain_refusal(output, suite, rerun=rerun, root=root)
        if refused is not None:
            return refused
        if _CARGO_TOO_OLD.search(output):
            found = _CARGO_VERSION.search(output)
            version = (found.group("version") or found.group("v2")) if found else ""
            cargo = f"cargo {version}" if version else "this cargo"
            return SetupProblem(
                reason=f"{cargo} is too old for the project or its dependencies: "
                + _first_line_matching(output, _CARGO_TOO_OLD),
                next_command=f"rustup update && {rerun}",
            )
        # Tests that ran and failed are a finding, whatever they printed.
        if _CARGO_DOWNLOAD.search(output) and "test result: FAILED" not in output:
            return SetupProblem(
                reason="cargo could not download the dependencies: "
                + _first_line_matching(output, _CARGO_DOWNLOAD),
                next_command=f"{_in(suite, 'cargo fetch')} && {rerun}",
            )
    if suite.ecosystem == "go":
        too_old = _GO_TOO_OLD.search(output)
        if too_old:
            return SetupProblem(
                reason=f"go {too_old.group('have')} is older than the go "
                f"{too_old.group('want')} that go.mod requires",
                next_command=f"install go {too_old.group('want')} or newer, then: {rerun}",
            )
        # GoOrder checks disabled imports against the original build events.
        # An unrelated timeout cannot turn a mixed failure into a setup problem.
        if (
            go_tests.OFFLINE_LOOKUP not in output
            and _GO_DOWNLOAD.search(output)
            and "--- FAIL" not in output
        ):
            return SetupProblem(
                reason="go could not download the modules: "
                + _first_line_matching(output, _GO_DOWNLOAD),
                next_command=f"{_in(suite, 'go mod download')} && {rerun}",
            )
    if suite.ecosystem == "cpp" and any(CTestResults.applies(cmd) for cmd in suite.argv()):
        for argv in suite.argv():
            if argv[:2] != ["cmake", "--build"] or len(argv) < 3:
                continue
            directory = workdir(root, suite) / argv[2]
            if (
                output.strip()
                in {
                    "Error: could not load cache",
                    "Error: not a CMake build directory (missing CMakeCache.txt)",
                    f"Error: {directory.as_posix()} is not a directory",
                }
                and not (directory / "CMakeCache.txt").is_file()
            ):
                return SetupProblem(
                    "CMake build directory is not configured",
                    f"configure the project's CMake build directory, then: {rerun}",
                )
        return _ctest_setup(output, rerun)
    if suite.ecosystem == "java":
        tool = (suite.commands[-1].split() or ["mvn"])[0] if suite.commands else "mvn"
        return _jvm_setup(output, suite, rerun, tool)
    return None


def _jvm_setup(output: str, suite: TestSuite, rerun: str, tool: str) -> SetupProblem | None:
    if problem := java_tests.maven_release_problem(output):
        # The command chain stops on failure. The compiler goal identifies Maven
        # even if the last planned command in the same workspace was Gradle.
        maven = next((cmd[0] for cmd in suite.argv() if MavenTests.applies(cmd)), None)
        if maven:
            return SetupProblem(
                reason=problem,
                next_command=f"check {_in(suite, maven + ' -version')} and select a JDK supporting the requested release, then: {rerun}",
            )
    if _JVM_DOWNLOAD.search(output) and not _JVM_RAN.search(output):
        # Without this, a build that could not download JUnit read as the tests failing.
        gradle = "gradle" in tool
        fetch = f"{tool} dependencies" if gradle else f"{tool} -B dependency:go-offline"
        return SetupProblem(
            reason=f"{'gradle' if gradle else 'maven'} could not download the build's "
            "dependencies: " + _first_line_matching(output, _JVM_DOWNLOAD),
            next_command=f"{_in(suite, fetch)} && {rerun}",
        )
    return None


def rust_toolchain_refusal(
    output: str,
    suite: TestSuite,
    *,
    rerun: str = "python -m sdetkit doctor",
    root: Path | None = None,
    cargo_arguments: bool = False,
) -> SetupProblem | None:
    """Why a failed Rust run says nothing about the code: this toolchain refused a flag the CI
    passes (a lint name it does not know, under `-D warnings`), code or a flag that only a
    nightly toolchain builds where the CI builds it on nightly (or the project pins nightly in
    `root`), or, when the command carries the CI's own arguments (`cargo_arguments`), one that
    this cargo does not take. The next command gets the CI's toolchain.

    A failure of the code is never one: tests that ran, an error of the code beside a refused
    flag, and a lint the CI's flag names that the code breaks all fail the check."""

    if _RUST_TESTS_RAN.search(output):
        return None
    refused = _refused_lint_flag(output)
    if refused is not None:
        flag, message = refused
        return SetupProblem(
            reason=f"this Rust toolchain refuses the CI's flag `{flag}` ({message})",
            next_command=_ci_toolchain(suite, rerun),
        )
    if _NIGHTLY_ONLY.search(output) and _built_on_nightly(suite, root):
        return SetupProblem(
            reason="it needs a nightly Rust toolchain: "
            + _first_line_matching(output, _NIGHTLY_ONLY),
            next_command=_ci_toolchain(suite, rerun, "nightly"),
        )
    unexpected = _CARGO_UNEXPECTED.search(output) if cargo_arguments else None
    if unexpected and _CARGO_USAGE.search(output):
        argument = unexpected.group("arg") or unexpected.group("old")
        return SetupProblem(
            reason=f"this cargo does not take the CI's argument `{argument}`",
            next_command=_ci_toolchain(suite, rerun),
        )
    return None


def _refused_lint_flag(output: str) -> tuple[str, str] | None:
    """The command-line lint flag rustc refused, and its message, when each error it gave is
    such a refusal (an unknown, renamed or removed lint or lint tool); None when any error is
    the code's own, such as a lint the flag sets that the code breaks."""

    errors: list[list[str]] = []  # [message, the flag named under it]
    current: list[str] | None = None
    for line in output.splitlines():
        header = _RUST_DIAGNOSTIC.match(line)
        if header:
            message = header.group("message")
            current = None
            if header.group("level") == "error" and not _RUST_SUMMARY.match(message):
                current = [message, ""]
                errors.append(current)
            continue
        flag = _FROM_COMMAND_LINE.match(line)
        if flag and current is not None and not current[1]:
            current[1] = flag.group("flag")
    refused = [(flag, message) for message, flag in errors if flag and _REFUSED_LINT.match(message)]
    return refused[0] if refused and len(refused) == len(errors) else None


def _built_on_nightly(suite: TestSuite, root: Path | None) -> bool:
    """Whether the CI builds the suite on nightly toolchains only, or the project pins one in a
    `rust-toolchain` file (rustup's, which a toolchain without rustup does not read). Otherwise
    code that only nightly builds fails the CI too: the code's problem."""

    toolchains = suite.toolchains
    if toolchains and all(name.strip().lower().startswith("nightly") for name in toolchains):
        return True
    if root is None:
        return False
    folder = root / suite.working_directory
    for parent in (folder, *folder.parents):
        for name in ("rust-toolchain", "rust-toolchain.toml"):  # rustup: the old name first
            try:
                text = (parent / name).read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                continue
            return _toolchain_file_channel(text).startswith("nightly")
        if parent == root:
            break
    return False


def _toolchain_file_channel(text: str) -> str:
    """The channel a `rust-toolchain(.toml)` file pins: its `[toolchain] channel`, or the old
    file's one line."""

    try:
        toolchain = _toml_loads(text).get("toolchain")
    except ValueError:
        return text.strip().lower()
    channel = toolchain.get("channel") if isinstance(toolchain, dict) else None
    return channel.strip().lower() if isinstance(channel, str) else ""


def _ci_toolchain(suite: TestSuite, rerun: str, wanted: str = "") -> str:
    """The command that gets the toolchain the CI runs the suite on, then runs `rerun` with it:
    an update when the CI runs a stable one (or names none)."""

    toolchains = suite.toolchains
    if not wanted and toolchains and "stable" not in toolchains:
        wanted = toolchains[0]
    if not wanted:
        return f"rustup update && {rerun}"
    clippy = " --component clippy" if any("clippy" in command for command in suite.commands) else ""
    return f"rustup toolchain install {wanted}{clippy} && RUSTUP_TOOLCHAIN={wanted} {rerun}"


def _first_line_matching(output: str, pattern: re.Pattern[str]) -> str:
    for line in output.splitlines():
        if pattern.search(line):
            return line.strip()
    return ""


def read_suite_output(
    output: str,
    *,
    suite: TestSuite,
    root: Path,
    exit_code: int | None,
    command: Sequence[str],
    reported_failure: bool = False,
) -> SuiteResult:
    """The findings in a failed suite's output (a run that passed has none), and the counts it
    printed. A failed run with nothing readable is one finding quoting its end."""

    wd = workdir(root, suite)
    output = _ANSI.sub("", output)
    found: list[Finding] = []
    summary = ""
    if suite.ecosystem == "javascript_typescript":
        node = _read_node_tap(output, suite, root)
        if not (node.findings or node.summary):
            node = _read_node_spec(output, suite, root)
        found += node.findings
        summary = node.summary
        found += _read_tsc(output, suite, root, wd, command)
    elif suite.ecosystem == "rust":
        cargo = _read_cargo(output, suite, root, wd, command)
        found += cargo.findings
        summary = cargo.summary
    elif suite.ecosystem == "go":
        found += _read_go(output, suite, root, wd)
    if exit_code == 0 and not reported_failure:
        return SuiteResult(summary=summary)
    if not found:
        return SuiteResult(
            findings=[_unreadable(output, suite, exit_code, command)],
            summary=summary,
            unreadable=True,
        )
    return SuiteResult(findings=found, summary=summary)


def _unreadable(
    output: str, suite: TestSuite, exit_code: int | None, command: Sequence[str]
) -> Finding:
    shown = shlex.join(command)
    tail = tuple(line.rstrip() for line in output.splitlines() if line.strip())[-_MAX_OUTPUT_LINES:]
    return Finding(
        id=f"{suite.step_id}:exit-{exit_code}",
        tool=command[0] if command else suite.ecosystem,
        kind="test",
        severity="high",
        message=(
            f"{shown} reported a failure despite exit code 0"
            if exit_code == 0
            else f"{shown} failed with exit code {exit_code}"
        ),
        output=tail,
        fix=f"read the end of the output above and fix what `{shown}` reports",
        verify=tuple(_verify_suite(suite, command)),
    )


def _verify_suite(suite: TestSuite, command: Sequence[str]) -> list[str]:
    """The suite's command, run from the repository root with the variables the suite runs
    with (`env RUSTFLAGS=-Dwarnings cargo test ...`: without the CI's flags a warning it
    denies passes)."""

    argv = _from_root(suite, command)
    if not suite.env or not argv:
        return argv
    return ["env", *(f"{name}={value}" for name, value in suite.env), *argv]


def _from_root(suite: TestSuite, command: Sequence[str]) -> list[str]:
    argv = list(command)
    wd = suite.working_directory
    if wd == "." or not argv:
        return argv
    exe = argv[0]
    if exe == "npm":
        return ["npm", "--prefix", wd, *argv[1:]]
    if exe == "pnpm":
        return ["pnpm", "-C", wd, *argv[1:]]
    if exe == "yarn":
        return ["yarn", "--cwd", wd, *argv[1:]]
    if exe == "go":
        return ["go", "-C", wd, *argv[1:]]
    if exe == "cargo" and len(argv) > 1:
        return ["cargo", argv[1], "--manifest-path", f"{wd}/Cargo.toml", *argv[2:]]
    if exe in {"mvn", "./mvnw"}:
        wrapper = "mvn" if exe == "mvn" else f"./{wd}/mvnw"
        return [wrapper, "-f", f"{wd}/pom.xml", *argv[1:]]
    if exe in {"gradle", "./gradlew"}:
        wrapper = "gradle" if exe == "gradle" else f"./{wd}/gradlew"
        return [wrapper, "-p", wd, *argv[1:]]
    if exe == "dotnet" and len(argv) > 1:
        return ["dotnet", argv[1], wd, *argv[2:]]
    if exe == "make":
        return ["make", "-C", wd, *argv[1:]]
    return argv


# Surefire prints one timed line per class, then the totals for that execution. A
# reactor can print several sets of totals. Never sum the two or trust just the last.
_MAVEN_COUNTS = re.compile(
    r"Tests run: ([0-9]{1,10}), Failures: ([0-9]{1,10}), Errors: ([0-9]{1,10}), "
    r"Skipped: ([0-9]{1,10})(?:, Flakes: ([0-9]{1,10}))?"
    r"(?P<detail>, Time elapsed: .+)?$"
)


@dataclass
class MavenTests:
    """Check Maven's own evidence on exit zero, before a sibling build tool runs.

    Never read target/surefire-reports here. A skipped run leaves old XML in place.
    """

    suite: TestSuite
    rerun: str
    problem: SetupProblem | None = None
    finding: Finding | None = None

    executed: int = 0

    @staticmethod
    def applies(command: Sequence[str]) -> bool:
        return bool(command) and command[0] in {"mvn", "./mvnw"} and "test" in command

    def read(self, command: Sequence[str], stdout: str, stderr: str) -> bool:
        """Stop on a confirmed failure. Incomplete evidence still allows sibling tests."""
        if not self.applies(command):
            return True

        pending = invalid = interrupted = False
        in_goal = False
        class_tests: int | None = None
        class_skips = 0
        partial = build_failure = ""
        for stream in (stdout, stderr):
            for raw in java_tests.maven_log(stream).splitlines():
                text = raw.strip()
                line = re.sub(r"^\[(?:INFO|WARNING|WARN|ERROR)]\s*", "", text)
                if re.match(r"^--- (?:maven-)?surefire(?:-plugin)?:[^: ]+:test ", line):
                    # A previous module's green total cannot fill in for this execution.
                    invalid |= pending or class_tests is not None
                    in_goal = pending = True
                    class_tests, class_skips = None, 0
                elif line in {"Tests are skipped.", "No tests to run."}:
                    partial = line
                    pending = False
                elif line.startswith("There was a timeout in the fork"):
                    interrupted = True
                elif line == "There are test failures.":
                    return self._failure(command, line)
                elif text.startswith("[ERROR] Failed to execute goal "):
                    # Quiet Maven can omit the INFO banner under --fail-never.
                    build_failure = line
                elif text != line and line in {"BUILD FAILURE", "Build failures were ignored."}:
                    build_failure = line
                elif line.startswith("Tests run:"):
                    # Test stdout is interleaved with Maven logs, even after a goal
                    # header. A test can print a saved summary of a different run.
                    if text == line:
                        continue
                    match = _MAVEN_COUNTS.fullmatch(line)
                    if not match:
                        invalid = True
                        continue
                    total, failures, errors, skipped, flakes = (
                        int(match[i] or 0) for i in range(1, 6)
                    )
                    counts = line.split(", Time elapsed:", 1)[0]
                    if failures or errors:
                        return self._failure(command, counts)
                    if skipped + flakes > total:
                        invalid = True
                    if skipped or flakes or not total:
                        partial = counts
                    if match["detail"]:
                        class_tests = (class_tests or 0) + total
                        class_skips += skipped
                        continue
                    # Surefire may suppress class detail. When present, it must
                    # explain this execution's total, not a different module's.
                    if (in_goal and not pending) or (
                        class_tests is not None and (class_tests, class_skips) != (total, skipped)
                    ):
                        invalid = True
                    pending = False
                    class_tests, class_skips = None, 0
                    self.executed += total - skipped

        invalid |= class_tests is not None
        if build_failure and not interrupted:
            # --fail-never can hide a dependency failure as well as a compiler error.
            self.problem = _jvm_setup(f"{stdout}\n{stderr}", self.suite, self.rerun, command[0])
            if not self.problem:
                return self._failure(command, build_failure, build=True)
        elif interrupted:
            self.problem = SetupProblem(
                "Maven Surefire reported a timeout in the fork",
                f"diagnose the timed-out Maven test process and rerun without ignoring failures, then: {self.rerun}",
            )
        elif invalid or pending or not self.executed:
            reason = (
                "inconsistent or missing test totals"
                if invalid or pending
                else partial or "no complete test totals"
            )
            self.problem = SetupProblem(
                f"Maven could not confirm test execution ({reason})",
                f"enable Maven tests and Surefire summaries without quiet mode in "
                f"{self.suite.working_directory}, then: {self.rerun}",
            )
        elif partial:
            self.finding = Finding(
                id=f"{self.suite.step_id}:maven-review",
                tool=command[0],
                kind="test",
                severity="medium",
                message=f"Maven reported skipped, empty or retried tests ({partial})",
                output=(partial,),
                fix="Review the Surefire selection, skips and retries. Rerun the affected tests.",
                verify=tuple(_verify_suite(self.suite, command)),
            )
        return True

    def _failure(self, command: Sequence[str], evidence: str, *, build: bool = False) -> bool:
        self.finding = Finding(
            id=f"{self.suite.step_id}:maven-failure",
            tool=command[0],
            kind="test",
            severity="high",
            message=f"Maven reported a failure despite exit code 0 ({evidence})",
            output=(evidence,),
            fix="Remove --fail-never (-fn) and fix the reported build failure."
            if build
            else "Remove maven.test.failure.ignore, fix the reported failure and rerun the tests.",
            verify=tuple(_verify_suite(self.suite, command)),
        )
        return False


def unresolved_ctest(model: RepoModel) -> str:
    """Retain an unresolved selection alongside all the safe commands we can run."""
    missing = model.surface.get("unresolved_ctest_workflows")
    if not missing:
        return ""
    return "Cannot resolve the CTest selection or working directory in " + ", ".join(missing)


# CTest can exit zero without running any tests. Its summary includes skipped
# tests in the denominator and omits disabled tests, even when both appear
# in the numbered progress rows.
_CTEST_TOTALS = re.compile(r"(\d{1,3})% tests passed, (\d{1,9}) tests failed out of (\d{1,9})")
_CTEST_ROW = re.compile(r"(\d{1,9})/(\d{1,9})\s+Test\s+#(\d{1,9}):\s*(.*)")
_CTEST_REPEAT = re.compile(r"Test\s+#\d+:\s*.*")
_CTEST_RESULT = re.compile(
    r"((?<!\S)Passed|\*\*\*Skipped|\*\*\*Not Run \(Disabled\))\s+\d+(?:\.\d+)?\s+sec$"
)
_CTEST_FAILURE = re.compile(r"\*\*\*(?:Failed|Timeout|Exception|Not Run(?! \(Disabled\)))")
_CTEST_UNBUILT = re.compile(r"\*\*\*Not Run\s+\d+(?:\.\d+)?\s+sec$")


def _ctest_setup(output: str, rerun: str) -> SetupProblem | None:
    """A missing binary is a setup problem only if it explains every failure."""
    lines = [_ANSI.sub("", line).strip() for line in output.splitlines()]
    if "No tests were found!!!" in lines and not any(
        _CTEST_FAILURE.search(line) or re.search(r"\b[1-9]\d* tests failed out of", line)
        for line in lines
    ):
        return SetupProblem(
            reason="CTest found no tests",
            next_command=f"check the build directory and CTest selection, then: {rerun}",
        )
    if not any(line.startswith("Unable to find executable:") for line in lines):
        return None
    totals = [int(m[2]) for line in lines if (m := _CTEST_TOTALS.fullmatch(line))]
    unbuilt = 0
    for line in lines:
        if _CTEST_ROW.fullmatch(line) or _CTEST_REPEAT.fullmatch(line):
            if _CTEST_UNBUILT.search(line):
                unbuilt += 1
            elif _CTEST_FAILURE.search(line):
                return None
    if unbuilt and totals == [unbuilt]:
        return SetupProblem(
            reason="CTest could not find the selected test executable",
            next_command=f"build the missing test targets and check the CTest directory, then: {rerun}",
        )
    return None


@dataclass
class CTestResults:
    suite: TestSuite
    rerun: str
    problem: SetupProblem | None = None
    finding: Finding | None = None
    executed: int = 0

    @staticmethod
    def applies(command: Sequence[str]) -> bool:
        return bool(command) and command[0].lower() in {"ctest", "ctest.exe"}

    def read(self, command: Sequence[str], stdout: str, stderr: str) -> bool:
        """Check each invocation before a later command replaces its output."""
        if not self.applies(command):
            return True
        output = stdout + "\n" + stderr
        if "Unable to find executable:" in output and (setup := _ctest_setup(output, self.rerun)):
            self.problem = setup
            return True
        numbers: set[int] = set()
        ids: set[int] = set()
        passed = skipped = disabled = expected = 0
        summaries: list[tuple[int, int, int]] = []
        invalid = False
        for raw in output.splitlines():
            line = _ANSI.sub("", raw).strip()
            row = _CTEST_ROW.fullmatch(line)
            summary = _CTEST_TOTALS.fullmatch(line)
            # CTest numbers just one attempt per test under --repeat. A
            # subsequent pass cannot erase a failure on another attempt.
            attempt = row or _CTEST_REPEAT.fullmatch(line)
            result = _CTEST_RESULT.search(line) if attempt else None
            if (
                (attempt and not result and _CTEST_FAILURE.search(line))
                or (summary and int(summary[2]))
                or line.startswith("The following tests FAILED:")
            ):
                self.problem = None
                self.finding = Finding(
                    id=f"{self.suite.step_id}:ctest-failure",
                    tool=command[0],
                    kind="test",
                    severity="high",
                    message="CTest reported a failure despite exit code 0",
                    output=(line,),
                    fix="Fix the failed tests and propagate the CTest exit code.",
                    verify=tuple(_verify_suite(self.suite, command)),
                )
                return False
            if summary:
                summaries.append((int(summary[1]), int(summary[2]), int(summary[3])))
            elif "tests failed out of" in line or line == "No tests were found!!!":
                invalid = True
            elif row:
                position, total, test_id = map(int, row.groups()[:3])
                expected = expected or total
                invalid |= total != expected or not (0 < position <= total and test_id > 0)
                invalid |= position in numbers or test_id in ids
                numbers.add(position)
                ids.add(test_id)
                if not result:
                    invalid = True
                elif result[1] == "Passed":
                    passed += 1
                elif result[1] == "***Skipped":
                    skipped += 1
                else:
                    disabled += 1

        if (
            invalid
            or not passed
            or summaries != [(100, 0, passed + skipped)]
            or len(ids) != expected
        ):
            self.problem = SetupProblem(
                "CTest could not confirm execution from the selected tests and totals",
                f"check the build directory and CTest selection, enable test output, then: {self.rerun}",
            )
        elif skipped or disabled:
            self.finding = Finding(
                id=f"{self.suite.step_id}:ctest-review",
                tool=command[0],
                kind="test",
                severity="medium",
                message="CTest reported skipped or disabled tests",
                output=(f"{passed} passed, {skipped} skipped, {disabled} disabled",),
                fix="Review the disabled tests and skip conditions, then rerun CTest.",
                verify=tuple(_verify_suite(self.suite, command)),
            )
        self.executed += passed
        return True


def ctest_build_steps(source_dir: Path, suite: TestSuite) -> list[list[str]]:
    """Require an unambiguous configure and build for every selected test directory."""
    commands = suite.argv()
    steps = [argv for argv in commands if argv[:1] == ["cmake"]]
    tests = [argv for argv in commands if CTestResults.applies(argv)]
    if commands != steps + tests or not tests:
        return []
    configured: set[Path] = set()
    built: dict[Path, str] = {}
    for step in steps:
        folder = configure_directory(step, source_dir, Path("."))
        if folder is not None:
            if folder in configured:
                return []
            source = step.index("-S") + 1
            step[source] = str(source_dir / step[source])
            configured.add(folder)
            continue
        # Never run install, custom targets, presets or other CMake modes as preparation.
        if len(step) not in {3, 5} or step[1] != "--build":
            return []
        folder = Path(step[2])
        if folder not in configured or folder in built:
            return []
        if len(step) == 5 and (step[3] != "--config" or not re.fullmatch(r"[\w.]+", step[4])):
            return []
        built[folder] = step[4] if len(step) == 5 else ""

    selected: set[Path] = set()
    for command in tests:
        if command.count("--test-dir") != 1 or command[-1] in {
            "--test-dir",
            "-C",
            "--build-config",
        }:
            return []
        folder = Path(command[command.index("--test-dir") + 1])
        configs = [
            command[i + 1] for i, flag in enumerate(command) if flag in {"-C", "--build-config"}
        ]
        if folder not in built or (configs and configs != [built[folder]]):
            return []
        selected.add(folder)
    return steps if selected == configured else []


STALE_CTEST = "Cannot verify a fresh CTest build. Use a clean build directory or provide matching CMake configure and build commands."


def _existing_ctest_tree(folder: Path, command: list[str]) -> bool:
    if not CTestResults.applies(command) or "--preset" in command:
        return False
    if "--test-dir" in command:
        index = command.index("--test-dir") + 1
        if index == len(command):
            return True
        folder = folder / command[index]
    return (folder / "CMakeCache.txt").exists() or (folder / "CTestTestfile.cmake").exists()


@contextmanager
def suite_workspace(
    root: Path, suite: TestSuite, order: GoOrder | None
) -> Iterator[tuple[Path, list[list[str]]] | None]:
    """Keep CI's workspace unless CTest risks reusing stale generated tests or binaries."""
    folder = workdir(root, suite)
    commands = order.commands() if order else suite.argv()
    if suite.ecosystem == "cpp" and any(CTestResults.applies(cmd) for cmd in commands):
        if not verified_ctest_paths(folder, commands):
            yield None
            return
    if suite.ecosystem != "cpp" or not any(_existing_ctest_tree(folder, cmd) for cmd in commands):
        yield folder, commands
        return
    steps = ctest_build_steps(folder, suite)
    if not steps:
        yield None
        return
    # CMake may retain a previously generated CTestTestfile.cmake after
    # enable_testing() is removed. Never clean or overwrite the original tree.
    with tempfile.TemporaryDirectory(prefix="sdetkit-ctest-") as directory:
        yield Path(directory), steps + commands[len(steps) :]


@dataclass
class RustWorkspaceTests:
    """Retain supported failures even when a different CI selection is unresolved."""

    suite: TestSuite
    rerun: str
    problem: SetupProblem | None = None
    finding: Finding | None = None

    def read(self, command: Sequence[str], stdout: str, stderr: str) -> bool:
        from .rust_tests import workspace_failure, workspace_problem

        if source := self.suite.unresolved_rust_workspace:
            self.problem = SetupProblem(
                f"Cannot verify the Cargo workspace selection in {source}",
                f"Check the workspace command in {source}, then: {self.rerun}",
            )
        if list(command) != ["cargo", "test", "--workspace"]:
            return True
        text = _ANSI.sub("", stdout)
        if line := workspace_failure(text):
            self.finding = Finding(
                id=f"{self.suite.step_id}:workspace-failure",
                tool="cargo",
                kind="test",
                severity="high",
                message="Cargo reported failed workspace tests despite exit code 0",
                output=(line,),
                fix="Fix the failed member tests and rerun the workspace.",
                verify=tuple(_verify_suite(self.suite, command)),
            )
            self.problem = None
            return False
        if reason := workspace_problem(text, _ANSI.sub("", stderr)):
            self.problem = SetupProblem(
                reason, f"Check {_in(self.suite, 'cargo test --workspace')}, then: {self.rerun}"
            )
        return True


# TAP prefixes console output with "# " as well. Only trust a contiguous
# run summary through its duration, never a diagnostic such as "# fail 1".
_NODE_TOTALS = re.compile(
    r"^(?P<prefix>#|ℹ) tests (?P<tests>[0-9]{1,12})\n"
    r"(?:(?P=prefix) suites [0-9]{1,12}\n)?"
    r"(?P=prefix) pass (?P<passed>[0-9]{1,12})\n"
    r"(?P=prefix) fail (?P<failed>[0-9]{1,12})\n"
    r"(?P=prefix) cancelled (?P<cancelled>[0-9]{1,12})\n"
    r"(?P=prefix) skipped (?P<skipped>[0-9]{1,12})\n"
    r"(?P=prefix) todo (?P<todo>[0-9]{1,12})\n"
    r"(?P=prefix) duration_ms [0-9]+(?:\.[0-9]+)?$",
    re.MULTILINE,
)


def _runs_node_tests(script: str) -> bool:
    """Recognize command positions and environment assignments without running the script."""
    words = shlex.shlex(script, posix=True, punctuation_chars=";&|")
    words.whitespace_split = True
    words.commenters = ""
    start = True
    node = False
    try:
        for word in words:
            if word in {";", "&&", "||", "|", "&"}:
                start, node = True, False
            elif start:
                if word in {"env", "cross-env"} or re.match(r"^[a-zA-Z_]\w*=", word):
                    continue
                start, node = False, word == "node"
            elif node:
                if word == "--test":
                    return True
                if word == "--" or not word.startswith("-"):
                    node = False
    except ValueError:
        # An incomplete script mentioning the runner still requires an execution report.
        return "node" in script and "--test" in script
    return False


@dataclass
class NodeTests:
    """A Node script can exit zero after running zero tests or swallowing a failure."""

    suite: TestSuite
    rerun: str
    problem: SetupProblem | None = None
    finding: Finding | None = None

    @staticmethod
    def applies(root: Path, suite: TestSuite) -> bool:
        if suite.ecosystem != "javascript_typescript":
            return False
        try:
            manifest = json.loads(
                (workdir(root, suite) / "package.json").read_text(encoding="utf-8")
            )
        except (OSError, ValueError):
            return False
        scripts = manifest.get("scripts") if isinstance(manifest, dict) else None
        return isinstance(scripts, dict) and _runs_node_tests(str(scripts.get("test") or ""))

    def read(self, command: Sequence[str], stdout: str, stderr: str) -> bool:
        counts: dict[str, int] = {}
        output = _ANSI.sub("", stdout).replace("\r\n", "\n")
        for match in _NODE_TOTALS.finditer(output):
            counts = {
                name: int(value) for name, value in match.groupdict().items() if name != "prefix"
            }
            if counts["failed"]:
                self.finding = Finding(
                    id=f"{self.suite.step_id}:node-failure",
                    tool="node",
                    kind="test",
                    severity="high",
                    message="Node reported failed tests despite exit code 0",
                    output=(match[0],),
                    fix="Fix the failed tests and propagate the Node test exit code.",
                    verify=tuple(_verify_suite(self.suite, command)),
                )
                return False
        # Do not let a later batch overwrite an incomplete earlier one.
        if (
            not counts
            or len(re.findall(r"^(?:#|ℹ) tests [0-9]+$", output, re.MULTILINE)) != 1
            or counts["tests"]
            != sum(counts[key] for key in ("passed", "failed", "cancelled", "skipped", "todo"))
        ):
            reason = "Node test totals are missing, repeated or inconsistent"
        elif counts["cancelled"]:
            reason = "Node cancelled tests"
        elif not counts["passed"]:
            reason = "Node passed no tests"
        elif counts["skipped"] or counts["todo"]:
            self.finding = Finding(
                id=f"{self.suite.step_id}:node-review",
                tool="node",
                kind="test",
                severity="medium",
                message="Node reported skipped or pending tests",
                output=(f"{counts['skipped']} skipped, {counts['todo']} pending",),
                fix="Review the skipped and pending cases and run the affected tests.",
                verify=tuple(_verify_suite(self.suite, command)),
            )
            return True
        else:
            return True
        self.problem = SetupProblem(
            reason,
            f"Check {_in(self.suite, shlex.join(command))} with the TAP or spec reporter, then: {self.rerun}",
        )
        return True


def suite_evidence(
    suite: TestSuite, rerun: str, *, root: Path | None = None
) -> CTestResults | MavenTests | RustWorkspaceTests | NodeTests:
    if NodeTests.applies(root or Path.cwd(), suite):
        return NodeTests(suite, rerun)
    if suite.unresolved_rust_workspace or "cargo test --workspace" in suite.commands:
        return RustWorkspaceTests(suite, rerun)
    if suite.ecosystem == "cpp":
        return CTestResults(suite, rerun)
    return MavenTests(suite, rerun)


def _rel(root: Path, wd: Path, path: str) -> str:
    path = path.removeprefix("file://")
    if Path(path).is_absolute() or path.startswith("/"):
        return relative_path(path, root)
    joined = PurePosixPath(wd.relative_to(root).as_posix() if wd != root else ".") / path
    return relative_path(joined.as_posix(), root)


# --- node --test ---------------------------------------------------------------------------------


@dataclass
class _TapEntry:
    names: list[str]
    fields: dict[str, list[str]]
    diagnostics: list[str]


def _read_node_tap(output: str, suite: TestSuite, root: Path) -> SuiteResult:
    lines = output.splitlines()
    if not any("# Subtest:" in line for line in lines):
        return SuiteResult()
    found: list[Finding] = []
    for entry in _tap_failures(lines):
        fields = entry.fields
        kind = _scalar(fields.get("type"))
        failure = _scalar(fields.get("failureType"))
        if kind != "test" or failure == "subtestsFailed":
            continue
        found.append(_node_finding(entry, suite, root))
    summary = ""
    counts = {key: _tap_count(lines, key) for key in ("pass", "fail")}
    if counts["pass"] is not None:
        parts = [f"{counts['fail']} failed"] if counts["fail"] else []
        parts.append(f"{counts['pass']} passed")
        summary = ", ".join(parts)
    return SuiteResult(findings=found, summary=summary)


def _tap_count(lines: Sequence[str], key: str) -> int | None:
    for line in reversed(lines):
        match = re.match(rf"^# {key} (\d+)$", line)
        if match:
            return int(match.group(1))
    return None


def _tap_failures(lines: Sequence[str]) -> Iterator[_TapEntry]:
    stack: list[str] = []
    diagnostics: list[str] = []
    index = 0
    while index < len(lines):
        line = lines[index]
        subtest = _TAP_SUBTEST.match(line)
        if subtest:
            level = len(subtest.group("indent")) // 4
            stack = [*stack[:level], subtest.group("name")]
            index += 1
            continue
        failed = _TAP_NOT_OK.match(line)
        if failed:
            level = len(failed.group("indent")) // 4
            names = [*stack[:level], failed.group("name")]
            fields, index = _tap_block(lines, index + 1, len(failed.group("indent")))
            if " # TODO" not in line:  # node expects a test it marks as to-do to fail
                yield _TapEntry(names=names, fields=fields, diagnostics=diagnostics)
            diagnostics = []
            continue
        if _TAP_RESULT.match(line):
            diagnostics = []
        elif line.startswith("# ") and not line.startswith("# Subtest:"):
            diagnostics.append(line)
        index += 1


def _tap_block(lines: Sequence[str], start: int, indent: int) -> tuple[dict[str, list[str]], int]:
    """The YAML block after a `not ok` line: each key with its value's lines (dedented)."""

    fields: dict[str, list[str]] = {}
    index = start
    if index >= len(lines) or lines[index].strip() != "---":
        return fields, index
    index += 1
    key_indent = indent + 2
    current = ""
    while index < len(lines):
        line = lines[index]
        if line.strip() == "..." and len(line) - len(line.lstrip()) == key_indent:
            return fields, index + 1
        key = _TAP_KEY.match(line)
        if key and len(key.group("indent")) == key_indent:
            current = key.group("key")
            value = key.group("value") or ""
            # A block value (`|-`, or a nested mapping on the lines below) starts with an empty
            # line, so it is never mistaken for a one-line value.
            fields[current] = [""] if value in ("|-", "|", ">-", "") else [value]
        elif current:
            fields[current].append(line[key_indent + 2 :] if line.strip() else "")
        index += 1
    return fields, index


def _read_node_spec(output: str, suite: TestSuite, root: Path) -> SuiteResult:
    """node's spec reporter: each entry of its `failing tests:` section, named by its place in the
    tree of results above it, read into the same fields as a TAP entry."""

    lines = output.splitlines()
    counts: dict[str, int] = {}
    for line in lines:
        count = _SPEC_COUNT.match(line.strip())
        if count:
            counts[count.group("key")] = int(count.group("value"))
    section = next((i for i, line in enumerate(lines) if line.strip() == _SPEC_FAILING), None)
    if "pass" not in counts and section is None:
        return SuiteResult()
    summary = ""
    if "pass" in counts:
        parts = [f"{counts['fail']} failed"] if counts.get("fail") else []
        parts.append(f"{counts['pass']} passed")
        summary = ", ".join(parts)
    if section is None:
        return SuiteResult(summary=summary)
    tree_end = next((i for i, line in enumerate(lines) if _SPEC_COUNT.match(line.strip())), section)
    leaves = _spec_failed_leaves(lines[:tree_end])
    found: list[Finding] = []
    for location, name, body in _spec_failures(lines[section + 1 :]):
        index = next((i for i, leaf in enumerate(leaves) if leaf[0][-1] == name), None)
        names, diagnostics = leaves.pop(index) if index is not None else ([name], [])
        entry = _TapEntry(names=names, fields=_spec_fields(location, body), diagnostics=diagnostics)
        found.append(_node_finding(entry, suite, root))
    return SuiteResult(findings=found, summary=summary)


def _spec_failed_leaves(lines: Sequence[str]) -> list[tuple[list[str], list[str]]]:
    """Each failed test in the tree, in order: its suites and name, and the lines printed just
    before it (a test file that could not load prints node's error there)."""

    leaves: list[tuple[list[str], list[str]]] = []
    stack: list[tuple[int, str]] = []
    printed: list[str] = []
    for line in lines:
        result = _SPEC_LINE.match(line)
        if not result:
            if line.strip():
                printed.append(f"# {line.rstrip()}")
            continue
        indent, mark, name = len(result.group("indent")), result.group("mark"), result.group("name")
        while stack and stack[-1][0] >= indent and stack[-1] != (indent, name):
            stack.pop()
        if mark == _SPEC_SUITE:
            stack.append((indent, name))
        elif stack and stack[-1] == (indent, name):
            stack.pop()  # the suite's own result closes it
        elif mark == _SPEC_FAILED and not result.group("directive"):
            leaves.append(([*(suite for _, suite in stack), name], printed))
        printed = []
    return leaves


def _spec_failures(lines: Sequence[str]) -> Iterator[tuple[str, str, list[str]]]:
    """The `failing tests:` section's entries: `test at <file:line:col>`, `<mark> <name>`, then the
    error indented below it."""

    location, name, body = "", "", list[str]()
    for line in lines:
        at = _SPEC_AT.match(line)
        start = _SPEC_LINE.match(line) if line.startswith(f"{_SPEC_FAILED} ") else None
        if at or start or (line and not line.startswith(" ")):
            if name:
                yield location, name, body
                location, name, body = "", "", []
            if at:
                location = at.group("location")
            elif start:
                name = start.group("name")
            continue
        if name:
            body.append(line[2:] if line.startswith("  ") else line.strip())
    if name:
        yield location, name, body


def _spec_fields(location: str, body: Sequence[str]) -> dict[str, list[str]]:
    """A spec entry's error, stack and `{ actual, expected, code }` as TAP's fields."""

    fields: dict[str, list[str]] = {"type": ["test"]}
    if location:
        fields["location"] = [location]
    message: list[str] = []
    frames: list[str] = []
    props: dict[str, str] = {}
    in_props = False
    for text in body:
        if in_props:
            if text.strip() == "}":
                in_props = False
            elif prop := _SPEC_PROP.match(text):
                props[prop.group("key")] = prop.group("value")
        elif text.startswith("    at "):
            frames.append(text.strip().removesuffix(" {"))
            in_props = text.rstrip().endswith(" {")
        elif frames:
            in_props = text.strip() == "{"
        else:
            message.append(text.rstrip())
    while message and not message[-1].strip():
        message.pop()
    header = _SPEC_ERROR.match(message[0]) if message else None
    if header:
        if header.group("name") != "Error":  # TAP names only an error of a kind of its own
            fields["name"] = [header.group("name")]
        message = [header.group("message"), *message[1:]]
    code = (header.group("code") if header else "") or props.get("code", "").strip("'")
    if code:
        fields["code"] = [code]
    if message:
        fields["error"] = [message[0]] if len(message) == 1 else ["", *message]
    fields["stack"] = frames
    for key in ("expected", "actual"):
        value = props.get(key, "")
        if value and not value.startswith(("{", "[")) and not value.endswith(("{", "[")):
            fields[key] = [value]  # one plain value; an object's diff is in the error above
    return fields


def _scalar(value: list[str] | None) -> str:
    if not value or len(value) != 1:
        return ""
    text = value[0].strip()
    if len(text) >= 2 and text[0] == text[-1] == "'":
        return text[1:-1].replace("''", "'")
    return text


def _node_finding(entry: _TapEntry, suite: TestSuite, root: Path) -> Finding:
    fields = entry.fields
    wd = workdir(root, suite)
    error_lines = [line.rstrip() for line in fields.get("error", [])]
    error = _scalar(fields.get("error")) or "\n".join(error_lines).strip()
    location = _scalar(fields.get("location"))
    loc = _FRAME.search(location) if location else None
    file = _rel(root, wd, loc.group("path")) if loc else ""
    line = int(loc.group("line")) if loc else None
    column = int(loc.group("col")) if loc else None
    # The failing line: the first frame of the stack in the test's own file.
    for frame_text in fields.get("stack", []):
        frame = _FRAME.search(frame_text)
        if frame and file and _rel(root, wd, frame.group("path")) == file:
            line, column = int(frame.group("line")), int(frame.group("col"))
            break
    name = " > ".join(entry.names)
    code = _scalar(fields.get("name")) or (
        "AssertionError" if _scalar(fields.get("code")) == "ERR_ASSERTION" else ""
    )
    is_file = (
        error == "test failed"
        and file
        and entry.names
        and entry.names[-1].endswith((".js", ".mjs", ".cjs", ".ts", ".mts", ".cts"))
    )
    if is_file:
        cause = next(
            (
                match.group("error")
                for raw in entry.diagnostics
                if (match := _NODE_ERROR_LINE.match(raw))
            ),
            "it exited with an error",
        )
        return Finding(
            id=f"node:{file}",
            tool="node",
            kind="test",
            severity="high",
            message=f"node could not load {file}: {cause}",
            file=file,
            output=tuple(raw.removeprefix("# ") for raw in entry.diagnostics)[-_MAX_OUTPUT_LINES:],
            fix=f"fix the import or syntax error so node can load {file}; none of its tests ran",
            verify=tuple(_verify_node(suite, file)),
        )
    expected = _scalar(fields.get("expected"))
    actual = _scalar(fields.get("actual"))
    lines = tuple(part for part in error.splitlines() if part.strip())
    compared = None
    if expected and actual and code == "AssertionError":
        # `Expected values to be strictly equal:` then `2 !== 3` say the comparison again.
        said = {f"{actual} !== {expected}", f"{actual} != {expected}"}
        restates = tuple(
            text
            for text in lines
            if text.strip() in said
            or (text.startswith("Expected values to be ") and text.endswith(":"))
        )
        if not any(text.strip() in said for text in restates):
            restates = ()
        compared = Comparison(expected=expected, got=actual, restates=restates)
    parts = [part.strip() for part in error.splitlines() if part.strip()]
    message = parts[0] if parts else "the test failed"
    if message.endswith(":") and len(parts) > 1 and len(parts[1]) <= 80:
        # `Expected values to be strictly equal:` says what failed on its next line.
        message = f"{message} {parts[1]}"
    return Finding(
        id=f"node:{file}::{name}",
        tool="node",
        kind="test",
        severity="high",
        message=message,
        file=file,
        line=line,
        column=column,
        code=code,
        symbol=name,
        source_line=source_line(root, file, line) if file else "",
        output=lines[-_MAX_OUTPUT_LINES:],
        fix=_fix(code, compared),
        verify=tuple(_verify_node(suite, file)),
        comparison=compared,
    )


def _verify_node(suite: TestSuite, file: str) -> list[str]:
    return ["node", "--test", file] if file else _verify_suite(suite, suite.argv()[-1])


def _fix(code: str, compared: Comparison | None) -> str:
    if compared is not None and compared.got_from:
        return f"make {compared.got_from} return {compared.expected}, or correct the expected value"
    if compared is not None:
        return (
            f"make the code give {compared.expected} instead of {compared.got}, "
            "or correct the expected value"
        )
    if code == "AssertionError":
        return "make the code return what the test expects, or correct the test if its expectation is wrong"
    return "read the failure above and fix its cause"


# --- cargo test ----------------------------------------------------------------------------------


def _read_cargo(
    output: str, suite: TestSuite, root: Path, wd: Path, command: Sequence[str]
) -> SuiteResult:
    lines = output.splitlines()
    found: list[Finding] = []
    index = 0
    while index < len(lines):
        block = _CARGO_BLOCK.match(lines[index])
        if not block:
            index += 1
            continue
        name = block.group("name")
        body: list[str] = []
        index += 1
        while index < len(lines) and not (
            _CARGO_BLOCK.match(lines[index]) or lines[index] == "failures:"
        ):
            body.append(lines[index])
            index += 1
        found.append(_cargo_finding(name, body, suite, root, wd, command))
    found += _read_rustc(lines, suite, root, wd, command)
    passed = failed = 0
    seen = False
    for line in lines:
        result = _CARGO_RESULT.match(line)
        if result:
            seen = True
            passed += int(result.group("passed"))
            failed += int(result.group("failed"))
    summary = ""
    if seen:
        summary = ", ".join(([f"{failed} failed"] if failed else []) + [f"{passed} passed"])
    return SuiteResult(findings=found, summary=summary)


_RUST_ASSERT_EQ = re.compile(r"^\s*(?:core::|std::)?assert_eq!\s*\((?P<args>.*)\)\s*;?\s*$")
# What `assert_eq!` printed for each side: `  left: 99.0` (Rust 1.73 and later) or
# `  left: \`99.0\`,` (before).
_RUST_SIDE = re.compile(r"^\s*(?P<side>left|right): (?P<value>.*?)\s*$")
_RUST_SCALAR = re.compile(
    r"""^(?:-?\d[\d_]*(?:\.\d[\d_]*)?(?:[eE][+-]?\d+)?(?:[iuf](?:8|16|32|64|128|size))?"""
    r"""|"(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)+'|true|false|None)$"""
)
_RUST_WRAPPERS = ("Some(", "Ok(", "Err(", "vec![", "[", "&[", "&")
_RUST_CLOSERS = {"(": ")", "[": "]", "{": "}"}


def _rust_arguments(text: str) -> list[str]:
    """The macro's arguments, split at the commas outside brackets and strings."""

    parts: list[str] = []
    depth, start, quote, index = 0, 0, "", 0
    while index < len(text):
        char = text[index]
        if quote:
            if char == "\\":
                index += 1
            elif char == quote:
                quote = ""
        elif char == '"':
            quote = char
        elif char in "([{":
            depth += 1
        elif char in ")]}":
            depth -= 1
        elif char == "," and depth == 0:
            parts.append(text[start:index].strip())
            start = index + 1
        index += 1
    parts.append(text[start:].strip())
    return [part for part in parts if part]


def _rust_expected(text: str) -> bool:
    """A side of `assert_eq!` the test wrote as what it expects: a literal (`90.0`, `"ab"`,
    `Some(3)`, `vec![1, 2]`, `&[]`) or a name starting with `expected` or `want`."""

    text = text.strip()
    if _RUST_SCALAR.match(text) or re.match(r"^(?:expected|want)\w*$", text):
        return True
    for opener in _RUST_WRAPPERS:
        if text.startswith(opener):
            inner = text[len(opener) :]
            if opener == "&":
                return bool(inner) and _rust_expected(inner)
            closer = _RUST_CLOSERS[opener[-1]]
            if not inner.endswith(closer):
                return False
            items = _rust_arguments(inner[: -len(closer)])
            return all(_rust_expected(item) for item in items)
    return False


def _cargo_comparison(source: str, message_lines: Sequence[str]) -> Comparison | None:
    """Expected and got for a failing `assert_eq!(got, expected)` whose one side is a literal."""

    call = _RUST_ASSERT_EQ.match(source)
    if call is None:
        return None
    arguments = _rust_arguments(call.group("args"))
    if len(arguments) < 2:
        return None
    printed: dict[str, str] = {}
    restates: list[str] = []
    for text in message_lines:
        side = _RUST_SIDE.match(text)
        if side and side.group("side") not in printed:
            printed[side.group("side")] = side.group("value").rstrip(",").strip("`")
            restates.append(text)
    if len(printed) != 2:
        return None
    left, right = arguments[0], arguments[1]
    if _rust_expected(right) and not _rust_expected(left):
        expected, got, got_from = printed["right"], printed["left"], left
    elif _rust_expected(left) and not _rust_expected(right):
        expected, got, got_from = printed["left"], printed["right"], right
    else:
        return None
    if not re.search(r"\w\s*(?:!\s*)?\(", got_from):
        got_from = ""  # a plain variable says nothing the values do not
    return Comparison(expected=expected, got=got, got_from=got_from, restates=tuple(restates))


def _cargo_source(root: Path, wd: Path, path: str) -> str:
    """Cargo may print paths relative to the parent workspace when run inside a member."""
    source = Path(path)
    if not source.is_absolute() and ".." not in source.parts and wd.is_relative_to(root):
        for parent in wd.parents:
            if not parent.is_relative_to(root):
                break
            candidate = parent / source
            if (
                candidate.is_relative_to(wd)
                and (parent / "Cargo.toml").is_file()
                and candidate.is_file()
            ):
                return _rel(root, parent, path)
    return _rel(root, wd, path)


def _cargo_finding(
    name: str, body: Sequence[str], suite: TestSuite, root: Path, wd: Path, command: Sequence[str]
) -> Finding:
    file, message_lines = "", list[str]()
    line: int | None = None
    column: int | None = None
    for index, text in enumerate(body):
        new = _CARGO_PANIC.match(text)
        old = None
        if new is None and text.startswith("thread '") and "' panicked at '" in text:
            # The message before Rust 1.73 can span lines; the place ends its last one.
            for end in range(index, min(index + _MAX_OUTPUT_LINES, len(body))):
                old = _CARGO_PANIC_OLD.match("\n".join(body[index : end + 1]))
                if old:
                    break
        match = new or old
        if not match:
            continue
        file = _cargo_source(root, wd, match.group("path"))
        line, column = int(match.group("line")), int(match.group("col"))
        if old:
            message_lines = old.group("message").splitlines()
            break
        for rest in body[index + 1 :]:
            if rest.startswith("note: run with `RUST_BACKTRACE") or rest.startswith(
                "stack backtrace:"
            ):
                break
            message_lines.append(rest.rstrip())
        break
    message_lines = [text for text in message_lines if text.strip()]
    message = message_lines[0].strip() if message_lines else "the test panicked"
    code = "assertion" if message.startswith("assertion") else "panic"
    where = f"{file}::" if file else ""
    source = source_line(root, file, line) if file else ""
    compared = _cargo_comparison(source, message_lines) if code == "assertion" else None
    return Finding(
        id=f"cargo:{where}{name}",
        tool="cargo",
        kind="test",
        severity="high",
        message=message,
        file=file,
        line=line,
        column=column,
        code=code,
        symbol=name,
        source_line=source,
        output=tuple(message_lines)[:_MAX_OUTPUT_LINES],
        comparison=compared,
        fix=_fix("AssertionError" if code == "assertion" else "", compared),
        verify=tuple(_verify_suite(suite, [*command, name, "--", "--exact"])),
    )


def _read_rustc(
    lines: Sequence[str], suite: TestSuite, root: Path, wd: Path, command: Sequence[str]
) -> list[Finding]:
    found: list[Finding] = []
    for index, text in enumerate(lines):
        error = _RUST_ERROR.match(text)
        if not error:
            continue
        arrow = next(
            (
                match
                for following in lines[index + 1 : index + 4]
                if (match := _RUST_ARROW.match(following))
            ),
            None,
        )
        if arrow is None:
            continue  # `error: could not compile ...` and other summaries name no place
        file = _cargo_source(root, wd, arrow.group("path"))
        line, column = int(arrow.group("line")), int(arrow.group("col"))
        code = error.group("code") or ""
        block = [text]
        for following in lines[index + 1 :]:
            if not following.strip() or _RUST_ERROR.match(following):
                break
            block.append(following.rstrip())
        found.append(
            Finding(
                id=f"rustc:{file}:{line}:{column}:{code}",
                tool="cargo",
                kind="type",
                severity="high",
                message=error.group("message"),
                file=file,
                line=line,
                column=column,
                code=code,
                source_line=source_line(root, file, line),
                output=tuple(block)[:_MAX_OUTPUT_LINES],
                fix="fix the compile error; no test in this crate ran",
                verify=tuple(_verify_suite(suite, [*command, "--no-run"])),
            )
        )
    return found


# --- go test -------------------------------------------------------------------------------------


_NO_SHUFFLE = re.compile(r"(?:flag provided but not defined|unknown flag): -(?:test\.)?shuffle\b")


@dataclass
class GoOrder:
    """Read two fresh runs of one Go suite. Only compare with a successful first run.

    Go's regular output has no list of the tests that passed: a package can still say 'ok'
    after a shuffle left out one of them. The JSON events include the package and test name.
    """

    suite: TestSuite
    root: Path
    rerun: str
    usual: dict[str, str] | None = None
    problem: SetupProblem | None = None
    failed: bool = False
    findings: list[Finding] = field(default_factory=list)

    @classmethod
    def for_suite(cls, suite: TestSuite, root: Path, rerun: str) -> GoOrder | None:
        # Never replace a project's own selection of tests or flags.
        if suite.ecosystem != "go" or suite.commands != ("go test ./...",):
            return None
        return cls(suite, root, rerun)

    def commands(self) -> list[list[str]]:
        return [
            ["go", "test", "-json", *go_tests.shuffle_args(seed)]
            for seed in (None, go_tests.FIRST_SHUFFLE_SEED)
        ]

    def read(self, stdout: str, stderr: str, exit_code: int | None) -> str:
        """Keep the ordinary diagnostics and return their text, never the full event stream."""

        wd = workdir(self.root, self.suite)
        module = _go_module(wd)
        text = go_tests.go_test_text(stdout)
        outcomes = go_tests.read_go_json(stdout, module)
        failed = sorted(key for key, status in outcomes.items() if status == "failed")
        ran = "passed" in outcomes.values()
        self.failed = bool(failed)
        if go_tests.offline_setup(stdout, stderr, module, outcomes, exit_code):
            self.problem = SetupProblem(
                "GOPROXY=off prevented Go module lookup. No tests ran in this package.",
                f"Restore the Go module cache for {self.suite.working_directory} "
                f"from a trusted source, then: {self.rerun}",
            )
            return text
        if self.usual is None:
            if not failed and exit_code == 0:
                if ran:
                    self.usual = outcomes
                else:
                    self._no_tests("usual", outcomes)
            return text

        output = f"{text}\n{stderr}"
        if exit_code and all(key.startswith("::") for key in failed) and _NO_SHUFFLE.search(output):
            # An older test binary can reject the flag and exit with a package failure.
            self.problem = SetupProblem(
                "go test does not support -shuffle", f"install Go 1.17 or newer, then: {self.rerun}"
            )
        elif any(key.startswith("::") for key in failed):
            # A package failed outside a test (e.g. a compiler error). This still blocks.
            return text
        elif failed:
            reasons = go_tests.read_go_failures(stdout, module)
            for key in failed:
                self._review(key, "failed", reasons.get(key, ""))
        elif exit_code:
            self.problem = suite_environment_problem(
                output, self.suite, exit_code, self.root, rerun=self.rerun
            ) or SetupProblem(
                f"the shuffled Go suite exited {exit_code} without reporting a failing test",
                self.rerun,
            )
        elif not ran:
            self._no_tests("shuffled", outcomes)
        else:
            self._compare(self.usual, outcomes)
            self._compare(outcomes, self.usual, usual=True)
        return text

    def _compare(self, ran: dict[str, str], other: dict[str, str], *, usual: bool = False) -> None:
        """Compare complete test IDs. Another subtest passing cannot cover a missing one."""

        for key, status in sorted(ran.items()):
            if status == "passed" and other.get(key) != "passed":
                self._review(key, "was skipped" if key in other else "was missing", usual=usual)

    def _no_tests(self, order: str, outcomes: dict[str, str]) -> None:
        reason = "skipped every test" if outcomes else "reported no test results"
        self.problem = SetupProblem(f"the {order} Go suite {reason}", self.rerun)

    def _review(self, key: str, status: str, evidence: str = "", *, usual: bool = False) -> None:
        directory, _, name = key.partition("::")
        failure = _GoFailure(name, 0, evidence.splitlines())
        item = _go_finding(
            failure, directory, self.suite, self.root, workdir(self.root, self.suite)
        )
        seed = go_tests.FIRST_SHUFFLE_SEED
        message = (
            f"{name} passed with shuffle seed {seed} and {status} in the usual order"
            if usual
            else f"The suite passed in its usual order. {name} {status} with shuffle seed {seed}"
        )
        # Filtering to just this test would omit the tests that may have left state behind.
        self.findings.append(
            replace(
                item,
                severity="medium",
                message=f"{message}: {item.message}" if evidence else message,
                fix="Check for shared state and restore it after each test",
                verify=tuple(_verify_suite(self.suite, self.commands()[0 if usual else 1])),
            )
        )


@dataclass
class _GoFailure:
    name: str
    indent: int
    lines: list[str] = field(default_factory=list)
    has_subtest_failure: bool = False


def _go_module(wd: Path) -> str:
    """The module path go.mod declares, or "" without one (package paths then stay as go
    printed them)."""

    try:
        text = (wd / "go.mod").read_text(encoding="utf-8")
    except OSError:
        return ""
    for line in text.splitlines():
        if line.startswith("module "):
            return line.split()[1].strip('"')
    return ""


def _go_package_dir(module: str, package: str) -> str:
    if module and package == module:
        return "."
    if module and package.startswith(module + "/"):
        return package[len(module) + 1 :]
    return "."


def _read_go(output: str, suite: TestSuite, root: Path, wd: Path) -> list[Finding]:
    module = _go_module(wd)
    lines = output.splitlines()
    found: list[Finding] = []
    pending: list[_GoFailure] = []
    open_failures: list[_GoFailure] = []
    build_package = ""
    for text in lines:
        header = _GO_BUILD_HEADER.match(text)
        if header:
            build_package = header.group("package").split(" ")[0]
            continue
        compile_error = go_tests.COMPILE_DIAGNOSTIC.match(text)
        if compile_error and build_package:
            found.append(_go_compile_finding(compile_error, suite, root, wd))
            continue
        failed = _GO_FAIL.match(text)
        if failed:
            indent = len(failed.group("indent"))
            failure = _GoFailure(name=failed.group("name"), indent=indent)
            open_failures = [item for item in open_failures if item.indent < indent]
            for parent in open_failures:
                parent.has_subtest_failure = True
            open_failures.append(failure)
            pending.append(failure)
            continue
        package_fail = _GO_PACKAGE_FAIL.match(text)
        package_ok = _GO_PACKAGE_OK.match(text)
        if package_fail or package_ok:
            package = (package_fail or package_ok).group("package")  # type: ignore[union-attr]
            directory = _go_package_dir(module, package)
            for failure in pending:
                if failure.has_subtest_failure and not any(
                    _GO_MESSAGE.match(x) for x in failure.lines
                ):
                    continue
                found.append(_go_finding(failure, directory, suite, root, wd))
            pending, open_failures, build_package = [], [], ""
            continue
        if not open_failures:
            continue
        if text.startswith(" "):
            # A test's log lines sit four spaces deeper than its `--- FAIL` line.
            depth = len(text) - len(text.lstrip(" "))
            owners = [item for item in open_failures if item.indent < depth]
            (owners or open_failures)[-1].lines.append(text)
        elif text.startswith(("\t", "panic:")):
            open_failures[-1].lines.append(text)
    for failure in pending:  # output cut off before the package line
        if not failure.has_subtest_failure:
            found.append(_go_finding(failure, ".", suite, root, wd))
    return found


def _go_finding(
    failure: _GoFailure, directory: str, suite: TestSuite, root: Path, wd: Path
) -> Finding:
    package_dir = wd / directory if directory != "." else wd
    file, line, message = "", None, ""
    output: list[str] = []
    for text in failure.lines:
        reported = _GO_MESSAGE.match(text)
        if reported and not file:
            file = _rel(root, package_dir, reported.group("file"))
            line = int(reported.group("line"))
            message = reported.group("message").strip()
        panic = _GO_PANIC.match(text.strip())
        if panic and not message:
            message = f"panic: {panic.group('message')}"
        frame = _GO_FRAME.match(text)
        if frame and not file:
            candidate = relative_path(frame.group("path"), root)
            if not candidate.startswith("/") and ":" not in candidate:
                file, line = candidate, int(frame.group("line"))
        if text.strip():
            output.append(text.strip())
    run_pattern = "/".join(f"^{_re2_escape(part)}$" for part in failure.name.split("/"))
    package_arg = "./" + directory if directory != "." else "."
    return Finding(
        id=f"go:{file or directory}::{failure.name}",
        tool="go",
        kind="test",
        severity="high",
        message=message or "the test failed",
        file=file,
        line=line,
        code="panic" if message.startswith("panic:") else "",
        symbol=failure.name,
        source_line=source_line(root, file, line) if file else "",
        output=tuple(output)[:_MAX_OUTPUT_LINES],
        fix=f"make {failure.name} pass: fix the code, or the test if its expectation is wrong",
        verify=tuple(_verify_suite(suite, ["go", "test", "-run", run_pattern, package_arg])),
    )


def _re2_escape(text: str) -> str:
    return re.sub(r"([\\.^$|?*+()\[\]{}])", r"\\\1", text)


def _go_compile_finding(match: re.Match[str], suite: TestSuite, root: Path, wd: Path) -> Finding:
    file = _rel(root, wd, match.group("path"))
    line, column = int(match.group("line")), int(match.group("col"))
    return Finding(
        id=f"go-build:{file}:{line}:{column}",
        tool="go",
        kind="type",
        severity="high",
        message=match.group("message"),
        file=file,
        line=line,
        column=column,
        source_line=source_line(root, file, line),
        output=(match.group(0),),
        fix="fix the compile error; no test in this package ran",
        verify=tuple(_verify_suite(suite, ["go", "vet", "./..."])),
    )


# --- tsc -----------------------------------------------------------------------------------------


def _read_tsc(
    output: str, suite: TestSuite, root: Path, wd: Path, command: Sequence[str]
) -> list[Finding]:
    found: list[Finding] = []
    seen: set[str] = set()
    for text in output.splitlines():
        error = _TSC_ERROR.match(text.strip())
        if not error:
            continue
        file = _rel(root, wd, error.group("path"))
        line = int(error.group("line") or error.group("line2"))
        column = int(error.group("col") or error.group("col2"))
        code = error.group("code")
        key = f"tsc:{file}:{line}:{column}:{code}"
        if key in seen:
            continue
        seen.add(key)
        found.append(
            Finding(
                id=key,
                tool="tsc",
                kind="type",
                severity="high",
                message=error.group("message"),
                file=file,
                line=line,
                column=column,
                code=code,
                source_line=source_line(root, file, line),
                output=(text.strip(),),
                fix="fix the type error TypeScript reports on that line",
                verify=tuple(_verify_suite(suite, command)),
            )
        )
    return found
