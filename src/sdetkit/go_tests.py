"""Go tests for `sdetkit verify change`: `go test -json`.

Test ids are `<package dir>::<TestName>` (subtests `<package dir>::<TestName>/<subtest>`), the
package directory relative to the module root and `.` for the root package, so the change's run,
the base's run and what the test files say compare by one name. A package that fails with no
failing test (its tests do not build, or it fails outside them) is reported as `::<package dir>`.

Test files are read with a small scanner, as for JavaScript: strings, runes and comments are
blanked, then each `func TestXxx(t *testing.T)` body is followed by its braces.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path, PurePosixPath
from typing import Any

from .junit import write_junit as write_junit

JsonObject = dict[str, Any]

# The fast checks try the first of the flakiness lane's reproducible orders.
FIRST_SHUFFLE_SEED = 2026
OFFLINE_LOOKUP = "module lookup disabled by GOPROXY=off"
COMPILE_DIAGNOSTIC = re.compile(
    r"^(?P<path>[^\s:]+\.go):(?P<line>\d+):(?P<col>\d+): (?P<message>.+)$"
)

_TEST_FUNC = re.compile(
    r"^func\s+(Test(?:[A-Z0-9_]\w*)?)\s*\(\s*\w+\s+\*\s*testing\.T\s*\)\s*\{", re.M
)
_HELPER_FUNC = re.compile(r"^func\s+([A-Za-z_]\w*)\s*\(", re.M)
# t.Error, t.Fatalf, b.Fail... and testify's assert.X / require.X.
_ASSERTION = re.compile(
    r"(?<![\w.])(?:(?!(?:fmt|errors|log)\b)\w+\s*\.\s*(?:Errorf?|Fatalf?|Fail|FailNow)"
    r"|(?:assert|require)\s*\.\s*[A-Z]\w*)"
    r"\s*\("
)
_ALWAYS_TRUE = re.compile(r"\s*\w+\s*,\s*true\s*[,)]")
_SKIP = re.compile(r"(?<![\w])\w+\s*\.\s*(?:Skip|Skipf|SkipNow)\s*\(")
# Checks that compare with an expected value: testify's Equal family, and a plain `if` whose
# condition compares (`if got != want {`, `if got := f(); got != want {`). NotNil, True and the
# like only check truth.
_COMPARING = re.compile(
    r"(?<![\w.])(?:assert|require)\s*\.\s*(?:Equal|EqualValues|Exactly|NotEqual|NotEqualValues|"
    r"Greater|GreaterOrEqual|Less|LessOrEqual|Len|Contains|NotContains|ElementsMatch|Subset|"
    r"InDelta|InEpsilon|JSONEq|YAMLEq|Regexp|ErrorIs|ErrorContains|EqualError|Same|IsType)f?\s*\("
    r"|\bif\s+[^{]*?(?:==|!=|<=|>=|(?<![<-])<(?![-=])|(?<![-=])>(?!=))[^{]*\{"
)


def is_go_test_file(path: str) -> bool:
    return path.endswith("_test.go") and "vendor" not in PurePosixPath(path).parts


def package_dir(path: str) -> str:
    """The directory of a Go file, as test ids name its package (`.` for the root)."""

    parent = PurePosixPath(path).parent.as_posix()
    return parent if parent not in {"", "."} else "."


def go_package_args(paths: Sequence[str]) -> list[str]:
    """`go test` package arguments for test files: their directories, as `./dir`."""

    return sorted(
        {"./" if package_dir(path) == "." else f"./{package_dir(path)}" for path in paths}
    )


def test_dependencies(
    workspace: Path, environment: Mapping[str, str], timeout_seconds: int = 300
) -> dict[str, set[str]] | None:
    """{directory of each package with tests: the module's package directories its test binary
    is built from}, from `go list -test` (which runs none of the code), or None when go list
    fails. A test that can reach a changed package is in one of the test binaries that list it."""

    go = shutil.which("go", path=environment.get("PATH"))
    if not go:
        return None
    try:
        completed = subprocess.run(
            [go, "list", "-test", "-f", '{{.ImportPath}}|{{join .Deps " "}}', "./..."],
            cwd=workspace,
            env=dict(environment),
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
            check=False,
            shell=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if completed.returncode != 0:
        return None
    module = _module_path(workspace)
    binaries: dict[str, set[str]] = {}
    for line in completed.stdout.splitlines():
        name, _, deps = line.partition("|")
        if not name.endswith(".test"):
            continue
        package = name[: -len(".test")]
        # A dependency rebuilt for the test binary reads `pkg [pkg.test]`.
        binaries[_dir_of(package, module)] = {
            _dir_of(dep.split(" ")[0], module)
            for dep in [package, *deps.split()]
            if dep.split(" ")[0] == module or dep.split(" ")[0].startswith(f"{module}/")
        }
    return binaries


def dependent_test_packages(binaries: Mapping[str, set[str]], path: str) -> list[str]:
    """`go test` arguments for the packages whose tests are built from `path`'s package."""

    changed = package_dir(path)
    return sorted(
        "./" if directory == "." else f"./{directory}"
        for directory, packages in binaries.items()
        if changed in packages
    )


