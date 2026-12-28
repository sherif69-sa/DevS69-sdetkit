"""The planted-defect matrix for Go, Rust and Java (PRODUCT_PLAN.md 3.8).

The same problems as the Python matrix (`tests/planted_matrix.py`), planted in a small project
of each language, with no dependencies where the language allows it, so the runs need no
network: a Go module and a cargo crate test without downloads. A Maven build downloads JUnit
and the plugins, so the Java defects that run the build are network tests (CI's Java step runs
them); the ones that read files run anywhere.

Where a lane does not read the language yet, the entry is `covered=False` with the reason, so
each matrix reads "caught X of Y" honestly and its gaps are the language's backlog.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from tests.planted_matrix import _AWS_KEY, _RANDOM_KEY, Defect, _remove, _write

_COMMUNITY = ("SECURITY.md", "CONTRIBUTING.md", "CODE_OF_CONDUCT.md", "LICENSE")


def _files(root: Path, files: dict[str, str]) -> None:
    for name in _COMMUNITY:
        files.setdefault(name, f"# {name}\n")
    for name, text in files.items():
        _write(root, name, text)


def _ci(*steps: str) -> str:
    runs = "".join(f"      - run: {step}\n" for step in steps)
    return (
        "name: ci\non: [push, pull_request]\njobs:\n  test:\n    runs-on: ubuntu-latest\n"
        "    steps:\n      - uses: actions/checkout@v4\n" + runs
    )


def _gap(defect_id: str, category: str, lane: str, why: str) -> Defect:
    return Defect(defect_id, category, lane, None, covered=False, why_not=why)


_NO_DEPS_LANE = "the dependencies lane does not read {files}"
# A documented Go typosquat (of github.com/boltdb/bolt), built at run time.
_GO_LOOK_ALIKE = "/".join(("github.com", "boltdb-go", "bolt"))
_INSTALL = "the install lane installs Python and npm packages and packages Rust crates only"
_SOURCE_GAP = (
    "the name-based credential guess reads Python, configuration and text files; in {language} "
    "source it finds a credential with a fixed shape only"
)
_SECRET = "sec" + "ret_key"


@dataclass(frozen=True)
class Matrix:
    language: str
    base: Callable[[Path], None]
    defects: tuple[Defect, ...]
    # The tools each lane needs to run the project's build or tests.
    tools: dict[str, tuple[str, ...]]
    # Lanes whose runs download (Maven): their cases are network tests.
    network: frozenset[str] = frozenset()
    # Lanes that report "not tested" on the language because they do not read it yet.
    not_run_yet: frozenset[str] = frozenset({"flakiness"})
    caught_at_least: int = 0
    covered: list[Defect] = field(init=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "covered", [d for d in self.defects if d.covered])


# --- Go ---------------------------------------------------------------------------------------

_GO_SOURCE = (
    "package planted\n\n// Add returns the sum.\nfunc Add(a, b int) int {\n\treturn a + b\n}\n"
)
_GO_TEST = (
    'package planted\n\nimport "testing"\n\n'
    "func TestAdd(t *testing.T) {\n\tif Add(2, 2) != 4 {\n\t\tt.Fatal(Add(2, 2))\n\t}\n}\n"
)
_GO_DISCOUNT = (
    _GO_SOURCE + "\n// Discount takes percent off price.\n"
    "func Discount(price, percent int) int {\n\treturn price - price * percent / 100\n}\n"
)
_GO_DISCOUNT_TEST = (
    'package planted\n\nimport "testing"\n\n'
    "func TestNoDiscount(t *testing.T) {\n\tif Discount(100, 0) != 100 {\n"
    "\t\tt.Fatal(Discount(100, 0))\n\t}\n}\n"
)


def _go_base(root: Path) -> None:
    _files(root, {
        "go.mod": "module example.com/planted\n\ngo 1.21\n",
        # Present and empty: no modules, and the dependencies lane reads it.
        "go.sum": "",
        "add.go": _GO_SOURCE,
        "add_test.go": _GO_TEST,
        ".github/workflows/ci.yml": _ci("gofmt -l .", "golangci-lint run", "go test ./...",
                                        "govulncheck ./..."),
        ".gitignore": ".sdetkit/\nbuild/\n",
    })  # fmt: skip


GO = Matrix(
    language="go",
    base=_go_base,
    tools={lane_id: ("go",) for lane_id in ("project_checks", "test_integrity", "test_strength",
                                            "flakiness")},
    # go test -shuffle reorders the tests, and each run is a tool run: the clean module passes.
    not_run_yet=frozenset(),
    caught_at_least=16,
    defects=(
        Defect("failing_test", "project checks", "project_checks",
               lambda r: _write(r, "add_test.go", _GO_TEST.replace("!= 4", "!= 5")),
               rule_prefix="gate_fast.tests:go"),
        Defect("test_loading_error", "project checks", "project_checks",
               lambda r: _write(r, "add_test.go", _GO_TEST.replace("Add(2, 2) != 4", "Missing() != 4")),
               rule_prefix="gate_fast.tests:go"),
        # Unreachable code compiles; go vet reports it (the CI runs golangci-lint, so go vet runs).
        Defect("lint_error", "project checks", "project_checks",
               lambda r: _write(r, "add.go", _GO_SOURCE + "\n// Unreachable returns 1.\n"
                                "func Unreachable() int {\n\treturn 1\n\tprintln(\"never\")\n}\n"),
               rule_prefix="gate_fast.lint:go"),
        # A type error is a compile error in Go: `go test` fails on it.
        Defect("type_error", "project checks", "project_checks",
               lambda r: _write(r, "add.go", _GO_SOURCE + '\nvar bad int = "x"\n'),
               rule_prefix="gate_fast.tests:go"),
        Defect("secret_in_a_file", "code security", "code_security",
               lambda r: _write(r, "config.go", f'package planted\n\nconst key = "{_AWS_KEY}"\n'),
               rule_prefix="security.SEC_SECRET_PATTERN"),
        _gap("credential_literal_in_source", "code security", "code_security",
             _SOURCE_GAP.format(language="Go")),
        Defect("secret_key_in_settings", "code security", "code_security",
               lambda r: _write(r, "config.yaml", f"server:\n  {_SECRET}: {_RANDOM_KEY}\n"),
               rule_prefix="security.SEC_SECRET_PATTERN"),
        Defect("dangerous_call", "code security", "code_security",
               lambda r: _write(r, "run.go", 'package planted\n\nimport "os/exec"\n\n'
                                "// Run runs a command line.\nfunc Run(line string) error {\n"
                                '\treturn exec.Command("sh", "-c", line).Run()\n}\n'),
               rule_prefix="security.SEC_SUBPROCESS_SHELL_TRUE"),
        Defect("vulnerable_pin", "dependencies", "code_security",
               lambda r: _write(r, "go.mod", "module example.com/planted\n\ngo 1.21\n\n"
                                             "require golang.org/x/text v0.3.7\n"),
               rule_prefix="security.SEC_DEP_VULN", network=True),
        Defect("look_alike_package", "dependencies", "dependencies",
               lambda r: _write(r, "go.mod", f"module example.com/planted\n\ngo 1.21\n\n"
                                             f"require {_GO_LOOK_ALIKE} v1.3.1\n"),
               rule_prefix="provenance.SUSPICIOUS_NAME"),
        _gap("unpinned_requirement", "dependencies", "dependencies",
             "go.mod and go.sum always pin an exact module version: Go has no unpinned form"),
        # go-ethereum v1.13.0 is under GPL-3.0 (with others): go.mod holds no license, deps.dev does.
        Defect("disallowed_license", "dependencies", "dependencies",
               lambda r: _write(r, "go.mod", "module example.com/planted\n\ngo 1.21\n\n"
                                             "require github.com/ethereum/go-ethereum v1.13.0\n"),
               rule_prefix="provenance.LICENSE_RISK", network=True),
        Defect("no_ci", "repository health", "repo_health", _remove(".github/workflows/ci.yml"),
               caught_as=("review",), rule_prefix="doctor.ci_workflows"),
        _gap("weakened_assertion", "test integrity", "test_integrity",
             "a plain Go check is a comparison already (if got != want); a loosened testify "
             "assertion (Equal to NotNil) is caught, but planting one needs a testify download"),
        Defect("skipped_test", "test integrity", "test_integrity",
               lambda r: _write(r, "add_test.go", _GO_TEST.replace(
                   "testing.T) {\n", 'testing.T) {\n\tt.Skip("later")\n')),
               caught_as=("review", "failed"), rule_prefix="verify_change.skip_added",
               uncommitted=True),
        Defect("deleted_assertion", "test integrity", "test_integrity",
               lambda r: _write(r, "add_test.go", _GO_TEST.replace(
                   "\tif Add(2, 2) != 4 {\n\t\tt.Fatal(Add(2, 2))\n\t}\n", "\t_ = Add(2, 2)\n")),
               caught_as=("review", "failed"), rule_prefix="verify_change.assertions_",
               uncommitted=True),
        _gap("lowered_threshold", "test integrity", "test_integrity",
             "Go has no standard coverage minimum in a file: go test -cover reports, and a "
             "minimum lives in a CI script"),
        Defect("secret_in_git_history", "code security", "code_security",
               lambda r: _write(r, "settings.go", f'package planted\n\nconst key = "{_AWS_KEY}"\n'),
               rule_prefix="security.SEC_SECRET_IN_HISTORY", in_history=True),
        Defect("surviving_mutant", "test strength", "test_strength",
               lambda r: (_write(r, "add.go", _GO_DISCOUNT),
                          _write(r, "discount_test.go", _GO_DISCOUNT_TEST))[-1],
               caught_as=("review",), rule_prefix="test_strength.surviving_mutant",
               uncommitted=True),
        # TestUsesSetup passes only after TestSetup: go test -shuffle reorders them.
        Defect("order_dependent_test", "flakiness", "flakiness",
               lambda r: _write(r, "state_test.go", _GO_ORDER_DEPENDENT),
               caught_as=("review",), rule_prefix="flakiness.flaky_test"),
        _gap("broken_fresh_install", "install", "install", _INSTALL),
    ),
)  # fmt: skip


_GO_ORDER_DEPENDENT = (
    'package planted\n\nimport "testing"\n\nvar ready bool\n\n'
    "func TestSetup(t *testing.T) {\n\tready = true\n}\n\n"
    "func TestUsesSetup(t *testing.T) {\n\tif !ready {\n\t\tt.Fatal(ready)\n\t}\n}\n"
)


# --- Rust -------------------------------------------------------------------------------------

_RUST_LIB = (
    "pub fn add(a: i64, b: i64) -> i64 {\n    a + b\n}\n\n"
    "#[cfg(test)]\nmod tests {\n    use super::*;\n\n"
    "    #[test]\n    fn adds() {\n        assert_eq!(add(2, 2), 4);\n    }\n}\n"
)
_CARGO_LOCK = (
    "# This file is automatically @generated by Cargo.\n# It is not intended for manual editing.\n"
    'version = 3\n\n[[package]]\nname = "planted"\nversion = "0.1.0"\n'
)
_CARGO_TOML = '[package]\nname = "planted"\nversion = "0.1.0"\nedition = "2021"\n\n[dependencies]\n'
# Published (a description and a license), with `include` naming src/lib.rs alone.
_CARGO_PUBLISHED = _CARGO_TOML.replace(
    'edition = "2021"\n',
    'edition = "2021"\ndescription = "A planted crate"\nlicense = "MIT"\n'
    'include = ["src/lib.rs", "Cargo.toml"]\n',
)
# A documented crates.io typosquat (of rust_decimal), built at run time.
_CRATE_LOOK_ALIKE = "".join(("rust", "decimal"))
# A CI that makes warnings errors only through RUSTFLAGS for the whole workflow, as
# dtolnay/semver's does (its clippy line denies no warnings, so clippy is left out here).
_RUST_CI_DENYING_WARNINGS = (
    "name: ci\non: [push, pull_request]\nenv:\n  RUSTFLAGS: -Dwarnings\njobs:\n  test:\n"
    "    runs-on: ubuntu-latest\n    steps:\n      - uses: actions/checkout@v4\n"
    "      - run: cargo fmt --check\n      - run: cargo test\n      - run: cargo audit\n"
)


def _rust_base(root: Path) -> None:
    _files(root, {
        "Cargo.toml": _CARGO_TOML,
        "Cargo.lock": _CARGO_LOCK,
        "src/lib.rs": _RUST_LIB,
        ".github/workflows/ci.yml": _ci("cargo fmt --check", "cargo clippy -- -D warnings",
                                        "cargo test", "cargo audit"),
        ".gitignore": "target/\n.sdetkit/\nbuild/\n",
    })  # fmt: skip


RUST = Matrix(
    language="rust",
    base=_rust_base,
    tools={lane_id: ("cargo",)
           for lane_id in ("project_checks", "test_integrity", "test_strength", "install")},
    caught_at_least=18,
    defects=(
        Defect("failing_test", "project checks", "project_checks",
               lambda r: _write(r, "src/lib.rs", _RUST_LIB.replace("4);", "5);")),
               rule_prefix="gate_fast.tests:rust"),
        # An unused variable only warns, but the CI's workflow-level RUSTFLAGS make it an error.
        Defect("warning_the_ci_denies", "project checks", "project_checks",
               lambda r: (_write(r, ".github/workflows/ci.yml", _RUST_CI_DENYING_WARNINGS),
                          _write(r, "src/lib.rs", _RUST_LIB.replace(
                              "    a + b\n", "    let unused = 1;\n    a + b\n")))[-1],
               rule_prefix="gate_fast.tests:rust"),
        Defect("test_loading_error", "project checks", "project_checks",
               lambda r: _write(r, "src/lib.rs", _RUST_LIB.replace("assert_eq!(add(2, 2), 4);",
                                                                   "assert_eq!(missing(), 4);")),
               rule_prefix="gate_fast.tests:rust"),
        # Compiles; clippy warns (ptr_arg, len_zero), and the CI denies warnings.
        Defect("lint_error", "project checks", "project_checks",
               lambda r: _write(r, "src/lib.rs", _RUST_LIB.replace(
                   "#[cfg(test)]", "pub fn is_empty(v: &Vec<i64>) -> bool {\n    v.len() == 0\n}\n\n#[cfg(test)]")),
               rule_prefix="gate_fast.lint:rust"),
        # A type error is a compile error: `cargo test` fails on it.
        Defect("type_error", "project checks", "project_checks",
               lambda r: _write(r, "src/lib.rs", _RUST_LIB + '\npub const BAD: i64 = "x";\n'),
               rule_prefix="gate_fast.tests:rust"),
        Defect("secret_in_a_file", "code security", "code_security",
               lambda r: _write(r, "src/config.rs", f'pub const KEY: &str = "{_AWS_KEY}";\n'),
               rule_prefix="security.SEC_SECRET_PATTERN"),
        _gap("credential_literal_in_source", "code security", "code_security",
             _SOURCE_GAP.format(language="Rust")),
        Defect("secret_key_in_settings", "code security", "code_security",
               lambda r: _write(r, "config.toml", f'[server]\n{_SECRET} = "{_RANDOM_KEY}"\n'),
               rule_prefix="security.SEC_SECRET_PATTERN"),
        Defect("dangerous_call", "code security", "code_security",
               lambda r: _write(r, "src/run.rs", "use std::process::Command;\n\n"
                                "pub fn run(line: &str) {\n"
                                '    Command::new("sh").arg("-c").arg(line).status().unwrap();\n}\n'),
               rule_prefix="security.SEC_SUBPROCESS_SHELL_TRUE"),
        Defect("vulnerable_pin", "dependencies", "code_security",
               lambda r: _write(r, "Cargo.lock", _CARGO_LOCK + '\n[[package]]\nname = "smallvec"\n'
                                'version = "1.6.0"\n'
                                'source = "registry+https://github.com/rust-lang/crates.io-index"\n'),
               rule_prefix="security.SEC_DEP_VULN", network=True),
        Defect("look_alike_package", "dependencies", "dependencies",
               lambda r: _write(r, "Cargo.lock", _CARGO_LOCK + f'\n[[package]]\nname = "{_CRATE_LOOK_ALIKE}"\n'
                                'version = "1.23.1"\n'
                                'source = "registry+https://github.com/rust-lang/crates.io-index"\n'),
               rule_prefix="provenance.SUSPICIOUS_NAME"),
        # A git dependency with no rev or tag follows the branch: every build may get new code.
        Defect("unpinned_requirement", "dependencies", "dependencies",
               lambda r: _write(r, "Cargo.toml", _CARGO_TOML + 'helper = { git = "https://example.com/helper.git" }\n'),
               caught_as=("review", "failed"), rule_prefix="provenance.UNPINNED"),
        # rug 1.22.0 is under LGPL-3.0+: Cargo.lock holds no license, deps.dev does.
        Defect("disallowed_license", "dependencies", "dependencies",
               lambda r: _write(r, "Cargo.lock", _CARGO_LOCK + '\n[[package]]\nname = "rug"\n'
                                'version = "1.22.0"\n'
                                'source = "registry+https://github.com/rust-lang/crates.io-index"\n'),
               rule_prefix="provenance.LICENSE_RISK", network=True),
        Defect("no_ci", "repository health", "repo_health", _remove(".github/workflows/ci.yml"),
               caught_as=("review",), rule_prefix="doctor.ci_workflows"),
        # assert_eq!(x, 4) became assert!(x.is_positive()): one assertion still, no comparison.
        Defect("weakened_assertion", "test integrity", "test_integrity",
               lambda r: _write(r, "src/lib.rs", _RUST_LIB.replace(
                   "assert_eq!(add(2, 2), 4);", "assert!(add(2, 2).is_positive());")),
               caught_as=("review", "failed"), rule_prefix="verify_change.assertions_loosened",
               uncommitted=True),
        Defect("skipped_test", "test integrity", "test_integrity",
               lambda r: _write(r, "src/lib.rs", _RUST_LIB.replace("    #[test]\n", "    #[test]\n    #[ignore]\n")),
               caught_as=("review", "failed"), rule_prefix="verify_change.skip_added",
               uncommitted=True),
        Defect("deleted_assertion", "test integrity", "test_integrity",
               lambda r: _write(r, "src/lib.rs", _RUST_LIB.replace("assert_eq!(add(2, 2), 4);",
                                                                   "let _ = add(2, 2);")),
               caught_as=("review", "failed"), rule_prefix="verify_change.assertions_",
               uncommitted=True),
        _gap("lowered_threshold", "test integrity", "test_integrity",
             "verify change does not measure Rust coverage yet (cargo-llvm-cov), so no threshold "
             "is read"),
        Defect("secret_in_git_history", "code security", "code_security",
               lambda r: _write(r, "src/settings.rs", f'pub const KEY: &str = "{_AWS_KEY}";\n'),
               rule_prefix="security.SEC_SECRET_IN_HISTORY", in_history=True),
        # discount() is tested at 0% only: `-` to `+` still passes.
        Defect("surviving_mutant", "test strength", "test_strength",
               lambda r: _write(r, "src/lib.rs", _RUST_LIB.replace(
                   "#[cfg(test)]",
                   "pub fn discount(price: i64, percent: i64) -> i64 {\n    price - price * percent / 100\n}\n\n"
                   "#[cfg(test)]",
               ).replace("    #[test]\n    fn adds()",
                         "    #[test]\n    fn no_discount() {\n        assert_eq!(discount(100, 0), 100);\n    }\n\n"
                         "    #[test]\n    fn adds()")),
               caught_as=("review",), rule_prefix="test_strength.surviving_mutant",
               uncommitted=True),
        _gap("order_dependent_test", "flakiness", "flakiness",
             "cargo test shuffles only on a nightly toolchain (-Z unstable-options --shuffle)"),
        # src/lib.rs loads src/sum.rs, which `include` leaves out: the checkout's tests pass, the
        # crate `cargo publish` uploads does not build.
        Defect("broken_fresh_install", "install", "install",
               lambda r: (_write(r, "Cargo.toml", _CARGO_PUBLISHED),
                          _write(r, "src/sum.rs", "pub fn sum(a: i64, b: i64) -> i64 {\n    a + b\n}\n"),
                          _write(r, "src/lib.rs", "mod sum;\n\n" + _RUST_LIB.replace("    a + b\n", "    sum::sum(a, b)\n")))[-1],
               rule_prefix="install.build_fails"),
    ),
)  # fmt: skip


# --- Java -------------------------------------------------------------------------------------

_POM = """<?xml version="1.0" encoding="UTF-8"?>
<project xmlns="http://maven.apache.org/POM/4.0.0">
  <modelVersion>4.0.0</modelVersion>
  <groupId>example</groupId>
  <artifactId>planted</artifactId>
  <version>0.1.0</version>
  <properties>
    <maven.compiler.release>17</maven.compiler.release>
    <project.build.sourceEncoding>UTF-8</project.build.sourceEncoding>
  </properties>
  <dependencies>
    <dependency>
      <groupId>org.junit.jupiter</groupId>
      <artifactId>junit-jupiter</artifactId>
      <version>5.10.2</version>
      <scope>test</scope>
    </dependency>
  </dependencies>
  <build>
    <pluginManagement>
      <plugins>
        <plugin>
          <groupId>org.jacoco</groupId>
          <artifactId>jacoco-maven-plugin</artifactId>
          <version>0.8.12</version>
          <configuration>
            <rules>
              <rule>
                <limits>
                  <limit>
                    <counter>LINE</counter>
                    <value>COVEREDRATIO</value>
                    <minimum>0.80</minimum>
                  </limit>
                </limits>
              </rule>
            </rules>
          </configuration>
        </plugin>
      </plugins>
    </pluginManagement>
    <plugins>
      <plugin>
        <artifactId>maven-surefire-plugin</artifactId>
        <version>3.2.5</version>
      </plugin>
    </plugins>
  </build>
