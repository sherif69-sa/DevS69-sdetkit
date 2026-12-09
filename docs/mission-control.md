# Mission Control

Mission Control is the canonical release-confidence evidence bundle for SDETKit.

Use it when you want one deterministic operator-facing starting point before running the deeper gates, diagnostics, review, and readiness commands.

```bash
python -m sdetkit mission-control run --out-dir build/mission-control
```

The command writes:

```text
build/mission-control/mission-control.json
build/mission-control/mission-control.md
```

The JSON bundle contains the schema version, repository identity, decision, risk band, workflow steps, findings, artifact index, and recommended next actions.

```bash
python -m sdetkit mission-control summarize --bundle build/mission-control/mission-control.json
```

The first Mission Control release is intentionally lightweight. It creates a stable evidence contract and points operators to the existing public release-confidence surfaces:

```text
gate fast
gate release
doctor
review
readiness
```

The release-room step is listed as a planned future public surface so the bundle can represent the full operator path before that command is promoted.

## Executable mode

Without `--execute`, Mission Control only plans the steps and reports the decision `NOT_RUN`: a plan proves nothing about the change, so it is never reported as shippable.

Use `--execute` when you want Mission Control to run the lightweight public gates and capture their stdout/stderr as bundle artifacts.

```bash
python -m sdetkit mission-control run --execute --out-dir build/mission-control
```

By default executable mode runs:

```text
gate fast
doctor
readiness
```

Use `--include-release` when the stricter release gate should also be executed and archived:

```bash
python -m sdetkit mission-control run --execute --include-release --out-dir build/mission-control
```

When an executed step fails, the bundle records the failing return code, keeps the step output files, sets `ok` to false, and returns `NO_SHIP`.

`gate fast` and `gate release` run with `--format json`, and Mission Control reads the verdict they report, not only their exit code: a gate can exit `0` with `NOT_RUN` when there is nothing to check or a suite was skipped because its tool is not installed. A gate whose verdict is `NOT_RUN`, a gate that printed no verdict, and a step that timed out or could not start are recorded with the status `not_run`; the run then reports `NOT_RUN`, sets `ok` to false and exits `2`, and its first next action re-runs that step. A failed step still makes the run `NO_SHIP`. A gate verdict of `REVIEW` is recorded as `review` and makes an executed run `SHIP_WITH_FINDINGS`. The bundle counts these in `not_run_step_count` and `review_step_count`.

## Run ledger

Each run appends a compact JSONL record to the local Mission Control ledger, `runs/mission-control-runs.jsonl` in the project's folder in your user cache (see [Where SDETKit keeps its files](doctor.md#where-sdetkit-keeps-its-files)). A run without `--out-dir` writes its bundle to `mission-control/` in the same folder, and prints where it wrote. Nothing is written into the repository unless an option names a path there.

The ledger keeps the run id, timestamp, repository, branch, commit, mode, decision, risk band, step counts, and artifact directory. Use it to track release-confidence history without needing a remote service.

Use `--ledger-path` when you want the ledger somewhere else:

```bash
python -m sdetkit mission-control run --ledger-path build/mission-control-runs.jsonl
```

Use `--no-ledger` for one-off smoke runs that should not append history:

```bash
python -m sdetkit mission-control run --execute --no-ledger
```

## History summary

Use `history` to summarize a Mission Control JSONL run ledger without starting a server or database.

```bash
python -m sdetkit mission-control history
```

The text summary reports run counts, decision counts, the latest decision and risk band, failed-run rate, and the most common failed step when matching bundle artifacts are still available.

Use JSON output for automation:

```bash
python -m sdetkit mission-control history --format json
```

## Report brief

Use `report` to turn a Mission Control bundle into a Markdown release brief.

```bash
python -m sdetkit mission-control report   --bundle build/mission-control/mission-control.json   --out build/mission-control/report.md
```

Add `--history` to include ledger trend context in the same brief:

```bash
python -m sdetkit mission-control report   --bundle build/mission-control/mission-control.json   --history build/mission-control-runs.jsonl   --out build/mission-control/report.md
```

The report includes the executive decision, risk band, execution counts, step outcomes, findings, history summary, next actions, and artifact paths.

## Doctor Cortex

Mission Control can collect the public Doctor Cortex summaries during a run:

```bash
python -m sdetkit mission-control run --doctor-cortex --out-dir build/mission-control
```

The bundle records a `doctor_cortex` summary with diagnosis status, diagnosis count, prescription status, and prescription count. It also writes public-safe Doctor Cortex JSON artifacts in the Mission Control output directory.

Mission Control stores only summary fields in the main bundle. Raw doctor evidence and raw fix text remain outside the Mission Control bundle.

## Evidence Graph

Mission Control can consume a read-only cross-system evidence graph during a run:

```bash
python -m sdetkit mission-control run \
  --evidence-graph build/sdetkit/evidence-graph/evidence-graph.json \
  --out-dir build/mission-control
```

The bundle records an `evidence_graph` summary with node count, review-first count, critical count, risk surfaces, source count, and `automation_allowed_now`.

If the graph contains active findings, Mission Control keeps the run advisory and reports `SHIP_WITH_FINDINGS` for an executed run (`NOT_RUN` for a plan-only run). It does not auto-fix, auto-commit, auto-push, auto-merge, or weaken checks.

The artifact index links the graph JSON, graph Markdown report, and graph manifest when those files are present beside the input graph.