# --- reading test files -----------------------------------------------------------------


def mask(source: str) -> str:
    """`source` with the inside of every string, rune and comment replaced by spaces."""

    out = list(source)
    i, n = 0, len(source)

    def blank(start: int, end: int) -> None:
        for k in range(start, min(end, n)):
            if out[k] != "\n":
                out[k] = " "

    while i < n:
        char = source[i]
        if source.startswith("//", i):
            end = source.find("\n", i)
            end = n if end < 0 else end
            blank(i, end)
            i = end
        elif source.startswith("/*", i):
            end = source.find("*/", i + 2)
            end = n if end < 0 else end + 2
            blank(i, end)
            i = end
        elif char == "`":
            end = source.find("`", i + 1)
            end = n if end < 0 else end
            blank(i + 1, end)
            i = end + 1
        elif char in "\"'":
            k = i + 1
            while k < n and source[k] != char and source[k] != "\n":
                k += 2 if source[k] == "\\" else 1
            blank(i + 1, k)
            i = k + 1
        else:
            i += 1
    return "".join(out)


def _closing(masked: str, open_index: int) -> int:
    depth = 0
    for k in range(open_index, len(masked)):
        if masked[k] == "{":
            depth += 1
        elif masked[k] == "}":
            depth -= 1
            if depth == 0:
                return k
    return -1


def _functions(source: str) -> tuple[list[JsonObject], dict[str, str]]:
    """The test functions of a file, and the bodies of its other top-level functions."""

    masked = mask(source)
    tests: list[JsonObject] = []
    for match in _TEST_FUNC.finditer(masked):
        close = _closing(masked, match.end() - 1)
        if close < 0:
            continue
        tests.append(
            {
                "name": match.group(1),
                "masked": masked[match.end() - 1 : close + 1],
                # The signature after the name and the body: what the test is, not what it is called.
                "text": source[match.end(1) : close + 1],
            }
        )
    helpers: dict[str, str] = {}
    for match in _HELPER_FUNC.finditer(masked):
        name = match.group(1)
        if name.startswith("Test") or name in helpers:
            continue
        brace = masked.find("{", match.end())
        close = _closing(masked, brace) if brace >= 0 else -1
        if close > 0:
            helpers[name] = masked[brace : close + 1]
    return tests, helpers


def _assertions(masked_body: str) -> int:
    count = 0
    for match in _ASSERTION.finditer(masked_body):
        # assert.True(t, true) checks nothing.
        if match.group(0).replace(" ", "").endswith(".True(") and _ALWAYS_TRUE.match(
            masked_body, match.end()
        ):
            continue
        count += 1
    return count


def go_test_facts(source: str) -> dict[str, JsonObject]:
    """{test name: {"assertions": n, "skips": n}} for every test function in a file."""

    tests, helpers = _functions(source)
    helper_counts: dict[str, int] = {}

    def with_helpers(body: str, seen: frozenset[str]) -> int:
        count = _assertions(body)
        for name, helper_body in helpers.items():
            if name in seen or not re.search(rf"(?<![\w.]){re.escape(name)}\s*\(", body):
                continue
            if name not in helper_counts:
                helper_counts[name] = with_helpers(helper_body, seen | {name})
            count += helper_counts[name]
        return count

    facts: dict[str, JsonObject] = {}
    for test in tests:
        assertions = with_helpers(test["masked"], frozenset())
        facts[test["name"]] = {
            "assertions": assertions,
            # Never more than the assertions (an `if` with no t.Error in it checks nothing).
            "comparisons": min(len(_COMPARING.findall(test["masked"])), assertions),
            "skips": len(_SKIP.findall(test["masked"])),
        }
    return facts


