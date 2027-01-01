"""Rust for `verify change`: the facts of a file's `#[test]` functions, and `cargo test` runs.

Rust keeps unit tests in the source file (`#[cfg(test)] mod tests`) and integration tests in
`tests/`, so any `.rs` file can hold tests: its facts are those of its `#[test]` functions. A
test's assertions are its `assert!`, `assert_eq!`, `assert_ne!` (and `debug_` forms) and
`panic!` calls, `assert!(true)` excepted; a skip is `#[ignore]`. Lines inside a
`#[cfg(test)]` module are tests, not code to mutate. `cargo test` prints one line per test
(`test tests::adds ... ok`) under the target that ran it (`Running unittests src/lib.rs`), so
a test's id is `<target>::<test path>`.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .go_tests import write_junit

JsonObject = dict[str, Any]

# An attribute that makes the next fn a test: #[test], #[tokio::test], #[rstest] and the like.
_TEST_ATTR = re.compile(r"#\[\s*(?:\w+::)*(?:test|rstest)\s*(?:\([^\]]*\))?\s*\]")
_ATTR = re.compile(r"#\[[^\]]*\]")
_FN = re.compile(r"\b(?:pub(?:\([^)]*\))?\s+)?(?:async\s+)?fn\s+([A-Za-z_]\w*)\s*[<(]")
_ASSERTION = re.compile(r"(?<![\w!])(?:debug_)?(?:assert|assert_eq|assert_ne|panic)!\s*[\(\[{]")
_ALWAYS_TRUE = re.compile(r"\s*true\s*[,)]")
_CFG_TEST_MOD = re.compile(
    r"#\[\s*cfg\s*\(\s*test\s*\)\s*\]\s*(?:pub(?:\([^)]*\))?\s+)?mod\s+\w+\s*\{"
)
# A source path can contain spaces. Cargo ends the header with the executable in
# parentheses. Also accept a bare Rust path, but not a test printing "Running cleanup".
_RUNNING = re.compile(r"^\s*Running (?:unittests |tests? )?(?P<target>.+?)(?: \(.+\)|(?<=\.rs))$")
_DOC_TESTS = re.compile(r"^\s*Doc-tests\s+(?P<name>\S+)")
_LIBTEST = re.compile(r"^running (\d+) tests?(?: \(shuffle seed: (\d+)\))?$", re.M)
_RESULT = re.compile(
    r"^test (?P<name>.+?)(?: - should panic)? \.\.\. (?P<result>ok|FAILED|ignored)\b"
)
_FAILURE = re.compile(r"^---- (?P<name>.+) stdout ----$")
_OUTCOME = {"ok": "passed", "FAILED": "failed", "ignored": "skipped"}


def is_rust_test_file(path: str) -> bool:
    return path.endswith(".rs")


def mask(source: str) -> str:
    """`source` with comments, strings and char literals blanked (offsets and newlines kept)."""

    out = list(source)
    n = len(source)

    def blank(start: int, end: int) -> None:
        for k in range(start, min(end, n)):
            if out[k] != "\n":
                out[k] = " "

    i = 0
    while i < n:
        if source.startswith("//", i):
            end = source.find("\n", i)
            end = n if end < 0 else end
            blank(i, end)
            i = end
        elif source.startswith("/*", i):
            depth, k = 1, i + 2
            while k < n and depth:
                if source.startswith("/*", k):
                    depth, k = depth + 1, k + 2
                elif source.startswith("*/", k):
                    depth, k = depth - 1, k + 2
                else:
                    k += 1
            blank(i, k)
            i = k
        elif (raw := re.match(r'b?r(#*)"', source[i : i + 260])) and (
            i == 0 or not (source[i - 1].isalnum() or source[i - 1] == "_")
        ):
            close = '"' + raw.group(1)
            end = source.find(close, i + raw.end())
            end = n if end < 0 else end + len(close)
            blank(i + raw.end(), end - len(close))
            i = end
        elif source[i] == '"':
            k = i + 1
            while k < n and source[k] != '"':
                k += 2 if source[k] == "\\" else 1
            blank(i + 1, k)
            i = k + 1
        elif source[i] == "'" and (
            char := re.match(r"'(?:\\.|\\u\{[0-9a-fA-F]+\}|[^'\\\n])'", source[i : i + 12])
        ):
            blank(i + 1, i + char.end() - 1)
            i += char.end()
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


def _tests(source: str) -> list[JsonObject]:
    """Each `#[test]` function: its name, its attributes, its masked body and its text."""

    masked = mask(source)
    tests: list[JsonObject] = []
    for attr in _TEST_ATTR.finditer(masked):
        # The attributes from this one to the fn, then the fn itself.
        k = attr.end()
        attributes = [masked[attr.start() : attr.end()]]
        while True:
            gap = re.match(r"\s*", masked[k:])
            k += gap.end() if gap else 0
            more = _ATTR.match(masked, k)
            if not more:
                break
            attributes.append(more.group())
            k = more.end()
        fn = _FN.match(masked, k)
        if not fn:
            continue
        brace = masked.find("{", fn.end())
        close = _closing(masked, brace) if brace >= 0 else -1
        if close < 0:
            continue
        tests.append({"name": fn.group(1), "attributes": attributes,
                      "masked": masked[brace : close + 1], "text": source[fn.end(1) : close + 1]})  # fmt: skip
    return tests


def _assertions(masked_body: str) -> int:
    count = 0
    for match in _ASSERTION.finditer(masked_body):
        if match.group().startswith(("assert!", "debug_assert!")) and _ALWAYS_TRUE.match(
            masked_body, match.end()
        ):
            continue  # assert!(true) checks nothing
        count += 1
    return count


_EQ_MACRO = re.compile(r"(?<![\w!])(?:debug_)?assert_(?:eq|ne)!\s*[\(\[{]")
_TRUTH_MACRO = re.compile(r"(?<![\w!])(?:debug_)?assert!\s*\(")
_OPERATOR = re.compile(r"==|!=|<=|>=|(?<![<>=-])[<>](?![<>=])")


def _macro_arguments(masked: str, open_paren: int) -> str:
    depth = 0
    for index in range(open_paren, len(masked)):
        if masked[index] in "([{":
            depth += 1
        elif masked[index] in ")]}":
            depth -= 1
            if depth == 0:
                return masked[open_paren + 1 : index]
    return masked[open_paren + 1 :]


def _comparisons(masked_body: str) -> int:
    """Assertions that compare with an expected value: `assert_eq!`, `assert_ne!`, and
    `assert!` whose condition compares. `assert!(x.is_positive())` only checks truth."""

    count = len(_EQ_MACRO.findall(masked_body))
    for match in _TRUTH_MACRO.finditer(masked_body):
        if _OPERATOR.search(_condition(_macro_arguments(masked_body, match.end() - 1))):
            count += 1
    return count


def _condition(arguments: str) -> str:
    """`assert!`'s first argument: up to the first comma outside brackets (the rest is the
    message)."""

    depth = 0
    for index, char in enumerate(arguments):
        if char in "([{":
            depth += 1
        elif char in ")]}":
            depth -= 1
        elif char == "," and depth == 0:
            return arguments[:index]
    return arguments


def rust_test_facts(source: str) -> dict[str, JsonObject]:
    """{test name: {"assertions": n, "comparisons": n, "skips": n}} for every `#[test]`
    function in a file."""

    facts: dict[str, JsonObject] = {}
    for test in _tests(source):
        assertions = _assertions(test["masked"])
        facts[test["name"]] = {
            "assertions": assertions,
            "comparisons": min(_comparisons(test["masked"]), assertions),
            "skips": sum(1 for a in test["attributes"] if re.match(r"#\[\s*ignore\b", a)),
        }
    return facts


def rust_test_fingerprints(source: str) -> dict[str, str]:
    return {
        test["name"]: hashlib.sha256(" ".join(test["text"].split()).encode("utf-8")).hexdigest()
        for test in _tests(source)
    }


def test_module_lines(source: str) -> set[int]:
    """The line numbers inside `#[cfg(test)] mod ... { }` blocks: tests, not code to mutate."""

    masked = mask(source)
    lines: set[int] = set()
    for match in _CFG_TEST_MOD.finditer(masked):
        close = _closing(masked, match.end() - 1)
        if close < 0:
            continue
        first = masked.count("\n", 0, match.start()) + 1
        last = masked.count("\n", 0, close) + 1
        lines.update(range(first, last + 1))
    return lines


# --- running the tests ------------------------------------------------------------------


def read_cargo_output(text: str, *, include_doctests: bool = False) -> dict[str, str]:
    """Read the suite's outcomes. Only order checks also count tests in documentation."""

    outcomes: dict[str, str] = {}
    target = ""
    for line in text.splitlines():
        running = _RUNNING.match(line)
        if running:
            target = running.group("target")
            continue
        if _DOC_TESTS.match(line):
            target = line.strip() if include_doctests else ""
            continue
        if line.startswith("failures:"):
            # A failing test's captured output may itself look like test results.
            target = ""
            continue
        result = _RESULT.match(line)
        if result and target:
            outcomes[f"{target}::{result.group('name')}"] = _OUTCOME[result.group("result")]
    return outcomes


