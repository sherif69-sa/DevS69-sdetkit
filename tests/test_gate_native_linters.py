"""`gate fast` runs Go's and Rust's linters when the project lints with them.

It runs the repository's own checks, so a linter runs only when the project uses it:
- Go: `go vet ./...` when the CI runs `go vet` or `golangci-lint`, or a `.golangci.*` config
  exists (go vet ships with Go; golangci-lint runs it by default).
- Rust: each clippy run of the CI (with its folder, targets and lint flags), or
  `cargo clippy --all-targets` when only a `clippy.toml` asks for clippy. Without the clippy
  component the step cannot run, and says so, never reading as a failure of the code.

The CI's rule that warnings are errors reaches clippy and `cargo test` however the CI spells it:
`-D warnings`, `-Dwarnings`, `--deny warnings` or `--deny=warnings` after clippy's `--`, or
RUSTFLAGS (or CARGO_ENCODED_RUSTFLAGS) in the workflow's, the job's or the step's env. semver
sets `RUSTFLAGS: -Dwarnings` for its whole workflow, and clippy and `cargo test` ran without it,
so a warning its CI rejects read passed. Lint flags are kept as the CI wrote them; flags that
change how the code is built (`-Z`, a job's own `--cfg`, `-C`) are left out, and so is an
argument the CI computes when it runs.

A lint or lint group that a CI job on another toolchain denies (semver's nightly clippy job, with
`-Dclippy::pedantic`) can fail here and not there, since lints differ between clippy versions:
when only it fails, the check reads REVIEW with a major finding, not NO_SHIP. `-D warnings` and
the denies of a job on this toolchain block. A flag this toolchain refuses reads NOT_RUN: the
toolchain, not the code, refused it. A lint the CI names that the code breaks is the code's
failure, never a refusal.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

import sdetkit.front_door  # noqa: F401  (registers the built-in lanes)
from sdetkit import lanes, repo_model, rust_ci
from sdetkit.front_door import common, project_checks
from sdetkit.gates import gate, gate_config


def _ci(root: Path, *runs: str) -> None:
    steps = "".join(f"      - run: {run}\n" for run in runs)
    (root / ".github" / "workflows").mkdir(parents=True)
    (root / ".github" / "workflows" / "ci.yml").write_text(
        "name: ci\non: [push]\njobs:\n  t:\n    runs-on: ubuntu-latest\n    steps:\n" + steps,
        encoding="utf-8",
    )


def _workflow(root: Path, text: str, name: str = "ci.yml") -> None:
    (root / ".github" / "workflows").mkdir(parents=True, exist_ok=True)
    (root / ".github" / "workflows" / name).write_text(text, encoding="utf-8")


def _go(root: Path) -> Path:
    (root / "go.mod").write_text("module example.com/app\n\ngo 1.21\n", encoding="utf-8")
    (root / "app.go").write_text("package app\n", encoding="utf-8")
    (root / "app_test.go").write_text(
        'package app\n\nimport "testing"\n\nfunc TestX(t *testing.T) {}\n', encoding="utf-8"
    )
    return root


def _rust(root: Path, lib: str = "pub fn f() {}\n") -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "Cargo.toml").write_text(
        '[package]\nname = "app"\nversion = "0.1.0"\nedition = "2021"\n', encoding="utf-8"
    )
    (root / "src").mkdir()
    (root / "src" / "lib.rs").write_text(lib, encoding="utf-8")
    return root


def _lint(root: Path) -> dict[str, str]:
    model = repo_model.build_repo_model(root)
    return {c.step_id: c.command for c in model.check_scripts if c.kind == "lint"}


def _clippy(root: Path) -> repo_model.CheckScript:
    [check] = [c for c in repo_model.build_repo_model(root).check_scripts if c.kind == "lint"]
    return check


def _suite(root: Path) -> repo_model.TestSuite:
    [suite] = repo_model.build_repo_model(root).test_suites
    return suite


@pytest.mark.parametrize("run", ["go vet ./...", "golangci-lint run ./..."])
def test_go_vet_runs_when_the_ci_lints_go(tmp_path: Path, run: str) -> None:
    _ci(_go(tmp_path), "go test ./...", run)

    assert _lint(tmp_path) == {"lint:go": "go vet ./..."}


def test_go_vet_runs_when_a_golangci_config_exists(tmp_path: Path) -> None:
    _go(tmp_path)
    (tmp_path / ".golangci.yml").write_text("linters:\n  enable: [govet]\n", encoding="utf-8")

    assert _lint(tmp_path) == {"lint:go": "go vet ./..."}


def test_a_go_project_that_does_not_lint_gets_no_lint_step(tmp_path: Path) -> None:
    _ci(_go(tmp_path), "go test ./...")

    assert _lint(tmp_path) == {}


def test_clippy_runs_as_the_ci_runs_it(tmp_path: Path) -> None:
    _ci(_rust(tmp_path), "cargo test", "cargo clippy --all-targets -- -D warnings")

    assert _lint(tmp_path) == {"lint:rust": "cargo clippy --all-targets -- -D warnings"}


@pytest.mark.parametrize(
    "deny", ["-D warnings", "-Dwarnings", "--deny warnings", "--deny=warnings", "-F warnings"]
)
def test_clippy_carries_the_ci_s_deny_however_it_is_spelled(tmp_path: Path, deny: str) -> None:
    _ci(_rust(tmp_path), "cargo test", f"cargo clippy --all-targets -- {deny}")

    assert _lint(tmp_path) == {"lint:rust": f"cargo clippy --all-targets -- {deny}"}


def test_clippy_keeps_the_ci_s_lint_groups_as_the_ci_wrote_them(tmp_path: Path) -> None:
    run = (
        "cargo clippy --workspace --all-features -- -D clippy::all -Wclippy::pedantic "
        "--allow=clippy::module_name_repetitions --force-warn clippy::dbg_macro"
    )
    _ci(_rust(tmp_path), run)

    assert _lint(tmp_path) == {"lint:rust": run}


def test_clippy_without_denied_warnings_reports_only_errors(tmp_path: Path) -> None:
    _rust(tmp_path)
    (tmp_path / "clippy.toml").write_text('msrv = "1.70"\n', encoding="utf-8")

    assert _lint(tmp_path) == {"lint:rust": "cargo clippy --all-targets"}
    assert _clippy(tmp_path).environment == {}


def test_a_ci_that_does_not_deny_warnings_runs_clippy_and_the_tests_without_flags(
    tmp_path: Path,
) -> None:
    _ci(_rust(tmp_path), "cargo clippy --all-targets", "cargo test")

    assert _lint(tmp_path) == {"lint:rust": "cargo clippy --all-targets"}
    assert _clippy(tmp_path).environment == {}
    assert _suite(tmp_path).environment == {}


def test_a_rust_project_that_does_not_lint_gets_no_lint_step(tmp_path: Path) -> None:
    _ci(_rust(tmp_path), "cargo test")

    assert _lint(tmp_path) == {}


def test_clippy_that_fixes_files_is_not_a_check(tmp_path: Path) -> None:
    _ci(_rust(tmp_path), "cargo clippy --fix --allow-dirty", "cargo test")

    assert _lint(tmp_path) == {}


_RUSTFLAGS_WORKFLOW = """\
name: ci
on: [push]
env:
  RUSTFLAGS: -Dwarnings
