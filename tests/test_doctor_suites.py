"""`sdetkit doctor` runs every test suite the repository has, not only pytest.

On tj/commander.js (node --test), dtolnay/semver (cargo test) and google/uuid (go test) doctor
ran nothing and said "no tool checked this project: no tests, and no ruff or mypy
configuration", while `gate fast` found and ran each suite. Doctor now runs the suites `gate fast`
runs and reads their runners' output: each failing test with its file and line, compile and
TypeScript errors with theirs, and a suite that could not run here as not run, with why.

The reader tests use output the runners really printed (node 22, cargo 1.75); Go's is its
documented format. The end-to-end tests run node and cargo where they are installed.
"""

from __future__ import annotations

import json
import re
import shlex
import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest

from sdetkit import doctor, doctor_tools
from sdetkit.doctor_tools import NO_TOOLS_ENV
from sdetkit.findings import Finding
from sdetkit.repo_model import TestSuite as Suite  # a `Test*` name would be collected
from sdetkit.repo_model import build_repo_model
from sdetkit.suite_readers import (
    read_suite_output,
    suite_environment_problem,
    suite_setup_problem,
)

JS = Suite("javascript_typescript", ".", ("npm test",))
RUST = Suite("rust", ".", ("cargo test",))
GO = Suite("go", ".", ("go test ./...",))

# node 22 `node --test` (TAP, as it prints when not on a terminal), from tj/commander.js with two
# planted test files; stack frames inside node itself are left out.
NODE_TAP = """# node:internal/modules/package_json_reader:314
#   throw new ERR_MODULE_NOT_FOUND(packageName, fileURLToPath(base), null);
#         ^
# Error [ERR_MODULE_NOT_FOUND]: Cannot find package 'nope-not-installed' imported from {root}/tests/zz-broken.test.js
#   code: 'ERR_MODULE_NOT_FOUND'
# }
# Node.js v22.22.3
# Subtest: tests/zz-broken.test.js
not ok 110 - tests/zz-broken.test.js
  ---
  duration_ms: 878.197799
  type: 'test'
  location: '{root}/tests/zz-broken.test.js:1:1'
  failureType: 'testCodeFailure'
  exitCode: 1
  signal: ~
  error: 'test failed'
  code: 'ERR_TEST_FAILURE'
  ...
# Subtest: planted
    # Subtest: adds
    not ok 1 - adds
      ---
      duration_ms: 1.227545
      type: 'test'
      location: '{root}/tests/zz-planted.test.js:5:3'
      failureType: 'testCodeFailure'
      error: |-
        Expected values to be strictly equal:

        2 !== 3

      code: 'ERR_ASSERTION'
      name: 'AssertionError'
      expected: 3
      actual: 2
      operator: 'strictEqual'
      stack: |-
        TestContext.<anonymous> (file://{root}/tests/zz-planted.test.js:6:12)
      ...
    # Subtest: throws
    not ok 2 - throws
      ---
      duration_ms: 0.108539
      type: 'test'
      location: '{root}/tests/zz-planted.test.js:8:3'
      failureType: 'testCodeFailure'
      error: 'boom'
      code: 'ERR_TEST_FAILURE'
      stack: |-
        TestContext.<anonymous> (file://{root}/tests/zz-planted.test.js:9:11)
      ...
    # Subtest: nested
        # Subtest: deep
        not ok 1 - deep
          ---
          duration_ms: 1.878176
          type: 'test'
          location: '{root}/tests/zz-planted.test.js:12:5'
          failureType: 'testCodeFailure'
          error: |-
            Expected values to be strictly deep-equal:
            + actual - expected

              {
            +   a: 1
            -   a: 2
              }

          code: 'ERR_ASSERTION'
          name: 'AssertionError'
          expected:
            a: 2
          actual:
            a: 1
          operator: 'deepStrictEqual'
          stack: |-
            TestContext.<anonymous> (file://{root}/tests/zz-planted.test.js:13:14)
          ...
        1..1
    not ok 3 - nested
      ---
      duration_ms: 2.078304
      type: 'suite'
      location: '{root}/tests/zz-planted.test.js:11:3'
      failureType: 'subtestsFailed'
      error: '1 subtest failed'
      code: 'ERR_TEST_FAILURE'
      ...
    # Subtest: later
    not ok 4 - later # TODO
      ---
      duration_ms: 0.1
      type: 'test'
      location: '{root}/tests/zz-planted.test.js:16:3'
      failureType: 'testCodeFailure'
      error: 'not yet'
      code: 'ERR_TEST_FAILURE'
      ...
    1..4
not ok 138 - planted
  ---
  duration_ms: 4.325306
  type: 'suite'
  location: '{root}/tests/zz-planted.test.js:4:1'
  failureType: 'subtestsFailed'
  error: '3 subtests failed'
  code: 'ERR_TEST_FAILURE'
  ...
# Subtest: top level fails
not ok 139 - top level fails
  ---
  duration_ms: 0.374406
  type: 'test'
  location: '{root}/tests/zz-planted.test.js:18:1'
  failureType: 'testCodeFailure'
  error: 'top level message'
  code: 'ERR_ASSERTION'
  name: 'AssertionError'
  expected: true
  actual: false
  operator: '=='
  stack: |-
    TestContext.<anonymous> (file://{root}/tests/zz-planted.test.js:19:10)
  ...
1..139
# tests 1435
# suites 193
# pass 1430
# fail 5
# cancelled 0
# skipped 0
# todo 0
# duration_ms 5356.801987
"""

PLANTED_TEST = """import { test, describe } from 'node:test';
import assert from 'node:assert/strict';

describe('planted', () => {
  test('adds', () => {
    assert.strictEqual(1 + 1, 3);
  });
  test('throws', () => {
    throw new Error('boom');
  });
  describe('nested', () => {
    test('deep', () => {
      assert.deepStrictEqual({ a: 1 }, { a: 2 });
    });
  });
});

test('top level fails', () => {
  assert.ok(false, 'top level message');
});
"""

# The same run with node 22 `node --test --test-reporter=spec`, the default reporter from Node 23:
# the start of its tree of results, the counts and its `failing tests:` section.
NODE_SPEC = """✔ a passing test (0.5ms)
node:internal/modules/package_json_reader:314
  throw new ERR_MODULE_NOT_FOUND(packageName, fileURLToPath(base), null);
        ^

Error [ERR_MODULE_NOT_FOUND]: Cannot find package 'nope-not-installed' imported from {root}/tests/zz-broken.test.js
    at Object.getPackageJSONURL (node:internal/modules/package_json_reader:314:9)
    at packageResolve (node:internal/modules/esm/resolve:768:81)
    at ModuleJob._link (node:internal/modules/esm/module_job:182:49) {
  code: 'ERR_MODULE_NOT_FOUND'
}

Node.js v22.22.3
✖ tests/zz-broken.test.js (51.327351ms)
▶ planted
  ✖ adds (1.187395ms)
  ✖ throws (0.131998ms)
  ▶ nested
    ✖ deep (2.270249ms)
  ✖ nested (2.495456ms)
✖ planted (4.759817ms)
✖ top level fails (0.213627ms)
ℹ tests 1435
ℹ suites 193
ℹ pass 1430
ℹ fail 5
ℹ cancelled 0
ℹ skipped 0
ℹ todo 0
ℹ duration_ms 2875.275814

✖ failing tests:

test at tests/zz-broken.test.js:1:1
✖ tests/zz-broken.test.js (51.327351ms)
  'test failed'

test at tests/zz-planted.test.js:5:3
✖ adds (1.187395ms)
  AssertionError [ERR_ASSERTION]: Expected values to be strictly equal:

  2 !== 3

      at TestContext.<anonymous> (file://{root}/tests/zz-planted.test.js:6:12)
      at Test.runInAsyncScope (node:async_hooks:214:14)
      at Array.map (<anonymous>) {
    generatedMessage: true,
    code: 'ERR_ASSERTION',
    actual: 2,
    expected: 3,
    operator: 'strictEqual',
    diff: 'simple'
  }

test at tests/zz-planted.test.js:8:3
✖ throws (0.131998ms)
  Error: boom
      at TestContext.<anonymous> (file://{root}/tests/zz-planted.test.js:9:11)
      at Test.runInAsyncScope (node:async_hooks:214:14)

test at tests/zz-planted.test.js:12:5
✖ deep (2.270249ms)
  AssertionError [ERR_ASSERTION]: Expected values to be strictly deep-equal:
  + actual - expected

    {
  +   a: 1
  -   a: 2
    }

      at TestContext.<anonymous> (file://{root}/tests/zz-planted.test.js:13:14)
      at Test.runInAsyncScope (node:async_hooks:214:14)
      at Array.map (<anonymous>) {
    generatedMessage: true,
    code: 'ERR_ASSERTION',
    actual: { a: 1 },
    expected: { a: 2 },
    operator: 'deepStrictEqual',
    diff: 'simple'
  }

test at tests/zz-planted.test.js:18:1
✖ top level fails (0.213627ms)
  AssertionError [ERR_ASSERTION]: top level message
      at TestContext.<anonymous> (file://{root}/tests/zz-planted.test.js:19:10)
      at Test.runInAsyncScope (node:async_hooks:214:14)
      at async startSubtestAfterBootstrap (node:internal/test_runner/harness:296:3) {
    generatedMessage: false,
    code: 'ERR_ASSERTION',
    actual: false,
    expected: true,
    operator: '==',
    diff: 'simple'
  }
"""

