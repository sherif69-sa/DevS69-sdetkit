# Doctor

`sdetkit doctor` diagnoses a project. It runs the project's own linter, type checker and tests
(ruff, mypy and pytest, configured as the project configures them, and each JavaScript or
TypeScript, Go and Rust test suite the repository holds), reports each problem with where it is,
what the tool said, a fix and the command that proves the fix, and then runs the setup checkup
(environment, packaging and repository checks).

```text
$ sdetkit doctor
shop: 3 problems found by pytest, mypy and ruff (ran in 5.8s)

1  FAILING TEST  tests/test_cart.py::test_total_with_ten_percent_discount
   tests/test_cart.py:5 | assert total([100.0], discount=0.10) == 90.0
   expected 90.0, got 99.0 from total([100.0], discount=0.1)
   called on that line: total() at src/shop/cart.py:4
   fix: make total([100.0], discount=0.1) return 90.0, or correct the expected value
   verify: python -m pytest tests/test_cart.py::test_total_with_ten_percent_discount

2  TYPE ERROR  src/shop/cart.py:10:12 in count()  [return-value]
   10 | return ",".join(items)
   Incompatible return value type (got "str", expected "int")
   fix: return a value of the declared type, or change the declared return type
   verify: python -m mypy src/shop/cart.py

3  LINT  src/shop/cart.py:1:8  F401 `os` imported but unused
   1 | import os
   fix: Remove unused import: `os`; ruff marks this fix safe, and `python -m ruff check --fix --select F401 src/shop/cart.py` applies it
   verify: python -m ruff check --no-fix --select F401 src/shop/cart.py

tools:
  ruff         failed   1 finding, 2.7s
  ruff format  passed   no findings, 0.1s
  mypy         failed   1 finding, 0.4s
  pytest       failed   1 failed, 1 passed, 2.6s
setup checkup: 1 passed, 0 failed, 12 not run (sdetkit doctor --checkup --all runs every check)
verdict: NO_SHIP (2 problems at or above high severity)
```

## Commands

- `sdetkit doctor`: the tools, then the setup checkup.
- `sdetkit doctor --quick`: the linter and the type checker, without the test suites.
- `sdetkit doctor --timeout 600`: stop any one tool that runs longer than 600 seconds (no limit
  by default).
- `sdetkit doctor --checkup`: the setup checkup only. It runs no project code. Every SDETKit
  command that runs doctor (`gate fast`, `gate release`, the MCP `doctor` tool, mission control,
  the evidence pack and others) runs it this way, so the tests never run twice.
- `sdetkit doctor --checkup --all --format json`
- `sdetkit doctor --checkup --dev --ci --deps --clean-tree --repo --format md`
- `sdetkit doctor --checkup --upgrade-audit --upgrade-audit-offline --format json`
- `sdetkit doctor --checkup --only pyproject --format json`
- `bash quality.sh doctor`

The checkup flags (`--all`, `--ci`, `--deps`, `--only` and the rest) select checkup checks with or
without `--checkup`; without it the tools run too.

## Running the project's code

Running the tests runs the project's code (its tests and `conftest.py`), as `sdetkit gate fast`
does. Run plain `doctor` only on a repository you trust; `--checkup` runs none of it.

## What doctor runs

Each tool runs the way `sdetkit gate fast` runs it: with the project's interpreter (its `.venv`,
or the interpreter its lock file names), and with the targets and arguments from
`[tool.sdetkit.gate]`, `[tool.ruff]`, `[tool.mypy]`, the pre-commit hooks or `tox.ini`. Doctor
adds only what makes the tool write a report a machine can read, and prints every command it ran.
Commands name the interpreter that ran the tool: `python` when it is the one on `PATH`, its path
otherwise (a project `.venv` reads as `.venv/bin/python`).

| Tool | What doctor adds | What it reads |
| --- | --- | --- |
| ruff | `check --output-format json --no-fix` | each violation's code, file, line, column, message, and whether ruff marks its fix safe; a syntax error however ruff codes it (`invalid-syntax`, no code, `E999`) |
| ruff format | `format --check --output-format json` (ruff 0.12 and older: `format --check`) | each file it would reformat, with the line and column where it first differs (ruff 0.16 and later) |
| mypy | `-O json` (mypy 1.11 and later; older versions: `--show-column-numbers --show-error-codes --no-error-summary --no-pretty`) | each error's file, line, column, code and message, with mypy's notes and hints |
| pytest | `--junitxml=<temp file> -o junit_family=xunit1 --tb=short` | each failed test's id and file, the failing line, pytest's `E` lines, the frames below the test, and modules pytest could not collect |