jobs:
  test:
    runs-on: ubuntu-latest
    steps:
      - run: cargo clippy --all-targets
      - run: cargo test
"""
_RUSTFLAGS_JOB = """\
name: ci
on: [push]
jobs:
  test:
    runs-on: ubuntu-latest
    env:
      RUSTFLAGS: "-D warnings"
    steps:
      - run: cargo clippy --all-targets
      - run: cargo test
"""
_RUSTFLAGS_STEP = """\
name: ci
on: [push]
jobs:
  test:
    runs-on: ubuntu-latest
    steps:
      - run: cargo clippy --all-targets
        env:
          RUSTFLAGS: --deny warnings
      - name: Test
        env: {RUSTFLAGS: --deny warnings}
        run: |
          cargo build
          cargo test --workspace
"""
_RUSTFLAGS_INLINE = """\
name: ci
on: [push]
jobs:
  test:
    runs-on: ubuntu-latest
    steps:
      - run: RUSTFLAGS="--deny=warnings" cargo clippy --all-targets
      - run: cargo fmt --check && env RUSTFLAGS=--deny=warnings cargo test
"""
_ENCODED_RUSTFLAGS = """\
name: ci
on: [push]
env:
  CARGO_ENCODED_RUSTFLAGS: "-D\\x1fwarnings"
jobs:
  test:
    runs-on: ubuntu-latest
    steps:
      - run: cargo clippy --all-targets
      - run: cargo test
"""


@pytest.mark.parametrize(
    ("workflow", "variable", "value"),
    [
        (_RUSTFLAGS_WORKFLOW, "RUSTFLAGS", "-Dwarnings"),
        (_RUSTFLAGS_JOB, "RUSTFLAGS", "-D warnings"),
        (_RUSTFLAGS_STEP, "RUSTFLAGS", "--deny warnings"),
        (_RUSTFLAGS_INLINE, "RUSTFLAGS", "--deny=warnings"),
        (_ENCODED_RUSTFLAGS, "CARGO_ENCODED_RUSTFLAGS", "-D\x1fwarnings"),
    ],
    ids=["workflow-env", "job-env", "step-env", "inline", "encoded"],
)
def test_the_ci_s_rustflags_reach_clippy_and_the_tests(
    tmp_path: Path, workflow: str, variable: str, value: str
) -> None:
    _workflow(_rust(tmp_path), workflow)

    clippy, suite = _clippy(tmp_path), _suite(tmp_path)

    assert clippy.command == "cargo clippy --all-targets"
    assert clippy.environment == {variable: value}
    assert suite.environment == {variable: value}
    assert (clippy.env_from, suite.env_from) == (".github/workflows/ci.yml",) * 2


def test_flags_that_change_the_build_are_left_out_and_lint_flags_kept(tmp_path: Path) -> None:
    _workflow(
        _rust(tmp_path),
        "name: ci\non: [push]\nenv:\n"
        "  RUSTFLAGS: -Zrandomize-layout -C target-cpu=native -Dwarnings\n"
        "jobs:\n  lint:\n    runs-on: ubuntu-latest\n"
        "    env:\n      RUSTFLAGS: --cfg tokio_unstable ${{ env.RUSTFLAGS }}\n    steps:\n"
        "      - run: cargo +nightly clippy --locked --target wasm32-unknown-unknown -Zbuild-std "
        "--all-targets -- -Z unstable-options --cfg=docsrs -D warnings\n"
        "      - run: cargo test -Zbuild-std --frozen\n",
    )

    clippy, suite = _clippy(tmp_path), _suite(tmp_path)

    assert clippy.command == "cargo clippy --all-targets -- -D warnings"
    assert clippy.environment == {"RUSTFLAGS": "-Dwarnings"}
    assert clippy.toolchains == ("nightly",)
    # The job's own --cfg goes too: it builds the code that one job tests.
    assert suite.environment == {"RUSTFLAGS": "-Dwarnings"}


def test_a_cfg_the_whole_workflow_builds_with_stays_beside_the_lint_flags(tmp_path: Path) -> None:
    # RUSTFLAGS replaces the project's own `build.rustflags`: a --cfg every job builds with is
    # how the code builds, and without it code behind it would not compile here.
    _workflow(
        _rust(tmp_path),
        "name: ci\non: [push]\nenv:\n"
        "  RUSTFLAGS: --cfg tokio_unstable -Dwarnings -Dclippy::pedantic\n"
        "jobs:\n  test:\n    runs-on: ubuntu-latest\n    steps:\n"
        "      - uses: dtolnay/rust-toolchain@nightly\n"
        "      - run: cargo clippy\n      - run: cargo test\n",
    )

    clippy, suite = _clippy(tmp_path), _suite(tmp_path)

    flags = {"RUSTFLAGS": "--cfg tokio_unstable -Dwarnings -Dclippy::pedantic"}
    assert (clippy.environment, suite.environment) == (flags, flags)
    assert clippy.without_toolchain_lints().environment == {
        "RUSTFLAGS": "--cfg tokio_unstable -Dwarnings"
    }


# The shape of dtolnay/semver's .github/workflows/ci.yml at 280ebcb6: RUSTFLAGS for the whole
# workflow (line 13), `-Zrandomize-layout` appended through $GITHUB_ENV on nightly only (33-36),
# `cargo test` (37), the node job's own `--cfg test_node_semver` (61), and clippy on nightly with
# the pedantic group denied (97).
SEMVER_CI = """\
name: CI