# cargo 1.75 `cargo test` on a library crate with two failing unit tests.
CARGO_OUTPUT = """   Compiling shop v0.1.0 ({root})
    Finished test [unoptimized + debuginfo] target(s) in 7.77s
     Running unittests src/lib.rs (target/debug/deps/shop-e3254f1a8a97a84c)

running 3 tests
test tests::total_with_discount ... FAILED
test tests::total_without_discount ... ok
test tests::panics_with_message ... FAILED

failures:

---- tests::total_with_discount stdout ----
thread 'tests::total_with_discount' panicked at src/lib.rs:12:9:
assertion `left == right` failed
  left: 99.0
 right: 90.0
note: run with `RUST_BACKTRACE=1` environment variable to display a backtrace

---- tests::panics_with_message stdout ----
thread 'tests::panics_with_message' panicked at src/lib.rs:22:9:
cart is empty


failures:
    tests::panics_with_message
    tests::total_with_discount

test result: FAILED. 1 passed; 2 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.01s

error: test failed, to rerun pass `--lib`
"""

CARGO_LIB = """pub fn total(prices: &[f64], discount: f64) -> f64 {
    let subtotal: f64 = prices.iter().sum();
    subtotal - subtotal * discount / 10.0
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn total_with_discount() {
        assert_eq!(total(&[100.0], 0.1), 90.0);
    }

    #[test]
    fn total_without_discount() {
        assert_eq!(total(&[1.0, 2.0], 0.0), 3.0);
    }

    #[test]
    fn panics_with_message() {
        panic!("cart is empty");
    }
}
"""

# `go test ./...`: failing tests and subtests, a panic, a passing package and one that does not
# build.
GO_OUTPUT = """--- FAIL: TestTotal (0.00s)
    cart_test.go:9: total([100], 0.1) = 99, want 90
--- FAIL: TestCount (0.00s)
    --- FAIL: TestCount/empty_list (0.00s)
        cart_test.go:21: count([]) = 1, want 0
    --- FAIL: TestCount/two.items (0.00s)
        cart_test.go:21: count([a b]) = 3, want 2
FAIL
FAIL\texample.com/shop\t0.003s
--- FAIL: TestParse (0.00s)
panic: runtime error: index out of range [3] with length 3 [recovered]
\tpanic: runtime error: index out of range [3] with length 3

goroutine 7 [running]:
testing.tRunner.func1.2({0x10a1e40, 0xc000018030})
\t/usr/local/go/src/testing/testing.go:1631 +0x24a
example.com/shop/parse.Parse(...)
\t{root}/parse/parse.go:12
example.com/shop/parse.TestParse(0xc0000a4680?)
\t{root}/parse/parse_test.go:8 +0x1e
FAIL\texample.com/shop/parse\t0.004s
ok  \texample.com/shop/util\t0.002s
# example.com/shop/broken [example.com/shop/broken.test]
broken/broken_test.go:7:2: undefined: Missing
FAIL\texample.com/shop/broken [build failed]
FAIL
"""

# dtolnay/semver with cargo 1.75: a dependency needs a newer cargo.
CARGO_TOO_OLD = """error: failed to parse manifest at `/home/u/.cargo/registry/src/index.crates.io-6f17d22bba15001f/clap_lex-1.1.2/Cargo.toml`

Caused by:
  feature `edition2024` is required

  The package requires the Cargo feature called `edition2024`, but that feature is not stabilized in this version of Cargo (1.75.0).
"""


