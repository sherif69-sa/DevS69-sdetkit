<div align="center">
  <img src="https://raw.githubusercontent.com/sherif69-sa/DevS69-sdetkit/v2.1.0/docs/assets/logo-mark.svg" alt="DevS69 mark" width="68" />
  <h1>DevS69 SDETKit</h1>
  <p><strong>SDETKit checks your project before you ship. One verdict shows the evidence, what to fix, and what went untested.</strong></p>

  <p>
    <a href="https://pypi.org/project/sdetkit/"><img src="https://img.shields.io/pypi/v/sdetkit?label=PyPI" alt="PyPI version" /></a>
    <a href="https://pypi.org/project/sdetkit/"><img src="https://img.shields.io/pypi/pyversions/sdetkit" alt="Supported Python versions" /></a>
    <a href="https://github.com/sherif69-sa/DevS69-sdetkit/actions/workflows/ci.yml"><img src="https://github.com/sherif69-sa/DevS69-sdetkit/actions/workflows/ci.yml/badge.svg?branch=main" alt="CI status" /></a>
    <a href="https://scorecard.dev/viewer/?uri=github.com/sherif69-sa/DevS69-sdetkit"><img src="https://api.scorecard.dev/projects/github.com/sherif69-sa/DevS69-sdetkit/badge" alt="OpenSSF Scorecard" /></a>
    <a href="https://www.bestpractices.dev/projects/17932"><img src="https://www.bestpractices.dev/projects/17932/badge" alt="OpenSSF Best Practices" /></a>
    <a href="https://github.com/sherif69-sa/DevS69-sdetkit/blob/main/LICENSE"><img src="https://img.shields.io/badge/license-Apache--2.0-blue" alt="License: Apache-2.0" /></a>
    <a href="https://sherif69-sa.github.io/DevS69-sdetkit/"><img src="https://img.shields.io/badge/docs-online-informational" alt="Documentation" /></a>
  </p>

  <p>
    <a href="https://github.com/sherif69-sa/DevS69-sdetkit#quick-start">Quick start</a> ·
    <a href="https://github.com/sherif69-sa/DevS69-sdetkit#how-it-works">How it works</a> ·
    <a href="https://github.com/sherif69-sa/DevS69-sdetkit#proven-on-real-projects">Real-project proof</a> ·
    <a href="https://sherif69-sa.github.io/DevS69-sdetkit/">Documentation</a> ·
    <a href="https://github.com/sherif69-sa/DevS69-sdetkit/blob/main/CONTRIBUTING.md">Contributing</a>
  </p>
</div>

## Quick start

### Try `attack` from source

