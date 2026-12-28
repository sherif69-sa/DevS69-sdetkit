# Field corpus

The field corpus is a set of real public repositories that sdetkit is run on every week, each at
a pinned commit. Each run of `gate fast`, `doctor`, `attack` and `attack --profile release`
becomes a small record: the verdicts, what ran, what was skipped and why, doctor's findings by
file, and the front door's lanes with the rules they reported. Each record is compared with an
expected file checked in next to the corpus. A wrong verdict on a real project then fails a
scheduled job instead of waiting to be found by hand.

Each entry also holds the verdict a careful engineer gives that commit, checked by hand against
the project's own CI. Where sdetkit prints another verdict the entry says why, and
[the table below](#the-corpus-today) counts it. The corpus keeps sdetkit still where it is
right and names where it is wrong.

It started from a hand field test on eight projects that found seventeen real problems: false
`SHIP` and `NO_SHIP` verdicts, `NOT_RUN` mislabelled, doctor running only Python. Most are fixed
now. The corpus keeps them fixed.

| Part | Where |
| --- | --- |
| The repositories, their commits, how each installs and the hand-checked verdict of each | `tests/field_corpus/corpus.toml` |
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
it runs, in the clone and in this order:

```bash
sdetkit gate fast --format json --stable-json
sdetkit doctor --format json
sdetkit attack --format json
sdetkit attack --profile release --format json
```

and keeps:

- **gate fast**: the exit code, the verdict's decision, each step with its command and its status
  (`passed`, `failed`, or `not_run` when the step could not run here), the failed steps, the
  skipped steps with their reasons, and the verdict's reasons when it is `NOT_RUN`.
- **doctor**: the exit code, the decision, each tool with its command, its status and whether it
  applies to the project (with the reason when it did not run), the failed checkup checks, the
  `NOT_RUN` reasons, and the findings counted by tool, kind and file.
- **attack** and **attack --profile release**: the exit code, the decision, the profile, and each
  lane that ran or could not run, with its status (`passed`, `review`, `failed` or `not_run`),
  its reason when it could not run, and the rule ids of its findings, each with the worst
  severity it was reported at. Then the lanes that did not apply to the project.

The commands are there because a passing step says nothing about what it checked: ruff on
`src tests` and ruff on `.` both pass on a project whose package sits at the root. Paths of the
machine read `<repo>` (the clone), `<python>` (the interpreter that made the project's `.venv`)
and `~`, and the machine's Node version, which a reason may quote, reads `<node-version>`.
Durations, test counts, how often and where a rule fired, and the wording of findings are left
out: they change without the verdict changing.

Each command has a time budget: 15 minutes for `gate fast` and for `doctor`, 40 for each
`attack`, and the time the commands before it did not use. The four together never run longer
than the sum, 110 minutes, which fits in the job's time limit, and a test keeps it so. A
command still running at its budget is stopped, its record block reads `TIMEOUT` with the
command's own budget (the job summary says when it was stopped), and the commands after it
still run, so a slow command never costs the record of the others. The handed-on time is there
because runners differ: typer's `attack --profile release` took 26 minutes on one and did not
finish in 40 on another, where the other commands took 1.7 to 1.8 times as long.

The four commands share one clone. The front door judges it as `gate fast` and `doctor` left
it, and the release profile as the default profile left it: what a second run on a person's
machine sees. A file one command leaves behind that changes the next one's verdict is in the
record, and it is a defect to fix, not noise to hide.

A record names its format: `sdetkit.field_corpus.record.v2`. Version 2 added the `attack` and
`attack_release` blocks.

## Hand-checked verdicts and gaps

An expected record holds what sdetkit prints, right or wrong. What it should print is in the
corpus file, on each entry:

- `hand_checked`: `SHIP`, `REVIEW` or `NO_SHIP`, the verdict a careful engineer gives the
  commit. Never `NOT_RUN`: that is what a tool says when it could not check, and a person who
  checked says one of the three.
- `hand_checked_why`: one line with the result of the project's own CI at the commit and what
  was verified by hand.
- `gate_fast_gap`, `doctor_gap`, `attack_gap` and `attack_release_gap`: one line each, present
  only where that command's verdict is not the hand-checked one, saying why.

A verdict is judged this way:

- A false `NO_SHIP` is `NO_SHIP`, or a blocker, on a project whose hand-checked verdict is
  `SHIP`.
- A false `SHIP` is `SHIP` where a check that applies failed or did not run, or where the
  hand-checked verdict is not `SHIP`.
- A false `REVIEW` is `REVIEW` with no finding a careful engineer would want to look at.
- `NOT_RUN` with a true reason is not a false verdict. It is still a gap: sdetkit could not
  say what a person could.
- `TIMEOUT` is a gap too: the command did not finish in the time the job gives it.

`tests/test_field_corpus.py` fails when an entry has no hand-checked verdict, when a record has
no `attack` or `attack --profile release` verdict, when a verdict differs from the hand-checked
one and the entry declares no gap, and when a gap is declared for a verdict that now matches.
So the fix that closes a gap removes its line in the same pull request, and the count below
goes up.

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

<!-- field-corpus:verdicts:start -->

| Repository | Ecosystem | Hand-checked | gate fast | doctor | attack | attack --profile release | attack matches |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [pallets/click](https://github.com/pallets/click) | Python | `SHIP` | `SHIP` | `SHIP` | `NOT_RUN` | `NOT_RUN` | no |
| [python-attrs/attrs](https://github.com/python-attrs/attrs) | Python | `SHIP` | `NOT_RUN` | `NOT_RUN` | `NO_SHIP` | `NO_SHIP` | no |
| [encode/httpx](https://github.com/encode/httpx) | Python | `SHIP` | `SHIP` | `SHIP` | `NO_SHIP` | `NO_SHIP` | no |
| [psf/requests](https://github.com/psf/requests) | Python | `SHIP` | `NOT_RUN` | `NOT_RUN` | `NO_SHIP` | `NO_SHIP` | no |
| [fastapi/typer](https://github.com/fastapi/typer) | Python | `SHIP` | `SHIP` | `SHIP` | `NO_SHIP` | `NO_SHIP` | no |
| [tj/commander.js](https://github.com/tj/commander.js) | Node | `SHIP` | `SHIP` | `SHIP` | `NOT_RUN` | `NOT_RUN` | no |
| [dtolnay/semver](https://github.com/dtolnay/semver) | Rust | `SHIP` | `SHIP` | `SHIP` | `NOT_RUN` | `NOT_RUN` | no |
| [google/uuid](https://github.com/google/uuid) | Go | `REVIEW` | `SHIP` | `SHIP` | `REVIEW` | `REVIEW` | yes |

`attack` gives the hand-checked verdict on 1 of 8 entries, and `attack --profile release` on 1 of 8.

Each verdict that is not the hand-checked one is a known gap, declared in `corpus.toml`:

- **click**, `attack` reads `NOT_RUN`, hand-checked `SHIP`. A false NOT_RUN. The flake-hunter command clears pytest's addopts with `-o addopts=`, dropping Click's `-m 'not stress'` filter. Its 30,000-iteration stress tests run, and the first test run hits the 600 s limit before any shuffling. Click's own random-order CI jobs pass.
- **click**, `attack --profile release` reads `NOT_RUN`, hand-checked `SHIP`. The same false NOT_RUN as `attack`. The first run times out after 600 s, so flake-hunter cannot compare other test orders.
- **attrs**, `gate fast` reads `NOT_RUN`, hand-checked `SHIP`. NOT_RUN with true reasons the corpus causes: the clone has no tags, so attrs installs as 0.1.dev1 and 3 tests in `tests/test_packaging.py` fail on that version, and mypy is in the `mypy` dependency group, which the corpus does not install (Q8).
- **attrs**, `doctor` reads `NOT_RUN`, hand-checked `SHIP`. NOT_RUN with the same true reasons as `gate fast`: the tagless clone (0.1.dev1) and mypy outside the groups the corpus installs.
- **attrs**, `attack` reads `NO_SHIP`, hand-checked `SHIP`. A false NO_SHIP: `flakiness.always_fails` counts the 3 tests the tagless clone fails, which `project_checks` reads as an environment problem, and `code_security` makes blockers of attrs' own codegen `eval` (`src/attr/_make.py:228`) and of `exec` and `pickle.loads` in its tests.
- **attrs**, `attack --profile release` reads `NO_SHIP`, hand-checked `SHIP`. The same false NO_SHIP as `attack`; `test_strength` and `test_integrity` also run here only, because this run finds an uncommitted change in the clone that the default run did not, and `test_integrity` reads review with no finding.
- **httpx**, `attack` reads `NO_SHIP`, hand-checked `SHIP`. A false NO_SHIP: the corpus's `.venv`, which httpx's `.gitignore` (`venv*/`) does not cover, is read as the change (`test_integrity` blockers on site-packages files, `repo_health` `clean_tree`), and `SEC_SECRET_PATTERN` makes blockers of password variables, docs examples and test passwords.
- **httpx**, `attack --profile release` reads `NO_SHIP`, hand-checked `SHIP`. The same false NO_SHIP as `attack`: the untracked `.venv` read as the change, and password names read as hardcoded credentials.
- **requests**, `gate fast` reads `NOT_RUN`, hand-checked `SHIP`. NOT_RUN with a true reason: ruff is configured but not in `requirements-dev.txt` (requests lints with pre-commit), so it cannot run in the environment the corpus installs.
- **requests**, `doctor` reads `NOT_RUN`, hand-checked `SHIP`. NOT_RUN with the same true reason as `gate fast`: ruff is not installed in the project's environment.
- **requests**, `attack` reads `NO_SHIP`, hand-checked `SHIP`. A false NO_SHIP: `SEC_SECRET_PATTERN` makes blockers of password variables with no literal (`src/requests/adapters.py:284`, `src/requests/auth.py:69`), and majors flag Digest auth's md5 and sha1 (`usedforsecurity=False`) and test calls without a timeout; that `project_checks` cannot run ruff is true.
- **requests**, `attack --profile release` reads `NO_SHIP`, hand-checked `SHIP`. The same false NO_SHIP as `attack`: password variables read as hardcoded credentials.
- **typer**, `attack` reads `NO_SHIP`, hand-checked `SHIP`. A false NO_SHIP: `flakiness.always_fails` although the same clone's pytest passes in `gate fast` (flake-hunter's runs, the first as collected, all fail; it runs pytest with `-o addopts=`, an order plugin and its own `PYTHONHASHSEED`), and `SEC_SECRET_PATTERN` blockers on a fake docs token and password parameter names.
- **typer**, `attack --profile release` reads `NO_SHIP`, hand-checked `SHIP`. The same false NO_SHIP as `attack`; `test_strength` and `test_integrity` also run here only, because this run finds an uncommitted change in the clone that the default run did not, and `test_integrity` reads review with no finding.
- **commander**, `attack` reads `NOT_RUN`, hand-checked `SHIP`. NOT_RUN with a true reason: `node --test` shuffles from Node 26.1 and the corpus runs Node 22. Every other lane passes, but the setup command it gives is `pip install sdetkit`, not a newer Node.
- **commander**, `attack --profile release` reads `NOT_RUN`, hand-checked `SHIP`. NOT_RUN with the same true reason as `attack`: Node 22 cannot shuffle `node --test`.
- **semver**, `attack` reads `NOT_RUN`, hand-checked `SHIP`. NOT_RUN with a true reason: `cargo test` shuffles only on a nightly toolchain and the corpus runs stable Rust. Every other lane passes, but the setup command it gives is `pip install sdetkit`, not a nightly toolchain.
- **semver**, `attack --profile release` reads `NOT_RUN`, hand-checked `SHIP`. NOT_RUN with the same true reason as `attack`: stable cargo cannot shuffle the tests.
- **uuid**, `gate fast` reads `SHIP`, hand-checked `REVIEW`. A false SHIP: `gate fast` runs `go test` in its declared order only, where the order-dependent `TestClockSeq` passes; only `attack`'s flakiness lane reorders the tests.
- **uuid**, `doctor` reads `SHIP`, hand-checked `REVIEW`. A false SHIP: `doctor` runs `go test` in its declared order only, as `gate fast` does.

The hand-checked verdicts and their evidence:

- **click**: `SHIP`. Its CI is green at this commit: tests on CPython 3.11 to 3.15t, PyPy, macOS and Windows, typing, and the random-order and stress jobs; ruff, mypy and pytest pass in the corpus.
- **attrs**: `SHIP`. Its CI is green at this commit: tests and mypy on 3.10 to 3.15, PyPy, linters, type checkers and docs. The 3 tests that fail in the corpus fail only because a clone without tags installs attrs as 0.1.dev1, and the `eval`, `exec` and `pickle.loads` that code security flags are attrs' code generation and its tests.
- **httpx**: `SHIP`. Its CI is green at this commit: tests on Python 3.10 to 3.14. ruff, mypy and pytest pass in the corpus, and no line code security flags holds a credential (password variables, docs examples, test passwords).
- **requests**: `SHIP`. Its CI is green at this commit apart from the urllib3 1.x job, whose one error is in a test certificate setup (ValueError: general_names must be a non-empty list), not in requests. No line code security flags holds a credential: each assigns a password variable.
- **typer**: `SHIP`. Its CI is green at this commit: test-latest-python, CodeQL, deploy-docs and smokeshow. Its pytest suite passes in the corpus, and no line code security flags holds a credential (a fake docs token, password parameter names).
- **commander**: `SHIP`. Its CI is green at this commit: tests on Node 22, 24 and 26 on Linux, macOS and Windows, and CodeQL; eslint, prettier, tsc and npm test pass in the corpus.
- **semver**: `SHIP`. Its CI is green at this commit: stable, beta, nightly, 1.68.0 and 1.86.0, clippy, miri, fuzz, docs and minimal versions; one of 169 daily 1.68.0 runs failed, on a serde_core release that needed rustc 1.71, not on semver. clippy and cargo test pass in the corpus.
- **uuid**: `REVIEW`. No CI result is kept for this 2024 merge commit (its tests run on pull requests). `go test` passes in order, but `TestSetRand` and `TestRandPool` replace the random source and never restore it, so `TestClockSeq` panics in any order that runs it after them.

<!-- field-corpus:verdicts:end -->

The table, the counts and the two lists are written by
`python scripts/field_corpus.py --write-page` from the corpus file and the expected records. A
test fails when they are out of date.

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
  the runs' exit codes and durations in `raw/`, the versions each Python project installed in
  `constraints/`, the install and sdetkit logs in `logs/`, `<name>.diff` for each record that
  differs, and `summary.md`.
- `--python PATH` is the interpreter that makes each Python project's `.venv` (default: the one
  running the script).
- `--unpinned` installs each Python project without its constraints file (see Held
  dependencies).
- `--write-page` writes the table of [The corpus today](#the-corpus-today) again and exits.
  It fetches and runs nothing.

The exit code is 0 when every record matches its expected file, 1 when one differs (or has no
expected file), and 2 when a record could not be made: a fetch or an install failed. A command
stopped at its budget is a `TIMEOUT` in the record, compared like any other verdict.

The front door runs a project's tests several times (the flakiness lane shuffles them), so an
entry takes several times as long as its `gate fast`. `summary.md` and the job summary show how
long each command ran, and `raw/<name>.run.json` keeps it.

## When the job fails

The job prints the diff between the expected file and the new record, writes the table of
verdicts to the run's summary, and uploads `field-corpus-<name>` with everything in `--out-dir`.
Read the diff against the raw reports and the logs:

- **A regression**: sdetkit changed its verdict, or what it runs, on a project where it was right.
  Fix sdetkit; the expected file stays.
- **An intended change**: sdetkit got more right (a new step, a better reason, a finding it used to
  miss, a false verdict gone). Update the expected file in the same pull request as the change,
  and remove the gap the change closes.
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

Then bring the corpus file and this page in step with the new records: remove each gap whose
verdict now matches the hand-checked one, declare each new one, and write the table again:

```bash
python scripts/field_corpus.py --write-page
python -m pytest -q tests/test_field_corpus.py
```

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
   # What a careful engineer says of this commit (SHIP, REVIEW or NO_SHIP), and on what
   # evidence, in one line.
   hand_checked = "SHIP"
   hand_checked_why = "Its CI is green at this commit; ruff, mypy and pytest pass in the corpus."
   ```

   An optional `env` table adds environment variables for the install and for sdetkit.
3. Record it with the workflow's toolchains:
   `python scripts/field_corpus.py --only click --update`. For a Python entry this also writes
   its constraints file from what the install resolved.
4. Check the record by hand before you commit it. Read the project's own CI at the commit, run
   its tests, linter and type checker, and read each blocker, each major finding and each lane
   that did not run in the raw `attack` reports against the file it names. Write the verdict
   you reach as `hand_checked`, with its evidence in `hand_checked_why`. Where sdetkit prints
   another verdict, fix sdetkit first, or declare the gap on the entry, naming the false
   verdict and its cause (`attack_gap = "a false NO_SHIP: ..."`).
5. Write the page's table again (`python scripts/field_corpus.py --write-page`) and commit the
   entry, `tests/field_corpus/expected/<name>.json`, this page and, for a Python entry,
   `tests/field_corpus/constraints/<name>.txt` together: `tests/test_field_corpus.py` fails when
   an entry has no expected file or a file no entry, when a Python entry has no constraints
   file, and when a verdict that is not the hand-checked one has no declared gap.

## The toolchains

The workflow pins Python, Node, Go and Rust (its `env` block), and the corpus file names the same
versions; `tests/test_field_corpus.py` keeps the two in step. A new version can change what a
project's tests do or what its tools print, so moving one is an intended change: move it in the
workflow and the corpus file, run the corpus with `--update`, and review the expected files.