on:
  push:
  pull_request:
  workflow_dispatch:
  schedule: [cron: "40 1 * * *"]

permissions:
  contents: read

env:
  RUSTFLAGS: -Dwarnings

jobs:
  pre_ci:
    uses: dtolnay/.github/.github/workflows/pre_ci.yml@master

  test:
    name: Rust ${{matrix.rust}}
    needs: pre_ci
    if: needs.pre_ci.outputs.continue
    runs-on: ubuntu-latest
    strategy:
      fail-fast: false
      matrix:
        rust: [nightly, beta, stable, 1.31.0]
    timeout-minutes: 45
    steps:
      - uses: actions/checkout@v4
      - uses: dtolnay/rust-toolchain@master
        with:
          toolchain: ${{matrix.rust}}
      - name: Enable type layout randomization
        run: echo RUSTFLAGS=${RUSTFLAGS}\\ -Zrandomize-layout >> $GITHUB_ENV
        if: matrix.rust == 'nightly'
      - run: cargo test
      - run: cargo check --no-default-features

  node:
    name: Node
    needs: pre_ci
    if: needs.pre_ci.outputs.continue
    runs-on: ubuntu-latest
    timeout-minutes: 45
    steps:
      - uses: actions/checkout@v4
      - uses: dtolnay/rust-toolchain@stable
      - run: npm install semver
      - run: cargo test
        env:
          RUSTFLAGS: --cfg test_node_semver ${{env.RUSTFLAGS}}

  clippy:
    name: Clippy
    runs-on: ubuntu-latest
    if: github.event_name != 'pull_request'
    timeout-minutes: 45
    steps:
      - uses: actions/checkout@v4
      - uses: dtolnay/rust-toolchain@clippy
      - run: cargo clippy --tests --benches -- -Dclippy::all -Dclippy::pedantic