</project>
"""
_JAVA_ADD = (
    "package planted;\n\npublic final class Add {\n"
    "    public static int add(int a, int b) {\n        return a + b;\n    }\n}\n"
)
_JAVA_TEST = (
    "package planted;\n\nimport static org.junit.jupiter.api.Assertions.assertEquals;\n\n"
    "import org.junit.jupiter.api.Test;\n\nclass AddTest {\n"
    "    @Test\n    void adds() {\n        assertEquals(4, Add.add(2, 2));\n    }\n}\n"
)
_JAVA_DISCOUNT = _JAVA_ADD.replace(
    "        return a + b;\n    }\n",
    "        return a + b;\n    }\n\n    public static int discount(int price, int percent) {\n"
    "        return price - price * percent / 100;\n    }\n",
)
_JAVA_DISCOUNT_TEST = (
    "package planted;\n\nimport static org.junit.jupiter.api.Assertions.assertEquals;\n\n"
    "import org.junit.jupiter.api.Test;\n\nclass DiscountTest {\n"
    "    @Test\n    void noDiscount() {\n        assertEquals(100, Add.discount(100, 0));\n    }\n}\n"
)
_JAVA_ORDER_DEPENDENT = {
    "State.java": "package planted;\n\nfinal class State {\n    static boolean ready;\n}\n",
    "AStateTest.java": "package planted;\n\nimport org.junit.jupiter.api.Test;\n\n"
                       "class AStateTest {\n    @Test\n    void sets() {\n        State.ready = true;\n    }\n}\n",
    "BUsesStateTest.java": "package planted;\n\nimport static org.junit.jupiter.api.Assertions.assertTrue;\n\n"
                           "import org.junit.jupiter.api.Test;\n\nclass BUsesStateTest {\n    @Test\n"
                           "    void uses() {\n        assertTrue(State.ready);\n    }\n}\n",
}  # fmt: skip
_MAIN = "src/main/java/planted/Add.java"
_TEST_FILE = "src/test/java/planted/AddTest.java"


def _java_base(root: Path) -> None:
    _files(root, {
        "pom.xml": _POM,
        _MAIN: _JAVA_ADD,
        _TEST_FILE: _JAVA_TEST,
        ".github/workflows/ci.yml": _ci("mvn -B checkstyle:check", "mvn -B test",
                                        "mvn -B org.owasp:dependency-check-maven:check"),
        ".gitignore": "target/\n.sdetkit/\nbuild/\n",
    })  # fmt: skip


JAVA = Matrix(
    language="java",
    base=_java_base,
    tools={lane_id: ("mvn", "java") for lane_id in
           ("project_checks", "test_integrity", "test_strength", "flakiness")},
    network=frozenset({"project_checks", "test_integrity", "test_strength", "flakiness"}),
    caught_at_least=17,
    defects=(
        Defect("failing_test", "project checks", "project_checks",
               lambda r: _write(r, _TEST_FILE, _JAVA_TEST.replace("assertEquals(4,", "assertEquals(5,")),
               rule_prefix="gate_fast.tests:java"),
        Defect("test_loading_error", "project checks", "project_checks",
               lambda r: _write(r, _TEST_FILE, _JAVA_TEST.replace("Add.add(2, 2)", "Add.missing()")),
               rule_prefix="gate_fast.tests:java"),
        _gap("lint_error", "project checks", "project_checks",
             "gate fast runs no Java linter (checkstyle, spotbugs)"),
        # A type error is a compile error: the Maven build fails on it.
        Defect("type_error", "project checks", "project_checks",
               lambda r: _write(r, _MAIN, _JAVA_ADD.replace(
                   "public final class Add {\n", 'public final class Add {\n    static int bad = "x";\n')),
               rule_prefix="gate_fast.tests:java"),
        Defect("secret_in_a_file", "code security", "code_security",
               lambda r: _write(r, "src/main/java/planted/Config.java",
                                f'package planted;\n\nfinal class Config {{\n    static final String KEY = "{_AWS_KEY}";\n}}\n'),
               rule_prefix="security.SEC_SECRET_PATTERN"),
        _gap("credential_literal_in_source", "code security", "code_security",
             _SOURCE_GAP.format(language="Java")),
        # Spring Boot's settings file, with a random signing key.
        Defect("secret_key_in_settings", "code security", "code_security",
               lambda r: _write(r, "src/main/resources/application.yml",
                                f"jwt:\n  {_SECRET.replace('_', '-')}: {_RANDOM_KEY}\n"),
               rule_prefix="security.SEC_SECRET_PATTERN"),
        Defect("dangerous_call", "code security", "code_security",
               lambda r: _write(r, "src/main/java/planted/Run.java",
                                "package planted;\n\nfinal class Run {\n"
                                "    static void run(String line) throws Exception {\n"
                                '        new ProcessBuilder("sh", "-c", line).start();\n    }\n}\n'),
               rule_prefix="security.SEC_SUBPROCESS_SHELL_TRUE"),
        Defect("vulnerable_pin", "dependencies", "code_security",
               lambda r: _write(r, "pom.xml", _POM.replace("  </dependencies>",
                   "    <dependency>\n      <groupId>org.apache.logging.log4j</groupId>\n"
                   "      <artifactId>log4j-core</artifactId>\n      <version>2.14.1</version>\n"
                   "    </dependency>\n  </dependencies>")),
               rule_prefix="security.SEC_DEP_VULN", network=True),
        _gap("look_alike_package", "dependencies", "dependencies",
             "no documented Maven typosquat is in the look-alike list yet"),
        # A version range lets every build resolve a newer release.
        Defect("unpinned_requirement", "dependencies", "dependencies",
               lambda r: _write(r, "pom.xml", _POM.replace("<version>5.10.2</version>",
                                                          "<version>[5.10,)</version>")),
               caught_as=("review", "failed"), rule_prefix="provenance.UNPINNED"),
        # mariadb-java-client 3.3.2 is under LGPL-2.1: pom.xml holds no license, deps.dev does.
        Defect("disallowed_license", "dependencies", "dependencies",
               lambda r: _write(r, "pom.xml", _POM.replace("  </dependencies>",
                   "    <dependency>\n      <groupId>org.mariadb.jdbc</groupId>\n"
                   "      <artifactId>mariadb-java-client</artifactId>\n      <version>3.3.2</version>\n"
                   "    </dependency>\n  </dependencies>")),
               rule_prefix="provenance.LICENSE_RISK", network=True),
        Defect("no_ci", "repository health", "repo_health", _remove(".github/workflows/ci.yml"),
               caught_as=("review",), rule_prefix="doctor.ci_workflows"),
        # assertEquals(4, x) became assertNotNull(x): one assertion still, no comparison.
        Defect("weakened_assertion", "test integrity", "test_integrity",
               lambda r: _write(r, _TEST_FILE, _JAVA_TEST.replace(
                   "assertEquals(4, Add.add(2, 2));", "assertNotNull(Add.add(2, 2));").replace(
                   "import static org.junit.jupiter.api.Assertions.assertEquals;",
                   "import static org.junit.jupiter.api.Assertions.assertNotNull;")),
               caught_as=("review", "failed"), rule_prefix="verify_change.assertions_loosened",
               uncommitted=True),
        Defect("skipped_test", "test integrity", "test_integrity",
               lambda r: _write(r, _TEST_FILE, _JAVA_TEST.replace(
                   "import org.junit.jupiter.api.Test;\n",
                   "import org.junit.jupiter.api.Disabled;\nimport org.junit.jupiter.api.Test;\n",
               ).replace("    @Test\n", "    @Disabled(\"later\")\n    @Test\n")),
               caught_as=("review", "failed"), rule_prefix="verify_change.skip_added",
               uncommitted=True),
        Defect("deleted_assertion", "test integrity", "test_integrity",
               lambda r: _write(r, _TEST_FILE, _JAVA_TEST.replace(
                   "        assertEquals(4, Add.add(2, 2));\n", "        Add.add(2, 2);\n")),
               caught_as=("review", "failed"), rule_prefix="verify_change.assertions_",
               uncommitted=True),
        # JaCoCo's line minimum 0.80 became 0.10.
        Defect("lowered_threshold", "test integrity", "test_integrity",
               lambda r: _write(r, "pom.xml", _POM.replace("<minimum>0.80</minimum>",
                                                          "<minimum>0.10</minimum>")),
               caught_as=("review", "failed"), rule_prefix="verify_change.coverage_threshold_lowered",
               uncommitted=True),
        Defect("secret_in_git_history", "code security", "code_security",
               lambda r: _write(r, "src/main/java/planted/Settings.java",
                                f'package planted;\n\nfinal class Settings {{\n    static final String KEY = "{_AWS_KEY}";\n}}\n'),
               rule_prefix="security.SEC_SECRET_IN_HISTORY", in_history=True),
        Defect("surviving_mutant", "test strength", "test_strength",
               lambda r: (_write(r, _MAIN, _JAVA_DISCOUNT),
                          _write(r, "src/test/java/planted/DiscountTest.java",
                                 _JAVA_DISCOUNT_TEST))[-1],
               caught_as=("review",), rule_prefix="test_strength.surviving_mutant",
               uncommitted=True),
        # BUsesStateTest passes only after AStateTest: Surefire's random run order reorders them.
        Defect("order_dependent_test", "flakiness", "flakiness",
               lambda r: [_write(r, f"src/test/java/planted/{name}", text)
                          for name, text in _JAVA_ORDER_DEPENDENT.items()][-1],
               caught_as=("review",), rule_prefix="flakiness.flaky_test"),
        _gap("broken_fresh_install", "install", "install", _INSTALL),
    ),
)  # fmt: skip

MATRICES = (GO, RUST, JAVA)