def _write(root: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return root


def _read(output: str, suite: Suite, root: Path, exit_code: int = 1):  # noqa: ANN202
    text = output.replace("{root}", root.as_posix())
    command = suite.argv()[-1]
    return read_suite_output(text, suite=suite, root=root, exit_code=exit_code, command=command)


# --- node --test --------------------------------------------------------------------------------


def test_node_test_failures_are_findings_with_their_line_and_what_they_compared(
    tmp_path: Path,
) -> None:
    _write(tmp_path, {"tests/zz-planted.test.js": PLANTED_TEST})

    result = _read(NODE_TAP, JS, tmp_path)

    assert result.summary == "5 failed, 1430 passed"
    assert [(item.id, item.location_text()) for item in result.findings] == [
        ("node:tests/zz-broken.test.js", "tests/zz-broken.test.js"),
        ("node:tests/zz-planted.test.js::planted > adds", "tests/zz-planted.test.js:6:12"),
        ("node:tests/zz-planted.test.js::planted > throws", "tests/zz-planted.test.js:9:11"),
        (
            "node:tests/zz-planted.test.js::planted > nested > deep",
            "tests/zz-planted.test.js:13:14",
        ),
        ("node:tests/zz-planted.test.js::top level fails", "tests/zz-planted.test.js:19:10"),
    ]
    broken, adds, throws, deep, top = result.findings
    assert broken.message == (
        "node could not load tests/zz-broken.test.js: Error [ERR_MODULE_NOT_FOUND]: Cannot find "
        f"package 'nope-not-installed' imported from {tmp_path.as_posix()}/tests/zz-broken.test.js"
    )
    assert adds.message == "Expected values to be strictly equal: 2 !== 3"
    assert adds.source_line == "assert.strictEqual(1 + 1, 3);"
    assert adds.comparison is not None and adds.comparison.text() == "expected 3, got 2"
    # The text report leaves out node's own lines that say the same thing again.
    assert adds.comparison.restates == ("Expected values to be strictly equal:", "2 !== 3")
    assert adds.fix == "make the code give 3 instead of 2, or correct the expected value"
    assert adds.verify == ("node", "--test", "tests/zz-planted.test.js")
    assert (throws.message, throws.comparison) == ("boom", None)
    # An object is not one value: the diff in the output says what differs.
    assert deep.comparison is None
    assert "+   a: 1" in deep.output
    assert top.comparison is not None and top.comparison.text() == "expected true, got false"
    assert top.comparison.restates == ()  # its message says more than the comparison
    assert {item.kind for item in result.findings} == {"test"}


def _same(item: Finding) -> tuple[object, ...]:
    compared = item.comparison.text() if item.comparison else None
    return (item.id, item.location_text(), item.message, item.code, compared, item.verify)


def test_node_s_spec_reporter_reads_as_its_tap_output_does(tmp_path: Path) -> None:
    _write(tmp_path, {"tests/zz-planted.test.js": PLANTED_TEST})

    spec = _read(NODE_SPEC, JS, tmp_path)
    tap = _read(NODE_TAP, JS, tmp_path)

    assert spec.summary == tap.summary == "5 failed, 1430 passed"
    assert [_same(item) for item in spec.findings] == [_same(item) for item in tap.findings]
    broken, adds, _, deep, _ = spec.findings
    assert "Error [ERR_MODULE_NOT_FOUND]" in broken.message
    assert adds.source_line == "assert.strictEqual(1 + 1, 3);"
    assert adds.comparison is not None
    assert adds.comparison.restates == ("Expected values to be strictly equal:", "2 !== 3")
    assert "+   a: 1" in deep.output and deep.comparison is None


def test_colours_a_ci_system_forces_do_not_hide_node_s_failures(tmp_path: Path) -> None:
    _write(tmp_path, {"tests/zz-planted.test.js": PLANTED_TEST})
    coloured = re.sub(
        r"^( *)([\u2716\u25b6\u2714])", "\\1\x1b[31m\\2\x1b[39m", NODE_SPEC, flags=re.M
    )

    result = _read(coloured, JS, tmp_path)

    assert [_same(item) for item in result.findings] == [
        _same(item) for item in _read(NODE_SPEC, JS, tmp_path).findings
    ]


def test_a_passing_spec_run_says_how_many_passed(tmp_path: Path) -> None:
    passing = "\u2714 adds (0.4ms)\n\u2139 tests 1\n\u2139 pass 1\n\u2139 fail 0\n"

    result = _read(passing, JS, tmp_path, exit_code=0)

    assert (result.findings, result.summary) == ([], "1 passed")


def test_a_passing_node_suite_has_no_findings_and_says_how_many_passed(tmp_path: Path) -> None:
    passing = (
        "# Subtest: adds\nok 1 - adds\n  ---\n  duration_ms: 1\n  ...\n1..1\n# pass 1\n# fail 0\n"
    )

    result = _read(passing, JS, tmp_path, exit_code=0)

    assert (result.findings, result.summary) == ([], "1 passed")


def test_typescript_errors_in_the_suite_output_are_type_findings(tmp_path: Path) -> None:
    _write(tmp_path, {"web/src/index.ts": "export const n: number = 'one';\n"})
    output = (
        "src/index.ts(1,14): error TS2322: Type 'string' is not assignable to type 'number'.\n"
        "src/use.ts:5:1 - error TS2554: Expected 1 arguments, but got 0.\n"
    )
    suite = Suite("javascript_typescript", "web", ("npm test",))

    result = _read(output, suite, tmp_path)

    assert [(item.kind, item.code, item.location_text()) for item in result.findings] == [
        ("type", "TS2322", "web/src/index.ts:1:14"),
        ("type", "TS2554", "web/src/use.ts:5:1"),
    ]
    assert result.findings[0].source_line == "export const n: number = 'one';"
    assert result.findings[0].verify == ("npm", "--prefix", "web", "test")


def test_a_failed_suite_with_nothing_readable_quotes_the_end_of_its_output(
    tmp_path: Path,
) -> None:
    output = "\n".join(f"line {number}" for number in range(40)) + "\n"

    result = _read(output, JS, tmp_path, exit_code=3)

    [finding] = result.findings
    assert result.unreadable
    assert finding.message == "npm test failed with exit code 3"
    assert finding.output[-1] == "line 39" and len(finding.output) == 20
    assert finding.verify == ("npm", "test")


@pytest.mark.parametrize(
    ("ecosystem", "command", "verify"),
    [
        ("java", "mvn test", ("mvn", "-f", "svc/pom.xml", "test")),
        ("java", "./gradlew test", ("./svc/gradlew", "-p", "svc", "test")),
        ("java", "gradle test", ("gradle", "-p", "svc", "test")),
        ("dotnet", "dotnet test", ("dotnet", "test", "svc")),
        ("cpp", "make test", ("make", "-C", "svc", "test")),
    ],
)
def test_a_suite_in_a_subfolder_is_verified_from_the_repository_root(
    tmp_path: Path, ecosystem: str, command: str, verify: tuple[str, ...]
) -> None:
    suite = Suite(ecosystem, "svc", (command,))

    [finding] = _read("BUILD FAILURE\n", suite, tmp_path).findings

    assert finding.verify == verify


# --- cargo test ---------------------------------------------------------------------------------


def test_cargo_test_failures_are_findings_where_they_panicked(tmp_path: Path) -> None:
    _write(tmp_path, {"src/lib.rs": CARGO_LIB})

    result = _read(CARGO_OUTPUT, RUST, tmp_path)

    assert result.summary == "2 failed, 1 passed"
    by_name = {item.symbol: item for item in result.findings}
    assert sorted(by_name) == ["tests::panics_with_message", "tests::total_with_discount"]
    failed = by_name["tests::total_with_discount"]
    assert failed.id == "cargo:src/lib.rs::tests::total_with_discount"
    assert failed.location_text() == "src/lib.rs:12:9"
    assert failed.source_line == "assert_eq!(total(&[100.0], 0.1), 90.0);"
    assert failed.message == "assertion `left == right` failed"
    assert failed.output == ("assertion `left == right` failed", "  left: 99.0", " right: 90.0")
    assert failed.comparison is not None
    assert failed.comparison.text() == "expected 90.0, got 99.0 from total(&[100.0], 0.1)"
    assert failed.comparison.restates == ("  left: 99.0", " right: 90.0")
    assert failed.fix == "make total(&[100.0], 0.1) return 90.0, or correct the expected value"
    assert failed.verify == ("cargo", "test", "tests::total_with_discount", "--", "--exact")
    panicked = by_name["tests::panics_with_message"]
    assert (panicked.message, panicked.location_text()) == ("cart is empty", "src/lib.rs:22:9")
    assert panicked.comparison is None


@pytest.mark.parametrize(
    ("line", "printed", "compared"),
    [
        (
            "assert_eq!(total(&[100.0], 0.1), 90.0);",
            ("99.0", "90.0"),
            "expected 90.0, got 99.0 from total(&[100.0], 0.1)",
        ),
        (
            "assert_eq!(90.0, total(&[100.0], 0.1));",
            ("90.0", "99.0"),
            "expected 90.0, got 99.0 from total(&[100.0], 0.1)",
        ),
        (
            'assert_eq!(names(), vec!["a", "b"], "names differ");',
            ('["a"]', '["a", "b"]'),
            'expected ["a", "b"], got ["a"] from names()',
        ),
        (
            "assert_eq!(cart.first(), Some(3));",
            ("None", "Some(3)"),
            "expected Some(3), got None from cart.first()",
        ),
        ("assert_eq!(total, expected_total);", ("1", "2"), "expected 2, got 1"),
        ("assert_eq!(count(), 2);", ("`1`,", "`2`"), "expected 2, got 1 from count()"),
        ("assert_eq!(a(), b());", ("1", "2"), None),
        ("assert_eq!(1, 2);", ("1", "2"), None),
        ("assert!(total > 2);", ("1", "2"), None),
    ],
)
def test_assert_eq_with_a_literal_side_says_what_it_expected_and_got(
    tmp_path: Path, line: str, printed: tuple[str, str], compared: str | None
) -> None:
    _write(tmp_path, {"src/lib.rs": f"fn f() {{\n    {line}\n}}\n"})
    output = (
        "---- tests::t stdout ----\n"
        "thread 'tests::t' panicked at src/lib.rs:2:5:\n"
        "assertion `left == right` failed\n"
        f"  left: {printed[0]}\n"
        f" right: {printed[1]}\n"
        "\nfailures:\n    tests::t\n"
    )

    [finding] = _read(output, RUST, tmp_path).findings

    assert (finding.comparison.text() if finding.comparison else None) == compared


def test_a_panic_line_naming_the_thread_s_id_is_read_too(tmp_path: Path) -> None:
    _write(tmp_path, {"src/lib.rs": CARGO_LIB})
    output = CARGO_OUTPUT.replace("' panicked at", "' (8123) panicked at")

    result = _read(output, RUST, tmp_path)

    assert [item.location_text() for item in result.findings] == [
        "src/lib.rs:12:9",
        "src/lib.rs:22:9",
    ]


def test_cargo_before_rust_1_73_names_the_panic_after_its_message(tmp_path: Path) -> None:
    output = (
        "---- tests::old stdout ----\n"
        "thread 'tests::old' panicked at 'assertion failed: `(left == right)`\n"
        "  left: `1`,\n"
        " right: `2`', src/lib.rs:7:5\n"
        "note: run with `RUST_BACKTRACE=1` environment variable to display a backtrace\n"
        "\nfailures:\n    tests::old\n"
    )
    suite = Suite("rust", "crates/shop", ("cargo test",))

    [finding] = _read(output, suite, tmp_path).findings

    assert finding.location_text() == "crates/shop/src/lib.rs:7:5"
    assert finding.output == ("assertion failed: `(left == right)`", "  left: `1`,", " right: `2`")
    assert finding.verify == (
        "cargo",
        "test",
        "--manifest-path",
        "crates/shop/Cargo.toml",
        "tests::old",
        "--",
        "--exact",
    )


def test_a_crate_that_does_not_compile_is_a_type_finding_at_the_error(tmp_path: Path) -> None:
    output = (
        "   Compiling shop v0.1.0\n"
        "error[E0425]: cannot find value `discont` in this scope\n"
        " --> src/lib.rs:3:27\n"
        "  |\n"
        "3 |     subtotal - subtotal * discont\n"
        "  |                           ^^^^^^^ help: a local variable with a similar name exists\n"
        "\n"
        "error: could not compile `shop` (lib test) due to 1 previous error\n"
    )

    [finding] = _read(output, RUST, tmp_path).findings

    assert (finding.kind, finding.code, finding.location_text()) == (
        "type",
        "E0425",
        "src/lib.rs:3:27",
    )
    assert finding.message == "cannot find value `discont` in this scope"
    assert finding.verify == ("cargo", "test", "--no-run")


# --- go test ------------------------------------------------------------------------------------


def test_go_test_failures_are_findings_in_their_package(tmp_path: Path) -> None:
    _write(
        tmp_path,
        {
            "go.mod": "module example.com/shop\n\ngo 1.21\n",
            "cart_test.go": "package shop\n" + "\n" * 7 + '\tt.Errorf("total")\n',
            "parse/parse.go": "package parse\n" + "\n" * 10 + "\treturn s[3]\n",
        },
    )

    found = _read(GO_OUTPUT, GO, tmp_path).findings

    assert [(item.kind, item.symbol or item.message, item.location_text()) for item in found] == [
        ("test", "TestTotal", "cart_test.go:9"),
        ("test", "TestCount/empty_list", "cart_test.go:21"),
        ("test", "TestCount/two.items", "cart_test.go:21"),
        ("test", "TestParse", "parse/parse.go:12"),
        ("type", "undefined: Missing", "broken/broken_test.go:7:2"),
    ]
    total, empty, dotted, parse, broken = found
    assert total.message == "total([100], 0.1) = 99, want 90"
    assert total.source_line == 't.Errorf("total")'
    assert total.verify == ("go", "test", "-run", "^TestTotal$", ".")
    assert empty.verify == ("go", "test", "-run", "^TestCount$/^empty_list$", ".")
    assert dotted.verify == ("go", "test", "-run", "^TestCount$/^two\\.items$", ".")
    assert parse.message == "panic: runtime error: index out of range [3] with length 3"
    assert parse.source_line == "return s[3]"
    assert parse.verify == ("go", "test", "-run", "^TestParse$", "./parse")
    assert broken.fix == "fix the compile error; no test in this package ran"


def test_go_in_a_subfolder_runs_there(tmp_path: Path) -> None:
    _write(tmp_path, {"svc/go.mod": "module example.com/svc\n"})
    output = (
        "--- FAIL: TestX (0.00s)\n    x_test.go:3: bad\nFAIL\nFAIL\texample.com/svc/inner\t0.1s\n"
    )
    suite = Suite("go", "svc", ("go test ./...",))

    [finding] = _read(output, suite, tmp_path).findings

    assert finding.location_text() == "svc/inner/x_test.go:3"
    assert finding.verify == ("go", "-C", "svc", "test", "-run", "^TestX$", "./inner")


# --- what keeps a suite from running ------------------------------------------------------------


@pytest.mark.parametrize(
    ("suite", "output", "exit_code", "reason", "next_command"),
    [
        (
            RUST,
            CARGO_TOO_OLD,
            101,
            "cargo 1.75.0 is too old for the project or its dependencies: feature `edition2024` "
            "is required",
            "rustup update && python -m sdetkit doctor",
        ),
        (
            JS,
            "> x@1.0.0 test\n> jest\n\nsh: 1: jest: not found\n",
            127,
            "jest is not installed (the project's dependencies provide it)",
            "npm install && python -m sdetkit doctor",
        ),
        (
            GO,
            "go: go.mod requires go >= 1.23 (running go 1.21.5; GOTOOLCHAIN=local)\n",
            1,
            "go 1.21.5 is older than the go 1.23 that go.mod requires",
            "install go 1.23 or newer, then: python -m sdetkit doctor",
        ),
    ],
)
def test_a_suite_that_could_not_run_says_why_and_how_to_set_it_up(
    tmp_path: Path,
    suite: Suite,
    output: str,
    exit_code: int,
    reason: str,
    next_command: str,
) -> None:
    problem = suite_environment_problem(output, suite, exit_code, tmp_path)

    assert problem is not None
    assert (problem.reason, problem.next_command) == (reason, next_command)


# A crate whose CI sets `RUSTFLAGS: -Dwarnings`: its suite runs with the CI's flags.
RUST_DENYING = Suite(
    "rust",
    ".",
    ("cargo test",),
    env=(("RUSTFLAGS", "-Dwarnings"),),
    env_from=".github/workflows/ci.yml",
)
VERIFY_DENIED_WARNING = "env RUSTFLAGS=-Dwarnings cargo test --no-run"
# cargo 1.75 when the CI's RUSTFLAGS names a lint this rustc does not know (with -Dwarnings).
CARGO_UNKNOWN_LINT = """error[E0602]: unknown lint: `no_such_lint`
  |
  = note: requested on the command line with `-D no_such_lint`
  = note: `-D unknown-lints` implied by `-D warnings`
  = help: to override `-D warnings` add `#[allow(unknown_lints)]`

For more information about this error, try `rustc --explain E0602`.
error: could not compile `probe` (lib) due to previous error
error: could not compile `probe` (lib test) due to previous error
"""
# cargo 1.75 on code that only a nightly toolchain builds (a bench using the `test` crate).
CARGO_NIGHTLY_ONLY = """error[E0554]: `#![feature]` may not be used on the stable release channel
 --> benches/b.rs:1:12
  |
1 | #![feature(test)]
  |            ^^^^

For more information about this error, try `rustc --explain E0554`.
error: could not compile `probe` (bench "b") due to previous error
"""
# cargo 1.75 with the CI's -Dwarnings: a warning in the code, which the flag makes an error.
CARGO_DENIED_WARNING = """error: unused variable: `unused`
 --> src/lib.rs:2:9
  |
2 |     let unused = 1;
  |         ^^^^^^ help: if this is intentional, prefix it with an underscore: `_unused`
  |
  = note: `-D unused-variables` implied by `-D warnings`
  = help: to override `-D warnings` add `#[allow(unused_variables)]`

error: could not compile `probe` (lib) due to previous error
"""
# Without -Dwarnings an unknown lint is only a warning: a test that fails still fails the suite.
CARGO_UNKNOWN_LINT_WARNED = (
    "warning[E0602]: unknown lint: `no_such_lint`\n  |\n"
    "  = note: requested on the command line with `-D no_such_lint`\n"
    "  = note: `#[warn(unknown_lints)]` on by default\n\n" + CARGO_OUTPUT
)


@pytest.mark.parametrize(
    ("suite", "output", "reason", "next_command"),
    [
        (
            RUST_DENYING,
            CARGO_UNKNOWN_LINT,
            "this Rust toolchain refuses the CI's flag `-D no_such_lint` "
            "(unknown lint: `no_such_lint`)",
            "rustup update && python -m sdetkit doctor",
        ),
        (
            Suite("rust", ".", ("cargo test",), toolchains=("nightly",)),
            CARGO_NIGHTLY_ONLY,
            "it needs a nightly Rust toolchain: error[E0554]: `#![feature]` may not be used on "
            "the stable release channel",
            "rustup toolchain install nightly && RUSTUP_TOOLCHAIN=nightly python -m sdetkit doctor",
        ),
        (
            Suite("rust", ".", ("cargo test",), toolchains=("1.31.0", "nightly")),
            CARGO_UNKNOWN_LINT,
            "this Rust toolchain refuses the CI's flag `-D no_such_lint` "
            "(unknown lint: `no_such_lint`)",
            "rustup toolchain install 1.31.0 && RUSTUP_TOOLCHAIN=1.31.0 python -m sdetkit doctor",
        ),
    ],
    ids=["unknown-lint", "nightly-only-code", "ci-toolchain-named"],
)
def test_what_this_rust_toolchain_refuses_is_not_run_never_a_failure_of_the_code(
    tmp_path: Path, suite: Suite, output: str, reason: str, next_command: str
) -> None:
    problem = suite_environment_problem(output, suite, 101, tmp_path)

    assert problem is not None
    assert (problem.reason, problem.next_command) == (reason, next_command)


@pytest.mark.parametrize(
    "output", [CARGO_DENIED_WARNING, CARGO_UNKNOWN_LINT_WARNED], ids=["denied", "only-warned"]
)
def test_a_warning_the_ci_denies_is_the_code_s_problem_not_the_toolchain_s(
    tmp_path: Path, output: str
) -> None:
    assert suite_environment_problem(output, RUST_DENYING, 101, tmp_path) is None


# rustc 1.75 when the CI's RUSTFLAGS deny one lint by name (`-D unused_variables`) and the code
# breaks it: rustc names the flag under the error, as it does under a lint name it refuses.
CARGO_NAMED_LINT_BROKEN = """error: unused variable: `unused`
 --> src/lib.rs:2:9
  |
2 |     let unused = 1;
  |         ^^^^^^ help: if this is intentional, prefix it with an underscore: `_unused`
  |
  = note: requested on the command line with `-D unused-variables`

error: could not compile `probe` (lib) due to previous error
"""
# cargo 1.75 with `RUSTFLAGS=-Dwarnings -D no_such_lint`: the flag this rustc refuses, and beside
# it a warning in the code that fails on any toolchain.
CARGO_REFUSED_AND_DENIED = """   Compiling probe v0.1.0 (/work/probe)
error[E0602]: unknown lint: `no_such_lint`
  |
  = note: requested on the command line with `-D no_such_lint`
  = note: `-D unknown-lints` implied by `-D warnings`
  = help: to override `-D warnings` add `#[allow(unknown_lints)]`

error: unused variable: `unused`
 --> src/lib.rs:2:9
  |
2 |     let unused = 1;
  |         ^^^^^^ help: if this is intentional, prefix it with an underscore: `_unused`
  |
  = note: `-D unused-variables` implied by `-D warnings`
  = help: to override `-D warnings` add `#[allow(unused_variables)]`

For more information about this error, try `rustc --explain E0602`.
error: could not compile `probe` (lib) due to 2 previous errors
warning: build failed, waiting for other jobs to finish...
error: could not compile `probe` (lib test) due to 2 previous errors
"""
# cargo 1.75: a test of a command-line tool ran and failed, and printed the tool's own error,
# in the words cargo uses for an argument it does not take.
CARGO_CLI_TEST_FAILED = """    Finished test [unoptimized + debuginfo] target(s) in 0.43s
     Running unittests src/lib.rs (target/debug/deps/probe-015e71e9df1b4c12)

running 1 test
test tests::adds ... FAILED

failures:

---- tests::adds stdout ----
error: unexpected argument '--colour' found
thread 'tests::adds' panicked at src/lib.rs:13:9:
the CLI refused --colour
note: run with `RUST_BACKTRACE=1` environment variable to display a backtrace


failures:
    tests::adds

test result: FAILED. 0 passed; 1 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.01s

error: test failed, to rerun pass `--lib`
"""

# cargo 1.75: a compile-fail test ran and failed, and printed the compiler output it checks, in
# the words rustc uses for a lint name it refuses.
CARGO_UI_TEST_FAILED = """running 1 test
test ui ... FAILED

failures:

---- ui stdout ----
error[E0602]: unknown lint: `no_such_lint`
  |
  = note: requested on the command line with `-D no_such_lint`

thread 'ui' panicked at tests/ui.rs:9:5:
the compiler's output changed
note: run with `RUST_BACKTRACE=1` environment variable to display a backtrace


failures:
    ui

test result: FAILED. 0 passed; 1 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.01s

error: test failed, to rerun pass `--test ui`
"""


@pytest.mark.parametrize(
    ("suite", "output"),
    [
        (
            Suite("rust", ".", ("cargo test",), env=(("RUSTFLAGS", "-D unused_variables"),)),
            CARGO_NAMED_LINT_BROKEN,
        ),
        (RUST_DENYING, CARGO_REFUSED_AND_DENIED),
        (RUST, CARGO_CLI_TEST_FAILED),
        (RUST_DENYING, CARGO_UI_TEST_FAILED),
        (Suite("rust", ".", ("cargo test",), toolchains=("stable",)), CARGO_NIGHTLY_ONLY),
        (RUST, CARGO_NIGHTLY_ONLY),
    ],
    ids=[
        "a-lint-the-flag-names",
        "an-error-beside-a-refused-flag",
        "a-test-that-printed-cargo-s-words",
        "a-test-that-printed-rustc-s-words",
        "nightly-code-on-a-stable-ci",
        "nightly-code-on-the-ci-s-default",
    ],
)
def test_a_failure_of_the_code_is_never_read_as_the_toolchain_refusing(
    tmp_path: Path, suite: Suite, output: str
) -> None:
    assert suite_environment_problem(output, suite, 101, tmp_path) is None


@pytest.mark.parametrize(
    ("name", "text"),
    [
        ("rust-toolchain.toml", '[toolchain]\nchannel = "nightly-2026-11-30"\n'),
        ("rust-toolchain", "nightly\n"),
    ],
)
def test_code_only_a_nightly_toolchain_builds_is_not_run_where_the_project_pins_nightly(
    tmp_path: Path, name: str, text: str
) -> None:
    (tmp_path / name).write_text(text, encoding="utf-8")

    problem = suite_environment_problem(CARGO_NIGHTLY_ONLY, RUST, 101, tmp_path)

    assert problem is not None
    assert problem.reason.startswith("it needs a nightly Rust toolchain")


def test_the_verify_command_carries_the_flags_the_ci_runs_the_suite_with(tmp_path: Path) -> None:
    [finding] = _read(CARGO_DENIED_WARNING, RUST_DENYING, tmp_path, exit_code=101).findings

    assert (finding.code, finding.location_text()) == ("", "src/lib.rs:2:9")
    assert finding.verify == tuple(shlex.split(VERIFY_DENIED_WARNING))


MAVEN = Suite("java", ".", ("mvn test",))
GRADLE = Suite("java", ".", ("./gradlew test",))
MAVEN_OFFLINE = (
    "[ERROR] Plugin org.apache.maven.plugins:maven-resources-plugin:3.3.1 or one of its "
    "dependencies could not be resolved:\n"
    "[ERROR] \tFailed to read artifact descriptor for org.apache.maven.plugins:"
    "maven-resources-plugin:jar:3.3.1\n"
    "[ERROR] \t\tCaused by: The following artifacts could not be resolved: org.apache.maven."
    "plugins:maven-resources-plugin:pom:3.3.1 (absent): Could not transfer artifact org.apache."
    "maven.plugins:maven-resources-plugin:pom:3.3.1 from/to central (https://repo.maven.apache."
    "org/maven2): repo.maven.apache.org: Name or service not known\n"
    "[ERROR] -> [Help 1]\n"
)
GRADLE_OFFLINE = (
    "FAILURE: Build failed with an exception.\n\n* What went wrong:\n"
    "Execution failed for task ':compileTestJava'.\n"
    "> Could not resolve all files for configuration ':testCompileClasspath'.\n"
    "   > Could not resolve org.junit.jupiter:junit-jupiter:5.10.2.\n"
    "      > Could not GET 'https://repo.maven.apache.org/maven2/org/junit/jupiter/junit-"
    "jupiter/5.10.2/junit-jupiter-5.10.2.pom'.\n"
    "         > repo.maven.apache.org: Temporary failure in name resolution\n"
)


@pytest.mark.parametrize(
    ("suite", "output", "reason", "next_command"),
    [
        (
            MAVEN,
            MAVEN_OFFLINE,
            "maven could not download the build's dependencies: [ERROR] \t\tCaused by: The "
            "following artifacts could not be resolved: org.apache.maven.plugins:maven-resources-"
            "plugin:pom:3.3.1 (absent): Could not transfer artifact org.apache.maven.plugins:maven-"
            "resources-plugin:pom:3.3.1 from/to central (https://repo.maven.apache.org/maven2): "
            "repo.maven.apache.org: Name or service not known",
            "mvn -B dependency:go-offline && python -m sdetkit doctor",
        ),
        (
            GRADLE,
            GRADLE_OFFLINE,
            "gradle could not download the build's dependencies: > Could not GET 'https://repo."
            "maven.apache.org/maven2/org/junit/jupiter/junit-jupiter/5.10.2/junit-jupiter-5.10.2."
            "pom'.",
            "./gradlew dependencies && python -m sdetkit doctor",
        ),
    ],
)
def test_a_java_build_that_could_not_download_is_not_a_test_failure(
    tmp_path: Path, suite: Suite, output: str, reason: str, next_command: str
) -> None:
    # Before, an offline Maven or Gradle build read as the project's tests failing: NO_SHIP.
    problem = suite_environment_problem(output, suite, 1, tmp_path)

    assert problem is not None
    assert (problem.reason, problem.next_command) == (reason, next_command)


@pytest.mark.parametrize(
    "output",
    [
        # Tests ran and failed; a download warning on the way does not make that a setup problem.
        "[WARNING] Could not transfer metadata x:y/maven-metadata.xml from/to central: timeout\n"
        "[ERROR] Tests run: 3, Failures: 1, Errors: 0, Skipped: 0\n"
        "[ERROR] There are test failures.\n",
        # The code does not compile.
        "[ERROR] COMPILATION ERROR :\n[ERROR] /src/main/java/A.java:[3,5] cannot find symbol\n"
        "[ERROR] UnknownHostException while reporting\n",
        # An artifact the repository does not have: the project names a version that is not there.
        "[ERROR] Failed to execute goal on project app: Could not resolve dependencies for project "
        "x:app:jar:1.0: Could not find artifact org.junit:junit:jar:9.9 in central\n",
    ],
)
def test_java_test_failures_and_missing_artifacts_stay_findings(
    tmp_path: Path, output: str
) -> None:
    assert suite_environment_problem(output, MAVEN, 1, tmp_path) is None


def test_a_test_that_prints_not_found_is_still_a_failing_test(tmp_path: Path) -> None:
    output = "--- FAIL: TestLookup (0.00s)\n    user_test.go:4: user: not found\nFAIL\n"

    assert suite_environment_problem(output, GO, 1, tmp_path) is None


@pytest.mark.parametrize(
    ("lockfile", "install"),
    [
        ("package-lock.json", "npm ci"),
        ("pnpm-lock.yaml", "pnpm install --frozen-lockfile"),
        ("yarn.lock", "yarn install --frozen-lockfile"),
        (None, "npm install"),
    ],
)
def test_javascript_dependencies_not_installed_keep_the_suite_from_running(
    tmp_path: Path, lockfile: str | None, install: str
) -> None:
    package = {"scripts": {"test": "jest"}, "devDependencies": {"jest": "^29"}}
    _write(tmp_path, {"web/package.json": json.dumps(package)})
    if lockfile:
        _write(tmp_path, {lockfile: ""})
    suite = Suite("javascript_typescript", "web", ("npm test",))

    problem = suite_setup_problem(tmp_path, suite)

    assert problem is not None
    assert (
        problem.reason == "the JavaScript dependencies are not installed in web (no node_modules)"
    )
    assert problem.next_command == f"(cd web && {install}) && python -m sdetkit doctor"
    (tmp_path / "node_modules").mkdir()  # a workspace hoists them to the root
    assert suite_setup_problem(tmp_path, suite) is None


def test_npm_s_placeholder_test_script_is_no_suite(tmp_path: Path) -> None:
    placeholder = {"scripts": {"test": 'echo "Error: no test specified" && exit 1'}}
    _write(tmp_path, {"package.json": json.dumps(placeholder), "index.js": "module.exports = 1\n"})

    assert build_repo_model(tmp_path).test_suites == ()


def test_a_cargo_fuzz_crate_is_no_suite(tmp_path: Path) -> None:
    crate = '[package]\nname = "shop"\nversion = "0.1.0"\nedition = "2021"\n'
    fuzz = (
        '[package]\nname = "shop-fuzz"\nversion = "0.0.0"\nedition = "2021"\n\n'
        "[package.metadata]\ncargo-fuzz = true\n\n"
        '[dependencies]\nlibfuzzer-sys = "0.4"\nshop = { path = ".." }\n\n[workspace]\n\n'
        '[[bin]]\nname = "parse"\npath = "parse.rs"\ntest = false\n'
    )
    _write(
        tmp_path,
        {
            "Cargo.toml": crate,
            "src/lib.rs": "pub fn f() {}\n",
            "fuzz/Cargo.toml": fuzz,
            "fuzz/parse.rs": "#![no_main]\n",
        },
    )

    assert [suite.step_id for suite in build_repo_model(tmp_path).test_suites] == ["tests:rust"]


# --- doctor -------------------------------------------------------------------------------------

RunDoctor = Callable[..., tuple[int, str, str]]


@pytest.fixture
def run_doctor(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> RunDoctor:
    monkeypatch.delenv(NO_TOOLS_ENV, raising=False)

    def run(root: Path, *args: str) -> tuple[int, str, str]:
        monkeypatch.chdir(root)
        rc = doctor.main(["--no-workspace", *args])
        captured = capsys.readouterr()
        return rc, captured.out, captured.err

    return run


def _go_project(root: Path) -> Path:
    return _write(
        root,
        {
            "go.mod": "module example.com/shop\n\ngo 1.21\n",
            "cart.go": "package shop\n",
            "cart_test.go": "package shop\n" + "\n" * 7 + '\tt.Errorf("total")\n',
        },
    )


def _fake_go(monkeypatch: pytest.MonkeyPatch, output: str, exit_code: int) -> list[list[str]]:
    calls: list[list[str]] = []
    real = doctor_tools._run

    def fake_run(cmd: list[str], root: Path, timeout: int | None) -> doctor_tools._Result:
        if Path(cmd[0]).stem == "go":
            calls.append([Path(cmd[0]).stem, *cmd[1:]])
            if "-json" in cmd and not exit_code:
                passed = '{"Action":"pass","Package":"example.com/shop","Test":"TestTotal"}'
                return doctor_tools._Result(0, passed, "", 5)
            return doctor_tools._Result(exit_code, output, "", 5)
        return real(cmd, root, timeout)

    monkeypatch.setattr(doctor_tools, "_run", fake_run)
    monkeypatch.setattr(
        "sdetkit.gates.gate_config.shutil.which",
        lambda name, *args, **kwargs: f"/usr/bin/{name}" if name == "go" else None,
    )
    return calls


def test_doctor_runs_a_go_repository_s_tests_and_reports_each_failure(
    tmp_path: Path, run_doctor: RunDoctor, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _go_project(tmp_path / "shop")
    failing = "--- FAIL: TestTotal (0.00s)\n    cart_test.go:9: got 99, want 90\nFAIL\nFAIL\texample.com/shop\t0.003s\nFAIL\n"
    calls = _fake_go(monkeypatch, failing, 1)

    rc, out, _ = run_doctor(root, "--format", "json")

    payload = json.loads(out)
    assert rc == 2
    assert calls == [["go", "test", "-json", "-count=1", "./..."]]
    [run] = [run for run in payload["tool_runs"] if run["tool"] == "tests:go"]
    assert (run["status"], run["command"], run["findings"]) == (
        "failed",
        ["go", "test", "-json", "-count=1", "./..."],
        1,
    )
    [finding] = payload["findings"]
    assert (finding["tool"], finding["kind"], finding["symbol"]) == ("go", "test", "TestTotal")
    assert finding["location"]["file"] == "cart_test.go"
    assert finding["verify"] == ["go", "test", "-run", "^TestTotal$", "."]
    assert payload["verdict"]["decision"] == "NO_SHIP"

    rc, out, _ = run_doctor(root, "--format", "text")

    assert out.splitlines()[0].startswith("shop: 1 problem found by go (ran in ")
    assert "1  FAILING TEST  cart_test.go::TestTotal" in out
    assert "  tests:go     failed   1 finding" in out


def test_doctor_calls_a_passing_go_suite_a_ship(
    tmp_path: Path, run_doctor: RunDoctor, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _go_project(tmp_path / "shop")
    calls = _fake_go(monkeypatch, "ok  \texample.com/shop\t0.002s\n", 0)

    rc, out, _ = run_doctor(root, "--format", "json")

    payload = json.loads(out)
    assert rc == 0
    assert payload["verdict"]["decision"] == "SHIP"
    assert payload["verdict"]["reasons"] == ["tests:go found no problems"]
    assert calls == [
        ["go", "test", "-json", "-count=1", "./..."],
        ["go", "test", "-json", "-count=1", "-shuffle=2026", "./..."],
    ]


def test_a_suite_whose_toolchain_is_missing_fails_doctor_as_not_run(
    tmp_path: Path, run_doctor: RunDoctor, monkeypatch: pytest.MonkeyPatch
) -> None:
    """google/uuid on a machine without Go: doctor said the project had no tests."""
    root = _go_project(tmp_path / "shop")
    monkeypatch.setattr(
        "sdetkit.gates.gate_config.shutil.which", lambda name, *args, **kwargs: None
    )

    rc, out, _ = run_doctor(root, "--format", "json")

    payload = json.loads(out)
    assert rc == 2
    [run] = [run for run in payload["tool_runs"] if run["tool"] == "tests:go"]
    assert (run["status"], run["reason"]) == ("not_run", "go is not installed")
    assert run["next_command"] == "install go, then: python -m sdetkit doctor"
    assert payload["verdict"]["decision"] == "NOT_RUN"
    assert payload["verdict"]["reasons"] == ["tests:go did not run: go is not installed"]


def test_a_toolchain_too_old_for_the_project_is_not_run_not_a_failing_test(
    tmp_path: Path, run_doctor: RunDoctor, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _go_project(tmp_path / "shop")
    _fake_go(monkeypatch, "go: go.mod requires go >= 1.23 (running go 1.21.5)\n", 1)

    rc, out, _ = run_doctor(root, "--format", "json")

    payload = json.loads(out)
    assert rc == 2
    assert payload["findings"] == []
    [run] = [run for run in payload["tool_runs"] if run["tool"] == "tests:go"]
    assert run["reason"] == "go 1.21.5 is older than the go 1.23 that go.mod requires"


def test_quick_leaves_the_suites_out(
    tmp_path: Path, run_doctor: RunDoctor, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _go_project(tmp_path / "shop")
    calls = _fake_go(monkeypatch, "", 0)

    rc, out, _ = run_doctor(root, "--quick", "--format", "json")

    payload = json.loads(out)
    assert (rc, calls) == (0, [])
    [run] = [run for run in payload["tool_runs"] if run["tool"] == "tests:go"]
    assert (run["status"], run["reason"]) == ("not_run", "--quick skips the tests")


def test_a_javascript_project_without_its_dependencies_is_not_run(
    tmp_path: Path, run_doctor: RunDoctor, monkeypatch: pytest.MonkeyPatch
) -> None:
    package = {"name": "web", "scripts": {"test": "jest"}, "devDependencies": {"jest": "^29"}}
    root = _write(
        tmp_path / "web", {"package.json": json.dumps(package), "package-lock.json": "{}"}
    )
    monkeypatch.setattr(
        "sdetkit.gates.gate_config.shutil.which", lambda name, *args, **kwargs: f"/usr/bin/{name}"
    )

    rc, out, _ = run_doctor(root, "--format", "json")

    payload = json.loads(out)
    assert rc == 2
    [run] = [run for run in payload["tool_runs"] if run["tool"] == "tests:javascript_typescript"]
    assert run["reason"] == "the JavaScript dependencies are not installed (no node_modules)"
    assert run["next_command"] == "npm ci && python -m sdetkit doctor"
    assert payload["next_action"]["next_command"] == "npm ci && python -m sdetkit doctor"


# --- end to end, where the toolchain is installed -----------------------------------------------


def _exit_code(command: tuple[str, ...] | list[str], root: Path) -> int:
    exe = shutil.which(command[0]) or command[0]
    return subprocess.run(
        [exe, *command[1:]], cwd=root, capture_output=True, check=False
    ).returncode


@pytest.mark.skipif(not (shutil.which("node") and shutil.which("npm")), reason="needs node")
def test_doctor_finds_a_failing_node_test_and_its_verify_command_proves_the_fix(
    tmp_path: Path, run_doctor: RunDoctor
) -> None:
    root = _write(
        tmp_path / "shop",
        {
            "package.json": json.dumps({"name": "shop", "scripts": {"test": "node --test"}}),
            "cart.js": "exports.total = (prices, discount) => {\n"
            "  const subtotal = prices.reduce((a, b) => a + b, 0);\n"
            "  return subtotal - subtotal * discount / 10;\n"
            "};\n",
            "test/cart.test.js": "const test = require('node:test');\n"
            "const assert = require('node:assert');\n"
            "const { total } = require('../cart.js');\n\n"
            "test('total with ten percent off', () => {\n"
            "  assert.strictEqual(total([100], 0.1), 90);\n"
            "});\n",
        },
    )

    rc, out, _ = run_doctor(root, "--format", "json")

    payload = json.loads(out)
    assert rc == 2
    [finding] = payload["findings"]
    assert finding["id"] == "node:test/cart.test.js::total with ten percent off"
    assert (finding["location"]["file"], finding["location"]["line"]) == ("test/cart.test.js", 6)
    assert finding["evidence"]["comparison"]["expected"] == "90"
    assert finding["evidence"]["comparison"]["got"] == "99"
    assert _exit_code(finding["verify"], root) != 0

    (root / "cart.js").write_text(
        (root / "cart.js").read_text(encoding="utf-8").replace(" / 10", ""), encoding="utf-8"
    )

    assert _exit_code(finding["verify"], root) == 0
    rc, out, _ = run_doctor(root, "--format", "json")
    assert rc == 0
    assert json.loads(out)["verdict"]["decision"] == "SHIP"


@pytest.mark.skipif(not shutil.which("cargo"), reason="needs cargo")
def test_doctor_finds_a_failing_cargo_test_and_its_verify_command_proves_the_fix(
    tmp_path: Path, run_doctor: RunDoctor
) -> None:
    root = _write(
        tmp_path / "shop",
        {
            "Cargo.toml": '[package]\nname = "shop"\nversion = "0.1.0"\nedition = "2021"\n',
            "src/lib.rs": CARGO_LIB.replace(
                '    #[test]\n    fn panics_with_message() {\n        panic!("cart is empty");\n    }\n',
                "",
            ),
        },
    )

    rc, out, _ = run_doctor(root, "--format", "json")

    payload = json.loads(out)
    assert rc == 2
    [finding] = payload["findings"]
    assert finding["id"] == "cargo:src/lib.rs::tests::total_with_discount"
    assert (finding["location"]["file"], finding["location"]["line"]) == ("src/lib.rs", 12)
    assert _exit_code(finding["verify"], root) != 0

    lib = root / "src" / "lib.rs"
    lib.write_text(lib.read_text(encoding="utf-8").replace(" / 10.0", ""), encoding="utf-8")

    assert _exit_code(finding["verify"], root) == 0
    rc, out, _ = run_doctor(root, "--format", "json")
    assert rc == 0
    assert json.loads(out)["verdict"]["decision"] == "SHIP"


# A crate whose CI makes warnings errors for the whole workflow, as dtolnay/semver's does.
DENYING_CI = (
    "name: ci\non: [push]\nenv:\n  RUSTFLAGS: -Dwarnings\njobs:\n  test:\n"
    "    runs-on: ubuntu-latest\n    steps:\n      - run: cargo test\n"
)


def _denying_crate(root: Path, lib: str) -> Path:
    return _write(
        root,
        {
            "Cargo.toml": '[package]\nname = "shop"\nversion = "0.1.0"\nedition = "2021"\n',
            "src/lib.rs": lib,
            ".github/workflows/ci.yml": DENYING_CI,
        },
    )


def test_doctor_runs_a_rust_suite_with_the_flags_its_ci_runs_it_with(
    tmp_path: Path, run_doctor: RunDoctor, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _denying_crate(tmp_path / "shop", "pub fn f() {}\n")
    calls: list[tuple[list[str], dict[str, str] | None]] = []
    real = doctor_tools._run

    def fake_run(
        cmd: list[str], where: Path, timeout: int | None, extra_env: dict[str, str] | None = None
    ) -> doctor_tools._Result:
        if Path(cmd[0]).stem == "cargo":
            calls.append(([Path(cmd[0]).stem, *cmd[1:]], extra_env))
            return doctor_tools._Result(101, "", CARGO_UNKNOWN_LINT, 5)
        return real(cmd, where, timeout)

    monkeypatch.setattr(doctor_tools, "_run", fake_run)
    monkeypatch.setattr(
        "sdetkit.gates.gate_config.shutil.which",
        lambda name, *args, **kwargs: f"/usr/bin/{name}" if name == "cargo" else None,
    )

    rc, out, _ = run_doctor(root, "--format", "json")

    payload = json.loads(out)
    assert calls == [(["cargo", "test"], {"RUSTFLAGS": "-Dwarnings"})]
    [run] = [run for run in payload["tool_runs"] if run["tool"] == "tests:rust"]
    assert (run["status"], run["reason"]) == (
        "not_run",
        "this Rust toolchain refuses the CI's flag `-D no_such_lint` (unknown lint: `no_such_lint`)",
    )
    assert payload["findings"] == []
    assert (rc, payload["verdict"]["decision"]) == (2, "NOT_RUN")


@pytest.mark.skipif(not shutil.which("cargo"), reason="needs cargo")
def test_doctor_reads_a_warning_the_ci_denies_and_its_verify_command_proves_the_fix(
    tmp_path: Path, run_doctor: RunDoctor
) -> None:
    root = _denying_crate(
        tmp_path / "shop",
        "pub fn add(a: i64, b: i64) -> i64 {\n    let unused = 1;\n    a + b\n}\n",
    )

    rc, out, _ = run_doctor(root, "--format", "json")

    payload = json.loads(out)
    assert rc == 2
    [run] = [run for run in payload["tool_runs"] if run["tool"] == "tests:rust"]
    assert (run["env"], run["env_from"]) == (
        {"RUSTFLAGS": "-Dwarnings"},
        ".github/workflows/ci.yml",
    )
    [finding] = payload["findings"]
    assert (finding["location"]["file"], finding["location"]["line"]) == ("src/lib.rs", 2)
    assert finding["verify"] == shlex.split(VERIFY_DENIED_WARNING)
    assert _exit_code(finding["verify"], root) != 0

    lib = root / "src" / "lib.rs"
    lib.write_text(lib.read_text(encoding="utf-8").replace("    let unused = 1;\n", ""), "utf-8")

    assert _exit_code(finding["verify"], root) == 0
    rc, out, _ = run_doctor(root, "--format", "json")
    assert (rc, json.loads(out)["verdict"]["decision"]) == (0, "SHIP")


@pytest.mark.parametrize("directory", ["crates/member", "service/crates/member"])
@pytest.mark.parametrize("prefix", ["", "crates/member/"])
def test_cargo_member_paths_refer_to_the_source_once(
    tmp_path: Path, directory: str, prefix: str
) -> None:
    workspace = (tmp_path / directory).parents[1]
    workspace.mkdir(exist_ok=True)
    (workspace / "Cargo.toml").write_text('[workspace]\nmembers = ["crates/member"]\n')
    suite = Suite("rust", directory, ("cargo test",))
    source = f"{directory}/src/lib.rs"
    _write(tmp_path, {source: "\n" * 11 + "assert_eq!(count(), 3);\n"})
    output = CARGO_OUTPUT.replace("src/lib.rs", prefix + "src/lib.rs")
    failed = _read(output, suite, tmp_path).findings[0]
    assert failed.file == source
    assert failed.source_line == "assert_eq!(count(), 3);"
    compiler = f"error[E0425]: unresolved name\n  --> {prefix}src/lib.rs:12:9\n"
    assert _read(compiler, suite, tmp_path).findings[0].file == source


@pytest.mark.parametrize(
    ("script", "expected"),
    [
        ("NODE_ENV=test node --test || true", True),
        ("env NODE_ENV='unit test' node --test", True),
        ("cross-env TZ=UTC node --experimental-strip-types --test", True),
        ("npm run build && node --test", True),
        ("echo node --test", False),
        ("echo 'sample && node --test '", False),
        ("NODE_ENV=test vitest run", False),
    ],
)
def test_node_test_detection_with_script_prefixes(
    tmp_path: Path, script: str, expected: bool
) -> None:
    from sdetkit.suite_readers import NodeTests

    (tmp_path / "package.json").write_text(json.dumps({"scripts": {"test": script}}))
    suite = Suite("javascript_typescript", ".", ("npm test",))
    assert NodeTests.applies(tmp_path, suite) is expected