def go_test_fingerprints(source: str) -> dict[str, str]:
    tests, _ = _functions(source)
    return {
        test["name"]: hashlib.sha256(" ".join(test["text"].split()).encode("utf-8")).hexdigest()
        for test in tests
    }


# --- running the tests ------------------------------------------------------------------


def shuffle_args(seed: int | None) -> list[str]:
    """A fresh run of the full suite. Filtering a test out changes the seeded order."""

    return ["-count=1", *([f"-shuffle={seed}"] if seed is not None else []), "./..."]


def _module_path(workspace: Path) -> str:
    try:
        text = (workspace / "go.mod").read_text(encoding="utf-8")
    except OSError:
        return ""
    match = re.search(r"^module\s+(\S+)", text, re.M)
    return match.group(1).strip('"') if match else ""


def _dir_of(package: str, module: str) -> str:
    if module and package == module:
        return "."
    if module and package.startswith(f"{module}/"):
        return package[len(module) + 1 :]
    return package


def read_go_json(text: str, module: str) -> dict[str, str]:
    """One outcome per Go test ID, preserving failures across repetitions."""

    return _go_results(text, module)[0]


def _go_results(
    text: str, module: str
) -> tuple[dict[str, str], dict[str, dict[str, int]], set[str], set[str]]:
    """Logical outcomes, repeated attempts, unfinished tests and packages that failed to build."""

    outcomes: dict[str, str] = {}
    attempt_counts: dict[str, dict[str, int]] = {}
    running: set[str] = set()
    unfinished: set[str] = set()
    # The packages with a failing test: that test says why the package failed.
    with_failing_test: set[str] = set()
    failed_packages: list[str] = []
    build_failures: set[str] = set()
    for line in text.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict) or "Package" not in event:
            continue
        action = event.get("Action")
        directory = _dir_of(str(event["Package"]), module)
        test = event.get("Test")
        key = f"{directory}::{test}"
        if test and action == "run":
            if key in running:
                unfinished.add(key)
            running.add(key)
        elif test and action in {"pass", "fail", "skip"}:
            running.discard(key)
            if action == "fail":
                with_failing_test.add(directory)
            outcome = {"pass": "passed", "fail": "failed", "skip": "skipped"}[action]
            previous = outcomes.get(key)
            if previous is not None:
                # -count and -cpu reuse the same ID. A passing attempt cannot clear
                # an earlier failure or make an unexecuted attempt count as passed.
                counts = attempt_counts.setdefault(key, {previous: 1})
                counts[outcome] = counts.get(outcome, 0) + 1
                if previous == "failed" or outcome == "passed":
                    continue
            outcomes[key] = outcome
        elif not test and action == "fail":
            failed_packages.append(directory)
            # TestMain can exit unsuccessfully after every test passed. Only
            # FailedBuild distinguishes a build failure from such a test run.
            failed_build = event.get("FailedBuild")
            if isinstance(failed_build, str) and failed_build.strip():
                build_failures.add(directory)
    # A package that failed with no failing test did not build, or failed outside its tests:
    # before one ran (a crash), or after they passed (TestMain's exit code, a leak check, go
    # test's own -timeout, whose stopped test gets no event). It is a failure all the same.
    for directory in failed_packages:
        if directory not in with_failing_test:
            outcomes[f"::{directory}"] = "failed"
    unfinished.update(running)
    for key in unfinished:
        if outcomes.get(key) == "passed":
            del outcomes[key]
        # A stopped attempt is a package execution error, never an assertion
        # failure. Reuse the package ID when Go also reported a package failure.
        outcomes[f"::{key.split('::', 1)[0]}"] = "failed"
    return outcomes, attempt_counts, unfinished, build_failures