"""


def test_semver_s_ci_carries_its_rustflags_and_its_clippy_denies(tmp_path: Path) -> None:
    _workflow(_rust(tmp_path), SEMVER_CI)

    clippy, suite = _clippy(tmp_path), _suite(tmp_path)

    assert clippy.command == "cargo clippy --tests --benches -- -Dclippy::all -Dclippy::pedantic"
    assert clippy.environment == {"RUSTFLAGS": "-Dwarnings"}
    assert clippy.toolchains == ("nightly",)
    # The test job's flags: neither the nightly-only -Zrandomize-layout nor the node job's --cfg.
    assert suite.commands == ("cargo test",)
    assert suite.environment == {"RUSTFLAGS": "-Dwarnings"}
    assert suite.toolchains == ("nightly", "beta", "stable", "1.31.0")


@pytest.mark.parametrize(
    ("jobs", "toolchains"),
    [
        ("      - uses: dtolnay/rust-toolchain@nightly\n      - run: cargo test\n", ("nightly",)),
        (
            "      - uses: dtolnay/rust-toolchain@nightly\n      - run: cargo test\n"
            "  default:\n    runs-on: ubuntu-latest\n    steps:\n      - run: cargo test\n",
            (),
        ),
    ],
    ids=["nightly-only", "nightly-and-the-default"],
)
def test_the_tests_know_the_toolchains_the_ci_runs_them_on_without_rustflags_too(
    tmp_path: Path, jobs: str, toolchains: tuple[str, ...]
) -> None:
    _workflow(
        _rust(tmp_path),
        "name: ci\non: [push]\njobs:\n  test:\n    runs-on: ubuntu-latest\n    steps:\n" + jobs,
    )

    suite = _suite(tmp_path)

    assert (suite.toolchains, suite.environment) == (toolchains, {})


def test_without_the_lints_of_another_toolchain_only_what_blocks_everywhere_is_left(
    tmp_path: Path,
) -> None:
    _workflow(_rust(tmp_path), SEMVER_CI)

    blocking = _clippy(tmp_path).without_toolchain_lints()

    assert blocking.command == "cargo clippy --tests --benches"
    assert blocking.environment == {"RUSTFLAGS": "-Dwarnings"}


def test_allowed_lints_stay_when_the_toolchain_s_own_lints_go(tmp_path: Path) -> None:
    _ci(
        _rust(tmp_path),
        "cargo clippy -- -W clippy::pedantic -D warnings -A clippy::module_name_repetitions",
    )

    blocking = _clippy(tmp_path).without_toolchain_lints()

    assert blocking.command == "cargo clippy -- -D warnings -A clippy::module_name_repetitions"


def test_a_clippy_step_that_runs_on_one_matrix_toolchain_names_that_one(tmp_path: Path) -> None:
    _workflow(
        _rust(tmp_path),
        "name: ci\non: [push]\njobs:\n  test:\n    runs-on: ubuntu-latest\n"
        "    strategy:\n      matrix:\n        rust: [stable, nightly]\n    steps:\n"
        "      - uses: actions-rs/toolchain@v1\n        with:\n"
        "          toolchain: ${{ matrix.rust }}\n"
        "      - run: cargo clippy -- -D clippy::pedantic\n"
        "        if: matrix.rust == 'nightly'\n"
        "      - run: cargo test\n",
    )

    assert _clippy(tmp_path).toolchains == ("nightly",)


def test_a_job_or_step_that_may_fail_does_not_decide_what_fails_here(tmp_path: Path) -> None:
    _workflow(
        _rust(tmp_path),
        "name: ci\non: [push]\njobs:\n  experimental:\n    runs-on: ubuntu-latest\n"
        "    continue-on-error: true\n    env:\n      RUSTFLAGS: -Dwarnings\n    steps:\n"
        "      - run: cargo clippy -- -D warnings -D clippy::pedantic\n"
        "      - run: cargo test\n"
        "  lint:\n    runs-on: ubuntu-latest\n    steps:\n"
        "      - run: cargo clippy -- -D clippy::nursery\n"
        "        continue-on-error: true\n"
        "      - run: cargo clippy --all-targets\n",
    )

    clippy = _clippy(tmp_path)

    assert (clippy.command, clippy.environment) == ("cargo clippy --all-targets", {})
    assert _suite(tmp_path).environment == {}


def test_rustup_run_and_shell_keywords_do_not_hide_the_ci_s_commands(tmp_path: Path) -> None:
    _workflow(
        _rust(tmp_path),
        "name: ci\non: [push]\njobs:\n  test:\n    runs-on: ubuntu-latest\n    steps:\n"
        "      - run: rustup run nightly cargo clippy --all-targets -- -D warnings\n"
        "      - run: if true; then cargo test --locked; fi\n"
        "        env:\n          RUSTFLAGS: -Dwarnings\n",
    )

    clippy = _clippy(tmp_path)

    assert (clippy.command, clippy.toolchains) == (
        "cargo clippy --all-targets -- -D warnings",
        ("nightly",),
    )
    assert _suite(tmp_path).environment == {"RUSTFLAGS": "-Dwarnings"}


@pytest.mark.parametrize(
    ("run", "command"),
    [
        (
            "cargo clippy --all-targets ${{ matrix.features }} -- -D warnings",
            "cargo clippy --all-targets -- -D warnings",
        ),
        (
            "cargo clippy --target ${{ matrix.target }} --all-targets -- -D warnings",
            "cargo clippy --all-targets -- -D warnings",
        ),
        (
            'cargo clippy --features "${{ matrix.features }}" --workspace -- -D warnings',
            "cargo clippy --workspace -- -D warnings",
        ),
        (
            "cargo clippy -p $CRATE --all-targets -- -D warnings -W $EXTRA_LINT",
            "cargo clippy --all-targets -- -D warnings",
        ),
        (
            "cargo clippy --all-targets --message-format=json -- -D warnings | clippy-sarif",
            "cargo clippy --all-targets -- -D warnings",
        ),
    ],
    ids=["matrix-value", "option-value", "quoted-value", "shell-variables", "output-format"],
)
def test_an_argument_the_ci_computes_when_it_runs_is_left_out_with_its_option(
    tmp_path: Path, run: str, command: str
) -> None:
    _ci(_rust(tmp_path), run)

    assert _lint(tmp_path) == {"lint:rust": command}


def test_an_env_value_the_ci_s_command_names_is_read_as_that_value(tmp_path: Path) -> None:
    _workflow(
        _rust(tmp_path),
        "name: ci\non: [push]\nenv:\n  FEATURES: --all-features\n  rust_clippy: '1.80'\n"
        "jobs:\n  lint:\n    runs-on: ubuntu-latest\n    steps:\n"
        "      - uses: dtolnay/rust-toolchain@master\n        with:\n"
        "          toolchain: ${{ env.rust_clippy }}\n"
        "      - run: cargo clippy ${{ env.FEATURES }} -- -D clippy::pedantic\n",
    )

    clippy = _clippy(tmp_path)

    assert (clippy.command, clippy.toolchains) == (
        "cargo clippy --all-features -- -D clippy::pedantic",
        ("1.80",),
    )


def test_a_healthy_project_whose_ci_computes_clippy_s_arguments_passes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _workflow(
        _rust(tmp_path),
        "name: ci\non: [push]\njobs:\n  lint:\n    runs-on: ubuntu-latest\n    strategy:\n"
        "      matrix:\n        target: [x86_64-unknown-linux-gnu]\n    steps:\n"
        "      - run: cargo clippy --target ${{ matrix.target }} --all-targets -- -D warnings\n"
        "      - run: cargo test\n",
    )

    code, payload, _ = _gate_fast(
        monkeypatch,
        capsys,
        tmp_path,
        lambda cmd, env: "" if all("$" not in w and "matrix" not in w for w in cmd) else "boom",
    )

    assert (code, payload["verdict"]["decision"]) == (0, "SHIP")


def test_the_ci_s_cd_moves_the_commands_after_it_into_that_folder(tmp_path: Path) -> None:
    _rust(tmp_path / "crate")
    _workflow(
        tmp_path,
        "name: ci\non: [push]\nenv:\n  RUSTFLAGS: -Dwarnings\njobs:\n  test:\n"
        "    runs-on: ubuntu-latest\n    steps:\n      - run: cd crate && cargo test\n",
    )

    [suite] = [s for s in repo_model.build_repo_model(tmp_path).test_suites]

    assert (suite.working_directory, suite.environment) == ("crate", {"RUSTFLAGS": "-Dwarnings"})


def test_every_cargo_command_on_a_line_of_another_ci_is_read(tmp_path: Path) -> None:
    _rust(tmp_path)
    (tmp_path / ".gitlab-ci.yml").write_text(
        "test:\n  script:\n    - RUSTFLAGS=-Dwarnings cargo test && cargo clippy -- -D warnings\n",
        encoding="utf-8",
    )

    assert _lint(tmp_path) == {"lint:rust": "cargo clippy -- -D warnings"}
    assert _suite(tmp_path).environment == {"RUSTFLAGS": "-Dwarnings"}


def test_a_command_the_ci_runs_through_a_wrapper_is_still_read(tmp_path: Path) -> None:
    _ci(
        _rust(tmp_path),
        "nix develop --command cargo clippy --all-targets -- -D warnings",
        "timeout 600 env RUSTFLAGS=-Dwarnings cargo test",
    )

    assert _lint(tmp_path) == {"lint:rust": "cargo clippy --all-targets -- -D warnings"}
    assert _suite(tmp_path).environment == {"RUSTFLAGS": "-Dwarnings"}


_TWO_CLIPPY_RUNS = """\
name: ci
on: [push]
jobs:
  quick:
    runs-on: ubuntu-latest
    steps:
      - run: cargo clippy -- -D warnings
  strict:
    runs-on: ubuntu-latest
    steps:
      - run: cargo clippy --all-targets --all-features -- -D warnings
      - run: cargo test
