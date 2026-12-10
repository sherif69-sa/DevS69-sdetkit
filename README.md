<div align="center">
  <img src="docs/assets/logo-mark.svg" alt="DevS69 mark" width="68" />
  <h1>DevS69 SDETKit</h1>
  <p><strong>From noisy CI evidence to deterministic ship / no-ship decisions.</strong></p>

  <p>
    <a href="https://pypi.org/project/sdetkit/"><img src="https://img.shields.io/pypi/v/sdetkit?label=PyPI" alt="PyPI version" /></a>
    <a href="https://pypi.org/project/sdetkit/"><img src="https://img.shields.io/pypi/pyversions/sdetkit" alt="Supported Python versions" /></a>
    <a href="https://github.com/sherif69-sa/DevS69-sdetkit/actions/workflows/ci.yml"><img src="https://github.com/sherif69-sa/DevS69-sdetkit/actions/workflows/ci.yml/badge.svg?branch=main" alt="CI status" /></a>
    <a href="https://github.com/ossf/scorecard/blob/main/docs/checks.md"><img src="https://api.scorecard.dev/projects/github.com/sherif69-sa/DevS69-sdetkit/badge" alt="OpenSSF Scorecard" /></a>
    <a href="https://www.bestpractices.dev/projects/17932"><img src="https://www.bestpractices.dev/projects/17932/badge" alt="OpenSSF Best Practices" /></a>
    <a href="LICENSE"><img src="https://img.shields.io/badge/license-Apache--2.0-blue" alt="License: Apache-2.0" /></a>
    <a href="https://sherif69-sa.github.io/DevS69-sdetkit/"><img src="https://img.shields.io/badge/docs-online-informational" alt="Documentation" /></a>
  </p>

  <p>
    <a href="#quick-start">Quick start</a> ·
    <a href="#how-it-works">How it works</a> ·
    <a href="#proven-on-real-projects">Real-project proof</a> ·
    <a href="https://sherif69-sa.github.io/DevS69-sdetkit/">Documentation</a> ·
    <a href="CONTRIBUTING.md">Contributing</a>
  </p>
</div>

DevS69 SDETKit is a release-confidence CLI for deterministic ship/no-ship decisions with machine-readable evidence. It runs your repository's own checks, reduces any failure to the first one that matters, and tells you the exact command to run next.

**Primary outcome:** know if a change is ready to ship.
**Runtime requirement:** Python 3.11+.

Canonical first path: `python -m sdetkit gate fast` -> `python -m sdetkit gate release` -> `python -m sdetkit doctor`.

## Quick start

```bash
python3.11 -m venv .venv
source .venv/bin/activate
python -m pip install -U pip
python -m pip install sdetkit==2.0.0

python -m sdetkit gate fast --format json --stable-json --out build/gate-fast.json
python -m sdetkit gate release --format json --out build/release-preflight.json
python -m sdetkit doctor --format json --out build/doctor.json
```

Each command writes one JSON artifact that people, bots and CI read the same way:

```text
build/
├── gate-fast.json          # lint, format, types and tests: the fast verdict
├── release-preflight.json  # release readiness: doctor, security scan, gate fast
└── doctor.json             # repository and environment health
```

## What a decision looks like

Every run ends in one verdict (`SHIP`, `REVIEW`, `NOT_RUN` or `NO_SHIP`), its first failure and the command to run next:

```text
SDETKit gate fast: NO_SHIP
A check failed.
python: ... (.venv)
[OK] doctor (...) rc=0
[OK] ruff (...) rc=0
[FAIL] pytest (...) rc=1
first failure (test): FAILED tests/test_release_contract.py::test_wheel_smoke
next: python -m pytest -q tests/test_release_contract.py -o addopts=
```

| Signal | Decision |
| --- | --- |
| Every check ran against the repository and passed | ✅ SHIP |
| A check failed: `failed_steps` names it and `next_action` holds its first failure | ❌ NO_SHIP |
| A check could not run against the repository (for example, the project is not installed) | ⏸ NOT_RUN, with the setup command |
| Nothing blocks, but a person should look first | 👀 REVIEW |

