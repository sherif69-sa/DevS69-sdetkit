# Field corpus

The field corpus is a set of real public repositories that sdetkit is run on every week, each at
a pinned commit. Each run of `gate fast` and `doctor` becomes a small record: the verdicts, what
ran, what was skipped and why, and doctor's findings by file. Each record is compared with an
expected file checked in next to the corpus. A wrong verdict on a real project then fails a
scheduled job instead of waiting to be found by hand.

It started from a hand field test on eight projects that found seventeen real problems: false
`SHIP` and `NO_SHIP` verdicts, `NOT_RUN` mislabelled, doctor running only Python. Most are fixed
now. The corpus keeps them fixed.

| Part | Where |
| --- | --- |
| The repositories, their commits and how each installs | `tests/field_corpus/corpus.toml` |
| The expected record of each | `tests/field_corpus/expected/<name>.json` |
| The versions each Python project's dependencies are held at | `tests/field_corpus/constraints/<name>.txt` |
| The runner | `scripts/field_corpus.py` |
| The weekly job, one matrix job per repository | `.github/workflows/field-corpus.yml` |
| Checks that run without the network on every test run | `tests/test_field_corpus.py` |

[External repository proof](external-repo-proof.md) is different: a page published once, with
notes on each outcome, of `gate fast` alone before and after setup. The corpus is the repeatable
check.

## What a record holds

For each repository the runner fetches the pinned commit alone (no history) and installs the
project the way it documents its development setup: a `.venv` of its own and its dev
dependency groups or requirements for Python, `npm ci` for Node, nothing for Rust and Go. Then
it runs, in the clone:

```bash
sdetkit gate fast --format json --stable-json
sdetkit doctor --format json
```

and keeps:

- **gate fast**: the exit code, the verdict's decision, each step with its command and its status
  (`passed`, `failed`, or `not_run` when the step could not run here), the failed steps, the
  skipped steps with their reasons, and the verdict's reasons when it is `NOT_RUN`.
- **doctor**: the exit code, the decision, each tool with its command, its status and whether it
  applies to the project (with the reason when it did not run), the failed checkup checks, the
  `NOT_RUN` reasons, and the findings counted by tool, kind and file.

