# First-failure triage

Use this page when a run does not end in `SHIP`: `sdetkit attack`, `gate fast`, `gate release` or `doctor`. `sdetkit attack` is new in 2.1.0, which is not on PyPI yet; install it from `main` with `python -m pip install "git+https://github.com/sherif69-sa/DevS69-sdetkit"`.

Goal: fix the first real failure first, and do not guess.

## Start from the report's next command

Every report names the first failure and the command to run next. Run that command before anything else.

- **`sdetkit attack`** (new in 2.1.0, [install from `main`](install.md#install-from-main-for-what-is-new-in-210)): the report opens with the verdict, its reasons and a `next:` line. Under "Problems" it lists each problem by severity with where it is and its evidence, and with a fix and the command that verifies it where it has them; under "Not tested", each lane that could not run, with the command that sets it up. In the JSON these are `next_action`, `lanes[].findings` and `not_tested`.
- **`python -m sdetkit gate fast`**: the text output names the first failure on its `first failure` line and the command to run on its `next:` line. In the JSON, `next_action` holds `first_failure`, `affected_file` and `next_command`, and `failed_steps` lists every step that failed.
- **`python -m sdetkit gate release`**: `failed_steps` lists the release steps that failed (`doctor_release`, `code_scanning` or `gate_fast`), `next_action` names the first failure, and `recommendations` gives one command per failed step.
- **`python -m sdetkit doctor`**: `next_action` names the first failure. `quality.failed_check_ids` lists the doctor checks that failed, and `tool_runs` gives the status of each tool doctor ran (ruff, mypy, pytest and the secrets scan), so a failing test shows there, not in `quality.failed_check_ids`. Doctor runs these tools, and reports `tool_runs`, from 2.1.0 on: 2.0.0's doctor checks the setup only.

## 60-second decision path

1. Run `gate fast` (or `sdetkit attack`) and read its `next_action`.
2. Fix the first failed quality step (`ruff`, `mypy` or the tests) and run the same command again.
3. If the first failing line is still unclear, or you only have a CI log, run `python -m sdetkit investigate failure` on the log.
4. Run `gate release` once `gate fast` passes.
5. Run `python -m sdetkit doctor --format json --out build/doctor.json` when a release prerequisite is unclear.

## Saved CI log triage

When a CI job already failed, save the failed step's log to a file and give it to `investigate failure`. `--log` is required:

```bash
python -m sdetkit investigate failure --log failed-ci.log --format markdown
```

`--format` takes `json` (the default) or `markdown`. `--out FILE` writes the report to a file in a folder that already exists.

The report finds the first real failure under the wrapper noise, such as a nonzero exit after a failed pytest, mypy, MkDocs, coverage or pre-commit run. The markdown has a summary, why it matters, the next actions, the commands that prove the fix, and a triage section: the actual failure, the likely owner files, the noise to ignore and the commands that reproduce it. In the JSON, `failure_vector` holds `first_failing_line`, `affected_files` and `local_repro_command`, and `triage` holds `actual_failure`, `likely_owner_files` and `verification_commands`.

The report is advisory only. It does not edit files, lower gates, commit, push or merge anything.

## Fix-first matrix

| What failed? | Check first | Fix before moving on | Run next |
| --- | --- | --- | --- |
| `python -m sdetkit attack` (new in 2.1.0) | The `next:` line, then "Problems" and "Not tested" | The first problem, or the setup of a lane that did not run | Rerun `python -m sdetkit attack` |
| `python -m sdetkit gate fast` | `next_action` and `failed_steps`, in the terminal or in the JSON you wrote with `--out` | The first failed step (usually `ruff`, `mypy` or `pytest`) | Rerun `python -m sdetkit gate fast` |
| `python -m sdetkit investigate failure --log failed-ci.log --format markdown` | The triage section: actual failure, likely owner files, reproduce | Reproduce the first failure locally with the command it gives | Rerun `python -m sdetkit gate fast` |
| `python -m sdetkit gate release` | `next_action`, `failed_steps` and `recommendations` | Clear the failed steps in order; if `gate_fast` failed, fix that first | Run `python -m sdetkit doctor --format json --out build/doctor.json`, then rerun `gate release` |
| `python -m sdetkit doctor --format json --out build/doctor.json` | `next_action`, `quality.failed_check_ids` and `tool_runs` in `build/doctor.json` | The first failed check or tool | Rerun `python -m sdetkit doctor --format json --out build/doctor.json` |

## Minimal triage order

1. `python -m sdetkit gate fast --format json --stable-json --out build/gate-fast.json`
2. Fix the first failed quality step and rerun `python -m sdetkit gate fast`
3. `python -m sdetkit gate release --format json --out build/release-preflight.json`
4. `python -m sdetkit doctor --format json --out build/doctor.json`

`--out` creates the `build/` folder when it is missing. `doctor` does that from 2.1.0 on: with 2.0.0, run `mkdir -p build` before `doctor --out`. For longer playbooks, continue with:

- [Adoption troubleshooting](adoption-troubleshooting.md)
- [Remediation cookbook](remediation-cookbook.md)

## Checking a different repository

For Python check failures, `gate fast --root /path/to/project` keeps that root
and the check's interpreter in its `next_command`. You can copy the
command from the report without first changing your current directory or
activating a different environment. Paths with spaces are shell-quoted. Parametrized pytest cases keep their full
case ID, including spaces and brackets, so the follow-up selects the same case.

Run a disposable example on a POSIX shell with SDETKit and pytest installed:

```bash
python examples/gate/replay_external_failure.py
```

It creates a failing test in a temporary repository, runs the
gate from outside it, and runs the reported follow-up from another directory.
Success means the follow-up reproduces that same assertion failure, not a
missing-file or missing-interpreter error. The example removes its files on exit.
