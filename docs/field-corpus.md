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

The runner checks out the pinned commit of each project. By default it fetches that commit
alone. The current reference projects also fetch the history needed for the release check.
An entry with `full_history = true` gets the commit and its ancestors without other branches
or tags. Projects that derive their version from Git can pin a `version_tag` in the corpus file.
For these entries the runner fetches the commit's history and only the named tag. It checks
the tag's object ID and verifies that the tagged commit is an ancestor of the pin before
installing. For attrs, the tag `26.1.0` is 106 commits behind the pin, so the build installs
`26.1.1.dev106`. A tagless checkout installed `0.1.dev1` and broke three packaging tests.

Python projects get their own `.venv` and the development groups or requirements listed in
the corpus file. The runner puts that environment's scripts first on the child processes'
`PATH` so tests can find commands such as `mypy`. SDETKit still uses its own interpreter.
Node projects use `npm ci`. Rust uses Cargo directly. The Go entries for zek and InfluxQL download and verify
their modules before testing. The remaining Go entries have no setup commands.
For Apache Commons CLI the runner first runs `mvn -B -ntp -C clean install` with JDK 21.
Maven builds the JAR, checks the project and installs it in its local repository.
This setup step is separate from SDETKit’s install lane. It cannot prove that all
upstream checks ran. The skipped Maven tests remain visible as REVIEW. In the release profile
two exact POM dependencies are checked against OSV. The other five require
review of the effective POM. They do not inherit the two lookup results.

The runner then runs these commands in order inside the clone.

```bash
sdetkit gate fast --format json --stable-json
sdetkit doctor --format json
sdetkit attack --format json
sdetkit attack --profile release --format json
```

For a public entry with `online_advisories = true` in the corpus file, the
runner appends `--online-advisories` to the last command only. This submits
dependency names and versions to OSV. It does not enable license requests.
The run receipt includes this choice in the setup digest. Replaying results
from a different setting requires a new run. Advisory data can change
independently of a repository pin, so investigate a new finding against
the package version and advisory before revising the reviewed record.
For these trials the raw release report must include one completed online
security scan with an inventory digest. An unrelated failure cannot stand in
for that evidence. The reduced record keeps the worst severity per rule.
Compare the raw advisory IDs when two runs show the same severity.

The runner keeps the following evidence.

- **gate fast**: the exit code, the verdict's decision, each step with its command and its status
  (`passed`, `review`, `failed`, or `not_run` when the step could not run here), the failed steps, the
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
Passing and reviewed Maven and CTest gate steps retain their execution counts. This
catches a reduced selection even when the decision stays the same. Skips are excluded,
and separate invocations of a case count separately. Equal totals cannot establish
that the identities match. Keep the raw reports for that comparison. The reduced record
omits other test counts, durations, finding text and rule frequencies.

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
it to the install as `PIP_CONSTRAINT`. Requests runs Ruff through pre-commit, so the
corpus adds the matching version (`0.16.4`) to its test environment. The development
requirements alone leave the configured linter unavailable.