def read_cargo_failures(text: str) -> dict[str, str]:
    """{test id: what it printed} for each failing test (`---- name stdout ----` sections)."""

    failures: dict[str, str] = {}
    target, current = "", ""
    body: list[str] = []

    def flush() -> None:
        if current:
            failures[f"{target}::{current}"] = "\n".join(body).strip()

    for line in text.splitlines():
        running = _RUNNING.match(line)
        if running or _DOC_TESTS.match(line):
            flush()
            target = running.group("target") if running else line.strip()
            current, body = "", []
            continue
        header = _FAILURE.match(line)
        if header:
            flush()
            current, body = header.group("name"), []
        elif current and (line.startswith("failures:") or line.startswith("---- ")):
            flush()
            current, body = "", []
        elif current:
            body.append(line)
    flush()
    return failures


@dataclass
class WorkspaceTargets:
    """Expected target identities from Cargo metadata, independent of each test run."""

    packages: set[str] = field(default_factory=set)
    binaries: dict[tuple[str, str, str], str] = field(default_factory=dict)
    docs: dict[str, str] = field(default_factory=dict)

    def headers(self, cwd: Path, stdout: str, stderr: str) -> list[str]:
        """Link each Running line to its compiled test executable, never its position.

        Cargo prints src/lib.rs for multiple members. The compiler JSON records
        the package ID and the full executable path for each one.
        """

        built: dict[Path, str] = {}
        expected = dict(self.binaries)
        for line in stdout.splitlines():
            if not line.strip():
                continue
            event = json.loads(line)
            if event["reason"] == "build-finished":
                if event["success"] is not True:
                    raise ValueError("Cargo build did not finish successfully")
                break
            if event["reason"] != "compiler-artifact" or not event["profile"]["test"]:
                continue
            executable = Path(event["executable"]).resolve()
            target = event["target"]
            key = (event["package_id"], target["name"], target["src_path"])
            if executable in built or key not in expected:
                raise ValueError("duplicate or unexpected Cargo test executable")
            built[executable] = expected.pop(key)
        else:
            raise ValueError("no Cargo build completion record")

        headers = []
        docs = dict(self.docs)
        for line in _cargo_targets(stderr):
            if doc := _DOC_TESTS.match(line):
                label = docs.pop(doc[0].strip(), "")
            else:
                match = re.fullmatch(r"\s*Running .+? \((.+)\)", line)
                label = built.pop((cwd / match[1]).resolve(), "") if match else ""
            if not label:
                raise ValueError("unknown or repeated Cargo workspace target")
            headers.append(f"Running {label} (workspace)")
        if expected or built or docs:
            raise ValueError("missing Cargo workspace target")
        return headers


