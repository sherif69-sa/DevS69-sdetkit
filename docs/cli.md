# CLI reference

This page is the **current CLI reference for command discovery** and mirrors the front-door product story: release confidence first, expansion second.

**Primary outcome:** know if a change is ready to ship.

**Canonical first path:** `python -m sdetkit gate fast` → `python -m sdetkit gate release` → `python -m sdetkit doctor`.


## Canonical first-time path (public / stable)

Use this exact sequence first:

1. `python -m sdetkit gate fast`
2. `python -m sdetkit gate release`
3. `python -m sdetkit doctor`

This is the primary product path for first-time adoption and release-confidence proof. If a new visitor remembers only one thing, it should be this exact path.

### What `gate fast` runs in your repository

`gate fast` enforces the policy your repository declares, not SDETKit's own conventions:

| Step | Runs when | Default command |
| --- | --- | --- |
| `doctor` | always | `sdetkit doctor --dev --deps --clean-tree` |
| `ruff`, `ruff_format` | ruff is configured (`[tool.ruff]`, `ruff.toml`, or a pre-commit ruff hook) | `ruff check .` / `ruff format --check .`, the whole project as your ruff configuration scopes it (its `include`, `exclude` and `extend-exclude`, `.gitignore`, ruff's default excludes); when the pre-commit ruff hook or the config's top level sets `files` or `exclude`, exactly the files pre-commit would pass to that hook; with a pre-commit ruff hook that sets neither, `.` without Markdown (`--extend-exclude=*.md`), as pre-commit passes that hook Python files |
| `mypy` | mypy is configured (`[tool.mypy]`, `mypy.ini`, or `setup.cfg [mypy]`) | `mypy` with your configured `files`; else the files and arguments of your pre-commit mypy hook (mirrors-mypy's, or a local hook whose `entry` runs mypy, such as `uv run mypy typer`); else each `mypy ...` command in `tox.ini`; else `mypy src` |
| `pytest` | the repository has Python and tests are detected (`tests/`, `test/`, or pytest config) | `pytest -q` |
| `lint:`, `format:`, `types:javascript_typescript[:<dir>]` | a JavaScript/TypeScript workspace's `package.json` has a lint, format-check or type-check script | the workspace's own script, run with its package manager: `npm run lint`, `pnpm run check:format`, `yarn run typecheck` (see below) |
| `tests:<ecosystem>[:<dir>]` | the repository model found a non-Python test suite | the workspace's own chain, for example `npm test`, `cargo test`, `mvn test`, `dotnet test`, or `cmake --preset` → `cmake --build` → `ctest` |
| `ci_templates` | opted in | SDETKit CI template validation |

For the default Go suite, `gate fast` and `doctor` run `go test -json -count=1 ./...`.
After a pass they repeat the full suite with `-shuffle=2026`. A test that fails only in
the shuffled run or runs in just one order needs `REVIEW`. An ordinary failure still
blocks. If the shuffle cannot run or all tests skip, expect `NOT_RUN`. A passing
result covers these two orders. The [flakiness lane](lanes.md#flakiness) tries six seeds.

When the targets come from pre-commit or tox, the step records it in `targets_from`. Skipped steps are listed under `skipped_steps` with a reason. Selecting a step with `--only <step>` forces it to run; `--only tests`, `--skip tests` and `--no-tests` select the non-Python suites, and `lint`, `format` and `types` the check scripts (`--skip types`, `--only lint,format`). A suite or check whose tool is not installed is skipped, the verdict is then `NOT_RUN`, not `SHIP`, and the gate exits 2, as for a Python tool that is not installed: green steps do not prove a release when the repository's own tests and checks never ran. `--skip tests` leaves the non-Python suites out on a machine that cannot run them.

A check script is the first of these names that `package.json` defines, so a project's own command is what runs:

| Step | Script names, in the order they are tried |
| --- | --- |
| `lint:` | `lint`, `lint:check`, `check:lint`, `eslint` |
| `format:` | `format:check`, `check:format`, `fmt:check`, `check:fmt`, `prettier:check`, `check:prettier`, `format-check`, `check-format` |
| `types:` | `typecheck`, `type-check`, `types`, `check:types`, `check:type`, `types:check`, `type:check`, `check-types`, `tsc` |

A script that changes files or never ends is not a check: one whose command, or a script it runs (`npm run lint:js`, `run-s lint:*`), has `--fix`, `--write`, `--watch` or `-w` is passed over for the next name. The package manager is the workspace's `packageManager`, else the lockfile in the workspace or the nearest folder above it (`pnpm-lock.yaml`, `yarn.lock`, `bun.lock`, `package-lock.json`), else npm. A workspace that declares dependencies needs them installed (`node_modules` in it or a folder above it, or Yarn's `.pnp.cjs`); otherwise its checks do not run and say `its dependencies are not installed (no node_modules): run npm install`. When a check fails, the next action names the first eslint error (`lib/option.js:379:7 error ... (no-unused-vars)`) or the first file `prettier --check` would change, and the command to re-run is the script itself. Override any default in `pyproject.toml`:

```toml
[tool.sdetkit.gate]
pytest_args = ["-q", "tests/smoke"]
mypy_args = ["src"]
ruff_paths = ["src", "tests"]
doctor_args = ["--dev", "--deps", "--clean-tree"]
ci_templates = false

[tool.sdetkit.doctor]
# Optional: require .github/workflows/release.yml to run this tag/version check.
release_tag_check_script = "scripts/check_release_tag_version.py"
```

#### Which Python runs your checks

`ruff`, `mypy` and `pytest` run in the project's own environment, so the tests import your checkout and mypy reads your dependencies. `gate fast` uses the first of:

1. `--python <interpreter>`
2. `.venv` or `venv` in the repository
3. Poetry's or Pipenv's environment (`poetry env info --executable`, `pipenv --py`) when the repository has their lockfile
4. an activated virtualenv (`VIRTUAL_ENV`). pre-commit points `VIRTUAL_ENV` at the environment it installed SDETKit in, so inside the [pre-commit hook](ide-and-precommit.md#run-the-gate-as-a-pre-commit-hook) the gate uses the first `python` on `PATH` outside that environment instead: your activated virtualenv, or the system Python
5. the interpreter SDETKit runs in

The payload's `environment` field records the interpreter and where it came from, and the text output prints it. When the project environment has no ruff or mypy, SDETKit's own copy runs (mypy with `--python-executable` pointing at the project's interpreter); it has to have pytest, or the `pytest` step does not run.

A failure that comes from the environment, not the code, reads `NOT_RUN` with `classification: environment`, and its next command sets the environment up (for example `uv sync && python -m sdetkit gate fast`). That covers a ruff, mypy or pytest that is not installed in the interpreter that ran it, pytest failing with `No module named '<your package>'` (the project is not installed where the tests ran), pytest missing any dependency while running in SDETKit's own interpreter, mypy errors that all sit in installed packages, and failing tests that ran against a different copy of the project. For a JavaScript/TypeScript, Go or Rust suite it covers a toolchain too old for the project (`cargo 1.75.0 is too old for the project or its dependencies: feature `edition2024` is required`, next `rustup update && python -m sdetkit gate fast`), dependencies that could not be downloaded (next `cargo fetch` or `go mod download` in the suite's folder) and a tool the suite's script calls that is not installed. That last case covers a project with no environment of its own and not installed in SDETKit's interpreter (mypy and pytest), and tests that imported another installed release instead of the checkout (pytest). The checkout counts as installed when it is an editable install of the repository, when the installed version equals the checkout's own `version`, or when its `src/` packages resolve inside the repository. The gate still exits non-zero: nothing was proven. A real code failure in another step outranks it and the verdict stays `NO_SHIP`.

## One repository model

`gate fast`, `doctor --ci`, `init` and `fit --root` read the repository through one model (`sdetkit.repo_model.v1`), built from the same discovery as `sdetkit adoption-surface`. It covers Python, JavaScript/TypeScript, Go, Java, Rust, .NET and C++, and GitHub Actions, GitLab CI, Jenkins, CircleCI and Azure Pipelines. Directories named `fixtures`, `node_modules`, `vendor`, `build`, `dist` and similar are not part of the model, and neither is another checkout inside the repository: a folder with its own `.git`, such as a git worktree (Claude Code keeps them in `.claude/worktrees/`) or a clone inside the clone, unless `.gitmodules` names it as a submodule. `gate fast`'s security scan leaves those checkouts out too.

- `gate fast` runs each workspace's own test chain and stops running pytest in repositories without Python. The payload's `repo` field records the languages, CI systems and suites it saw.
- `doctor --ci` accepts CI on any detected system: a CI file that runs a linter or formatter satisfies the quality group, and one that runs a security scanner satisfies the security group. A workflow's file name does not count: a `security.yml` that runs no scanner leaves the security group missing.
- `init` reports the languages, CI and test suites it found, warns when the `enterprise_python` preset would scaffold Python CI into a repository without Python, and suggests `gate fast`, `doctor --ci` and `gate release --reuse-fast`.
- `fit --root <path>` infers the repository size, lists what it found, and leads its next steps with the gaps (no proven test command, no CI, no security scanner in CI).

## One verdict across every decision

`gate fast`, `gate release`, `mission-control run`, `release-room plan` and `diagnose run` each add a `verdict` object (`sdetkit.verdict.v1`) to their JSON output. It uses four decisions, `SHIP`, `REVIEW`, `NOT_RUN` and `NO_SHIP`, and every authority flag in it is `false`.

`gate release` reads each step's own verdict. A step that could not run against the repository (`gate fast` whose suites could not run, say) makes the release `NOT_RUN`, not `NO_SHIP`, with that step's reason (`gate_fast did not run against this repository: tests:go did not run: go is not installed`) and next command. A step that failed in the code outranks it: the release reads `NO_SHIP`, and its reasons still name the step that could not run.

Pass results forward instead of re-running them:

```bash
python -m sdetkit gate fast --format json --out build/gate-fast.json
# Reuses gate fast when it was recorded on this commit with a clean tree; otherwise runs it again.
python -m sdetkit gate release --format json --reuse-fast build/gate-fast.json --out build/gate-release.json
# The most severe verdict wins: green required checks do not hide a NO_SHIP gate.
python -m sdetkit verify merge --checks-json checks.json --evidence build/gate-release.json
```

## Enterprise reliability workflow (step-by-step)

After the canonical path succeeds, use the enterprise doctor profile for stricter release governance and focused remediation loops:

1. Full enterprise scan:
   - `python -m sdetkit doctor --enterprise --format md`
2. Focused failed-check rerun from workspace history:
   - `python -m sdetkit doctor --enterprise-rerun-failed --json`
   - optional scope cap: `--enterprise-rerun-top <N>`
3. Focused high-severity rerun from workspace history:
   - `python -m sdetkit doctor --enterprise-rerun-high --json`
   - optional scope cap: `--enterprise-rerun-top <N>`
4. Repeat rerun/fix cycles until blockers are cleared and score stabilizes.
5. Automation handoff (emit only suggested follow-up pass command):
   - `python -m sdetkit doctor --enterprise-next-pass-only`
   - CI-friendly status mode: `python -m sdetkit doctor --enterprise-next-pass-only --enterprise-next-pass-exit-code`
     (returns exit code `2` when a follow-up pass is recommended, else `0`)
   - plain output emits three lines: command/no-op, `reason: ...`, `alternates: ...`
   - markdown-friendly output: `python -m sdetkit doctor --enterprise-next-pass-only --format md`
   - when no follow-up is needed in markdown mode, output is `_no follow-up pass required_`
   - markdown mode also emits a second line reason hint: `` `reason: <reason>` ``
   - markdown mode also emits a third line alternates hint: `` `alternates: <cmds|none>` ``
   - JSON handoff payload includes `schema_version=sdetkit.doctor.next_pass.v1`
   - JSON handoff payload includes `has_next_pass` boolean for direct pipeline branching
   - JSON handoff payload includes `next_pass_reason` (`none|blockers_present|failed_checks_present`)
   - JSON handoff payload includes `alternate_commands` for fallback lane selection
   - JSON handoff payload includes `exit_code_hint` (`0` no follow-up, `2` follow-up recommended)
   - note: this handoff mode is standalone and cannot be combined with rerun flags.
   - note: `--enterprise-next-pass-exit-code` only works with `--enterprise-next-pass-only`.

If historical workspace payloads do not include per-check severity metadata, `--enterprise-rerun-high` falls back to rerunning recorded failed checks.

Expected enterprise outputs include:

- profile markers (`profile=enterprise`, `profile_mode=full_scan|rerun_failed|rerun_high`)
- rerun scope metadata (`rerun_top`) when `--enterprise-rerun-top` is used
- enterprise execution insights (maturity tier, blockers, optimization queue, follow-up pass reason)
- follow-up command hint (`next_pass_command`) for the recommended focused rerun step
- remediation bundle items for rapid operator follow-up

## Experimental commands

Commands not yet proven against planted defects live under `python -m sdetkit experimental`,
and `python -m sdetkit experimental --help` lists them. The main help leaves them out. They
include `release`, `kits`, `intelligence`, `integration`, `forensics`, `review`, `evidence`,
`report`, `mission-control`, `cockpit`, `radar`, `ship`, `boost`, `advise` and `release-room`,
and their copies under commands that stay, such as `verify ship` and `diagnose advise`.
Since plan item 1.11 the main help lists only `attack`, `gate`, `doctor`, `verify change`,
`investigate`, `flake-hunter`, `security`, `mcp` and `experimental`: `repo`, `init`, `diagnose`,
`auto-fix`, `chaos`, `quarantine`, `replay`, `polyglot`, `patch`, `policy` and the other commands are
experimental too, and so are `verify`'s subcommands other than `change`.

Each still runs under its old name, so scripts and workflows keep working, but every run
prints a line on stderr that starts with `experimental:`. Read its output as a hint, not a
verdict. `python -m sdetkit intelligence upgrade-audit`, which `doctor --upgrade-audit`
points to, runs without that line.

## Command reference

`python -m sdetkit --help` lists every command that is not experimental. Run `python -m sdetkit <command> --help` for its options. [Exit codes](exit-codes.md) lists what each stable command exits with, and [Verdict, lane and finding records](verdict-contract.md) the JSON they write.

!!! note "New in 2.1.0"
    `attack`, `flake-hunter` and `experimental` are on `main` and not in a release yet: PyPI
    serves 2.0.0, which does not have them. To try them, install from the repository:
    `pip install "git+https://github.com/sherif69-sa/DevS69-sdetkit"`.

### Release confidence

| Command | What it does |
| --- | --- |
| `attack` | Run every check that applies (`--lane` to pick) and write one verdict: SHIP, REVIEW, NOT_RUN or NO_SHIP. `--profile release` reads SHIP only when every lane a release needs ran. `--skip-lane` leaves a lane out, such as `test_strength` on a slow suite. See [sdetkit attack](attack.md) and its [lanes](lanes.md) |
| `gate` | Run the fast or release quality gate (SHIP, REVIEW, NOT_RUN or NO_SHIP). See [What `gate fast` runs](#what-gate-fast-runs-in-your-repository) and [Configuration](configuration.md) |
| `doctor` | Check repository and release readiness. See [Doctor checks](doctor.md) |
| `release` | Release kit: release gate|doctor|security|evidence|repo |
| `security` | Scan for secrets and risky code, with a baseline. See [Security gate](security-gate.md) |
| `evidence` | Pack, validate and compare release evidence |
| `report` | Ingest, diff and build run report artifacts |

### Diagnose and adopt

| Command | What it does |
| --- | --- |
| `diagnose` | Diagnosis engine: check intelligence, failure vectors, remediation plans |
| `verify` | `verify change` runs the tests on a change and checks that none were weakened; the other subcommands are experimental, or old names of other commands (`verify flake` is `flake-hunter`). See [Verify a change](verify-change.md) |
| `mcp` | Serve SDETKit's commands as tools to coding agents over MCP stdio, `verify_change`, `gate_fast` and `doctor` among them. See [Coding agents (MCP)](mcp.md) |
| `investigate` | Diagnose a failure and print the next action. See [Investigation operator guide](investigation-operator-guide.md) |
| `investigate failure` | Diagnose a saved CI job log (`triage-ci` is its old name) |
| `mission-control` | Build a release-confidence evidence bundle |
| `adoption-surface` | Map a repository's languages, CI and proof commands (read-only) |
| `adoption-proof-recommendations` | Recommend proof commands from an adoption-surface artifact |
| `adoption-repo-topology` | Map workspace topology from an adoption-surface artifact |
| `fit` | Recommend an adoption depth for a repository (`--root` reads the repository) |
| `adoption` | Plan follow-up actions from fit and gate results |
| `repo` | Check, fix and audit repository hygiene |
| `init` | Scaffold SDETKit config in a repository |
| `dev` | Developer setup: pre-commit hooks, and a repository audit and fix |
| `maintenance` | Run repository maintenance checks |

### SDET utilities

| Command | What it does |
| --- | --- |
| `flake-hunter` | Run a pytest suite several times, in different orders, and say whether a test is flaky. See [flake-hunter](flake-hunter.md) |
| `apiget` | HTTP GET JSON with retries, pagination and cassette record/replay |
| `cassette-get` | Record or replay a single HTTP GET cassette |
| `kv` | Parse key=value input into JSON |
| `patch` | Apply a JSON patch spec to files, with size limits |
| `serve` | Run SDETKit as a local review API service |
| `inspect` | Inspect CSV/JSON evidence and emit diagnostics |
| `inspect-compare` | Compare inspect snapshots for baseline drift |
| `inspect-project` | Run inspection policy packs over dataset families |

### Advanced

| Command | What it does |
| --- | --- |
| `experimental` | Run a command not yet proven against planted defects; it prints a notice on stderr first. See [Experimental commands](#experimental-commands) and [Command surface inventory](command-surface.md) |
| `readiness` | Score repository release readiness |
| `release-room` | Build a release-room operator plan |
| `adaptive` | Local adaptive memory: init, ingest, history, explain |
| `ci` | Validate CI workflow templates |
| `policy` | Snapshot, check and diff repository policy |
| `review` | Run the review workflow over a repository |
| `boost` | Scan a repository and rank local risk signals |
| `index` | Build or inspect a local repository index |
| `kits` | List, search and describe the umbrella kits |
| `intelligence` | Flake detection, change impact and failure fingerprints |
| `integration` | Integration checks, environment matrix and cassette validation |
| `forensics` | Failure forensics kit |
| `contract` | Print SDETKit runtime and integration contracts |
| `example` | Run the guided example flow |
| `notify` | Send a message through a notification adapter |
| `ops` | Run, replay and diff operations workflows |
| `workflow-governance-report` | Report on GitHub Actions workflow permissions (read-only) |

### Subcommand groups

`release`, `diagnose` and `verify` take a subcommand and pass the remaining arguments to it. `python -m sdetkit <group> --help` lists them.

#### `release`

| Subcommand | What it does |
| --- | --- |
| `gate` | Run the gate |
| `doctor` | Run doctor |
| `security` | Run the security gate |
| `evidence` | Build or check evidence |
| `repo` | Run repository checks |

#### `diagnose`

`diagnose run` chains the other subcommands end to end; with no `--log` it reads the failed steps of the latest `gate fast` or `gate release` run. See [Remediation loop](remediation-loop.md).

| Subcommand | What it does |
| --- | --- |
| `run` | Run the full loop on saved CI logs: diagnose, plan, prove in a copy, verify |
| `card` | Build the decision card and PR comment for a run |
| `decide` | Record a person's approve/reject on a decision card |
| `checks` | Classify failed checks and their provenance |
| `ci-log` | Extract the first failure from a CI log |
| `vector` | Build a diagnostic vector for a failure |
| `plan` | Plan which proofs to run for a failure |
| `job` | Run a full diagnostic job from saved evidence |
| `remediation` | Build a review-first remediation plan |
| `trajectory` | Record a diagnostic worker trajectory |
| `history` | Record diagnostic trajectories |
| `memory` | Show what the repository's remediation history has proven |
| `security` | Summarise security review evidence |

#### `verify`

| Subcommand | What it does |
| --- | --- |
| `change` | Verify any change (an AI agent's too): run the tests, check none were weakened |
| `patch` | Verify a candidate patch against protections |
| `score` | Score a candidate patch |
| `benchmark` | Replay a fix benchmark |
| `merge` | Decide merge readiness from evidence |
| `isolated` | Run a proof command in isolation |
| `network` | Check a proof run's network boundary |
| `inventory` | Collect a git file inventory |
### Removed commands

The CLI no longer includes the hidden playbook, closeout, phase and legacy-namespace commands (`playbooks`, `legacy`, `*-closeout`, `phase*`, `start`, `onboarding`, `agent`, `author` and similar) together with `--show-hidden` and `--no-legacy-hint`. Their workflows were reporting-only and are not replaced. `gate release` no longer runs a playbook validation step.

## Adoption surface artifact

Use `adoption-surface` when an operator needs a read-only map of the repository before choosing proof commands or rollout depth.

```bash
python -m sdetkit adoption-surface --root . --out build/sdetkit/adoption-surface.json --format text
```

The command writes a deterministic JSON artifact at `build/sdetkit/adoption-surface.json` by default. It detects repository evidence such as languages, package managers, CI systems, security tools, artifact surfaces, and recommended proof commands.

Safety boundary:

- it does not run the recommended proof commands
- it does not install dependencies
- it does not apply patches
- it does not authorize automation or merge
- the emitted payload keeps `automation_allowed=false`, `merge_authorized=false`, and `semantic_equivalence_proven=false`

Use this artifact as an operator handoff before expanding into CI rollout, investigation, or portfolio automation.

## Contract expectations

Public kit commands are contract-oriented:

- machine-readable JSON with `schema_version`
- deterministic ordering and reproducible artifacts
- stable exit-code lanes (`0` success, `1` policy/contract failure, `2` invalid input/usage)


## Boost Scan Engine (experimental)

`boost scan` is a deterministic local-only repo intelligence surface that ranks important local signals into one concise operator report.

Posture:

- no external services
- no network dependency
- stable machine-readable output via `operator-json`

Recommended first command:

```bash
python -m sdetkit boost scan . --minutes 5 --max-lines 100 --format text
```

Operator JSON contract example:

```bash
python -m sdetkit boost scan . --minutes 5 --max-lines 100 --format operator-json
```

The v1 report (default mode) includes decision, score, top risks, recommended fixes, high-signal files, next PR candidates, and evidence files.

### Boost Scan v2 (adaptive mode)

When `--deep` and/or `--learn` is enabled, Boost Scan switches to adaptive schema `sdetkit.boost.scan.v2`.

- `--deep` builds repo index evidence via the local index engine.
- `--learn` initializes and ingests into local SQLite adaptive memory.
- `--db` sets adaptive DB path (local file, do not commit).
- `--index-out` sets index evidence output location.
- `--evidence-dir` writes `boost-scan.json`, `boost-scan.txt`, `index.json`, and memory evidence files when learning.

Examples:

```bash
python -m sdetkit boost scan . --deep --learn --db .sdetkit/adaptive.db --max-lines 100 --format text
python -m sdetkit boost scan . --deep --learn --db .sdetkit/adaptive.db --format operator-json
python -m sdetkit boost scan . --index-out build/sdetkit-index --evidence-dir build/boost-scan --format operator-json
```

## Related references

- [Command surface inventory (stability-aware)](command-surface.md)
- [Stability levels](stability-levels.md)
- [Versioning and support posture](versioning-and-support.md)
- [Command taxonomy](command-taxonomy.md)
- [Umbrella architecture](architecture/umbrella-kits.md)

### `sdetkit adoption-surface --format report`

Render a Markdown-style operator readiness report while also writing the deterministic adoption-surface JSON artifact:

```bash
python -m sdetkit adoption-surface --root . --out build/sdetkit/adoption-surface.json --format report
```

Use this report for review-first adoption planning. It does not authorize automation, patch application, merging, or semantic-equivalence claims.