"""


def test_each_clippy_run_of_the_ci_is_a_check_of_its_own(tmp_path: Path) -> None:
    # Each lints code the other does not: the strict one the tests, the quick one the code
    # behind `#[cfg(not(feature = ...))]`. The CI fails when either does.
    _workflow(_rust(tmp_path), _TWO_CLIPPY_RUNS)

    assert _lint(tmp_path) == {
        "lint:rust": "cargo clippy -- -D warnings",
        "lint:rust#2": "cargo clippy --all-targets --all-features -- -D warnings",
    }


def test_a_clippy_run_of_another_crate_of_the_workspace_runs_in_that_crate(
    tmp_path: Path,
) -> None:
    _rust(tmp_path / "core")
    _rust(tmp_path / "derive")
    (tmp_path / "Cargo.toml").write_text(
        '[workspace]\nmembers = ["core", "derive"]\n', encoding="utf-8"
    )
    _ci(
        tmp_path,
        "cargo clippy --manifest-path core/Cargo.toml -- -Dclippy::all",
        "cargo clippy --manifest-path=derive/Cargo.toml -- -Dclippy::all",
    )

    assert _lint(tmp_path) == {
        "lint:rust:core": "cargo clippy -- -Dclippy::all",
        "lint:rust:derive": "cargo clippy -- -Dclippy::all",
    }


@pytest.mark.parametrize(
    ("other", "toolchains"),
    [("dtolnay/rust-toolchain@1.70", ("stable", "nightly", "1.70")), ("actions/checkout@v4", ())],
    ids=["named", "the-ci-s-default"],
)
def test_the_same_clippy_run_on_several_toolchains_is_one_check_on_all_of_them(
    tmp_path: Path, other: str, toolchains: tuple[str, ...]
) -> None:
    _workflow(
        _rust(tmp_path),
        "name: ci\non: [push]\njobs:\n  lint:\n    runs-on: ubuntu-latest\n    strategy:\n"
        "      matrix:\n        rust: [stable, nightly]\n    steps:\n"
        "      - uses: dtolnay/rust-toolchain@master\n        with:\n"
        "          toolchain: ${{ matrix.rust }}\n"
        "      - run: cargo clippy -- -D clippy::pedantic\n"
        f"  msrv:\n    runs-on: ubuntu-latest\n    steps:\n      - uses: {other}\n"
        "      - run: cargo clippy -- -D clippy::pedantic\n",
    )

    [check] = [c for c in repo_model.build_repo_model(tmp_path).check_scripts if c.kind == "lint"]

    assert (check.command, check.toolchains) == ("cargo clippy -- -D clippy::pedantic", toolchains)


def test_a_warning_only_one_of_the_ci_s_clippy_runs_lints_fails_the_gate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _workflow(_rust(tmp_path), _TWO_CLIPPY_RUNS)

    code, payload, calls = _gate_fast(
        monkeypatch,
        capsys,
        tmp_path,
        lambda cmd, env: UNUSED_OUTPUT if "--all-targets" in cmd else "",
    )

    assert [cmd for cmd, _ in calls] == [
        ["cargo", "clippy", "--", "-D", "warnings"],
        ["cargo", "clippy", "--all-targets", "--all-features", "--", "-D", "warnings"],
        ["cargo", "test"],
    ]
    assert (code, payload["verdict"]["decision"]) == (2, "NO_SHIP")
    assert payload["failed_steps"] == ["lint:rust#2"]


@pytest.mark.parametrize(
    ("ci", "channel", "version", "matches"),
    [
        ("stable", "stable", "1.100.1", True),
        ("nightly", "stable", "1.100.1", False),
        ("nightly-2026-11-30", "nightly", "1.102.0", True),
        ("beta", "nightly", "1.102.0", False),
        ("1.100", "stable", "1.100.1", True),
        ("1.100.1", "stable", "1.100.1", True),
        ("1.31.0", "stable", "1.100.1", False),
        ("${{ matrix.rust }}", "stable", "1.100.1", False),
    ],
)
def test_a_ci_toolchain_matches_the_one_here_by_channel_or_pinned_version(
    ci: str, channel: str, version: str, matches: bool
) -> None:
    assert rust_ci.toolchain_matches(ci, channel, version) is matches


def test_without_the_clippy_component_the_step_says_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ci(_rust(tmp_path), "cargo clippy")
    [check] = [c for c in repo_model.build_repo_model(tmp_path).check_scripts if c.kind == "lint"]
    monkeypatch.setattr(gate_config.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(gate_config, "_clippy_installed", lambda root: False)

    plan = gate_config.plan_check(tmp_path, check)

    assert plan.skip_reason == "clippy is not installed: rustup component add clippy"


def test_go_vet_needs_only_go(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _ci(_go(tmp_path), "go vet ./...")
    [check] = [c for c in repo_model.build_repo_model(tmp_path).check_scripts if c.kind == "lint"]
    monkeypatch.setattr(
        gate_config.shutil, "which", lambda name: f"/usr/bin/{name}" if name == "go" else None
    )

    assert gate_config.plan_check(tmp_path, check).args == ("go vet ./...",)


# --- how gate fast runs them --------------------------------------------------------------------

# What clippy prints for a pedantic lint (stable clippy; the CI's nightly may not report it).
PEDANTIC_OUTPUT = """\
error: item in documentation is missing backticks
 --> src/lib.rs:1:9
  |
1 | /// The semver crate.
  |         ^^^^^^
  |
  = note: `-D clippy::doc-markdown` implied by `-D clippy::pedantic`

error: could not compile `app` (lib) due to 1 previous error
"""
# What rustc printed (1.75) for a warning the CI's -Dwarnings turns into an error.
UNUSED_OUTPUT = """\
error: unused variable: `unused`
 --> src/lib.rs:2:9
  |
2 |     let unused = 1;
  |         ^^^^^^ help: if this is intentional, prefix it with an underscore: `_unused`
  |
  = note: `-D unused-variables` implied by `-D warnings`
  = help: to override `-D warnings` add `#[allow(unused_variables)]`

error: could not compile `app` (lib) due to previous error
"""
# What rustc printed (1.75) for a lint name the CI passes that this toolchain does not know.
UNKNOWN_LINT_OUTPUT = """\
error[E0602]: unknown lint: `clippy::needless_pass_by_ref_mut`
  |
  = note: requested on the command line with `-D clippy::needless_pass_by_ref_mut`
  = note: `-D unknown-lints` implied by `-D warnings`
  = help: to override `-D warnings` add `#[allow(unknown_lints)]`