def _workspace_summaries(
    stdout: str, inventory: WorkspaceTargets, outcomes: Mapping[str, str]
) -> str:
    """A missing summary, skipped test or empty member leaves the order check incomplete."""

    active = {name.partition("/")[0] for name, state in outcomes.items() if state != "skipped"}
    if inactive := inventory.packages - active:
        return "No tests executed in Cargo workspace packages: " + ", ".join(sorted(inactive))
    for _, block in _libtest_blocks(stdout):
        lines = block.partition("\nfailures:")[0].splitlines()
        counts = Counter(m["result"] for line in lines if (m := _RESULT.match(line)))
        summaries = [line for line in block.splitlines() if line.startswith("test result: ")]
        state = "FAILED" if counts["FAILED"] else "ok"
        expected = (
            f"test result: {state}. {counts['ok']} passed; {counts['FAILED']} failed; "
            "0 ignored; 0 measured; 0 filtered out;"
        )
        if counts["ignored"] or len(summaries) != 1 or not summaries[0].startswith(expected):
            return "incomplete Cargo workspace summary or skipped test"
    return ""


def run_cargo_tests(
    *,
    workspace: Path,
    junit_path: Path,
    test_args: Sequence[str],
    timeout_seconds: int,
    environment: Mapping[str, str],
    output_tail_chars: int,
    isolate: Callable[[list[str]], list[str]] | None = None,
    fail_fast: bool = False,
    toolchain: str = "",
    check_order: bool = False,
    inventory: WorkspaceTargets | None = None,
) -> JsonObject:
    """Run `cargo test` (every test, unless `fail_fast`); the result has a pytest run's shape.
    `isolate` wraps the command to run it without network access (the crates must then be in
    cargo's cache)."""

    program = "rustup" if toolchain else "cargo"
    executable = shutil.which(program, path=environment.get("PATH"))
    prefix = ["run", toolchain, "cargo"] if toolchain else []
    args = [*prefix, "test", *([] if fail_fast else ["--no-fail-fast"]), *test_args]
    result: JsonObject = {
        "runner": "cargo",
        "command": " ".join(["cargo", "test", *test_args]),
        "exit_code": 127,
        "timed_out": False,
        "pytest_missing": False,
        "runner_missing": not executable,
        "counts": {"passed": 0, "failed": 0, "skipped": 0},
        "outcomes": {},
        "failures": {},
        "output_tail": "",
    }
    if check_order:
        result["argv"] = [program, *args]
    if not executable:
        result["output_tail"] = f"{program} is not installed"
        return result
    argv = [executable, *args]
    env = {**environment, "CARGO_TERM_COLOR": "never"}
    try:
        completed = subprocess.run(isolate(argv) if isolate else argv, cwd=workspace, env=env,
                                   capture_output=True, text=True, timeout=timeout_seconds,
                                   check=False, shell=False)  # fmt: skip
        result["exit_code"] = completed.returncode
        stdout, stderr = completed.stdout, completed.stderr
    except subprocess.TimeoutExpired as exc:
        result.update(exit_code=-1, timed_out=True)
        stdout, stderr = (
            part.decode("utf-8", errors="replace") if isinstance(part, bytes) else part or ""
            for part in (exc.stdout, exc.stderr)
        )
    problem = ""
    if inventory and result["timed_out"]:
        stderr_headers = ""
        problem = "timed out before completing the Cargo workspace"
    elif inventory:
        try:
            stderr_headers = "\n".join(inventory.headers(workspace, stdout, stderr))
        except (KeyError, TypeError, OSError, ValueError) as exc:
            stderr_headers = ""
            problem = f"Cannot verify Cargo workspace targets: {exc}"
    else:
        stderr_headers = stderr
    merged = merge_streams(stderr_headers, stdout)
    outcomes = read_cargo_output(merged, include_doctests=check_order)
    if check_order and not result["timed_out"]:
        seed = (
            test_args[test_args.index("--shuffle-seed") + 1]
            if "--shuffle-seed" in test_args
            else None
        )
        targets = _cargo_targets(stderr_headers)
        result["cargo_targets"] = targets
        problem = problem or _order_problem(targets, stdout, seed, outcomes)
        if inventory:
            problem = problem or _workspace_summaries(stdout, inventory, outcomes)
    if problem:
        outcomes = {}
        if inventory:
            result["environment_problem"] = problem
            if failure := workspace_failure(stdout):
                result["build_failure"] = failure
    write_junit(outcomes, junit_path)
    result["outcomes"] = outcomes
    result["failures"] = {
        test: why
        for test, why in read_cargo_failures(merged).items()
        if outcomes.get(test) == "failed"
    }
    result["counts"] = {key: sum(1 for v in outcomes.values() if v == key)
                        for key in ("passed", "failed", "skipped")}  # fmt: skip
    output = f"{stdout}\n{stderr}".strip()
    if problem:
        output = f"{output}\n{problem}"
    result["output_tail"] = output[-output_tail_chars:]
    if check_order:
        # The run log needs every target's seed and the order, including long suites.
        result["order_log"] = output
    return result