def go_test_text(text: str) -> str:
    """The text of a 'go test -json' run for the ordinary failure readers.

    Packages can print concurrently. Keep each one's output together, including compiler
    diagnostics. Before a test binary starts, Go also writes plain setup errors.
    """

    printed: dict[str, list[str]] = {}
    for line in text.splitlines(keepends=True):
        event = _event(line)
        if event.get("Action") in {"output", "build-output"}:
            package = str(event.get("Package") or event.get("ImportPath") or "")
            printed.setdefault(package, []).append(str(event.get("Output", "")))
        elif not event.get("Action"):
            printed.setdefault("", []).append(line)
    return "\n".join("".join(lines) for lines in printed.values())


# The lines go test writes around a test's own output.
_FRAME = re.compile(r"^\s*(?:=== (?:RUN|PAUSE|CONT|NAME)|--- (?:FAIL|PASS|SKIP)):?\s")


def read_go_failures(text: str, module: str, *, stderr: str = "") -> dict[str, str]:
    """{test id: what it printed} for the failed tests, and the compiler's errors for a package
    that did not build, from `go test -json` output."""

    printed: dict[str, list[str]] = {}
    failed_output: dict[str, list[str]] = {}
    build: dict[str, list[str]] = {}
    failed: dict[str, str] = {}
    for line in text.splitlines():
        event = _event(line)
        action = event.get("Action")
        if action == "build-output":
            build.setdefault(str(event.get("ImportPath")), []).append(str(event.get("Output", "")))
            continue
        if "Package" not in event:
            continue
        directory = _dir_of(str(event["Package"]), module)
        test = event.get("Test")
        key = f"{directory}::{test}" if test else f"::{directory}"
        if action == "output":
            printed.setdefault(key, []).append(str(event.get("Output", "")))
        elif action == "fail":
            failed[key] = str(event.get("FailedBuild") or "")
            failed_output.setdefault(key, []).extend(printed.pop(key, []))
        elif action in {"run", "pass", "skip"}:
            printed.pop(key, None)
    # Before Go emitted build-output events, compiler errors went to stderr,
    # grouped under "# import/path [import/path.test]". Keep packages separate.
    diagnostics: dict[str, list[str]] = {}
    package = ""
    for line in stderr.splitlines(keepends=True):
        if line.startswith("# "):
            package = _dir_of(line.split()[1], module) if line[2:].strip() else ""
        elif package:
            diagnostics.setdefault(f"::{package}", []).append(line)
    failures: dict[str, str] = {}
    for key, failed_build in failed.items():
        lines = build.get(failed_build, []) or diagnostics.get(key) or failed_output[key]
        why = "".join(line for line in lines if not _FRAME.match(line)).strip()
        if why:
            failures[key] = why
    return failures


def offline_setup(
    stdout: str, stderr: str, module: str, outcomes: Mapping[str, str], exit_code: int | None
) -> bool:
    """Recognize a Go package blocked only by unavailable imports in offline mode."""
    if exit_code != 1 or outcomes != {"::.": "failed"}:
        return False
    if not module or OFFLINE_LOOKUP not in stdout:
        return False
    if any(
        not re.fullmatch(r"go: downloading \S+ \S+", line) for line in stderr.splitlines() if line
    ):
        return False

    # Check the actual build events. Test output can quote these diagnostics, and
    # flattening the stream would lose interrupted tests or other package failures.
    try:
        events = [json.loads(line) for line in stdout.splitlines() if line.strip()]
    except ValueError:
        return False
    if (
        len(events) < 6
        or len(events) % 3
        or any(
            not isinstance(e, dict)
            or "Test" in e
            or (e.get("Output") and e.get("Action") not in ("build-output", "output"))
            for e in events
        )
    ):
        return False
    package = events[-3:]
    if (
        [e.get("Action") for e in package] != ["start", "output", "fail"]
        or any(e.get("Package") != module for e in package)
        or package[1].get("Output") != f"FAIL\t{module} [setup failed]\n"
    ):
        return False

    # Each missing import has its own header, compiler diagnostic and build-fail.
    imports: set[str] = set()
    for index in range(0, len(events) - 3, 3):
        header, diagnostic, failure = events[index : index + 3]
        path = header.get("ImportPath")
        match = COMPILE_DIAGNOSTIC.fullmatch(str(diagnostic.get("Output", "")).removesuffix("\n"))
        if (
            not isinstance(path, str)
            or not path
            or path in imports
            or diagnostic.get("ImportPath") != path
            or failure.get("ImportPath") != path
            or header.get("Action") != "build-output"
            or diagnostic.get("Action") != "build-output"
            or failure.get("Action") != "build-fail"
            or header.get("Output") != f"# {module}\n"
            or not match
            or match["message"] != OFFLINE_LOOKUP
        ):
            return False
        imports.add(path)
    failed = package[2].get("FailedBuild")
    return isinstance(failed, str) and failed in imports


