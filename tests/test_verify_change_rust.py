"""`verify change` for Rust: test facts, `cargo test` runs and mutants of `.rs` files.

Rust keeps unit tests in the source file (`#[cfg(test)] mod tests`), so a `.rs` file's facts are
its `#[test]` functions: assertions (`assert!`, `assert_eq!`, `assert_ne!`, `panic!`, never
`assert!(true)`) and skips (`#[ignore]`). Lines in a test module are not mutated. `cargo test`
output is read per target (`Running unittests src/lib.rs`), so a test's id is
`<target>::<test path>`.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from sdetkit import change_verifier, changed_mutation, rust_tests

LIB = """pub fn add(a: i64, b: i64) -> i64 {
    a + b
}

/// Never "assert!(x)" in a doc comment.
pub fn label<'a>(name: &'a str) -> &'a str {
    if name.len() > 3 { name } else { "short" }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn adds() {
        assert_eq!(add(2, 2), 4);
        assert!(add(1, 1) > 1, "message with assert!(nothing)");
    }

    #[test]
    #[ignore]
    fn later() {
        assert_ne!(add(1, 1), 3);
    }

    #[test]
    fn nothing() {
        assert!(true);
    }
}
"""


def test_facts_count_assertions_and_ignore_skips() -> None:
    assert rust_tests.rust_test_facts(LIB) == {
        # assert_eq! and assert!(a > b) compare.
        "adds": {"assertions": 2, "comparisons": 2, "skips": 0},
        "later": {"assertions": 1, "comparisons": 1, "skips": 1},
        # assert!(true) checks nothing.
        "nothing": {"assertions": 0, "comparisons": 0, "skips": 0},
    }


def test_assert_eq_swapped_for_a_truth_check_compares_less() -> None:
    loosened = LIB.replace("assert_eq!(add(2, 2), 4);", "assert!(add(2, 2).is_positive());")

    assert rust_tests.rust_test_facts(loosened)["adds"] == {
        "assertions": 2,
        "comparisons": 1,
        "skips": 0,
    }


def test_fingerprints_ignore_whitespace_and_follow_the_body() -> None:
    first = rust_tests.rust_test_fingerprints(LIB)
    spaced = rust_tests.rust_test_fingerprints(
        LIB.replace("assert_eq!(add(2, 2), 4);", "assert_eq!( add(2, 2), 4 );")
    )
    changed = rust_tests.rust_test_fingerprints(
        LIB.replace("assert_eq!(add(2, 2), 4);", "assert_eq!(add(2, 2), 5);")
    )

    assert first["later"] == changed["later"] and first["adds"] != changed["adds"]
    assert spaced["adds"] != changed["adds"]


def test_the_mask_blanks_strings_comments_and_chars_but_not_lifetimes() -> None:
    masked = rust_tests.mask(
        "let s = \"a > b\"; // c > d\nlet c = '>'; fn f<'a>(x: &'a u8) {}\nlet r = r#\"x > y\"#;\n"
    )

    assert ">" not in masked.split("fn f")[0]
    assert "<'a>" in masked and "&'a u8" in masked
    assert masked.count("\n") == 3 and "x > y" not in masked


def test_test_module_lines_cover_the_cfg_test_module() -> None:
    lines = rust_tests.test_module_lines(LIB)
    source = LIB.splitlines()

    assert min(lines) == source.index("#[cfg(test)]") + 1
    assert max(lines) == len(source)
    assert source.index("    a + b") + 1 not in lines


STDERR = """   Compiling planted v0.1.0 (/tmp/planted)
    Finished `test` profile [unoptimized + debuginfo] target(s) in 0.52s
     Running unittests src/lib.rs (target/debug/deps/planted-3c8f2a)
     Running tests/it.rs (target/debug/deps/it-9b1d4e)
   Doc-tests planted
error: 1 target failed:
    `--lib`
"""
STDOUT = """
running 2 tests
test tests::adds ... ok
test tests::fails ... FAILED

failures:

---- tests::fails stdout ----

thread 'tests::fails' panicked at src/lib.rs:12:9:
assertion `left == right` failed
  left: 4
 right: 5

failures:
    tests::fails

test result: FAILED. 1 passed; 1 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.00s


running 1 test
test later ... ignored

test result: ok. 0 passed; 0 failed; 1 ignored; 0 measured; 0 filtered out; finished in 0.00s


running 0 tests

test result: ok. 0 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.00s

