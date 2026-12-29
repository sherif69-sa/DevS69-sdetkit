# flake-hunter

!!! note "New in 2.1.0"
    `sdetkit flake-hunter` is on `main` and not in a release yet: PyPI serves 2.0.0, which does
    not have it. To try it, install from the repository:
    `pip install "git+https://github.com/sherif69-sa/DevS69-sdetkit"`.

`sdetkit flake-hunter` runs a pytest suite several times, in different orders and with different
hash seeds, and reports whether the result changes. To check suites that use
other runners, see the [flakiness lane](lanes.md#flakiness) of `sdetkit attack`.

```bash
# Run the project's usual pytest selection five times.
python -m sdetkit flake-hunter

# Ten runs of one file, with an option passed on to pytest after `--`.
python -m sdetkit flake-hunter --runs 10 tests/test_order.py -- -k first

# A one-line result, and the JSON record kept in a file.
python -m sdetkit flake-hunter --format text --out flake-hunter.json
```

`sdetkit verify flake`, an older name, prints
"deprecated: `sdetkit verify flake` is `sdetkit flake-hunter`; the old name goes in the next
release." on stderr, then runs flake-hunter with the same arguments.

## Arguments

| Argument | Default | What it does |
| --- | --- | --- |
| `target` | the gate's pytest selection | A test path or id for pytest, such as `tests/test_api.py::test_case`. |
| `--repo-root PATH` | `.` | The project. pytest runs in this folder. |
| `--runs N` | `5` | How many runs. Fewer than 2 becomes 2, more than 100 becomes 100. |
| `--no-shuffle` | off | Every run as collected, with the same hash seed: `--seed`, or 0. |
| `--seed N` | none | Seeds the generator that draws each run's seed, so the same `--seed` gives the same orders and hash seeds. Without it the generator is seeded with 42, so runs without `--seed` repeat the same orders too. |
| `--timeout SECONDS` | `60` | The limit for each run. A timeout on run 1 stops the hunt. A later timeout can make the verdict `flaky`. |
| `--max-seconds SECONDS` | none | Start no new run after this many seconds. If the budget cuts short a series of passes, the verdict is `not_run`. |
| `--fail-fast` | off | Stop at the first run that disagrees with an earlier one (a pass and a failure). |
| `--format {md,json,text}` | `md` | What to print: a Markdown summary, the JSON record, or one line. |
| `--out PATH` | none | Also write the JSON record to this file, whatever `--format` says. The folder must exist: a missing folder stops flake-hunter with an error, after the runs. |
| `--capsule-dir PATH` | `capsules/` in the project's cache folder | Save [replay capsules](#replay-capsules) in this directory. |
| `extra_args` | none | More arguments, passed to pytest after the target. Put `--` before them when they start with `-`. |

## How the runs are ordered

The hunt uses the project's pytest configuration, including `addopts`. With
no target or extra arguments it uses `pytest_args` from `[tool.sdetkit.gate]`
when configured, otherwise `-q`. A target or extra arguments replace the gate's
arguments after `-q`. Project options such as a marker filter still apply.

The hunt leaves out the caller's `PYTEST_ADDOPTS` and `PYTEST_XDIST_WORKER`.
It honors exports from a detected project test script. The order plugin removes
options that can hide failures or change the requested order, including worker
distribution, reruns and early stops. It also records what ran.

- Run 1 keeps collection order. Run 2 reverses it. Later runs use a seeded shuffle.
- Each run gets a `PYTHONHASHSEED`. A shuffled run uses the same seed for its
  order, recorded as `shuffled:<seed>`.
- With `--no-shuffle`, every run keeps collection order and the same hash seed.
  The temporary `_sdetkit_flake_order` plugin still records the test selection.

Inspect `pytest.command` for the actual command and `pytest.runs` for selected
and deselected counts. Individual run records can include `removed_options`.
If the project selected fewer tests than expected, check its marker filters
before comparing the results.

pytest runs in the project's own Python: `.venv` or `venv` in the project, else the Poetry or
Pipenv environment when the project has their lockfile, else an activated virtual environment
(`VIRTUAL_ENV`), else the Python that runs sdetkit. That is the order `gate fast` uses, without its
`--python` option (see [Which Python runs your checks](cli.md#which-python-runs-your-checks)).

## Verdicts and exit codes

A passing run needs evidence that tests ran in the requested order. A failure
hidden by a retry can still count as a failure. The report counts timeouts
separately in `timed_out_runs`.
Run 1 sets the baseline. If it times out, the hunt stops before trying another order.

| Verdict | When | `ok` | Exit code |
| --- | --- | --- | --- |
| `deterministic` | every planned run finished and passed | `true` | 0 |
| `flaky` | at least one run passed and another failed or timed out | `false` | 1 |
| `broken` | at least one run finished and every finished run failed | `false` | 1 |
| `not_run` | the baseline timed out, no tests ran, the order could not be verified, or the time budget expired before any run or after only passes | `true` | 0 |

An option argparse rejects exits 2. In scripts, check `verdict` even when the command exits 0.
For example, if only one of five runs starts before the time budget expires and that run passes,
the verdict is `not_run`.

When some runs pass and others fail, `flaky_tests` lists the test ids pytest printed as
`FAILED` or `ERROR` in the failed runs (the target, or `test suite`, when it printed none).
The list stays empty when only timeouts made the verdict `flaky`, and for every other verdict.
Each failed run also gets a `cause`, a guess from words in pytest's output: `TIMING_RACE`
(a timeout, a deadline, a wait), `STATE_POLLUTION` (something that already exists, a duplicate,
an address in use, a fixture), or `UNKNOWN`. The words can come from any line of the output, a
warning included.

## Output

`--format text` prints one line:

```text
verdict=flaky flake_rate=40.0% runs=5
```

That is the result on a project whose `test_second` passes only after `test_first` has run. Its
runs, from the JSON record (each run's `seed`, `order`, `passed` and `failed_tests`):

| Run | Order | Seed | Result |
| --- | --- | --- | --- |
| 1 | as collected | 670488 | passed |
| 2 | `reversed` | 116740 | failed: `tests/test_order.py::test_second` |
| 3 | `shuffled:26226` | 26226 | passed |
| 4 | `shuffled:777573` | 777573 | passed |
| 5 | `shuffled:288390` | 288390 | failed: `tests/test_order.py::test_second` |

`--format md` starts with the verdict (`### [FLAKE] Flake Hunter: FLAKY (PROVEN NON-DETERMINISTIC)`,
`[OK]` for deterministic, `[FAIL]` for broken, `[SKIP]` for not run), then the target, the runs
completed, the flake rate and the run durations, the flaky tests, and for each of the first five
failed runs its `cause` and the first 200 characters of its `error_snippet`.

`--format json`, and `--out`, write the record: `ok`, `verdict`, `target`, `runs_planned`,
`runs_completed`, `timed_out_runs`, `passed_runs`, `failed_runs`, `flake_rate`,
`duration_stats` (`min`, `max`, `mean`, `stddev`), `flaky_tests`, `failures` (the failed runs),
`runs` (each with `run`, `passed`, `duration`, `seed`, `order` and `failed_tests`, and `cause` and
`error_snippet` when it failed or `timed_out` when it did not finish), `reasons`,
`replay_capsule` and `replay_cmd`. A `not_run` record includes `reason`. If no run finished,
the record omits `target` and the replay fields. `error_snippet` is the last 500 characters of
its stderr, or of its stdout when stderr is empty. When pytest writes warnings to stderr, the
snippet can hold only those warnings.

## Replay capsules

After a completed failure, `flake-hunter` tries to save one file named
`cap_<id>.json` for the first failed run. Timeouts alone produce no capsule.
It records the first failing test ID, the seed and the environment settings
(`PYTHONHASHSEED` and `TZ=UTC`). If pytest reports no failing ID, the capsule uses the
target or `all`.

- Run `flake-hunter` directly and the file goes under `capsules/` in the project's folder
  in your user cache by default. Use `--capsule-dir PATH` to choose another directory.
- The [flakiness lane](lanes.md#flakiness) of `sdetkit attack` keeps the file with its
  [evidence](attack.md#evidence), under `lanes/flakiness/capsules/` in that cache folder
  by default. With `--evidence-dir PATH`, look under `PATH/flakiness/capsules/`.

The JSON record gives the absolute path in `replay_capsule`. Run the command in
`replay_cmd` from the project root to retry the recorded test with its seed. If saving
fails, `replay_capsule` is `null` and `replay_cmd` contains the error.

Replay runs the recorded test or target with the saved hash seed and clears
pytest's configured options with `-o addopts=`. It does not recreate the suite
order. If the test passes alone, repeat the original hunt from the same checkout
with the same arguments. If replay reports `REPRODUCED`, inspect its output
to confirm the failure. A timeout or a failure to launch pytest can produce the
same result.

`sdetkit experimental replay` also accepts the name of a capsule in the standalone cache
folder or the old `.sdetkit/capsules/` directory. For a lane or custom directory, use
the full path.

## Commands it routes to (experimental)

When the first argument is one of these words, flake-hunter runs another command instead of a
hunt. Each is experimental: its output and options may change, so do not read it as a verdict.
The same commands run under `sdetkit experimental <command>`, which prints the experimental
notice on stderr first; run through flake-hunter they print no notice.

| First argument | Runs |
| --- | --- |
| `quarantine` | the test quarantine: `add`, `list`, `audit`, `filter`, `shadow-run` and `graduate`. They read and write `.sdetkit/quarantine.json` in the project, or the file `--manifest` names. |
| `add`, `list`, `audit`, `filter`, `shadow-run`, `graduate` | the same quarantine verbs, without the word `quarantine`. `check` and `shadow_run` are routed there too, and the quarantine command rejects them. |
| `replay` | replays a capsule |
| `bisect` | bisect |
| `genome`, `flake-genome` | genome |
| `chaos` | chaos |
| `verify-mocks`, `verify_mocks`, `mocks` | verify-mocks |

An argument that is exactly `verify-mocks`, `verify_mocks`, `replay`, `bisect`, `genome` or
`quarantine` routes the same way wherever it stands on the command line, after `--` too: a hunt
with `-k bisect` passed to pytest runs bisect instead. Select such a test by its id or with
another `-k` expression.
