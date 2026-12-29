# Lanes

!!! note "New in 2.1.0"
    Lanes run under [`sdetkit attack`](attack.md), which is on `main` and not in a release yet.
    PyPI serves 2.0.0, which has neither. To try them, install from the repository:
    `pip install "git+https://github.com/sherif69-sa/DevS69-sdetkit"`.

A lane is one direction `sdetkit attack` checks a project from. Each lane wraps one engine, most
often another sdetkit command, reads its report, and returns one `sdetkit.lane.v1` record: a
status, the tools it ran, and `sdetkit.finding.v1` findings. The record format is on
[Verdict, lane and finding records](verdict-contract.md). This page reads every lane from its
code in `src/sdetkit/front_door/`.

Eight lanes are built. They run in this order, and each runs only when it applies:

| Order | Lane | What it runs | Applies when |
| --- | --- | --- | --- |
| 1 | [project_checks](#project_checks) | `sdetkit gate fast` | the project has any file |
| 2 | [test_strength](#test_strength) | `sdetkit verify change --mutate` | the git checkout has a change |
| 3 | [test_integrity](#test_integrity) | `sdetkit verify change --working-tree` | the git checkout has an uncommitted change |
| 4 | [flakiness](#flakiness) | `sdetkit flake-hunter`, or the test runner's own shuffle | the project has a test suite |
| 5 | [code_security](#code_security) | `sdetkit security scan --history` | the project has any file |
| 6 | [dependencies](#dependencies) | `sdetkit experimental provenance` | the project has a dependency file the audit reads |
| 7 | [install](#install) | a fresh install of the package | the project is a Python, npm or Rust package |
| 8 | [repo_health](#repo_health) | `sdetkit doctor --checkup` | the project has any file |

## How a lane reads

- **Statuses.** `passed`, `review`, `failed` and `not_run`. In the verdict they read `SHIP`,
  `REVIEW`, `NO_SHIP` and `NOT_RUN`.
- **Severities.** Each finding is a `blocker`, `major` or `minor`. Most lanes fail on a blocker
  and read `review` on a major finding; the sections below say where a lane differs.
- **Not run.** A lane that applies but cannot run says why (`not_run_reason`) and what to set up
  (`setup_command`). The report lists it under "Not tested". It is never a pass.
- **A lane that breaks.** A lane that crashes, cannot tell whether it applies, or returns a
  record that breaks the contract reads `not_run`, with the reason and the setup command
  `python -m pip install --upgrade sdetkit`.
- **Evidence.** Each lane keeps its tool's report and output in its own folder, by default in
  your user cache (see [Evidence](attack.md#evidence)).
- **One lane alone.** `sdetkit attack --lane <lane id>` runs only that lane; repeat `--lane` for
  more. When none of the lanes asked for applies, the verdict is `NOT_RUN` with the reason
  "no lane ran: ... did not apply to this project", and the exit code is 2.

Where a lane runs an sdetkit command, it runs it with the Python that runs `sdetkit attack`, in
the project's folder. The engine record names the command; its `version` is the installed
sdetkit version, or `null` when sdetkit runs from a source checkout that is not installed.

## project_checks

The project's own checks, as `sdetkit gate fast` runs them: doctor, the secrets scan, the linters,
type checkers and test suites the project configures (see
[What gate fast runs](cli.md#what-gate-fast-runs-in-your-repository)).

- **Engine:** `sdetkit gate fast`. It runs
  `python -m sdetkit gate fast --format json --out <evidence>/gate-fast.json`.
- **Applies:** to any project with a file. gate fast runs what the project itself configures,
  in each language it detects: pytest, ruff and mypy for Python, a JavaScript workspace's own
  lint, format, type-check and test scripts, and the test commands of Go, Rust, Java, .NET and
  CMake suites.
- **Status:** gate fast's verdict. `SHIP` is `passed`, `NO_SHIP` is `failed`, `REVIEW` is
  `review`, and `NOT_RUN`, or no report, is `not_run`.
- A failed step produces a blocker. A step that needs review produces a major finding.
  For example, if a Go test fails only with shuffle seed 2026, `gate_fast.tests:go`
  includes the evidence and the command that reruns that order.
- **Rule ids:** `gate_fast.<step id>` for each failure or review, including `gate_fast.doctor`,
  `gate_fast.ci_templates` (when the project turns that step on), `gate_fast.secrets`,
  `gate_fast.ruff`, `gate_fast.ruff_format`, `gate_fast.mypy`, `gate_fast.pytest`, and, for a
  workspace's own checks and suites, `gate_fast.<kind>:<language>` with `:<folder>` added for a
  workspace in a subfolder (`<kind>` is `lint`, `format`, `types` or `tests`), such as
  `gate_fast.lint:javascript_typescript` or `gate_fast.tests:go`; and `gate_fast.verdict` when the
  verdict fails and no failed step is in the report.
- **Not run:** the reason gate fast gives, and its next action as the setup command. With no
  tests and no ruff or mypy configuration it reads "sdetkit gate fast read NOT_RUN: nothing in
  this repository was checked: no tests, and no ruff or mypy configuration", and asks you to add
  tests or configure ruff or mypy. A suite whose tool is missing asks you to install the missing
  tools and run gate fast again.
- **Alone:** `sdetkit attack --lane project_checks`.

## test_strength

Would the tests notice a bug in the change? The lane runs mutation testing on the changed lines
only: each mutant changes one operator or constant on a changed line that the tests run, and
the tests run again.

- **Engine:** `sdetkit verify change --mutate`. On an uncommitted change it runs
  `verify change --working-tree --mutate`; on a clean tree, `verify change --head HEAD --base <merge base> --mutate`.
  The mutants stop starting after 900 seconds (`--max-mutation-seconds 900`); verify change
  makes at most 20.
- **Applies:** to a git checkout with a change: an uncommitted one, or commits since HEAD left
  the default branch (the merge base with `origin/HEAD`, `origin/main` or `origin/master`, as on
  a pull request's checkout). A clean checkout on the default branch has nothing to mutate.
  verify change mutates Python, JavaScript, TypeScript, Go, Java, Rust, C and C++ files.
- **Status:** `review` when a mutant survived, `passed` when none did, `not_run` when the
  mutants could not run. It never reads `failed`.
- **Severities:** a surviving mutant is major, one finding per changed line, at its file and
  line. Mutants left unrun by the time limit are one minor finding.
- **Rule ids:** `test_strength.surviving_mutant`, `test_strength.time_limit`.
- **Not run:** "The mutants could not run: ..." with verify change's reason (for example, the
  tests fail on the change), and verify change's next action as the setup command.
- **Alone:** `sdetkit attack --lane test_strength`. The report lists the surviving mutants again
  under "Bugs your tests would not catch".

## test_integrity

Were the tests weakened to make the change pass? The lane reads `sdetkit verify change` on the
uncommitted change; see [Verify a change](verify-change.md) for what verify change checks.

- **Engine:** `sdetkit verify change`. It runs
  `verify change --working-tree --format json --out-dir <evidence>/verify-change`.
- **Applies:** to a git checkout with an uncommitted change (`git status --porcelain` lists
  something). Commits on a branch do not count here; `test_strength` reads them.
- **Status:** verify change's status. `VERIFIED` is `passed`, `REVIEW` is `review`, `FAILED` is
  `failed`, and anything else is `not_run`.
- **Severities:** a finding verify change marks blocking is a blocker, whatever the status. The
  others are major when the status is `REVIEW` and minor otherwise.
- **Rule ids:** `verify_change.<code>`, with the codes verify change reports on `main`:
  `assertions_loosened`, `assertions_reduced`, `assertions_removed`,
  `changed_code_not_supported`, `changed_code_without_tests`, `changed_files_not_measured`,
  `changed_lines_not_checked`, `changed_lines_not_measured`, `changed_lines_not_mutated`,
  `changed_lines_not_run`, `changed_projects_not_tested`, `ci_change_not_read`,
  `ci_check_removed`, `ci_condition_added`, `ci_failure_ignored`, `ci_tests_deselected`,
  `ci_trigger_narrowed`, `coverage_threshold_lowered`, `credential_added`, `only_added`,
  `skip_added`, `test_config_changed`, `test_harness_changed`, `test_tampering_detected`,
  `tests_do_not_prove_the_change`, `tests_removed`, `tests_renamed` and `unquarantined_skip`.
  The six `ci_` codes are what the change weakens in CI (see
  [A change that weakens CI](verify-change.md#a-change-that-weakens-ci)); verify change marks each
  blocking. The lane adds `verify_change.failed` when verify change fails for a reason that is
  not a finding.
- **Not run:** "verify change read ...: ..." with its reasons, and its next action as the setup
  command.
- **Alone:** `sdetkit attack --lane test_integrity`.

## flakiness

Do the tests pass every time, in any order?

A pytest suite runs under `sdetkit flake-hunter`: the lane runs
`flake-hunter --runs 5 --timeout 600 --max-seconds 1800`, five runs, the first as collected, the
second reversed and the rest shuffled, each with another hash seed (see
[flake-hunter](flake-hunter.md)). Go, Rust, Maven and JavaScript suites use their own runners.
The lane plans seven runs, the first as collected and then the seeds 2026, 31, 4242, 777,
90001 and 13. Each has a 600-second limit and records one tool run, even when it passes.

| Suite | How a run is reordered | Needs |
| --- | --- | --- |
| Go | `go test -count=1 -shuffle=<seed> ./...` | `go` on the PATH |
| Rust | `cargo test --no-fail-fast --offline --locked -- -Z unstable-options --test-threads=1 --shuffle-seed <seed>` | A nightly Rust test harness, a lockfile and cached dependencies |
| Maven | `-Dsurefire.runOrder=random -Dsurefire.runOrder.random.seed=<seed>` | `mvn` on the PATH |
| Vitest | `--sequence.shuffle --sequence.seed=<seed>` | `node_modules/.bin/vitest` (run `npm ci` first) |
| Jest | `--randomize --seed=<seed>` | `node_modules/.bin/jest`, Jest 29.2 or later |
| `node --test` | `--test-random-seed=<seed>` | Node 26.1 or later |

### Running a Rust suite

For a project with a single `cargo test` suite, run the ordinary tests first so
Cargo has the dependencies and lockfile. The order check uses an active nightly,
or an already installed dated nightly selected just for this check. For example,
the field corpus uses the following setup with stable Rust as the default.

```bash
rustup toolchain install nightly-2026-12-15 --profile minimal --no-self-update
cargo test
SDETKIT_RUST_SHUFFLE_TOOLCHAIN=nightly-2026-12-15 python -m sdetkit attack --lane flakiness
```

The lane uses the project's supported Rust lint flags. If the detected CI selects
a different suite with an option such as `--all-features`, `--workspace` or
`--include-ignored`, the lane reports `NOT_RUN`. It only verifies the default
`cargo test` selection.

The lane puts its build output in the evidence directory. Cargo runs offline
with the lockfile fixed. The project's own tests can still use the network
or write files. Each test binary runs serially,
first in its usual order and then with each seed. Replay the full command in the
finding so earlier tests can recreate any state the failing test needs.

A passing result requires a complete set of target reports, confirmation of the
seed, and a different observed order for each target with at least two tests
that ran. Without a usable nightly or a demonstrated change in order, a clean
run reads `NOT_RUN`. A test missing in only one order needs review.

### Interpreting flakiness results

- **Engine:** `sdetkit flake-hunter` for pytest; for the others, Rust libtest, `go test -shuffle`,
  `Maven Surefire runOrder=random`, `vitest --sequence.shuffle`, `jest --randomize` or
  `node --test-random-seed`.
- **Applies:** to a project with a test suite the repository model finds. A project with a
  pytest suite runs flake-hunter, whatever other suites it has. Otherwise it tries a JavaScript suite
  (from `package.json`), then Go, then Maven, using the first available runner. A standalone
  Rust suite uses the [Rust order check](#running-a-rust-suite).
- **Pytest discovery:** a root `pytest.ini`, `.pytest.ini`, `pytest.toml` or `.pytest.toml`
  identifies a pytest suite. The detector also recognizes `[tool:pytest]` in `setup.cfg` and
  `[pytest]` in `tox.ini`. Pytest selects the tests. If every test is skipped or deselected,
  the lane reports `not_run`.
- **Status:** `passed` requires every planned run to finish and pass. A flaky test or a
  later run that hangs gives `review` unless a blocker makes the lane `failed`.
- **Severities:** a flaky test is major. The finding points to its `def` line for pytest
  or gives the command to repeat the whole order, such as `go test -count=1 -shuffle=31 ./...`.
  A pytest suite that failed in every finished run, or a test that failed in every
  finished run under another runner, gives one blocker.
- **Unfinished runs:** if run 1 finishes but a later order times out, the lane reports
  one major finding for the unfinished runs and a command to replay the first of them.
  With Go, Rust, Maven or JavaScript, this can also happen when a later run exits nonzero
  without a failing test or leaves out tests that ran in the first order.
- **Rule ids:** `flakiness.flaky_test`, `flakiness.always_fails`, `flakiness.does_not_finish`.
- **Not run:** the lane reports `not_run` if run 1 times out or the time budget ends
  after only passes, before all planned orders have run. For Go, Rust, Maven and JavaScript it
  also reports `not_run` if the first run produces no usable results, or if every other
  order skips all tests or returns no results without timing out.
  If the lane cannot reorder a suite, read the reason for the missing tool or unsupported
  runner. Examples include a missing `go` or `mvn`, a Gradle build, stable Rust alone, missing
  Vitest or Jest, an older Node for `node --test`, or an unfamiliar runner in `package.json`.
- **Alone:** `sdetkit attack --lane flakiness`.

For pytest failures, the lane keeps [replay capsules](flake-hunter.md#replay-capsules)
with its evidence. The default is `lanes/flakiness/capsules/` under the project's folder
in your user cache. With [`--evidence-dir PATH`](attack.md#evidence), look in
`PATH/flakiness/capsules/`. The lane's `flake-hunter.json` gives the exact path in
`replay_capsule` when a capsule was saved.

## code_security

The project's code, as `sdetkit security scan` reads it.

- **Engine:** `sdetkit security scan`. It runs
  `security scan --history --fail-on none --format json --out <evidence>/security-scan.json`,
  with `--online` when `sdetkit attack --online` asks for it.
- **Applies:** to any project with a file. The scan reads credential patterns in the project's
  text and configuration files and `.env` files, outside folders such as `.git`, `.venv`,
  `node_modules`, `build` and `dist`, and with `--history` the credentials that commits added
  and the files no longer hold. Its
  code rules read Python (from the syntax tree), JavaScript and TypeScript, and shell commands
  built in Go, Rust and Java. Offline, it checks pinned Python packages against a short built-in
  table of known vulnerabilities; with `--online`, it asks OSV about every pinned dependency
  (Python, npm, Go, Rust, Maven).
- **Status:** `failed` with a blocker, `review` with a major finding, `passed` otherwise.
- **Severities:** errors normally block the verdict. Warnings are major findings. Info-level
  findings, and four warning rules that point at code smells (`SEC_EMPTY_EXCEPT`,
  `SEC_POTENTIAL_UNSAFE_WRITE`, `SEC_POTENTIAL_PATH_TRAVERSAL`, `SEC_HIGH_ENTROPY_STRING`), are
  one minor finding per rule, with a count.
- **Python method generation and test data.** The lane keeps the rule, location and reason
  for each call. Paired method builders must supply the source and namespace through every
  visible call to the private compiler. Test imports must resolve to project modules. A
  local round trip needs a matching dump and load. For archived test records the lane reads
  the instructions without loading the objects and checks the type against the project.
  With this evidence the finding is minor. Partial evidence still needs review. Unknown
  input still blocks, even on the same line. The standalone scan keeps its error counts
  and still fails with `--fail-on high`.
- **HTTP calls.** In a Python test module the lane distinguishes status lookups and requests
  exercised by assertions, expected exceptions, warning checks, response checks or fixture
  URLs. These timeout warnings are minor. Production calls without timeouts still need
  review. For HTTP Digest, a compatibility branch with an explicit algorithm choice and a
  modern alternative, or a client nonce formatted from fresh random input, can explain a
  hash warning. The warning stays visible. A hash name or `usedforsecurity=False` alone
  cannot lower its severity.
- **Rule ids:** `security.<scan rule>`. Error level: `SEC_DANGEROUS_EVAL`,
  `SEC_SUBPROCESS_SHELL_TRUE`, `SEC_OS_SYSTEM`, `SEC_INSECURE_DESERIALIZATION`,
  `SEC_YAML_UNSAFE_LOAD`, `SEC_UNCONTROLLED_PATH_EXPRESSION`, `SEC_SECRET_PATTERN`,
  `SEC_SECRET_IN_HISTORY`, `SEC_DEP_VULN`. Warning level: `SEC_WEAK_HASH`,
  `SEC_NETWORK_TIMEOUT` and the four smells above. Info level: `SEC_TEST_FIXTURE_KEY`,
  `SEC_DEBUG_PRINT`. An OSV advisory found with `--online` is an error when it is critical,
  high or unrated, a warning when moderate and info when low.
- **Not run:** when the scan writes no report: "sdetkit security scan wrote no report (exit code
  ...); see its output".
- **Alone:** `sdetkit attack --lane code_security`.

## dependencies

The project's dependencies, as the lockfile audit reads them.

- **Engine:** `sdetkit provenance`. It runs
  `experimental provenance --format json --out <evidence>/provenance.json`, with `--online` when
  `sdetkit attack --online` asks for it: then the licenses the lockfiles leave unknown are looked
  up on deps.dev.
- **Applies:** when the project's root folder holds one of `uv.lock`, `poetry.lock`, `pdm.lock`,
  `Pipfile.lock`, `requirements.lock`, `requirements.txt.lock`, `requirements.txt`,
  `requirements.in`, `package-lock.json`, `package.json`, `go.sum`, `go.mod`, `Cargo.lock`,
  `Cargo.toml` or `pom.xml`.
- **Status:** `failed` with a blocker, `review` with a major finding, `passed` otherwise.
- **Severities:** a look-alike package name and a disallowed license are blockers; an unpinned
  dependency is major. Each is at the line of the file that names the package.
- **Rule ids:** `provenance.SUSPICIOUS_NAME`, `provenance.LICENSE_RISK`, `provenance.UNPINNED`.
- **Not run:** when the audit writes no report.
- **Alone:** `sdetkit attack --lane dependencies`.

Known vulnerabilities in pinned versions are the `code_security` lane's (`SEC_DEP_VULN`).

## install

Does the package work when someone installs it fresh, outside the checkout?

- **Engine:** by package kind. Python: `pip install .` (not editable) into a new virtual
  environment in a temporary folder, then each top-level module the installed distribution holds
  is imported and each console script runs with `--help`. npm (npm 7.18 or later): `npm pack`,
  then `npm install` of the tarball into a new folder, then each entry point loads, each `bin`
  command runs with `--help`, and the `types` file must be there. Rust: `cargo package`, which
  builds the `.crate` file on its own, in a temporary folder, and puts back a `Cargo.lock` it
  changed. A Python or npm install may take 900 seconds and each import or command 120; a Rust
  build may take 1,800. A timeout leaves the check incomplete. The lane reports
  `not_run` and names the step to retry. If a different check found a blocker, the lane
  still fails and lists the incomplete check under **Not tested**.
- **Applies:** to a Python package (`[project]` or `[build-system]` in `pyproject.toml`, or a
  `setup.py` or `setup.cfg`), an npm package someone installs (a `package.json` with a name, not
  private), and a crate someone publishes (a `[package]` in the root `Cargo.toml` with a
  description and a license, not `publish = false`). A crate built into a Python package
  (maturin, setuptools-rust) goes through the Python check. A project that is more than one
  gets each check, in one record.
- **Status:** `failed` with a finding; else `not_run` when a check could not run; else
  `passed`.
- **Severities:** every finding is a blocker.
- **Rule ids:** `install.install_fails`, `install.import_fails`, `install.script_fails`,
  `install.types_missing` (npm), `install.build_fails` (Rust).
- **Not run:** with the reason and what to do: pip cannot reach the package index ("Run it
  where pip can reach the index."), no Node.js or npm, an npm older than 7.18, a registry that
  wants a login, `workspace:` or `catalog:` dependencies, an entry point that a build step makes and that was
  not built here, no cargo ("Install Rust, which brings cargo: https://rustup.rs"), and others.
- **Alone:** `sdetkit attack --lane install`. This is also the verify command of its findings.

## repo_health

The repository's health, as doctor's checkup reads it.

- **Engine:** `sdetkit doctor --checkup`. It runs
  `doctor --checkup --ci --deps --clean-tree --release --format json --out <evidence>/doctor.json`.
- **Applies:** to any project with a file.
- **Status:** `failed` with a blocker, `review` with a major finding, `passed` otherwise.
- **Severities:** doctor's own severity of each failed check: high is a blocker, medium major,
  low minor. Three checks are capped: `clean_tree` (an uncommitted change) at major,
  `security_files` (SECURITY.md and the like) at minor, and `ci_workflows` at major when the
  project has no CI at all and at minor when its CI runs no linter or security scanner doctor
  knows.
- **An empty test log.** The lane records a minor `doctor.clean_tree` finding if the only
  change is an untracked regular file at the repository root containing exactly Python’s
  empty TLS log header, and a tracked pytest test sets `SSLKEYLOGFILE` to that name.
  Any log data, other change or missing proof keeps the normal severity. The file stays
  in place. Use pytest’s `tmp_path` for the log and review any existing file before
  committing. Standalone doctor still reports a dirty tree.
- **Rule ids:** `doctor.<check id>`. The checks this command runs are `pyproject`,
  `stdlib_shadowing`, `clean_tree`, `deps`, `ci_workflows`, `security_files` and
  `release_meta`.
- **Not run:** when doctor writes no report, or runs no check ("sdetkit doctor ran no check
  here."). A check doctor could not run, such as `deps` when the project has no environment of
  its own to run `pip check` in, is left out of the record; it is not listed as not tested.
- **Alone:** `sdetkit attack --lane repo_health`.

## Not built yet

`sdetkit attack --lane` accepts three more lane ids that have no engine yet:

- `ci_failure`
- `running_app`
- `database`

Asked for with `--lane`, each reads not tested ("--lane asked for this lane, and it is not
built yet"), so the verdict is `NOT_RUN` and the exit code is 2. Without `--lane` they do not
appear. `--profile release` does not need them.