- A tool the project does not configure (no `[tool.ruff]`, no `[tool.mypy]`, no tests) reads
  `not run` with the reason. It leaves nothing unchecked that the project asked for.
- A tool that cannot run here (not installed, the project not importable, stopped by
  `--timeout`, pytest collecting no test) reads `not run` with the reason and the command that
  sets up the environment. The verdict is then `NOT_RUN` and doctor exits 2, as `gate fast`
  does: nothing was proven, so a CI job that runs doctor does not pass.
- A tool you leave out (`pytest` and the other test suites under `--quick`) reads `not run` too,
  and the verdict is `NOT_RUN` when nothing else is found, but it does not fail doctor.
- A tool that fails without output doctor can read is a `tool_error` finding that quotes its
  output.
- Doctor changes no source file: ruff runs with `--no-fix` even when the project sets
  `fix = true`. The tools keep their usual caches.
- Doctor sets `SDETKIT_DOCTOR_NO_TOOLS=1` for every tool it runs, and runs no tools itself while
  it is set. A test suite that runs `sdetkit doctor` then gets the checkup instead of running
  itself again.

### Test suites in other languages

Doctor runs each non-Python test suite that `gate fast` runs (the `tests:<ecosystem>[:<dir>]`
steps in [cli.md](cli.md)): the workspace's own configure, build and test commands, in its own
folder, stopping at the first that fails. It then reads what the runner printed:

| Runner | What it reads |
| --- | --- |
| `node --test`, also under `npm test` (its spec reporter, the default from Node 23, or its TAP, the default before when not on a terminal) | each failing test's file, line and error, and for an assertion on two plain values what it expected and got; a test file node could not load |
| `cargo test` | each failing test, the line where it panicked and the panic message, and for `assert_eq!` with a literal side what it expected and got; each compile error at its place |
| `go test` | each failing test and subtest at the line it logged, a panic at its first frame in the repository, and each compile error of a package that did not build |
| `tsc` (when the test script runs it) | each error, as a type finding |

```text
1  FAILING TEST  src/lib.rs::tests::total_with_discount
   src/lib.rs:12 | assert_eq!(total(&[100.0], 0.1), 90.0);
   expected 90.0, got 99.0 from total(&[100.0], 0.1)
   assertion `left == right` failed
   fix: make total(&[100.0], 0.1) return 90.0, or correct the expected value
   verify: cargo test tests::total_with_discount -- --exact
```

