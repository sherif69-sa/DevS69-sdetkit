# Recommended CI flow for team adoption

One CI path for a repository that adopts SDETKit, in three stages:

1. **Pull requests:** one check gives the verdict. With the 2.0.0 release that is `gate fast`; with 2.1.0, which is new on `main`, it is `sdetkit attack`.
2. **Pull requests from coding agents:** `verify change` runs the change and checks that the tests were not weakened.
3. **Before a release:** `gate release`.

First-time local users should start with [Blank repo to value in 60 seconds](blank-repo-to-value-60-seconds.md). Reading the JSON reports is covered in the [CI artifact walkthrough](ci-artifact-walkthrough.md).

## Pull requests with the 2.0.0 release: `gate fast`

The [GitHub Action](gate-action.md) runs `gate fast` on the pull request, puts the verdict in the job summary and in one pull request comment, and fails the job on `NO_SHIP` or `NOT_RUN`:

```yaml
name: SDETKit gate

on: pull_request

permissions:
  contents: read
  pull-requests: write # for the pull request comment

jobs:
  gate:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with:
          python-version: "3.12"
      - run: python -m pip install -e ".[test]" # however your project installs its tests' dependencies
      - uses: sherif69-sa/DevS69-sdetkit@v2.0.0
```

On another CI system, install the release and run the same command:

```bash
python -m pip install sdetkit==2.0.0
python -m sdetkit gate fast --format json --stable-json --out build/gate-fast.json
```

`gate fast` exits `0` when every step passed and `2` when a step failed or could not run. Two `NOT_RUN` results exit `0` in 2.0.0: a repository with nothing to check (no tests, and no ruff or mypy configuration), and a non-Python suite whose tool is not installed, which exits `2` from 2.1.0 on. So a job that must prove something reads `verdict.decision` in the report, as the action does. [GitLab CI](integrations/gitlab-reference-pack.md) and [Jenkins](integrations/jenkins-reference-pack.md) have ready-made jobs.

## Pull requests with 2.1.0: `sdetkit attack`

`sdetkit attack` is new in 2.1.0, which is not on PyPI yet: install it from `main`. It runs every lane that applies to the project (the project's own checks through `gate fast`, test strength, test integrity, flakiness, code security, dependencies, the install and the repository's health) and gives one verdict. It exits `0` on `SHIP`, `1` on `REVIEW`, and `2` on `NO_SHIP` or `NOT_RUN`.

```yaml
name: SDETKit attack

on:
  pull_request:
  push:
    branches: [main]

permissions:
  contents: read

jobs:
  attack:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
        with:
          fetch-depth: 0 # test strength needs the base branch; code security reads the history
      - uses: actions/setup-python@v5
        with:
          python-version: "3.12"
      - run: python -m pip install -e ".[test]" # however your project installs its tests' dependencies
      - run: python -m pip install "git+https://github.com/sherif69-sa/DevS69-sdetkit"
      - name: Run sdetkit attack
        run: |
          set +e
          python -m sdetkit attack --format md --out build/attack.md
          rc=$?
          cat build/attack.md >> "$GITHUB_STEP_SUMMARY"
          # REVIEW (exit 1) passes with its findings in the summary; NO_SHIP and NOT_RUN fail.
          # A crash also exits 1, so the report's first line must name the verdict too.
          test "$rc" -le 1 && grep -Eq '^# SDETKit attack: (SHIP|REVIEW)$' build/attack.md
```

`--format json --out build/attack.json` writes the same report as JSON (`sdetkit.verdict.v1`) for another tool. With `--out`, nothing is printed.

Two lanes run the test suite many times: `test_strength` runs it once more for each mutant of the changed lines, and `flakiness` runs it in different orders, five times for pytest and seven for Go, Maven, Vitest, Jest and `node --test`. On a slow suite, leave them out of the required check with `--skip-lane test_strength --skip-lane flakiness` and run them in a separate job with `--lane test_strength --lane flakiness`, as this repository's own `sdetkit attack` check does. The report lists each skipped lane.

`test_strength` reads the change as the commits since the pull request left the default branch, so it needs the history that `fetch-depth: 0` checks out: a shallow checkout has no base branch to compare with.

## Pull requests from coding agents: `verify change`

`verify change` builds the change in a temporary clone, runs the tests on the base and on the change, and reports `VERIFIED`, `REVIEW`, `FAILED` or `NOT_RUN`. It has its own GitHub Action; see [verify a change in GitHub Actions](verify-change.md#in-github-actions) and [pull requests opened by AI agents](verify-change.md#for-pull-requests-opened-by-ai-agents).

## Before a release: `gate release`

```bash
python -m sdetkit gate release --format json --out build/release-preflight.json
```

`gate release` runs `doctor --release`, a code-scanning `security scan` and `gate fast`, and exits `2` when any of them fails. Its `failed_steps` and `recommendations` say which and what to run. With 2.1.0, `python -m sdetkit attack --profile release` reads `SHIP` only when every lane a release needs ran.

## Artifacts to keep

- `build/gate-fast.json` (or the `report` output of the action)
- `build/attack.md` or `build/attack.json`
- `build/release-preflight.json`

Every gate report carries the shared verdict under `verdict` (`sdetkit.verdict.v1`); the report of `sdetkit attack` is that verdict.

## When checks fail

- `gate fast` failed: open `build/gate-fast.json` and run its `next_action.next_command`.
- `sdetkit attack` failed: read the "Problems" and "Not tested" sections of the summary.
- `gate release` failed: open `build/release-preflight.json` and start from the first entry in `failed_steps`.

[First-failure triage](first-failure-triage.md) gives the order to work in.

## Containers

`Dockerfile.runtime` builds an image that holds SDETKit and its own runtime dependencies, with `sdetkit` as its entry point. It holds none of your project's tools (pytest, ruff, mypy, Node.js and the like), so run `gate fast` and `sdetkit attack` in the job's own environment, where the project is installed. See the [container runtime](container-runtime.md).