The commands are there because a passing step says nothing about what it checked: ruff on
`src tests` and ruff on `.` both pass on a project whose package sits at the root. Paths of the
machine read `<repo>` (the clone), `<python>` (the interpreter that made the project's `.venv`)
and `~`. Durations, test counts and the wording of findings are left out: they change without
the verdict changing.

## Held dependencies

A pinned commit does not pin what the project installs: its requirements name ranges, and a new
release of one dependency can fail its tests, or pass them, while sdetkit and the project stay
the same. So each Python entry has a constraints file, `tests/field_corpus/constraints/<name>.txt`:
the `pip freeze` of the project's `.venv` when its expected record was made. The runner passes
it to the install as `PIP_CONSTRAINT`, so the documented install command stays as the project
wrote it and resolves to the same versions every week. Node entries are held by their
`package-lock.json` (`npm ci`), Go entries by `go.sum`. A Rust entry without a checked-in
`Cargo.lock` (semver has none) resolves its dev-dependencies afresh; when one of them breaks its
build, the job says so in the cargo log.

To move a Python entry's dependencies forward on purpose, install without the constraints and
record what resolved:

```bash
python scripts/field_corpus.py --only click --unpinned --update
git diff tests/field_corpus/
```

## The corpus today

| Repository | Ecosystem | gate fast | doctor | What decides it |
| --- | --- | --- | --- | --- |
| [pallets/click](https://github.com/pallets/click) | Python | `SHIP` | `SHIP` | ruff, ruff format, mypy and pytest pass in its `.venv` |
| [python-attrs/attrs](https://github.com/python-attrs/attrs) | Python | `NO_SHIP` | `NO_SHIP` | 3 tests in `tests/test_packaging.py` fail: a clone without tags gets the version `0.1.dev1`, which they cannot parse. mypy is not in its dev groups, so it does not run |
| [encode/httpx](https://github.com/encode/httpx) | Python | `SHIP` | `SHIP` | ruff, ruff format, mypy and pytest pass |
| [psf/requests](https://github.com/psf/requests) | Python | `NOT_RUN` | `NOT_RUN` | ruff is configured but not in its dev requirements, so it cannot run; pytest passes |
| [fastapi/typer](https://github.com/fastapi/typer) | Python | `NO_SHIP` | `NO_SHIP` | 5 tests fail at this commit: they expect help and error text that the click and rich versions its constraints hold print differently |
| [tj/commander.js](https://github.com/tj/commander.js) | Node | `SHIP` | `SHIP` | its `check:lint` (eslint), `check:format` (prettier), `check:type` (tsc) and `npm test` pass; doctor runs `npm test` |
| [dtolnay/semver](https://github.com/dtolnay/semver) | Rust | `SHIP` | `SHIP` | `cargo clippy --all-targets` and `cargo test` pass |
| [google/uuid](https://github.com/google/uuid) | Go | `SHIP` | `SHIP` | `go test` passes |

Each verdict was checked against the project's own tools when it was recorded. One is a known
gap rather than a goal: attrs' failures come from the one-commit clone, not from attrs.

The expected files were recorded on Linux with the toolchains the workflow sets up: Python 3.12,
Node 22, Go 1.25 and Rust 1.100.1 with clippy. Changing one is an intended change (see
below).

## Run it

On Linux (or WSL), with git and network access, and Node, Go and Rust for the entries that need
them:

```bash
python -m pip install --require-hashes -r locks/runtime.txt
python -m pip install --no-deps --no-build-isolation -e .
python scripts/field_corpus.py --only click
```

Install sdetkit with its runtime dependencies only, as the workflow does: a ruff or pytest next
to sdetkit would be on PATH for the corpus projects, whose own environments decide what sdetkit
finds.

- `--only NAME` runs one entry (repeatable); without it every entry runs.
- `--workdir DIR` is where the clones go (default: `sdetkit-field-corpus` in the temporary
  directory). It must be outside this repository, and each run replaces the clones it makes.
- `--out-dir DIR` (default `build/field-corpus`) gets `records/<name>.json`, the raw reports and
  the runs' exit codes in `raw/`, the versions each Python project installed in `constraints/`,
  the install and sdetkit logs in `logs/`, `<name>.diff` for each record that differs, and
  `summary.md`.
- `--python PATH` is the interpreter that makes each Python project's `.venv` (default: the one
  running the script).
- `--unpinned` installs each Python project without its constraints file (see Held
  dependencies).

The exit code is 0 when every record matches its expected file, 1 when one differs (or has no
expected file), and 2 when a record could not be made: a fetch or an install failed, or sdetkit
ran past its time limit.

## When the job fails

The job prints the diff between the expected file and the new record, writes the table of
verdicts to the run's summary, and uploads `field-corpus-<name>` with everything in `--out-dir`.
Read the diff against the raw reports and the logs:

- **A regression**: sdetkit changed its verdict, or what it runs, on a project where it was right.
  Fix sdetkit; the expected file stays.
- **An intended change**: sdetkit got more right (a new step, a better reason, a finding it used to
  miss). Update the expected file in the same pull request as the change.
- **The environment**: the network failed, or a new toolchain or a dependency the constraints do
  not hold changed the project's install or its tests (the install log and the raw reports show
  which). Move the entry to a newer commit of the project that works again, or record the new
  verdict when sdetkit reads it right.

## Update the expected results after an intended change

Run the entries the change affects with `--update`, then review and commit what it rewrote
(the constraints files stay as they are unless the install resolved differently):

```bash
python scripts/field_corpus.py --only click --update
git diff tests/field_corpus/expected/
```

To take the records from a workflow run instead (its toolchains, no local setup), download its
`field-corpus-<name>` artifact into a folder and make the record from the raw reports in it:

```bash
python scripts/field_corpus.py --only click --from-raw --out-dir path/to/artifact --update
```

`--from-raw` also makes the records again after a change to the runner's reduction alone,
without fetching, installing or running anything.

## Add a repository

1. Choose a public repository and the commit to pin (the default branch today:
   `git ls-remote https://github.com/OWNER/REPO HEAD`).
2. Add an entry to `tests/field_corpus/corpus.toml`:

   ```toml
   [[repository]]
   name = "click"                     # lowercase; names the expected file and the job
   url = "https://github.com/pallets/click"
   commit = "08b803cf32ceb2ae6a772c62d5da42757a897d44"
   ecosystem = "python"               # python, node, rust or go
   # The project's documented development install, run in the clone. {python} is the
   # interpreter of the .venv the runner makes for a Python project.
   install = ["{python} -m pip install -e . --group dev --group tests --group typing"]
   ```

   An optional `env` table adds environment variables for the install and for sdetkit.
3. Record it with the workflow's toolchains:
   `python scripts/field_corpus.py --only click --update`. For a Python entry this also writes
   its constraints file from what the install resolved.
4. Check the record against the project's own tools before you commit it: run its tests, linter
   and type checker by hand. The expected file is meant to hold a right verdict, not only the
   current one. When sdetkit gets the project wrong, fix that first, or say in the pull request
   which part of the record is a known gap.
5. Commit the entry, `tests/field_corpus/expected/<name>.json` and, for a Python entry,
   `tests/field_corpus/constraints/<name>.txt` together: `tests/test_field_corpus.py` fails when
   an entry has no expected file or a file no entry, and when a Python entry has no constraints
   file.

## The toolchains

The workflow pins Python, Node, Go and Rust (its `env` block), and the corpus file names the same
versions; `tests/test_field_corpus.py` keeps the two in step. A new version can change what a
project's tests do or what its tools print, so moving one is an intended change: move it in the
workflow and the corpus file, run the corpus with `--update`, and review the expected files.