def _cargo_targets(stderr: str) -> list[str]:
    return [line for line in stderr.splitlines() if _RUNNING.match(line) or _DOC_TESTS.match(line)]


def _libtest_blocks(stdout: str) -> list[tuple[re.Match[str], str]]:
    """Keep a failed test's captured output in its block, even if it prints a test header."""

    headers = []
    captured = False
    for marker in re.finditer(r"^(?:running .*|failures:|test result: .*)$", stdout, re.M):
        line = marker[0]
        if line == "failures:":
            captured = True
        elif line.startswith("test result: "):
            captured = False
        elif not captured and (header := _LIBTEST.match(stdout, marker.start())):
            headers.append(header)
    ends = [h.start() for h in headers[1:]] + [len(stdout)]
    return [
        (header, stdout[header.start() : end]) for header, end in zip(headers, ends, strict=False)
    ]


def workspace_failure(stdout: str) -> str:
    """A named failure remains blocking even when a later summary is missing."""
    for line in stdout.splitlines():
        case = _RESULT.match(line)
        if line.startswith("test result: FAILED.") or (case and case["result"] == "FAILED"):
            return line
    return ""


def workspace_problem(stdout: str, stderr: str) -> str:
    """Check each libtest target separately. Members can all be named src/lib.rs."""
    blocks = _libtest_blocks(stdout)
    if not blocks or len(blocks) != len(_cargo_targets(stderr)):
        return "missing Cargo workspace target results"
    total = 0
    for header, block in blocks:
        lines = block.splitlines()
        results = [match for line in lines if (match := _RESULT.match(line))]
        count = len(results)
        if any(match["result"] != "ok" for match in results):
            return "a Cargo workspace test did not pass"
        summaries = [line for line in lines if line.startswith("test result: ")]
        expected = (
            f"test result: ok. {count} passed; 0 failed; 0 ignored; 0 measured; 0 filtered out;"
        )
        if (
            str(count) != header[1]
            or len({match["name"] for match in results}) != count
            or len(summaries) != 1
            or not summaries[0].startswith(expected)
        ):
            return "incomplete Cargo workspace test results"
        total += count
    return "" if total else "cargo test --workspace ran no tests"