## How it works

| Step | Command | What it does |
| --- | --- | --- |
| Fast gate | `python -m sdetkit gate fast` | Runs the checks your repository configures (ruff, mypy, pytest, and Go, JavaScript, Rust, Java, .NET or C++ test suites) in the project's own environment. |
| Release gate | `python -m sdetkit gate release` | Runs `doctor --release`, an offline security scan and the fast gate, and combines them into one release verdict. |
| Health check | `python -m sdetkit doctor` | Checks the repository and environment: lockfiles, CI, clean tree, tooling. |
| Fix loop | `python -m sdetkit diagnose run --prove` | Diagnoses the latest failing gate, proves the narrowest mechanical fix in a throwaway copy, and writes a decision card for a person to approve. Nothing is applied for you. |
| Change verifier | `python -m sdetkit verify change --base origin/main --head <branch>` | Verifies a change from anyone, an AI agent included: runs the tests (pytest, vitest, jest, `node --test`, `go test`, Maven or Gradle) before and after it in a temporary clone, flags tests that were removed, emptied, skipped or configured away, shows which of its tests fail without it, which of its changed lines no test runs and (with `--mutate`) which no test checks, and writes a signable attestation; `--network deny` runs the tests without the network. |

Configuration is optional. `gate fast` follows the policy your repository already declares, and `[tool.sdetkit.gate]` in `pyproject.toml` overrides it; see the [CLI reference](docs/cli.md).

### Run it on every pull request

```yaml
      - uses: sherif69-sa/DevS69-sdetkit@v2.0.0
```

The action runs `gate fast` with your project's own environment, puts the verdict in the job summary and in one pull request comment, and fails the job on `NO_SHIP` or `NOT_RUN`. The gate action is available at the immutable `v2.0.0` tag. See [the gate action](docs/gate-action.md) for the full workflow and its inputs.

### Verify an AI agent's pull request