def run_go_tests(
    *,
    workspace: Path,
    junit_path: Path,
    test_args: Sequence[str],
    timeout_seconds: int,
    environment: Mapping[str, str],
    output_tail_chars: int,
    isolate: Callable[[list[str]], list[str]] | None = None,
    cover_profile: Path | None = None,
    fail_fast: bool = False,
    check_order: bool = False,
) -> JsonObject:
    """Run `go test -json`; the result has the same shape as a pytest run's. `isolate` wraps
    the command, to run it without network access (modules must then be in the module cache).
    `cover_profile` records coverage there, of every package of the module (`-coverpkg=./...`),
    so code a test in another package runs counts too. `fail_fast` stops a package at its
    first failing test. For order checks, a confirmed build failure prevents comparing orders,
    and a proven offline setup failure is missing evidence, not a failed test."""

    go = shutil.which("go", path=environment.get("PATH"))
    args = list(test_args) or ["./..."]
    result: JsonObject = {
        "runner": "go",
        "command": " ".join(["go", "test", *args]),
        "exit_code": 127,
        "timed_out": False,
        "pytest_missing": False,
        "runner_missing": not go,
        "counts": {"passed": 0, "failed": 0, "skipped": 0},
        "outcomes": {},
        "failures": {},
        "output_tail": "",
    }
    if not go:
        result["output_tail"] = "go is not installed"
        return result
    try:
        cover = [f"-coverprofile={cover_profile}", "-coverpkg=./..."] if cover_profile else []
        argv = [go, "test", "-json", *(["-failfast"] if fail_fast else []), *cover, *args]
        completed = subprocess.run(
            isolate(argv) if isolate else argv,
            cwd=workspace,
            env=dict(environment),
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
            check=False,
            shell=False,
        )
        result["exit_code"] = completed.returncode
        stdout, stderr = completed.stdout, completed.stderr
    except subprocess.TimeoutExpired as exc:
        result.update(exit_code=-1, timed_out=True)
        stdout, stderr = (
            part.decode("utf-8", errors="replace") if isinstance(part, bytes) else part or ""
            for part in (exc.stdout, exc.stderr)
        )
    module = _module_path(workspace)
    outcomes, attempt_counts, unfinished, build_failures = _go_results(stdout, module)
    if check_order and build_failures:
        if offline_setup(stdout, stderr, module, outcomes, result["exit_code"]):
            # The only outcome is Go's package setup marker. No test ran.
            outcomes = {}
            result["environment_problem"] = (
                "GOPROXY=off prevented Go module lookup. Restore the Go module cache "
                "from a trusted source and retry."
            )
        else:
            result["build_failure"] = "Go could not build: " + ", ".join(sorted(build_failures))
    if attempt_counts:
        result["attempt_counts"] = attempt_counts
    errors = {f"::{key.split('::', 1)[0]}" for key in unfinished}
    if unfinished:
        result["unfinished_tests"] = sorted(unfinished)
        result["execution_errors"] = sorted(errors)
        if result["exit_code"] == 0:
            result["junit_error"] = "unfinished Go test attempts: " + ", ".join(sorted(unfinished))
    write_junit(outcomes, junit_path, errors=errors)
    output = "\n".join(
        str(event.get("Output", ""))
        for event in map(_event, stdout.splitlines())
        if event.get("Action") in {"output", "build-output"}
    )
    result["outcomes"] = outcomes
    result["failures"] = {
        test: why
        for test, why in read_go_failures(stdout, module, stderr=stderr).items()
        if outcomes.get(test) == "failed"
    }
    result["counts"] = {
        key: sum(1 for value in outcomes.values() if value == key)
        for key in ("passed", "failed", "skipped")
    }
    result["output_tail"] = f"{output}\n{stderr}".strip()[-output_tail_chars:]
    return result


def _event(line: str) -> JsonObject:
    try:
        event = json.loads(line)
    except ValueError:
        return {}
    return event if isinstance(event, dict) else {}
