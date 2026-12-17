# Workflow local equivalents

This file maps workflow governance findings to local operator commands.
It is intentionally review-first and does not authorize workflow mutation or permission reduction.

Baseline governance check for every workflow:

```bash
python -m sdetkit workflow-governance-report --root . --format text
```

## `.github/workflows/adoption-real-repo-canonical.yml`

Local equivalent command:

```bash
python -m sdetkit workflow-governance-report --root . --format text
```

Workflow command hints extracted from the YAML for operator review:

```bash
python -m pip install --require-hashes -r locks/pytest.txt
python -m pip install --no-deps --no-build-isolation -e .
python scripts/regenerate_real_repo_adoption_goldens.py --check
|
python -m sdetkit gate fast --format json --stable-json --out build/gate-fast.json
python -m sdetkit gate release --format json --out build/release-preflight.json
python -m sdetkit doctor --format json --out build/doctor.json
python ../../../scripts/real_repo_adoption_projection.py \
```

## `.github/workflows/dependency-audit.yml`

Local equivalent command:

```bash
python -m sdetkit workflow-governance-report --root . --format text
```

Workflow command hints extracted from the YAML for operator review:

```bash
|
python -m pip install --require-hashes -r locks/pip-audit.txt
python -m pip install --require-hashes -r locks/runtime.txt
python -m pip install --no-deps --no-build-isolation -e .
python .github/scripts/check_pip_audit_baseline.py
```

## `.github/workflows/dependency-auto-merge.yml`

Local equivalent command:

```bash
python -m sdetkit workflow-governance-report --root . --format text
```

Its `refresh-lock` job refreshes `uv.lock` and the ruff and mypy pre-commit hook revs on Dependabot pull requests. Locally:

```bash
make lock
```

Its `update-behind` job runs after each push to `main` and merges `main` into every open Dependabot pull request that has auto-merge on and is behind it. Locally, for one pull request:

```bash
gh api --method PUT repos/sherif69-sa/DevS69-sdetkit/pulls/<number>/update-branch
```

## `.github/workflows/dependency-review.yml`

Local equivalent command:

```bash
python -m sdetkit workflow-governance-report --root . --format text
```

## `.github/workflows/docs-link-check.yml`

Local equivalent command:

```bash
python -m sdetkit workflow-governance-report --root . --format text
```

## `.github/workflows/enforce-branch-protection.yml`

Local equivalent command:

```bash
python -m sdetkit workflow-governance-report --root . --format text
```

Workflow command hints extracted from the YAML for operator review:

```bash
python -m pip install --require-hashes -r locks/runtime.txt
python -m pip install --no-deps --no-build-isolation -e .
|
python tools/enforce_branch_protection.py \
```

## `.github/workflows/field-corpus.yml`

Local equivalent command (Linux or WSL, with git, network access, and Node 22, Go 1.25 and
Rust 1.100.1 for the entries that need them):

```bash
python -m pip install --require-hashes -r locks/runtime.txt
python -m pip install --no-deps --no-build-isolation -e .
python scripts/field_corpus.py --only click
```

Each matrix job runs one entry of `tests/field_corpus/corpus.toml` and fails when its reduced
record differs from `tests/field_corpus/expected/<name>.json`. The job uploads
`field-corpus-<name>` (the record, the raw reports, the installed versions, the logs and the
diff). Python entries install with `tests/field_corpus/constraints/<name>.txt` as
`PIP_CONSTRAINT`. After an intended change, `--update` rewrites the expected files;
`--from-raw --out-dir <artifact>` makes them from a workflow run's artifact. See
`docs/field-corpus.md`.

## `.github/workflows/first-proof.yml`

Local equivalent command:

```bash
python -m sdetkit workflow-governance-report --root . --format text
```

Workflow command hints extracted from the YAML for operator review:

```bash
|
python -m pip install --require-hashes -r locks/test-requirements.txt
python -m pip install --no-deps --no-build-isolation -e .
make first-proof-verify
python - <<'PY'
```

## `.github/workflows/front-door.yml`

Local equivalent command:

```bash
python -m sdetkit attack --format md
```