For more information about this error, try `rustc --explain E0602`.
error: could not compile `app` (lib) due to previous error
"""


def _gate_fast(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    root: Path,
    fails: Any,
    *,
    local: tuple[str, str] | None = ("stable", "1.100.1"),
) -> tuple[int, dict[str, Any], list[tuple[list[str], dict[str, str]]]]:
    """gate fast on `root` with each command faked: `fails(cmd, env)` returns the output of a
    failing run, or "" for a passing one."""

    calls: list[tuple[list[str], dict[str, str]]] = []

    def fake_run(cmd: list[str], cwd: Path, env: dict[str, str] | None = None) -> dict[str, Any]:
        calls.append((cmd, dict(env or {})))
        output = fails(cmd, dict(env or {}))
        rc = 101 if output else 0
        return {"cmd": cmd, "rc": rc, "ok": rc == 0, "stdout": "", "stderr": output}

    monkeypatch.setattr(gate, "_run", fake_run)
    monkeypatch.setattr(gate_config.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(gate_config, "_clippy_installed", lambda root: True)
    monkeypatch.setattr(gate, "local_rust_toolchain", lambda workdir: local)
    code = gate.main(["fast", "--root", str(root), "--no-doctor", "--format", "json"])
    return code, json.loads(capsys.readouterr().out), calls


def _steps(payload: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {step["id"]: step for step in payload["steps"]}


def _lane(monkeypatch: pytest.MonkeyPatch, root: Path, payload: dict[str, Any]) -> dict[str, Any]:
    """The project_checks lane reading `payload` as the report gate fast wrote."""

    def fake_report(ctx: lanes.LaneContext, args: Any, *, name: str) -> tuple[Any, Any, Any]:
        run = {
            "command": ["sdetkit", "gate", "fast"],
            "cwd": str(ctx.root),
            "rc": 0,
            "duration": 0.1,
            "stdout": "",
            "stderr": "",
            "interpreter": None,
        }
        return run, ["sdetkit", "gate", "fast"], payload

    monkeypatch.setattr(common, "run_report", fake_report)
    evidence = root.parent / f"{root.name}-evidence"
    evidence.mkdir()
    record = dict(
        project_checks.LANE.run(
            repo_model.build_repo_model(root), lanes.LaneContext(root, evidence)
        )
    )
    assert lanes.validate_lane(record) == []
    return record


def test_the_ci_s_rustflags_are_set_for_clippy_and_cargo_test(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _workflow(_rust(tmp_path), _RUSTFLAGS_WORKFLOW)

    code, payload, calls = _gate_fast(monkeypatch, capsys, tmp_path, lambda cmd, env: "")

    assert code == 0
    assert calls == [
        (["cargo", "clippy", "--all-targets"], {"RUSTFLAGS": "-Dwarnings"}),
        (["cargo", "test"], {"RUSTFLAGS": "-Dwarnings"}),
    ]
    for step_id in ("lint:rust", "tests:rust"):
        step = _steps(payload)[step_id]
        assert step["env"] == {"RUSTFLAGS": "-Dwarnings"}
        assert step["env_from"] == ".github/workflows/ci.yml"
    assert payload["verdict"]["decision"] == "SHIP"


def test_a_warning_the_ci_denies_fails_the_tests_and_the_next_command_carries_the_flags(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _workflow(_rust(tmp_path), _RUSTFLAGS_WORKFLOW)

    code, payload, _ = _gate_fast(
        monkeypatch,
        capsys,
        tmp_path,
        lambda cmd, env: UNUSED_OUTPUT if env.get("RUSTFLAGS") == "-Dwarnings" else "",
    )

    assert code == 2
    assert payload["failed_steps"] == ["lint:rust", "tests:rust"]
    assert payload["verdict"]["decision"] == "NO_SHIP"
    assert (
        payload["verdict"]["next_action"] == "env RUSTFLAGS=-Dwarnings cargo clippy --all-targets"
    )
    assert "env RUSTFLAGS=-Dwarnings cargo test" in payload["recommendations"]


def test_a_lint_only_another_toolchain_s_ci_job_denies_reads_review_not_no_ship(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _workflow(_rust(tmp_path), SEMVER_CI)

    code, payload, calls = _gate_fast(
        monkeypatch,
        capsys,
        tmp_path,
        lambda cmd, env: PEDANTIC_OUTPUT if "-Dclippy::pedantic" in cmd else "",
    )

    full = ["cargo", "clippy", "--tests", "--benches", "--", "-Dclippy::all", "-Dclippy::pedantic"]
    blocking = ["cargo", "clippy", "--tests", "--benches"]
    assert [cmd for cmd, _ in calls] == [full, blocking, ["cargo", "test"]]
    assert {tuple(cmd): env for cmd, env in calls}[tuple(blocking)] == {"RUSTFLAGS": "-Dwarnings"}
    assert code == 0
    assert payload["failed_steps"] == []
    step = _steps(payload)["lint:rust"]
    assert step["ok"] is True and step["cmd"] == full
    assert "nightly" in step["review"] and "stable 1.100.1" in step["review"]
    assert payload["verdict"]["decision"] == "REVIEW"
    command = (
        "env RUSTFLAGS=-Dwarnings cargo clippy --tests --benches -- -Dclippy::all "
        "-Dclippy::pedantic"
    )
    assert payload["verdict"]["next_action"] == command

    record = _lane(monkeypatch, tmp_path, payload)

    assert record["status"] == lanes.LANE_REVIEW
    [finding] = record["findings"]
    assert (finding["severity"], finding["rule_id"]) == ("major", "gate_fast.lint:rust")
    assert finding["verify"] == command
    assert "src/lib.rs:1:9" in finding["evidence"]


def test_the_same_lints_on_the_ci_s_own_toolchain_block(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _workflow(_rust(tmp_path), SEMVER_CI)

    code, payload, calls = _gate_fast(
        monkeypatch,
        capsys,
        tmp_path,
        lambda cmd, env: PEDANTIC_OUTPUT if "-Dclippy::pedantic" in cmd else "",
        local=("nightly", "1.102.0"),
    )

    assert len(calls) == 2  # clippy once, as the CI runs it, then the tests
    assert code == 2
    assert payload["failed_steps"] == ["lint:rust"]
    assert payload["verdict"]["decision"] == "NO_SHIP"

    record = _lane(monkeypatch, tmp_path, payload)

    assert record["status"] == lanes.FAILED
    assert [f["severity"] for f in record["findings"]] == ["blocker"]


def test_a_warning_the_ci_denies_blocks_whatever_toolchain_its_clippy_job_runs_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _workflow(_rust(tmp_path), SEMVER_CI)

    code, payload, _ = _gate_fast(
        monkeypatch,
        capsys,
        tmp_path,
        lambda cmd, env: UNUSED_OUTPUT if "clippy" in cmd else "",
    )

    assert code == 2
    assert payload["verdict"]["decision"] == "NO_SHIP"
    step = _steps(payload)["lint:rust"]
    # The failure that blocks is the one without the nightly job's lint groups.
    assert step["cmd"] == ["cargo", "clippy", "--tests", "--benches"]
    assert step["env"] == {"RUSTFLAGS": "-Dwarnings"}
    assert "review" not in step


def test_an_unknown_toolchain_here_never_turns_another_toolchain_s_lints_into_blockers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _workflow(_rust(tmp_path), SEMVER_CI)

    _, payload, _ = _gate_fast(
        monkeypatch,
        capsys,
        tmp_path,
        lambda cmd, env: PEDANTIC_OUTPUT if "-Dclippy::pedantic" in cmd else "",
        local=None,
    )

    assert payload["verdict"]["decision"] == "REVIEW"


def test_a_flag_this_toolchain_refuses_reads_not_run_not_no_ship(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _workflow(
        _rust(tmp_path),
        "name: ci\non: [push]\nenv:\n  RUSTFLAGS: -Dwarnings\njobs:\n  lint:\n"
        "    runs-on: ubuntu-latest\n    steps:\n      - uses: dtolnay/rust-toolchain@stable\n"
        "      - run: cargo clippy -- -D clippy::needless_pass_by_ref_mut\n",
    )

    code, payload, _ = _gate_fast(
        monkeypatch,
        capsys,
        tmp_path,
        lambda cmd, env: UNKNOWN_LINT_OUTPUT if "clippy" in cmd else "",
    )

    assert code == 2
    assert payload["verdict"]["decision"] == "NOT_RUN"
    step = _steps(payload)["lint:rust"]
    assert step["environment_problem"] == (
        "this Rust toolchain refuses the CI's flag `-D clippy::needless_pass_by_ref_mut` "
        "(unknown lint: `clippy::needless_pass_by_ref_mut`)"
    )
    assert step["next_command"] == "rustup update && python -m sdetkit gate fast"


# What clippy prints when the code breaks a lint the CI names on the command line: rustc names
# the flag under the error, as it does under a lint name it refuses.
NAMED_LINT_OUTPUT = """\
error: used `unwrap()` on an `Option` value
 --> src/lib.rs:2:5
  |
