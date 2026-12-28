# Exit codes

The exit codes of every stable command, as the code on `main` returns them. The stable commands
are the ones `python -m sdetkit --help` lists: `attack`, `gate`, `doctor`, `security`, `verify`
(its `change` subcommand), `mcp`, `investigate`, `flake-hunter` and `experimental`. Every other
command is experimental (its exit codes may change with it) or an old name that goes in the
next release (see the last table).

!!! note "New in 2.1.0"
    `attack`, `flake-hunter` and `experimental` are on `main` and not in a release yet: PyPI
    serves 2.0.0, which does not have them. To try them, install from the repository:
    `pip install "git+https://github.com/sherif69-sa/DevS69-sdetkit"`.

An exit code says less than the verdict. Four commands can exit 0 when nothing was proven:
`gate fast` when it found nothing to check, `gate release` when its `gate fast` step found
nothing to check, `doctor` when no tool checked the project, and `flake-hunter` when the first run
timed out or the time budget cut short a series of passes. In a script, read the JSON report's
`decision` or [flake-hunter's `verdict`](flake-hunter.md#verdicts-and-exit-codes) as well.
See [Verdict, lane and finding records](verdict-contract.md).

| Command | 0 | 1 | 2 |
| --- | --- | --- | --- |
| `attack` | `SHIP` | `REVIEW` | `NO_SHIP` or `NOT_RUN`; an unknown lane id; a `--root` that is not a folder |
| `gate fast` | no step failed and every detected suite could run. The verdict can still read `NOT_RUN`: with no tests and no ruff or mypy configuration, nothing was checked | | a step failed (`NO_SHIP`); a step or suite could not run here (`NOT_RUN`); an unknown step id in `--only` or `--skip`; a configuration error; a `--python` that does not run; no step left to run |
| `gate release` | no step failed. The verdict can still read `NOT_RUN`: when its `gate fast` step found nothing to check | | a step failed, including a `gate fast` whose suites could not run (the release verdict then reads `NOT_RUN`); no release check enabled |
| `gate trend` | the comparison was written | a `--baseline` or `--current` file it cannot read (it stops with a Python error) | |
| `gate baseline write`, `gate baseline check` (not listed in `gate --help`) | the snapshot was written; the snapshot matches | | `check`: the snapshot is missing or differs. Either: the gate run under it exited non-zero (its code is returned) |
| `doctor` | no check, and no finding of the project's tools, at or above `--fail-on`, and every tool the project uses could run. The verdict can still read `NOT_RUN`: when no tool checked the project, such as one with no tests and no ruff or mypy configuration | | a check or a finding at or above `--fail-on`, or a tool the project uses that could not run; a `--diff-snapshot` that differs; an `--out`, `--evidence-dir` or `--workspace-root` path rejected, or a report it could not write |
| `security scan` | no finding reached `--fail-on` | a finding reached `--fail-on` | the scan failed (an `--online` lookup that could not reach OSV, or a file it could not read or write) |
| `security check` | no new finding (against the baseline) reached `--fail-on` | a new finding did | as `scan` |
| `security enforce` | within every budget | a budget was exceeded | as `scan` |
| `security report`, `security fix` | done | | as `scan` |
| `security baseline` | the baseline was written | | as `scan`; no `--output` |
| `verify change` | `VERIFIED` | `REVIEW` | `FAILED` or `NOT_RUN`; an error, such as "verify change error: there is no uncommitted change to verify" |
| `mcp` | its input closed | | |
| `investigate failure`, `investigate repo`, `investigate surface`, `investigate evidence` | the report was written, whatever it found | an `--out` it could not write, under the installed `sdetkit` script (it stops with a Python error) | a file it could not read, such as a `--log` that does not exist; an `--out` it could not write, under `python -m sdetkit` |
| `flake-hunter` | `deterministic` or `not_run` (no run finished, or the time budget ended after only passes) | `flaky` or `broken`, or a missing folder for `--out` (a Python error after the runs) | |
| `experimental` | `--help` | | no command name; the name of a stable or deprecated command; a name that is not a command |

`experimental <command>` otherwise exits with the command's own code, after the experimental
notice on stderr. Every command also exits 2 on a usage error: an option or argument argparse
rejects, with its usage on stderr.

`doctor --enterprise-next-pass-only` prints only the next pass to run and exits 0, whatever the
checks found; with `--enterprise-next-pass-exit-code` it exits 2 when it recommends a follow-up
pass.

## The levels `--fail-on` reads

- `doctor --fail-on`: `low`, `medium` or `high`. Without it, the policy's `thresholds.fail_on`,
  else `high`. A check at or above the level fails doctor.
- `security --fail-on`: `none`, `low`, `medium`, `high`, `critical`, `warn` or `error`; the default
  is `medium`. The scan's findings are `info`, `warn` or `error`: `low` trips on any finding,
  `medium` and `warn` on a warning or an error, `high`, `critical` and `error` on an error, and
  `none` on nothing.

## The command line itself

| Case | Exit code |
| --- | --- |
| `python -m sdetkit --help`, `python -m sdetkit --version` | 0 |
| no command (`sdetkit: error: the following arguments are required: command`) | 2 |
| a command that does not exist (`invalid choice`) | 2 |
| `verify` with no subcommand (`verify error: expected a subcommand (...)`) | 2 |
| `verify` with an experimental subcommand, such as `verify patch` | that command's own code, after the experimental notice on stderr |
| an experimental command under its own name, such as `sdetkit provenance` | that command's own code, after the experimental notice on stderr |
| a deprecated name: `triage-ci`, `heal`, `verify flake` and the other old `verify` names | the code of the command it runs, after a `deprecated:` line on stderr. `triage-ci` still runs its old code, not `investigate failure`: a `--log` that does not exist stops it with a Python error (1), where `investigate failure` exits 2 |

`investigate advise` is not in `investigate --help`. It runs the experimental advisor, which
exits 0 when its verdict is `SHIP` or `REVIEW` and 1 otherwise, without the experimental notice.

flake-hunter runs another command when its first argument names one (`quarantine`, `replay`,
`bisect`, `genome`, `chaos`, `verify-mocks`); then the exit code is that command's. See
[flake-hunter](flake-hunter.md#commands-it-routes-to-experimental).