```yaml
      - uses: sherif69-sa/DevS69-sdetkit/verify-change@main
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

Each mutant re-runs only the tests that ran its line (pytest) or the test files that import its file (jest, vitest), so it costs those tests, not the suite. On apache/commons-cli (1,002 tests) it found `argCount > 1` could become `argCount > 2` with every test passing. `min-changed-coverage` and `min-mutation-score` turn either into a gate. See [verify a change](docs/verify-change.md).

Outside GitHub, the same check runs from [GitLab CI and Jenkins templates](docs/verify-change.md#in-gitlab-ci-and-jenkins) on each merge or pull request. To check one pull request from your own machine, without checking it out:

```bash
python -m sdetkit verify change --pr 123 --mutate
```

### Let a coding agent check its own work

```bash
claude mcp add sdetkit -- python -m sdetkit mcp
```

`sdetkit mcp` serves SDETKit over the Model Context Protocol, so Claude Code, Cursor or any MCP client can call `verify_change` on its uncommitted work before it commits, and `gate_fast` for the repository's own checks. See [coding agents (MCP)](docs/mcp.md).

### Fix a failing CI job

```bash
python -m sdetkit diagnose run --log build/ci-logs/lint/ci_log.txt --prove
python -m sdetkit diagnose decide --card build/sdetkit/remediation-loop/decision-card.json --approve --reviewer <you>
```

After a failing local `gate fast`, `python -m sdetkit diagnose run --prove` picks up the failed steps on its own. See the [remediation loop](docs/remediation-loop.md) and [first-failure triage](docs/first-failure-triage.md).

## Proven on real projects

`gate fast` has been run on seven well-known open-source projects at pinned commits. Each ran once on a fresh clone and once after the setup command SDETKit suggests. Every fresh clone reads NOT_RUN with the setup command it needs. After setup, pallets/itsdangerous, markupsafe and click, pytest-dev/pluggy and python-poetry/poetry-core read SHIP; python-attrs/attrs and psf/requests read NO_SHIP, each for a real failing test. The page records every result as it came out and explains each one: [external repository proof](docs/external-repo-proof.md).

What `sdetkit attack` catches is proven per language: one problem at a time is planted in a small clean project, and a named rule must catch it, on every pull request. Python is caught 18 of 18; JavaScript, Go, Rust and Java each list what is caught and what is still missed, with the reason: [planted-defect proof](docs/planted-defect-proof.md).

<!-- product-proof-start -->
SDETKit is also backed by committed live-adoption proof.

- **Evidence:** `docs/artifacts/live-adoption/product-proof-post-1072/`
- **Decision:** `SHIP with known STRICT_FINDINGS`
- **Blocking failures:** `0`
- **Known strict finding:** `legacy-noargs` compatibility behavior only
- **Proof page:** [`docs/live-adoption-product-proof.md`](docs/live-adoption-product-proof.md)
<!-- product-proof-end -->

The [public launch proof](docs/public-launch-proof.md) reduces a saved pytest failure to its first failing node, affected file and focused proof command. For this repository, `make first-proof` emits `FIRST_PROOF_DECISION=SHIP|NO-SHIP` and writes its bundle under `build/first-proof/`.

## Safety boundaries

- **Review-first by default.** SDETKit diagnoses and recommends; it does not apply patches, merge, or dismiss findings. Every authority flag in its output (`automation_allowed`, `patch_application_allowed`, `merge_authorized`, and the others) is `false`.
- **Proof in isolation.** `diagnose run --prove` tests candidate fixes in a throwaway copy, never in your working tree.
- **Your code runs.** `gate fast` runs your repository's own tests and tools, so run it on code you would run `pytest` on. See the [security policy](SECURITY.md).

## Release channel

The install command above uses the published package, `sdetkit==2.0.0`, released on November 16, 2026 from source commit `5b2b409910406cb7e637b7116436552824107e38`. Its distributions and clean installation are recorded in the [public release verification log](docs/release-verification.md).

Use Python 3.11 or newer (`python3.12` also works). Run the gate commands inside the repository you want to check, after installing that project's own test and development dependencies. An empty repository reports `NOT_RUN`; the release gate can report `NO_SHIP` when release metadata is missing. These are readiness results, not installation failures.

`main` contains changes made after 2.0.0. Examples using `@main`, including the evolving verify-change action, follow that development branch rather than the released package. See the [current product delta](docs/current-product-delta.md) and the 2.0.0 upgrade notes in [CHANGELOG.md](CHANGELOG.md).

## Documentation

| Start | Operate | Reference |
| --- | --- | --- |
| [Start in 5 minutes](docs/start-here-5-minutes.md) | [Operator essentials](docs/operator-essentials.md) | [CLI reference](docs/cli.md) |
| [First-failure triage](docs/first-failure-triage.md) | [Investigation guide](docs/investigation-operator-guide.md) | [Artifact reference](docs/artifact-reference.md) |
| [Recommended CI flow](docs/recommended-ci-flow.md) | [Adaptive diagnosis](docs/adaptive-diagnosis.md) | [Docs map](docs/docs-map.md) |

More lanes (repository audit, security scan, evidence packs, review, investigation) are in the [full documentation](https://sherif69-sa.github.io/DevS69-sdetkit/). `make help` lists the developer targets.

Historical and transition-era references (secondary) remain outside the first-time path: [external repository adoption](docs/adoption.md), [operations handbook](docs/operations-handbook.md), [remediation cookbook](docs/remediation-cookbook.md) and the [release process](docs/project/release-process.md).

## Community

- [Contributing guide](CONTRIBUTING.md): set up, validate and open a pull request.
- [Security policy](SECURITY.md): report a vulnerability privately.
- [Code of conduct](CODE_OF_CONDUCT.md): how we work together.
- [Support](SUPPORT.md): where to ask for help.
- [Changelog](CHANGELOG.md): what changed in each release.

## License

SDETKit is released under the [Apache License 2.0](LICENSE).
