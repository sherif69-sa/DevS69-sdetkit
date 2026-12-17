# Single-Operator Workflow (SDETKit)

The maintained operator workflow is the gate-first path in `docs/operator-essentials.md`.

This root pointer is kept for existing external links. `tests/test_docs_commands_exist.py` checks that the sdetkit commands, options and scripts it names exist.

## Startup (first time in a checkout)

```bash
bash scripts/bootstrap.sh && . .venv/bin/activate
```

## Tier 1 — Daily / PR lane (default)

```bash
python -m sdetkit gate fast
python -m sdetkit gate release
python -m sdetkit doctor
```

## Tier 2 — Weekly health lane (scheduled)

```bash
PYTHONPATH=src pytest -q
bash quality.sh cov
ruff check .
mutmut results
```

## Tier 3 — Release-day / advanced lane (opt-in)

```bash
python -m sdetkit review . --no-workspace --format operator-json
```

## Default ignore list (to reduce context switching)

Do not explore archive/history-heavy docs unless the task explicitly needs them.

## Quick run checklist

1. Run the Tier 1 gate path.
2. Inspect artifacts before raw logs.
3. Escalate only when the diagnostic lane needs more evidence.

## Before every PR

The checks `AGENTS.md` asks for before a change is called done:

```bash
ruff check .
ruff format --check .
mypy src
python scripts/check_quality_truth_baseline.py
python -m pytest -q
```

Commit, then run `python scripts/check_generated_artifacts_freshness.py` on the clean tree. `AGENTS.md` holds the rest: the full suite on Linux, and the known traps.

## Security and the front door

```bash
bash security.sh
python -m sdetkit attack --skip-lane test_strength --skip-lane flakiness --format md
```

`security.sh` checks the repository layout and runs `sdetkit security check`. The `attack` line runs the lanes of the required `sdetkit attack` check on pull requests; the two lanes it skips run the whole test suite many times, and CI runs them in a second job.

## Failure triage from a saved log

```bash
python -m sdetkit investigate failure --log ci-fail.log --format json
```
