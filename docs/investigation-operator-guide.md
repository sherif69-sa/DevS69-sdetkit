# Investigation operator guide

Use the `investigate` commands when a CI log, a pull request check or a maintenance run needs a person's triage before anything is fixed. Start here from [Operator essentials](operator-essentials.md), and use the [Artifact reference and generated sample map](artifact-reference.md) when you need exact runtime or workflow-uploaded paths.

`investigate` only reports. It explains the failure, recommends the next proof command and records the safety posture. It does not create branches, push commits, open pull requests or apply fixes, and it writes files only where you name them (`--out`, and the folders of `investigate evidence --out-dir` and `investigate failure --failure-bundle-out-dir`).

Each subcommand takes `--format json` (the default) or `--format markdown`. `--out FILE` writes the report to a file in a folder that already exists, so create the folder first:

```bash
mkdir -p build/investigation
```

## Failure log triage

Start with the failure command when you have a saved log. `--log` is required:

```bash
python -m sdetkit investigate failure --log build/quality.log --format markdown
```

For machine-readable output:

```bash
python -m sdetkit investigate failure \
  --log build/quality.log \
  --format json \
  --out build/investigation/failure.json
```

Read these fields first:

- `classification`
- `summary`
- `why_it_matters`
- `next_actions`
- `proof_commands`
- `triage`: `actual_failure`, `likely_owner_files`, `noise_to_ignore` and `verification_commands`
- `memory_lookup_key`
- `diagnostic_only`
- `automation_allowed`
- `safe_to_auto_fix`
- `requires_human_review`

`investigate failure` always reports `diagnostic_only` as `true` and `automation_allowed` as `false`.

## Repository and surface narrowing

Use the repository summary when you do not yet know which area owns the failure:

```bash
python -m sdetkit investigate repo --root . --format json --out build/investigation/repo.json
```

It lists up to eight surfaces, named after the `.py` files under `src/` or `sdetkit/` and the test files (`.py` files under a `tests` folder or named `test_*.py`), each with the `investigate surface` command that probes it. Its `repo_shape` counts the `.py` files under `src/`, the `test*.py` files under `tests/` and the workflow files in `.github/workflows/`; when all three are zero, it counts the source and test files the surfaces are named after instead. It reads no other layout: in a project whose code is not under `src/` or `sdetkit/`, it counts no source files and names surfaces from the tests only.

Use the surface command after the repo summary points at a likely area, with the surface name it gave:

```bash
python -m sdetkit investigate surface \
  --root . \
  --surface <surface> \
  --format markdown \
  --out build/investigation/surface.md
```

The surface result lists the production and test files for that name, their public symbols and any sync/async parity risks, to narrow the next focused test. It is diagnostic only.

## This repository's maintenance autopilot

The `maintenance-autopilot` workflow of the SDETKit repository runs `tools/maintenance_autopilot.py` and uploads its investigation and safe-fix audit artifacts when they are produced. The full upload map lives in [Artifact reference and generated sample map](artifact-reference.md#maintenance-autopilot-upload-set). Start with:

- `build/maintenance/autopilot/autopilot-report.json`
- `build/maintenance/autopilot/autopilot-report.md`
- `build/maintenance/autopilot/adaptive-diagnosis.json`
- `build/maintenance/autopilot/adaptive-diagnosis.md`
- `build/maintenance/autopilot/safe-fix-plan.json`
- `build/maintenance/autopilot/adaptive-safe-remediation-result.json`
- `build/maintenance/autopilot/adaptive-safe-commit-result.json`
- `.sdetkit/maintenance/failure-memory.jsonl`
- `.sdetkit/maintenance/adaptive-safe-fix-memory.jsonl`

Treat safe-fix, candidate, probation, policy proposal, dry-run and guardrail outputs as audit evidence unless a separate reviewed policy path explicitly authorizes the next step.

## Safety interpretation

The investigation chain may recommend commands, list candidate classes or build a dry-run plan. Those outputs are not permission to change the repository.

Use this rule of thumb:

```text
diagnose and plan first; change files only after reviewed guardrails allow it
```

Before any fix is applied, confirm:

1. the payload still says `automation_allowed: false` unless a specific guarded lane is being reviewed;
2. `auto_fix_allowed_now`, where a payload carries it, is not treated as approval unless the policy and PR-only guardrails are also satisfied;
3. the proof command is run on the exact branch being reviewed;
4. generated artifacts are attached to the pull request or workflow run;
5. no direct push to `main` is part of the investigation path.

## Common operator flow

```bash
mkdir -p build/investigation
python -m sdetkit investigate failure --log build/quality.log --format markdown
python -m sdetkit investigate repo --root . --format json --out build/investigation/repo.json
python -m sdetkit investigate surface --root . --surface <surface> --format markdown
```

Then run the proof command the failure report gave (its `proof_commands`, or the `reproduce` line of its triage section). If the focused proof passes, update the pull request with the investigation summary and the proof command. If it fails, keep the failure log and rerun `investigate failure` on the new evidence.