def _order_problem(
    targets: list[str], stdout: str, seed: str | None, outcomes: Mapping[str, str]
) -> str:
    """libtest must confirm the requested order on every target, even a later binary."""

    blocks = _libtest_blocks(stdout)
    if len(targets) != len(blocks) or not blocks:
        return "cargo did not report a libtest header for every target"
    counts = Counter(name.partition("::")[0] for name in outcomes)
    for target, (header, block) in zip(targets, blocks, strict=True):
        if header[2] != seed:
            return f"{target.strip()} did not confirm " + (
                f"shuffle seed {seed}" if seed else "the original order"
            )
        running = _RUNNING.match(target)
        name = running["target"] if running else target.strip()
        lines = block.partition("\nfailures:")[0].splitlines()
        reported = sum(bool(_RESULT.match(line)) for line in lines)
        if reported != int(header[1]) or counts.pop(name, 0) != reported:
            return f"cargo did not report each test result for {name} exactly once"
    if counts:
        return "cargo reported results outside a known target"
    return ""


def merge_streams(stderr: str, stdout: str) -> str:
    """One text with each `Running <target>` line (stderr) before that target's block of test
    lines (stdout): cargo writes them to different streams, in the same order."""

    targets = _cargo_targets(stderr)
    if not targets and any(_RUNNING.match(line) for line in stdout.splitlines()):
        return stdout
    blocks = (block for _, block in _libtest_blocks(stdout))
    return "\n".join(f"{header}\n{block}" for header, block in zip(targets, blocks, strict=False))