2 |     v.first().unwrap()
  |     ^^^^^^^^^^^^^^^^^^
  |
  = help: if this value is `None`, it will panic
  = note: requested on the command line with `-D clippy::unwrap-used`

error: could not compile `app` (lib) due to 1 previous error
"""
# What cargo 1.75 printed for an argument of the CI's that it does not take.
UNEXPECTED_ARGUMENT_OUTPUT = """\
error: unexpected argument '--no-such-flag' found

Usage: cargo check --all-targets

For more information, try '--help'.
"""


def test_a_lint_the_ci_names_and_the_code_breaks_blocks_and_is_not_read_as_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _workflow(
        _rust(tmp_path),
        "name: ci\non: [push]\njobs:\n  lint:\n    runs-on: ubuntu-latest\n    steps:\n"
        "      - uses: dtolnay/rust-toolchain@stable\n"
        "      - run: cargo clippy -- -D clippy::unwrap_used\n",
    )

    code, payload, _ = _gate_fast(
        monkeypatch,
        capsys,
        tmp_path,
        lambda cmd, env: NAMED_LINT_OUTPUT if "clippy" in cmd else "",
    )

    assert (code, payload["verdict"]["decision"]) == (2, "NO_SHIP")
    step = _steps(payload)["lint:rust"]
    assert step["ok"] is False and "environment_problem" not in step


def test_an_argument_of_the_ci_s_this_cargo_does_not_take_reads_not_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _ci(_rust(tmp_path), "cargo clippy --all-targets --no-such-flag -- -D warnings")

    code, payload, _ = _gate_fast(
        monkeypatch,
        capsys,
        tmp_path,
        lambda cmd, env: UNEXPECTED_ARGUMENT_OUTPUT if "clippy" in cmd else "",
    )

    assert (code, payload["verdict"]["decision"]) == (2, "NOT_RUN")
    assert _steps(payload)["lint:rust"]["environment_problem"] == (
        "this cargo does not take the CI's argument `--no-such-flag`"
    )


def test_a_flag_only_another_toolchain_s_job_passes_and_this_one_refuses_reads_not_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _workflow(
        _rust(tmp_path),
        "name: ci\non: [push]\nenv:\n  RUSTFLAGS: -Dwarnings\njobs:\n  lint:\n"
        "    runs-on: ubuntu-latest\n    steps:\n      - uses: dtolnay/rust-toolchain@nightly\n"
        "      - run: cargo clippy -- -D clippy::needless_pass_by_ref_mut\n",
    )

    _, payload, _ = _gate_fast(
        monkeypatch,
        capsys,
        tmp_path,
        lambda cmd, env: UNKNOWN_LINT_OUTPUT if "-D" in cmd else "",
    )

    assert payload["verdict"]["decision"] == "NOT_RUN"
    assert _steps(payload)["lint:rust"]["next_command"] == (
        "rustup toolchain install nightly --component clippy && "
        "RUSTUP_TOOLCHAIN=nightly python -m sdetkit gate fast"
    )


# --- on a real toolchain (cargo; clippy where it is installed) ---------------------------------

_NEEDS_CARGO = pytest.mark.skipif(not shutil.which("cargo"), reason="needs cargo")
_WARNING = "pub fn add(a: i64, b: i64) -> i64 {\n    let unused = 1;\n    a + b\n}\n"


def _real_gate_fast(root: Path) -> tuple[int, dict[str, Any]]:
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    out = root.parent / "gate.json"
    code = gate.main(["fast", "--root", str(root), "--no-doctor", "--format", "json", "--out",
                      str(out)])  # fmt: skip
    return code, json.loads(out.read_text(encoding="utf-8"))


@_NEEDS_CARGO
def test_on_cargo_a_warning_the_ci_denies_fails_the_tests_with_its_file_and_line(
    tmp_path: Path,
) -> None:
    root = _rust(tmp_path / "app", _WARNING)
    _workflow(root, "name: ci\non: [push]\nenv:\n  RUSTFLAGS: -Dwarnings\njobs:\n  test:\n"
                    "    runs-on: ubuntu-latest\n    steps:\n      - run: cargo test\n")  # fmt: skip

    code, payload = _real_gate_fast(root)

    assert (code, payload["verdict"]["decision"]) == (2, "NO_SHIP")
    step = _steps(payload)["tests:rust"]
    assert step["ok"] is False and "environment_problem" not in step
    assert "src/lib.rs:2:9" in step["stderr"]


@_NEEDS_CARGO
def test_on_cargo_the_same_warning_passes_when_the_ci_does_not_deny_it(tmp_path: Path) -> None:
    root = _rust(tmp_path / "app", _WARNING)
    _workflow(root, "name: ci\non: [push]\njobs:\n  test:\n"
                    "    runs-on: ubuntu-latest\n    steps:\n      - run: cargo test\n")  # fmt: skip

    code, payload = _real_gate_fast(root)

    assert (code, payload["verdict"]["decision"]) == (0, "SHIP")
    assert _steps(payload)["tests:rust"]["ok"] is True


@_NEEDS_CARGO
def test_on_cargo_a_lint_the_ci_names_and_the_code_breaks_fails_with_its_file_and_line(
    tmp_path: Path,
) -> None:
    root = _rust(tmp_path / "app", _WARNING)
    _workflow(root, "name: ci\non: [push]\nenv:\n  RUSTFLAGS: -D unused_variables\njobs:\n"
                    "  test:\n    runs-on: ubuntu-latest\n    steps:\n"
                    "      - run: cargo test\n")  # fmt: skip

    code, payload = _real_gate_fast(root)

    assert (code, payload["verdict"]["decision"]) == (2, "NO_SHIP")
    step = _steps(payload)["tests:rust"]
    assert step["ok"] is False and "environment_problem" not in step
    assert "src/lib.rs:2:9" in step["stderr"]


@_NEEDS_CARGO
def test_on_cargo_a_test_that_fails_after_printing_cargo_s_words_fails_the_suite(
    tmp_path: Path,
) -> None:
    lib = (
        "#[test]\nfn refuses_colour() {\n"
        "    let out = \"error: unexpected argument '--colour' found\";\n"
        '    println!("{out}");\n    assert!(out.is_empty());\n}\n'
    )
    root = _rust(tmp_path / "app", lib)
    _workflow(root, "name: ci\non: [push]\njobs:\n  test:\n"
                    "    runs-on: ubuntu-latest\n    steps:\n      - run: cargo test\n")  # fmt: skip

    code, payload = _real_gate_fast(root)

    assert (code, payload["verdict"]["decision"]) == (2, "NO_SHIP")
    assert "environment_problem" not in _steps(payload)["tests:rust"]


@_NEEDS_CARGO
def test_on_cargo_code_only_a_nightly_toolchain_builds_fails_a_project_built_on_stable(
    tmp_path: Path,
) -> None:
    if "nightly" in subprocess.run(["rustc", "--version"], capture_output=True, text=True).stdout:
        pytest.skip("this toolchain is nightly")
    root = _rust(tmp_path / "app", "#![feature(test)]\npub fn f() {}\n")
    _workflow(root, "name: ci\non: [push]\njobs:\n  test:\n    runs-on: ubuntu-latest\n"
                    "    steps:\n      - uses: dtolnay/rust-toolchain@stable\n"
                    "      - run: cargo test\n")  # fmt: skip

    code, payload = _real_gate_fast(root)

    assert (code, payload["verdict"]["decision"]) == (2, "NO_SHIP")
    assert "environment_problem" not in _steps(payload)["tests:rust"]


@_NEEDS_CARGO
def test_on_cargo_a_cfg_the_whole_workflow_builds_with_still_builds_the_code(
    tmp_path: Path,
) -> None:
    # The project's cargo config sets the --cfg; the CI repeats it in RUSTFLAGS, which replaces
    # that config, beside -Dwarnings. Without it the test below does not compile.
    lib = (
        "#[cfg(docsrs)]\npub fn needed() -> i64 {\n    1\n}\n\n"
        "#[test]\nfn uses_it() {\n    assert_eq!(needed(), 1);\n}\n"
    )
    root = _rust(tmp_path / "app", lib)
    (root / ".cargo").mkdir()
    (root / ".cargo" / "config.toml").write_text(
        '[build]\nrustflags = ["--cfg", "docsrs"]\n', encoding="utf-8"
    )
    _workflow(root, 'name: ci\non: [push]\nenv:\n  RUSTFLAGS: "--cfg docsrs -Dwarnings"\n'
                    "jobs:\n  test:\n    runs-on: ubuntu-latest\n    steps:\n"
                    "      - run: cargo test\n")  # fmt: skip

    code, payload = _real_gate_fast(root)

    assert (code, payload["verdict"]["decision"]) == (0, "SHIP")
    assert _steps(payload)["tests:rust"]["env"] == {"RUSTFLAGS": "--cfg docsrs -Dwarnings"}


@_NEEDS_CARGO
def test_on_cargo_a_flag_the_toolchain_refuses_reads_not_run(tmp_path: Path) -> None:
    root = _rust(tmp_path / "app")
    _workflow(root, "name: ci\non: [push]\nenv:\n  RUSTFLAGS: -Dwarnings -D no_such_lint_here\n"
                    "jobs:\n  test:\n    runs-on: ubuntu-latest\n    steps:\n"
                    "      - run: cargo test\n")  # fmt: skip

    code, payload = _real_gate_fast(root)

    assert (code, payload["verdict"]["decision"]) == (2, "NOT_RUN")
    assert _steps(payload)["tests:rust"]["environment_problem"] == (
        "this Rust toolchain refuses the CI's flag `-D no_such_lint_here` "
        "(unknown lint: `no_such_lint_here`)"
    )


@_NEEDS_CARGO
def test_on_cargo_code_only_a_nightly_toolchain_builds_reads_not_run_on_stable(
    tmp_path: Path,
) -> None:
    if "nightly" in subprocess.run(["rustc", "--version"], capture_output=True, text=True).stdout:
        pytest.skip("this toolchain is nightly")
    root = _rust(tmp_path / "app", "#![feature(test)]\npub fn f() {}\n")
    _workflow(root, "name: ci\non: [push]\njobs:\n  test:\n    runs-on: ubuntu-latest\n"
                    "    steps:\n      - uses: dtolnay/rust-toolchain@nightly\n"
                    "      - run: cargo test\n")  # fmt: skip

    code, payload = _real_gate_fast(root)

    assert (code, payload["verdict"]["decision"]) == (2, "NOT_RUN")
    assert _steps(payload)["tests:rust"]["environment_problem"].startswith(
        "it needs a nightly Rust toolchain"
    )