- When a Go test fails only after shuffling, replay the entire suite with
  `go test -json -count=1 -shuffle=2026 ./...`. Running one test in isolation can
  hide state left by a previous test. See [the two Go runs](cli.md#what-gate-fast-runs-in-your-repository).
- For ordinary failures the verify command runs the one failing test from the repository root: `node --test <file>`,
  `cargo test <name> -- --exact`, `go test -run '^TestName$/^subtest$' ./<package>`. A suite in a
  subfolder names its folder (`npm --prefix web test`, `go -C api ...`,
  `cargo ... --manifest-path crates/core/Cargo.toml`, `mvn -f svc/pom.xml`, `gradle -p svc`,
  `dotnet test svc`, `make -C svc`).
- A suite that failed with nothing doctor can read (Jest, Vitest, Maven and the rest) is one
  finding that quotes the last 20 lines of its output.
- A suite that cannot run here reads `not run` with the reason and the command that sets it up,
  and fails doctor as above: its tool is not installed (`install go, then: python -m sdetkit
  doctor`), a JavaScript workspace has no `node_modules` (`npm ci && python -m sdetkit doctor`,
  or the pnpm, Yarn or Bun install its lockfile names), the toolchain is older than the project
  or its dependencies need (`cargo 1.75.0 is too old for the project or its dependencies:
  feature edition2024 is required`, `go 1.21 is older than the go 1.22 that go.mod requires`),
  the shell could not find a command the script calls, or a download failed.
- Doctor leaves out what only looks like a suite, as `gate fast` does: npm's placeholder
  `"test": "echo \"Error: no test specified\" && exit 1"` and a cargo-fuzz crate.

### What a failing test's finding says

- **Expected and got.** When the failing line is `assert <got> == <expected>` (or `is`), and one
  side is what the test expects (a literal such as `90.0`, `[]` or `None`, `pytest.approx(...)`,
  or a name starting with `expected` or `want`), the finding reads
  `expected 90.0, got 99.0 from total([100.0], discount=0.1)`. The values are the ones pytest
  printed. The call comes from pytest when it names the same call (with its arguments' values),
  and from the test's own text otherwise (`basket.count()`, where pytest prints `count()`). The
  fix names the call and the value. pytest's lines that say the same thing again are left out of
  the text report; the JSON keeps them in `output`. Any other assertion keeps pytest's own lines.
- **Called on that line.** The functions and classes the failing line calls, where the project
  defines them: `called on that line: total() at src/shop/cart.py:4`. Doctor follows the test
  file's own imports (`from shop.cart import total`, `import shop.cart as cart`,
  `from shop import cart`, relative imports, and a package that re-exports a name from its
  `__init__.py`) into the project's files: the test's folder and those above it, the
  `pythonpath` in `[tool.pytest.ini_options]`, `src/` and the root. A method called on a local
  name counts when the test assigns that name once, from a class it can find
  (`basket = Basket(...)`, then `basket.count()`). Calls into installed packages, the standard
  library, fixture arguments and objects whose class the test does not show are left out, and so
  is the block under a `with` or `for` line.

Severities: a failing test, a type error, a syntax error and a `tool_error` are `high`; a lint
violation is `medium`; a file ruff would reformat is `low`.

## Contract

- Plain `doctor` writes `schema_version: sdetkit.doctor.v3`. It keeps every key of the checkup
  (`checks`, `quality`, `score`, `judgment`, `ok` and the rest) and adds:
  - `findings`: one per problem, most severe first, each with `id`, `tool`, `kind` (`test`,
    `type`, `lint`, `format`, `tool_error`), `severity`, `location` (`file`, `line`, `column`),
    `code`, `symbol`, `message`, `evidence` (`source_line`, the tool's own `output` lines, and
    for a failing test `comparison` (`expected`, `got` and `from`, or null) and `called` (each
    with `name`, `file` and `line`)),
    `fix` (`text`, and `safe` when the tool certifies its fix), `verify` (the command, as a list)
    and `cause_id` (null until root causes group findings);
  - `tool_runs`: one per tool, with `status` (`passed`, `failed`, `not_run`), `command`,
    `exit_code`, `duration_ms`, `findings`, `applies`, `reason` and `next_command` when it did
    not run, and `working_directory` when a suite ran in a subfolder (its `tool` is the suite's
    step, such as `tests:go` or `tests:javascript_typescript:web`);
  - `verdict`: the shared `sdetkit.verdict.v1` verdict: `NO_SHIP` when a finding is at or above
    `--fail-on` or a checkup check failed, `NOT_RUN` when a tool that applies could not run (even
    with findings below `--fail-on`), `REVIEW` when findings are all below it, `NOT_RUN` when a
    tool you left out did not run or none ran, `SHIP` otherwise.
- `doctor --checkup` writes `schema_version: sdetkit.doctor.v2`, unchanged.
- `ok` is false when a checkup check or a finding fails at or above `--fail-on`, or a tool the
  project uses could not run.
- Stable check IDs and deterministic JSON ordering.
- Explicit failure classification in JSON error payloads (for example: `plan_id_mismatch`).
- Exit codes:
  - `0`: no check that ran and no finding failed at or above the `--fail-on` threshold (default
    `high`), and every tool the project uses ran (or you left it out, as `--quick` leaves out
    the tests)
  - `2`: a check or a finding failed at or above it, a tool the project uses could not run, or
    contract mismatch in apply-plan flow

## The setup checkup

The checkup looks at production-relevant failure modes:

- toolchain availability and virtualenv posture
- dependency graph consistency (`--deps` runs `pip check` in the project's own environment: `.venv`, `venv`, a Poetry, Pipenv or PDM environment, or `VIRTUAL_ENV`, or SDETKit's own when the project is installed there; with none of these the check is not run and says how to create one)
- repo cleanliness + release metadata (`--clean-tree` ignores untracked files SDETKit and the test run write on their own: `.sdetkit/`, `build/`, `__pycache__/`, `*.pyc` and tool caches; tracked files and any other untracked file count)
  - release metadata (`--release`) reads the project's own version: `[project].version` in `pyproject.toml`, `Cargo.toml` (or `[workspace.package]`) or `package.json`. A version computed at build time (`dynamic = ["version"]`, `setup.py`) or taken from git tags (Go) is fine. When the project keeps a changelog (`CHANGELOG`, `CHANGES`, `HISTORY`, `NEWS`, `RELEASE_NOTES` or `RELEASES`, as `.md`, `.rst`, `.txt` or no extension), it must have a heading for that version: `## [1.2.3]`, `## v1.2.3`, `## Version 1.2.3`, or a reStructuredText title. A `.dev` or pre-release version counts under the release it leads to. A project with no changelog file is not failed for it: release notes may live in GitHub releases or the docs. A `[project]` table with no version and no `dynamic` version fails. With nothing to read at all, the check is skipped.
- CI + governance file integrity (`--repo` checks sdetkit's own scripts, `ci.sh`, `quality.sh`, `security.sh`, `scripts/bootstrap.sh` and `scripts/check_repo_layout.py`: on any other project it is not run, `sdetkit-internal check, not applicable`)
- stdlib-shadowing and non-ASCII hygiene

Each failing check includes actionable remediation (`fix`) and supporting evidence.

When `--upgrade-audit` is enabled, `doctor` also emits ranked dependency-maintenance hints with
repo impact areas, recommended lanes, and validation commands so dependency planning becomes part
of the same readiness report. The upgrade-audit metadata now also carries lane and impact summaries,
so doctor recommendations can call out quality-tooling, runtime-core, and integration-adapter work
with concrete follow-up commands instead of only listing raw packages.

Doctor also exposes focused upgrade-audit controls directly from the readiness surface:

- `--upgrade-audit-query` to search across package names, lanes, notes, usage files, and commands.
- `--upgrade-audit-impact-area` to zoom into runtime-core, quality-tooling, integration-adapters, and other repo impact maps.
- `--upgrade-audit-manifest-action` to isolate pin refresh, floor raise, staged upgrade, and major-planning work.
- `--upgrade-audit-top` to trim the result set to the highest-risk matching packages.

All output formats now include a quality summary that reports pass/fail/not-run check counts,
pass rate, highest failure severity, failing check IDs, and hint/fix/evidence coverage.

## What ran, and the score

- Each check's `status` is `pass`, `fail` or `not_run`.
  - A check runs only when its flag asks for it: `--ascii`, `--ci`, `--deps`, `--clean-tree`,
    `--pre-commit`, `--repo`, `--release`, `--dev`, `--pyproject` or `--upgrade-audit`.
    `stdlib_shadowing` always runs.
  - `--all` turns on the ascii, ci, deps, clean-tree and upgrade-audit checks.
- A check that did not run has `ok: null`. It never counts as a pass, never fails the gate, and
  never becomes an action item or a diagnosis. `quality.not_run_check_ids` lists these checks.
- `score` is the percentage of the checks that ran which passed. The text and markdown reports
  say how many ran, for example `doctor score: 100% (1 of 13 checks ran)`.
- When no check ran, `score` and `quality.pass_rate` are `null` and the report reads
  `not measured`.
- `judgment.confidence` grows with the share of the selected checks that ran. It is `0` when
  none ran.

## Where SDETKit keeps its files

Doctor, `gate fast`, `gate release`, `review`, `cockpit`, `radar`, `release-room`, `ship`,
`mission-control` and `verify change` leave the repository as they found it. What they keep
about a project goes to one folder per project in your user cache:

- `$SDETKIT_CACHE_DIR`, when it is set (on CI, point it at a folder the job keeps);
- otherwise `%LOCALAPPDATA%\sdetkit\Cache` on Windows, `~/Library/Caches/sdetkit` on macOS,
  and `$XDG_CACHE_HOME/sdetkit` (by default `~/.cache/sdetkit`) elsewhere.

Inside it, `projects/<folder name>-<12 hex digits>/` is the project's. The digits come from the
project's full path, so two checkouts with the same name keep apart. It holds:

| File | Written by | Read by |
| --- | --- | --- |
| `runs/gate-latest.json` | `gate fast`, `gate release` | `diagnose run` with no `--log` |
| `workspace/` | doctor and `review` (`--workspace-root` moves it) | doctor's history and reruns, `review` |
| `trends.jsonl` | `cockpit`, `radar`, `release-room` | the same commands |
| `review/` | `review` (`--out-dir` moves it) | `serve` |
| `code-scanning.sarif` | `gate release` (`--code-scan-out` moves it) | `review --code-scan-json` |
| `mission-control/`, `runs/mission-control-runs.jsonl` | `mission-control run` (`--out-dir`, `--ledger-path`) | `mission-control history` |
| `change-verification/` | `verify change` (`--out-dir` moves it) | you: the report, the patch, the JUnit files and the attestation (see [What you get](verify-change.md#what-you-get)) |

A report you ask for with `--out` still goes where you say. In shown commands and stable JSON
the folder reads `<sdetkit-cache>`, so no machine's path is printed. The project's own tools
may still leave their caches (`.pytest_cache`, `.ruff_cache`, `.mypy_cache`, `__pycache__`), as
they do when you run them yourself. A `.sdetkit/workspace` that an older SDETKit left in the
project is still read by `review` until the new folder has one.

## Determinism

- Baseline snapshots are emitted with stable key ordering.
- Check collections are explicitly ordered.
- Snapshot diff output is normalized for reproducible CI gating.