The workflow runs `sdetkit attack --format json`, writes the Markdown report to the run summary,
keeps `build/attack/attack.json` as an artifact, and fails on NO_SHIP or NOT_RUN (exit code 2).
REVIEW passes: its findings are in the summary. Its job, `sdetkit attack`, is a required check on
`main` (`enforce-branch-protection.yml`, `docs/contracts/required-checks.v1.json`). It runs on
every event of the workflow, with no condition: a skipped job reads as passed. The required job
skips `test_strength` and `flakiness`; `sdetkit attack: slow lanes` runs them (about 46 minutes,
a 90-minute limit, not required) and writes the changed lines no test checks and the tests that
pass or fail by run order to its summary.

The slow lanes run where they can change what they report:

- on a pull request that changes a file they load or install: `SLOW_LANE_PATHS` in the workflow,
  the import closure of the two lanes and of the commands they run (`verify change --mutate`,
  `flake-hunter`), with `pyproject.toml`, `locks/test-requirements.txt` and the workflow itself.
  `tests/test_front_door_workflow.py` recomputes it from the code and fails when it differs;
- on a pull request with the `slow-lanes` label (adding the label starts a run);
- nightly on `main` (01:47 UTC), where there is no change for `test_strength` to mutate, so only
  `flakiness` runs, and by hand (`workflow_dispatch`).

A first job, `sdetkit attack: should the slow lanes run`, decides with `git diff` on the merge
commit the pull request checks out, and writes why to its summary. On any other pull request the
slow lanes are skipped; a change it cannot read runs them. Local equivalent of the slow lanes:

```bash
python -m sdetkit attack --lane test_strength --lane flakiness --format md
```

## `.github/workflows/fuzz.yml`

Local equivalent command (Linux x86_64, Python 3.12 or newer; Atheris has no other wheels):

```bash
python -m pip install --require-hashes -r locks/fuzz.txt
python -m pip install --no-deps --no-build-isolation -e .
mkdir -p build/fuzz/corpus && cp -r fuzz/corpus/lockfiles/. build/fuzz/corpus/
python fuzz/fuzz_lockfiles.py -max_total_time=60 -timeout=10 build/fuzz/corpus
```

Each harness's `check` is its contract, and `tests/test_fuzz_contracts.py` runs it on every
file in `fuzz/corpus/<target>/` on any platform, without Atheris. When the fuzzer finds a
crash or a slow input, the job uploads it (`fuzz-<target>-artifacts`): fix the parser and add
the input to the corpus.

## `.github/workflows/legacy-required-status-bridge.yml`

Local equivalent command:

```bash
python -m sdetkit workflow-governance-report --root . --format text
```

## `.github/workflows/maintenance-autopilot.yml`

Local equivalent command:

```bash
python -m sdetkit workflow-governance-report --root . --format text
```

Workflow command hints extracted from the YAML for operator review:

```bash
|
python -m pip install --require-hashes -r locks/dev-test.txt
python -m pip install --no-deps --no-build-isolation -e .
python - <<'PY'
```

## `.github/workflows/osv-scanner.yml`

Local equivalent command:

```bash
python -m sdetkit workflow-governance-report --root . --format text
```

Workflow command hints extracted from the YAML for operator review:

```bash
./
```

## `.github/workflows/pages.yml`

Local equivalent command:

```bash
python -m sdetkit workflow-governance-report --root . --format text
```

Workflow command hints extracted from the YAML for operator review:

```bash
|
python -m pip install --require-hashes -r locks/docs-requirements.txt
python -m pip install --no-deps --no-build-isolation -e .
python scripts/check_public_surface_alignment.py
NO_MKDOCS_2_WARNING=1 python -m mkdocs build --strict
```

## `.github/workflows/pre-commit-autoupdate.yml`

Local equivalent command:

```bash
python -m sdetkit workflow-governance-report --root . --format text
```

Workflow command hints extracted from the YAML for operator review:

```bash
|
python -m pip install --require-hashes -r locks/pre-commit.txt
pre-commit autoupdate --repo https://github.com/pre-commit/pre-commit-hooks
```

## `.github/workflows/quality.yml`

Local equivalent command:

```bash
python -m sdetkit workflow-governance-report --root . --format text
```

Workflow command hints extracted from the YAML for operator review:

```bash
|
python -m pip install --require-hashes -r locks/dev-test-docs.txt
python -m pip install --no-deps --no-build-isolation -e .
python -m sdetkit.doctor --ascii
python -m pre_commit run -a
bash quality.sh registry
bash quality.sh cov
```

## `.github/workflows/release.yml`

Local equivalent command:

```bash
python -m sdetkit workflow-governance-report --root . --format text
```

Workflow command hints extracted from the YAML for operator review:

```bash
|
python scripts/release_preflight.py --tag "${{ steps.resolved.outputs.tag }}" --format json --out build/release-preflight.json
python scripts/check_release_tag_version.py "${{ steps.resolved.outputs.tag }}"
python -m pip install --require-hashes -r locks/release.txt
python -m pip install --no-deps --no-build-isolation -e .
bash quality.sh cov
python -m build
python -m twine check dist/*
python -m check_wheel_contents --ignore W009 dist/*.whl
```

## `.github/workflows/repo-audit.yml`

Local equivalent command:

```bash
python -m sdetkit workflow-governance-report --root . --format text
```

## `.github/workflows/sbom.yml`

Local equivalent command:

```bash
python -m sdetkit workflow-governance-report --root . --format text
```

Workflow command hints extracted from the YAML for operator review:

```bash
|
python -m pip install --require-hashes -r locks/test-docs-requirements.txt
python -m pip install --no-deps --no-build-isolation -e .
python -m pip install --require-hashes -r locks/cyclonedx-bom.txt
```

## `.github/workflows/scorecard.yml`

Local equivalent command:

```bash
python -m sdetkit workflow-governance-report --root . --format text
```

OpenSSF Scorecard runs on GitHub only: it reads the repository through the GitHub API. Its results are on the Security tab under Code scanning (tool `Scorecard`), one alert per failed check, and in the `scorecard-sarif` artifact of each run. Publishing the results for the README badge needs the `analysis` job to use only the actions Scorecard allows and no `run` steps.

## `.github/workflows/security.yml`

Local equivalent command:

```bash
python -m sdetkit workflow-governance-report --root . --format text
```

CodeQL runs twice: the `codeql` job analyses the Python code in `src` and `tools` (`.github/codeql-config.yml`), and the `codeql-actions` job analyses the workflows and composite actions (`.github/codeql-actions-config.yml`). Both use the `security-and-quality` queries; their alerts are on the Security tab under Code scanning.

## `.github/workflows/versioning.yml`

Local equivalent command:

```bash
python -m sdetkit workflow-governance-report --root . --format text
```

Workflow command hints extracted from the YAML for operator review:

```bash
|
```

## Hash-checked installs

Every workflow installs its dependencies from a set in `locks/` with `--require-hashes`, and
the project itself with `--no-deps --no-build-isolation`, so pip checks the hash of every file
it downloads and the project build fetches nothing. Each set is a `uv export` of `uv.lock`
(`scripts/export_locked_requirements.py`); `make lock` refreshes `uv.lock` and the sets, and
CI fails when they disagree. The versions are still the pins in `requirements*.txt` and
`constraints-ci.txt`, which Dependabot moves.

## Workflow contracts

```bash
python scripts/check_workflow_contracts.py \
  --root . \
  --topology-contract docs/contracts/workflow-topology.v1.json \
  --required-checks-contract docs/contracts/required-checks.v1.json \
  --out-json build/workflow-contracts/report.json \
  --out-md build/workflow-contracts/report.md
```

For an authenticated live required-context comparison:

```bash
gh api repos/sherif69-sa/DevS69-sdetkit/branches/main/protection/required_status_checks/contexts \
  > /tmp/devs69-required-contexts.json

python scripts/check_workflow_contracts.py \
  --root . \
  --live-required-contexts-json /tmp/devs69-required-contexts.json
```

The checker is reporting-only. It does not change branch protection, workflows, permissions, or merge state.

## `.github/workflows/release-candidate.yml`

Local equivalent command:

```bash
make release-preflight && python -m build
```