Commander uses Node 26.15.1 for `node --test-random-seed`. The other matrix jobs keep
Node 22. Node entries are held by their
`package-lock.json` (`npm ci`), Go entries by `go.sum`. The semver pin has no
`Cargo.lock`. Its first stable Cargo run resolves the development dependencies.
The [Rust order check](lanes.md#running-a-rust-suite) then uses that lockfile
and cached crates, with a dated nightly for the seeded test harness. If the
lockfile or the harness is missing, the lane reports `NOT_RUN`.

To move a Python entry's dependencies forward on purpose, install without the constraints and
record what resolved:

```bash
python scripts/field_corpus.py --only click --unpinned --update
git diff tests/field_corpus/
```

## The corpus today

A matching comparison means SDETKit reproduced the reviewed outcome for that pin.
For example, seven tests pass in zek, but a sibling command package fails the Go
build checks. Its expected decision is `NO_SHIP`. Treat a change to `SHIP` as a
discrepancy to investigate. For pflag, the normal order passes and shuffled runs
expose shared state. The expected decision is `REVIEW`.

The checks run on Linux. The GitLab CI configuration in zek and the Jenkinsfile
in InfluxQL describe how the upstream projects run tests. These results do not
confirm execution on either external service. The passing Rust entries exercise
single crates. No multi-member Cargo workspace is counted here.
Gate and Doctor preserve literal `cargo test --workspace` and `cargo test --all`
from CI. A passing root crate alone cannot establish the workspace result.
If a manifest's default selection can omit declared members, the development
version also checks the whole workspace. Check the recorded command and each
target. Unresolved workspace selections need manual verification.

### Checking a mixed project

The development version can compare pytest, Node and Go suites in the same
checkout. From the repository root, run the following checks with the project's
test dependencies installed. Node's built-in test runner needs Node 26.1 or
newer to shuffle tests.

```bash
python -m sdetkit gate fast --only pytest,tests --format json
python -m sdetkit doctor --no-workspace --format json
python -m sdetkit attack --lane flakiness --format json
```

Compare the reported working directories with the suites you expect. Each
detected suite needs its own results. To reproduce a failure, use the reported
command from the repository root. A missing runner or an empty test selection
prevents a pass. A confirmed failure remains blocking even when another suite
has incomplete evidence. These commands do not establish full release readiness.

For a nested Python project, keep a pytest configuration or a Python manifest
alongside the tests. A bare directory of Python files may need an explicit
selection. An explicit root pytest configuration may also collect a nested
project's tests. Check the selected paths if a test runs twice. The order
comparison supports simple Node file selectors. Shell wrappers that cannot
be replayed safely leave the comparison incomplete.

The [three-language trial](https://github.com/CeerDecy/novita-ci-demo/tree/f4823ee9868e67c37719a56fe71b95b0bf8c0306)
ran five Python, five Node and four Go tests with the project's dependencies
installed. Check for five pytest runs and seven orders each for Node and Go.
The separate [Open Location Code control](https://github.com/google/open-location-code/tree/448c1cb287d259c30c453474383a31467b632ac6)
uses nine upstream Python tests, seven upstream Go tests and six Node tests
adapted from the shared data files. The Node checks exercise the original
JavaScript implementation. The upstream browser suite and other languages are
outside this control.

### Checking Cargo workspace test order

From the workspace root, use a committed lockfile, locally available dependencies
and the installed nightly toolchain used by the corpus.

```bash
SDETKIT_RUST_SHUFFLE_TOOLCHAIN=nightly-2026-12-15 python -m sdetkit attack --lane flakiness --format json
```

The development version checks the selected members and test binaries against
Cargo metadata. It compares the original order with six seeded runs. Look for
the crate, target and test name together when replaying failures. A failure that
occurs in some runs needs review. Repeating the test in isolation helps distinguish
order dependence from a timing issue. An unavailable toolchain, unresolved
membership or unsupported selection such as a package exclusion leaves the
comparison incomplete. These controls run separately from the weekly pins.

The hand checks describe the original CI at each pin. Release checks also
consult OSV for the selected inventories. A match can apply to a development
or test dependency. It does not establish exploitability in a shipped product.
For example, zek already failed its build check. The additional advisory
on golang.org/x/net v0.53.0 (GO-2026-5025) leaves that decision unchanged.

<!-- field-corpus:verdicts:start -->

| Repository | Ecosystem | Hand-checked | gate fast | doctor | attack | attack --profile release | attack matches |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [pallets/click](https://github.com/pallets/click) | Python | `SHIP` | `SHIP` | `SHIP` | `SHIP` | `NO_SHIP` | default profile only |
| [python-attrs/attrs](https://github.com/python-attrs/attrs) | Python | `SHIP` | `SHIP` | `SHIP` | `SHIP` | `NO_SHIP` | default profile only |
| [encode/httpx](https://github.com/encode/httpx) | Python | `SHIP` | `SHIP` | `SHIP` | `SHIP` | `NO_SHIP` | default profile only |
| [psf/requests](https://github.com/psf/requests) | Python | `SHIP` | `SHIP` | `SHIP` | `SHIP` | `SHIP` | yes |
| [fastapi/typer](https://github.com/fastapi/typer) | Python | `SHIP` | `SHIP` | `SHIP` | `SHIP` | `REVIEW` | default profile only |
| [tj/commander.js](https://github.com/tj/commander.js) | Node | `SHIP` | `SHIP` | `SHIP` | `SHIP` | `NO_SHIP` | default profile only |
| [dtolnay/semver](https://github.com/dtolnay/semver) | Rust | `SHIP` | `SHIP` | `SHIP` | `SHIP` | `SHIP` | yes |
| [google/uuid](https://github.com/google/uuid) | Go | `REVIEW` | `REVIEW` | `REVIEW` | `REVIEW` | `REVIEW` | yes |
| [apache/commons-cli](https://github.com/apache/commons-cli) | Java | `REVIEW` | `REVIEW` | `REVIEW` | `REVIEW` | `REVIEW` | yes |
| [nemtrif/utfcpp](https://github.com/nemtrif/utfcpp) | C++ | `SHIP` | `SHIP` | `SHIP` | `SHIP` | `SHIP` | yes |
| [spf13/pflag](https://github.com/spf13/pflag) | Go | `REVIEW` | `REVIEW` | `REVIEW` | `REVIEW` | `REVIEW` | yes |
| [google/go-cmp](https://github.com/google/go-cmp) | Go | `SHIP` | `SHIP` | `SHIP` | `SHIP` | `SHIP` | yes |
| [rust-lang/cfg-if](https://github.com/rust-lang/cfg-if) | Rust | `SHIP` | `SHIP` | `SHIP` | `SHIP` | `SHIP` | yes |
| [miku/zek](https://github.com/miku/zek) | Go | `NO_SHIP` | `NO_SHIP` | `NO_SHIP` | `NO_SHIP` | `NO_SHIP` | yes |
| [influxdata/influxql](https://github.com/influxdata/influxql) | Go | `SHIP` | `SHIP` | `SHIP` | `SHIP` | `SHIP` | yes |

`attack` gives the hand-checked verdict on 15 of 15 entries, and `attack --profile release` on 10 of 15.

Each verdict that is not the hand-checked one is a known gap, declared in `corpus.toml`:

- **click**, `attack --profile release` reads `NO_SHIP`, hand-checked `SHIP`. OSV reports a blocker for anyio 4.13.0 (GHSA-82r6-8w77-94w6). The original CI review did not include this advisory check.
- **attrs**, `attack --profile release` reads `NO_SHIP`, hand-checked `SHIP`. OSV reports a blocker for docutils 0.21.2 (GHSA-c3cf-rq9c-2hg9). The original CI review did not include this advisory check.
- **httpx**, `attack --profile release` reads `NO_SHIP`, hand-checked `SHIP`. OSV reports a blocker for cryptography 45.0.7 (GHSA-537c-gmf6-5ccf). The original CI review did not include this advisory check.
- **typer**, `attack --profile release` reads `REVIEW`, hand-checked `SHIP`. OSV flags Pillow 13.0.0 (GHSA-rr9w-vmjp-9cg9) for review. The original CI review did not include this advisory check.
- **commander**, `attack --profile release` reads `NO_SHIP`, hand-checked `SHIP`. OSV reports a blocker for cross-spawn 7.0.6 (GHSA-ghv9-86vm-4v8m). The original CI review did not include this advisory check.

The hand-checked verdicts and their evidence:

- **click**: `SHIP`. Its CI is green at this commit: tests on CPython 3.11 to 3.15t, PyPy, macOS and Windows, typing, and the random-order and stress jobs; ruff, mypy and pytest pass in the corpus.
- **attrs**: `SHIP`. The pinned commit passed upstream CI on Python 3.10 to 3.15 and PyPy, including type checks, linters and docs. The dynamic calls build methods and exercise imports and serialization in tests.
- **httpx**: `SHIP`. Its CI is green at this commit: tests on Python 3.10 to 3.14. ruff, mypy and pytest pass in the corpus, and no line code security flags holds a credential (password variables, docs examples, test passwords).
- **requests**: `SHIP`. Its CI is green at this commit apart from the urllib3 1.x job, whose one error is in a test certificate setup (ValueError: general_names must be a non-empty list), not in requests. No line code security flags holds a credential: each assigns a password variable.
- **typer**: `SHIP`. Its CI is green at this commit: test-latest-python, CodeQL, deploy-docs and smokeshow. Its pytest suite passes in the corpus, and no line code security flags holds a credential (a fake docs token, password parameter names).
- **commander**: `SHIP`. Its CI is green at this commit: tests on Node 22, 24 and 26 on Linux, macOS and Windows, and CodeQL; eslint, prettier, tsc and npm test pass in the corpus.
- **semver**: `SHIP`. Its CI is green at this commit: stable, beta, nightly, 1.68.0 and 1.86.0, clippy, miri, fuzz, docs and minimal versions; one of 169 daily 1.68.0 runs failed, on a serde_core release that needed rustc 1.71, not on semver. clippy and cargo test pass in the corpus.
- **uuid**: `REVIEW`. No CI result is kept for this 2024 merge commit (its tests run on pull requests). `go test` passes in order, but `TestSetRand` and `TestRandPool` replace the random source and never restore it, so `TestClockSeq` panics in any order that runs it after them.
- **commons-cli**: `REVIEW`. No GitHub checks were recorded for this release candidate. Maven on JDK 21 passed 916 tests and skipped 61, including unsupported parser cases. The skipped cases still require review.
- **utfcpp**: `SHIP`. All three upstream compiler jobs passed. A clean Linux Release build installed the headers and CMake package. All six CTest cases passed, including invalid input and builds without exceptions.
- **pflag**: `REVIEW`. Upstream CI run 52613970613 passed but explicitly leaves shuffling disabled because tests share global state. All 329 tests and subtests pass in order. With seed 2026 TestEverything loses the flags registered at package initialization.
- **go-cmp**: `SHIP`. Upstream race tests and formatting passed on Linux and macOS in run 40792201878. All 710 cases passed on Go 1.25 in three orders. Extra go vet diagnostics are confined to type-formatting and unkeyed struct fixtures outside the project's lint selection.
- **cfg-if**: `SHIP`. Upstream CI run 35129380185 passed on Rust 1.32, stable, beta and nightly. Cargo passed two unit tests, a cross-crate test and a doctest. The three non-doc tests also passed in a seeded nightly run.
- **zek**: `NO_SHIP`. No upstream job result is retained on GitHub. The GitLab pipeline runs go test -v ./... on Go 1.25. Seven tests pass but cmd/zek/main.go lines 181 and 183 fail the default printf check. The full suite exits 1 in all three orders.
- **influxql**: `SHIP`. No external build result is retained on GitHub. The Jenkinsfile runs Go tests and the CircleCI job also runs vet. All 76 cases passed on Go 1.25 in three orders and vet passed. The old Jenkins image is below the declared Go version and remains unverified.

<!-- field-corpus:verdicts:end -->

The table, the counts and the two lists are written by
`python scripts/field_corpus.py --write-page` from the corpus file and the expected records. A
test fails when they are out of date.

The Linux jobs use Python 3.12, Node 22, Go 1.25 and Rust 1.100.1 with clippy.
Commander uses Node 26.15.1. Both semver and cfg-if use Rust nightly-2026-12-15 for seeded orders.
The Commons CLI job selects JDK 21 and verifies the compiler and Maven before setup.

## Run it

The workflow builds one wheel for all entries. Each job checks its source commit,
version and SHA-256 digest before installation, then checks pip's installation record and
the imported package location. The [release qualification](project/release-candidate-qualification.md)
builds a separate distribution from the reviewed source.

To run one entry on Linux or WSL, use a fresh virtual environment and an empty `dist/`
directory. You need Git and network access, plus the toolchains named above for the projects you select.
Build from this checkout in the fresh environment. If you already installed the
[candidate wheel](project/release-candidate-qualification.md#test-the-source-wheel)
from this exact source, run just the last command.

```bash
python -m pip install --require-hashes -r locks/runtime.txt
python -m pip wheel --no-build-isolation --no-index --no-deps --wheel-dir dist .
python -m pip install --no-index --no-deps --find-links dist "sdetkit==2.2.0"
python -m pip check
python scripts/field_corpus.py --only click
```

Install sdetkit with its runtime dependencies only, as the workflow does: a ruff or pytest next
to sdetkit would be on PATH for the corpus projects, whose own environments decide what sdetkit
finds.

For Commons CLI, set `JAVA_HOME` to a JDK 21 installation and put its `bin` directory
first on `PATH`. Use a disposable environment with a writable Maven repository and
access to Maven Central. Confirm the versions and rerun the four commands together.

```bash
javac -version
mvn --version
python scripts/field_corpus.py --only commons-cli
```

UTF8-CPP needs a C++ compiler and CMake with seeded CTest scheduling. In the
isolated Linux x86-64 environment, install the same hash-checked binary used in CI.

```bash
python -m pip install --force-reinstall --no-deps --require-hashes --only-binary=:all: -r locks/cmake.txt
ctest --version
python scripts/field_corpus.py --only utfcpp
```

The entry configures, builds and installs the headers and CMake package. Two CTest
invocations exercise the same six cases. The gate records 12 executions. A missing
seed option or an unconfirmed change of order leaves the order check incomplete.
For a reproducible comparison, SDETKit needs a literal configure and build sequence
followed by CTest selections from the same directory. It builds in a separate directory
to avoid testing stale binaries. Complex presets and unresolved directories can give
`NOT_RUN`. Review the commands and the build logs before relying on a previous pass.

For semver and cfg-if, keep Rust 1.100.1 as the default and install the extra test harness
with rustup. The corpus entry sets `SDETKIT_RUST_SHUFFLE_TOOLCHAIN` for this
project only.

```bash
rustup toolchain install nightly-2026-12-15 --profile minimal --no-self-update
python scripts/field_corpus.py --only semver --only cfg-if
```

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
   ecosystem = "python"               # python, node, rust, go, java or cpp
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

The workflow selects JDK 21 for Commons CLI and installs the wheel listed in
`locks/cmake.txt` for UTF8-CPP. Its `env` block specifies Python,
Node, Go and Rust. The corpus lists the same versions and `tests/test_field_corpus.py` keeps the two in step. A new version can change what a
project's tests do or what its tools print, so moving one is an intended change: move it in the
workflow and the corpus file, run the corpus with `--update`, and review the expected files.