"""


def test_cargo_output_is_read_per_target() -> None:
    merged = rust_tests.merge_streams(STDERR, STDOUT)

    assert rust_tests.read_cargo_output(merged) == {
        "src/lib.rs::tests::adds": "passed",
        "src/lib.rs::tests::fails": "failed",
        "tests/it.rs::later": "skipped",
    }
    failures = rust_tests.read_cargo_failures(merged)
    assert list(failures) == ["src/lib.rs::tests::fails"]
    assert "assertion `left == right` failed" in failures["src/lib.rs::tests::fails"]


def test_auto_picks_cargo_for_a_crate(tmp_path: Path) -> None:
    (tmp_path / "Cargo.toml").write_text(
        '[package]\nname = "x"\nversion = "0.1.0"\n', encoding="utf-8"
    )

    assert change_verifier.resolve_runner(tmp_path) == "cargo"
    assert change_verifier._language("src/lib.rs") == "rust"
    assert ".rs" not in change_verifier.UNSUPPORTED_LANGUAGES


def test_rust_lines_get_c_like_mutants_and_attributes_none() -> None:
    source = "#[inline]\npub fn f(x: i64) -> i64 {\n    if x > 0 { x - 1 } else { 0 }\n}\n"

    mutants = changed_mutation.line_mutants("src/lib.rs", source, [1, 2, 3])

    assert 1 not in mutants and 2 not in mutants  # an attribute, and `->` is not a comparison
    afters = {m.after.strip() for m in mutants[3]}
    assert "if x >= 0 { x - 1 } else { 0 }" in afters
    assert "if !(x > 0) { x - 1 } else { 0 }" in afters
    assert "if x > 0 { x + 1 } else { 0 }" in afters


@pytest.mark.skipif(
    shutil.which("cargo") is None or shutil.which("git") is None, reason="needs cargo and git"
)
def test_verify_change_runs_cargo_and_finds_an_ignored_test(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / "crate"
    (root / "src").mkdir(parents=True)
    (root / "Cargo.toml").write_text(
        '[package]\nname = "planted"\nversion = "0.1.0"\nedition = "2021"\n', encoding="utf-8"
    )
    (root / "src" / "lib.rs").write_text(LIB.replace("    #[ignore]\n", ""), encoding="utf-8")
    git = ["git", "-c", "user.email=t@example.com", "-c", "user.name=t"]
    subprocess.run([*git, "init", "-q", "-b", "main"], cwd=root, check=True)
    subprocess.run([*git, "add", "-A"], cwd=root, check=True)
    subprocess.run([*git, "commit", "-qm", "x"], cwd=root, check=True)
    (root / "src" / "lib.rs").write_text(LIB, encoding="utf-8")

    change_verifier.main(["--repo-root", str(root), "--working-tree", "--no-coverage",
                          "--format", "json", "--out-dir", str(tmp_path / "out")])  # fmt: skip
    report = json.loads(capsys.readouterr().out)

    assert report["tests"]["runner"] == "cargo"
    assert "skip_added" in {f["code"] for f in report["findings"]}


@pytest.mark.skipif(shutil.which("git") is None, reason="needs git")
@pytest.mark.parametrize(
    ("old", "new", "code"),
    [
        ("    #[test]\n    fn adds()", "    #[test]\n    #[ignore]\n    fn adds()", "skip_added"),
        ("        assert_eq!(add(2, 2), 4);\n", "", "assertions_reduced"),
    ],
)
def test_static_findings_read_rust_test_changes(
    tmp_path: Path, old: str, new: str, code: str
) -> None:
    # The gate that decides which changed files hold tests must include .rs files.
    root = tmp_path / "crate"
    (root / "src").mkdir(parents=True)
    (root / "src" / "lib.rs").write_text(LIB, encoding="utf-8")
    git = ["git", "-c", "user.email=t@example.com", "-c", "user.name=t"]
    subprocess.run([*git, "init", "-q", "-b", "main"], cwd=root, check=True)
    subprocess.run([*git, "add", "-A"], cwd=root, check=True)
    subprocess.run([*git, "commit", "-qm", "base"], cwd=root, check=True)
    base = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=root, capture_output=True, text=True, check=True
    ).stdout.strip()
    (root / "src" / "lib.rs").write_text(LIB.replace(old, new), encoding="utf-8")
    subprocess.run([*git, "commit", "-qam", "change"], cwd=root, check=True)
    head = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=root, capture_output=True, text=True, check=True
    ).stdout.strip()

    findings = change_verifier.static_findings(
        root,
        {
            "base_sha": base,
            "head_sha": head,
            "changed": [{"path": "src/lib.rs", "old_path": "src/lib.rs", "status": "M"}],
        },
    )

    assert code in {f["code"] for f in findings}