Use Python 3.11 or newer. [PyPI 2.1.0](https://pypi.org/project/sdetkit/2.1.0/) includes [`sdetkit attack`](https://github.com/sherif69-sa/DevS69-sdetkit/blob/main/docs/attack.md). Follow the [installation guide](https://github.com/sherif69-sa/DevS69-sdetkit/blob/main/docs/install.md) to check your own project. The example below uses the fixtures in a checkout of `main`.

From the root of a fresh SDETKit checkout, run just the repository health check on the [bundled Python project](https://github.com/sherif69-sa/DevS69-sdetkit/tree/main/examples/adoption/real-repo/).

```bash
python3.11 -m venv .venv
source .venv/bin/activate
python -m pip install .
python -m sdetkit attack --root examples/adoption/real-repo --lane repo_health
```

## What a decision looks like

This example exits with code 2. The report opens with the verdict and a suggested next step.

```text
# SDETKit attack: NO_SHIP

- lane:repo_health: NO_SHIP
- next: Add minimal CI workflow
```

The missing CI workflow needs review. A separate problem blocks the release. The package declares version `0.1.0`, but its changelog lists only `Unreleased`.

```text
- **repo_health**: release_meta: release metadata missing or inconsistent (`python -m sdetkit doctor --checkup --ci --deps --clean-tree --release`)
  - evidence: missing changelog heading for 0.1.0
  - fix: Add a CHANGELOG.md heading for 0.1.0 (e.g., ## [0.1.0] or ## v0.1.0).
  - verify: `python -m sdetkit doctor --checkup --ci --deps --clean-tree --release`
```

To run every applicable check, use `python -m sdetkit attack` in the root of a project you trust. The report lists what ran, what went untested and why. The verdict is `SHIP`, `REVIEW`, `NOT_RUN` or `NO_SHIP`.

## Use the published release

Use a separate environment in your own project and install its test dependencies.

The 2.1.0 release-confidence CLI provides deterministic ship/no-ship decisions with machine-readable evidence.

**Primary outcome:** know if a change is ready to ship.

Canonical first path: `python -m sdetkit gate fast` -> `python -m sdetkit gate release` -> `python -m sdetkit doctor`.

```bash
python3.11 -m venv .venv
source .venv/bin/activate
python -m pip install sdetkit==2.1.0

python -m sdetkit gate fast --format json --stable-json --out build/gate-fast.json
python -m sdetkit gate release --format json --out build/release-preflight.json
python -m sdetkit doctor --format json --out build/doctor.json
```

In 2.1.0 the gates and `doctor` write `verdict.decision`. The `attack` report uses `decision`.

## How it works

These commands are available in 2.1.0.

| Step | Command | What it does |
| --- | --- | --- |
| Full project check | `python -m sdetkit attack` | Runs the applicable [lanes](https://github.com/sherif69-sa/DevS69-sdetkit/blob/main/docs/lanes.md), combines their findings and lists checks that could not run. |
| Fast gate | `python -m sdetkit gate fast` | Runs the checks your repository configures (ruff, mypy, pytest, and Go, JavaScript, Rust, Java, .NET or C++ test suites) in the project's own environment. |
| Release gate | `python -m sdetkit gate release` | Runs `doctor --release`, an offline security scan and the fast gate, and combines them into one release verdict. |
| Health check | `python -m sdetkit doctor` | Checks the repository and environment: lockfiles, CI, clean tree, tooling. |
| Fix loop | `python -m sdetkit diagnose run --prove` | Diagnoses the latest failing gate, proves the narrowest mechanical fix in a throwaway copy, and writes a decision card for a person to approve. Approval records the decision. You choose when to apply the patch. |
| Change verifier | `python -m sdetkit verify change --base origin/main --head <branch>` | Verifies a change from anyone, an AI agent included: runs the tests (pytest, vitest, jest, `node --test`, `go test`, Maven or Gradle) before and after it in a temporary clone, flags tests that were removed, emptied, skipped or configured away, shows which of its tests fail without it, which of its changed lines no test runs and (with `--mutate`) which no test checks, and writes a signable attestation; `--network deny` runs the tests without the network. |

Configuration is optional. `gate fast` follows the policy your repository already declares, and `[tool.sdetkit.gate]` in `pyproject.toml` overrides it; see the [CLI reference](https://github.com/sherif69-sa/DevS69-sdetkit/blob/main/docs/cli.md).

### Run it on every pull request

```yaml
      - uses: sherif69-sa/DevS69-sdetkit@v2.1.0
```

The action runs `gate fast` with your project's own environment, puts the verdict in the job summary and in one pull request comment, and fails the job on `NO_SHIP` or `NOT_RUN`. The gate action is available at the `v2.1.0` tag. See [the gate action](https://github.com/sherif69-sa/DevS69-sdetkit/blob/main/docs/gate-action.md) for the full workflow and its inputs.

### Verify an AI agent's pull request

```yaml
      - uses: sherif69-sa/DevS69-sdetkit/verify-change@v2.1.0
        with:
          fail-on: FAILED,NOT_RUN,REVIEW
          mutate: "true"
```

Green CI is easy to fake: delete the failing test, assert nothing, add a skip, or add tests that call the new code and check nothing. The verify-change action runs the pull request's tests before and after the change, reports `VERIFIED`, `REVIEW`, `FAILED` or `NOT_RUN` in one pull request comment, and says which of the new tests actually fail without the change. With `fail-on: FAILED,NOT_RUN,REVIEW` a pull request that weakens tests cannot merge until a person approves.

It also reads the change line by line, and marks on the pull request's "Files changed" what it finds:

| On the diff | Means |
| --- | --- |
| notice: *No test runs this code* | no test reaches these changed lines (coverage.py, `go test -coverprofile`, V8 for jest/vitest/`node --test`, JaCoCo for Maven/Gradle) |
| warning: *No test checks this line* | with `mutate: "true"`: the line was changed (`>=` to `>`, `and` to `or`, a returned value to `None`, ...) and every test still passed |

Each mutant re-runs only the tests that ran its line (pytest) or the test files that import its file (jest, vitest), so it costs those tests, not the suite. On apache/commons-cli (1,002 tests) it found `argCount > 1` could become `argCount > 2` with every test passing. `min-changed-coverage` and `min-mutation-score` turn either into a gate. See [verify a change](https://github.com/sherif69-sa/DevS69-sdetkit/blob/main/docs/verify-change.md).

Outside GitHub, the same check runs from [GitLab CI and Jenkins templates](https://github.com/sherif69-sa/DevS69-sdetkit/blob/main/docs/verify-change.md#in-gitlab-ci-and-jenkins) on each merge or pull request. To check one pull request from your own machine, without checking it out:

```bash
python -m sdetkit verify change --pr 123 --mutate
```

### Let a coding agent check its own work

```bash
claude mcp add sdetkit -- python -m sdetkit mcp
```

`sdetkit mcp` serves SDETKit over the Model Context Protocol, so Claude Code, Cursor or any MCP client can call `verify_change` on its uncommitted work before it commits, and `gate_fast` for the repository's own checks. See [coding agents (MCP)](https://github.com/sherif69-sa/DevS69-sdetkit/blob/main/docs/mcp.md).

### Fix a failing CI job

```bash
python -m sdetkit diagnose run --log build/ci-logs/lint/ci_log.txt --prove
python -m sdetkit diagnose decide --card build/sdetkit/remediation-loop/decision-card.json --approve --reviewer <you>
```

After a failing local `gate fast`, `python -m sdetkit diagnose run --prove` picks up the failed steps on its own. See the [remediation loop](https://github.com/sherif69-sa/DevS69-sdetkit/blob/main/docs/remediation-loop.md) and [first-failure triage](https://github.com/sherif69-sa/DevS69-sdetkit/blob/main/docs/first-failure-triage.md).

## Proven on real projects

The [field corpus](https://github.com/sherif69-sa/DevS69-sdetkit/blob/main/docs/field-corpus.md) compares results on pinned commits with a human review. It shows where the verdicts agree and where they differ.

The [planted-defect report](https://github.com/sherif69-sa/DevS69-sdetkit/blob/main/docs/planted-defect-proof.md) comes from the test cases. It lists the problems each language's checks catch and explains the misses.

## Safety boundaries

- **Run checks on trusted code.** `attack` and `gate fast` can execute the project's tests and tools. These can write files. The install lane can contact package registries even without `--online`.
- **Choose where reports go.** `attack` prints its report to standard output and keeps lane evidence, including pytest replay files, in your user cache. Use `--out` for a report file or `--evidence-dir` for a directory outside the project.
- **Review edits first.** The experimental `auto-fix --dry-run` previews a fix. `auto-fix --apply` and `security fix --apply` can change source files. `gate fast --fix` and `doctor --treat` can also edit files. See the [security policy](https://github.com/sherif69-sa/DevS69-sdetkit/blob/main/SECURITY.md).

## Release channel

The [published package](https://pypi.org/project/sdetkit/2.1.0/) `sdetkit==2.1.0` was released on January 1, 2027 from source commit `bd18153ec06cb766f8df522950719998317b15fb`. The [public release verification log](https://github.com/sherif69-sa/DevS69-sdetkit/blob/main/docs/release-verification.md) lists file hashes and clean installation results.

Use Python 3.11 or newer (`python3.12` also works). Run the gate commands inside the repository you want to check, after installing that project's own test and development dependencies. An empty repository reports `NOT_RUN`; the release gate can report `NO_SHIP` when release metadata is missing. These are readiness results, not installation failures.

The `v2.1.0` tag fixes both actions to the release. Using `@main` tracks development. See the [current product delta](https://github.com/sherif69-sa/DevS69-sdetkit/blob/main/docs/current-product-delta.md) and the 2.1.0 upgrade notes in [CHANGELOG.md](https://github.com/sherif69-sa/DevS69-sdetkit/blob/main/CHANGELOG.md).

## Documentation

| Start | Operate | Reference |
| --- | --- | --- |
| [Start in 5 minutes](https://github.com/sherif69-sa/DevS69-sdetkit/blob/main/docs/start-here-5-minutes.md) | [Operator essentials](https://github.com/sherif69-sa/DevS69-sdetkit/blob/main/docs/operator-essentials.md) | [CLI reference](https://github.com/sherif69-sa/DevS69-sdetkit/blob/main/docs/cli.md) |
| [First-failure triage](https://github.com/sherif69-sa/DevS69-sdetkit/blob/main/docs/first-failure-triage.md) | [Investigation guide](https://github.com/sherif69-sa/DevS69-sdetkit/blob/main/docs/investigation-operator-guide.md) | [Artifact reference](https://github.com/sherif69-sa/DevS69-sdetkit/blob/main/docs/artifact-reference.md) |
| [Recommended CI flow](https://github.com/sherif69-sa/DevS69-sdetkit/blob/main/docs/recommended-ci-flow.md) | [Adaptive diagnosis](https://github.com/sherif69-sa/DevS69-sdetkit/blob/main/docs/adaptive-diagnosis.md) | [Docs map](https://github.com/sherif69-sa/DevS69-sdetkit/blob/main/docs/docs-map.md) |

More lanes (repository audit, security scan, evidence packs, review, investigation) are in the [full documentation](https://sherif69-sa.github.io/DevS69-sdetkit/). `make help` lists the developer targets.

Historical and transition-era references (secondary) remain outside the first-time path: [external repository adoption](https://github.com/sherif69-sa/DevS69-sdetkit/blob/main/docs/adoption.md), [operations handbook](https://github.com/sherif69-sa/DevS69-sdetkit/blob/main/docs/operations-handbook.md), [remediation cookbook](https://github.com/sherif69-sa/DevS69-sdetkit/blob/main/docs/remediation-cookbook.md) and the [release process](https://github.com/sherif69-sa/DevS69-sdetkit/blob/main/docs/project/release-process.md).

## Community

- [Contributing guide](https://github.com/sherif69-sa/DevS69-sdetkit/blob/main/CONTRIBUTING.md): set up, validate and open a pull request.
- [Security policy](https://github.com/sherif69-sa/DevS69-sdetkit/blob/main/SECURITY.md): report a vulnerability privately.
- [Code of conduct](https://github.com/sherif69-sa/DevS69-sdetkit/blob/main/CODE_OF_CONDUCT.md): how we work together.
- [Support](https://github.com/sherif69-sa/DevS69-sdetkit/blob/main/SUPPORT.md): where to ask for help.
- [Changelog](https://github.com/sherif69-sa/DevS69-sdetkit/blob/main/CHANGELOG.md): what changed in each release.

## License

SDETKit is released under the [Apache License 2.0](https://github.com/sherif69-sa/DevS69-sdetkit/blob/main/LICENSE).
