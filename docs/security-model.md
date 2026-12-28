# Security model

SDETKit is built to be safe to run on a repository it does not trust, and to never act for you:

1. **Review first.** SDETKit merges nothing and dismisses nothing. The stable commands change your files only with an option that says so, and the other places they write into a project are [listed below](#what-writes-into-your-project). Every verdict records `automation_allowed`, `patch_application_allowed`, `merge_authorized` and `semantic_equivalence_proven` as `false`.
2. **Repository security gate** (`sdetkit security`): offline scanning for risky code and leaked secrets, with a regression baseline.
3. **Guarded local servers**: the experimental `sdetkit serve` and `sdetkit ops serve` answer only callers that hold their token.
4. **CI regression checks** on every pull request.

## Threat model assumptions

- The repository may contain untrusted code changes from contributors and automation.
- `gate fast` and `sdetkit attack` run the repository's own tests and tools, so run them on code you would run `pytest` on, and use an isolated environment for code you do not trust.
- CI and local execution stay offline-capable for the core checks.
- Preventing accidental secret leakage and high-risk patterns takes priority over broad heuristic noise.
- Security checks are deterministic, so baselines and diffs are reliable.

## What writes into your project

What the stable commands record about a project goes to one folder per project in your user cache: `$SDETKIT_CACHE_DIR` when it is set, otherwise `%LOCALAPPDATA%\sdetkit\Cache` on Windows, `~/Library/Caches/sdetkit` on macOS and `$XDG_CACHE_HOME/sdetkit` (by default `~/.cache/sdetkit`) elsewhere. That covers the latest gate run, doctor's history, the code-scanning SARIF of `gate release`, the evidence of `sdetkit attack` and the reports of `verify change`. The user cache is new in 2.1.0, which is not on PyPI yet: 2.0.0 writes these into the project, the latest gate run to `.sdetkit/runs/gate-latest.json`, doctor's workspace to `.sdetkit/workspace/`, the SARIF to `build/code-scanning.sarif` and the reports of `verify change` to `build/sdetkit/change-verification/`.

The stable commands write into the project only here:

- `gate fast --fix` and `gate fast --fix-only` run `ruff check --fix .` and `ruff format .` in the repository.
- `doctor --treat` and `doctor --treat-only` run `ruff check --fix .` and `ruff format .` in the folder doctor runs from. So does `doctor --apply-plan` with the plan id that `doctor --plan` prints; with `--pre-commit` the plan also runs `pre-commit run -a`, whose hooks may fix files.
- `security fix --apply` makes [three rewrites](security-gate.md#what-security-fix-rewrites) in the `.py` files under `--root`, and with `--run-ruff` also runs `ruff check --fix`. Without `--apply` it writes nothing.
- A file or folder you name with an option: `--out`, `--output`, `--out-dir` and `--summary-out` on any command, `--evidence-dir` of `sdetkit attack`, `gate release --code-scan-out`, `doctor --snapshot`, `--evidence-dir` (or `--bundle`), `--workspace-root` and `--report-artifact-dir`, `security scan --sbom-output`, and `investigate failure --failure-bundle-out-dir`.
- `gate baseline write` writes `.sdetkit/gate.fast.snapshot.json` (`gate.release.snapshot.json` with `--profile release`) and `doctor baseline write` writes `.sdetkit/doctor.snapshot.json`, in the folder they run from, or the file `--path` names. Their `check` subcommands create the snapshot's folder, empty, when it is missing.
- When the project declares dependencies, doctor's upgrade audit writes what PyPI answered to `.sdetkit/cache/upgrade-audit-cache.json` in the folder doctor runs from, unless you add `--upgrade-audit-offline`. `doctor --upgrade-audit` runs the audit, and so do `doctor --all`, `--release-full` and `--enterprise`, and `gate release --release-full`, which runs `doctor --release-full`.
- `flake-hunter` writes a replay capsule to `.sdetkit/capsules/` in the project when a test fails in one of its runs, and so does the `flakiness` lane of `sdetkit attack`, which runs it. When its first word is `quarantine` or a quarantine verb (such as `add` or `graduate`), or `chaos`, `replay`, `bisect`, `genome` or `verify-mocks`, `flake-hunter` runs that experimental command instead, without the experimental stamp: `flake-hunter add` and `flake-hunter graduate` write `.sdetkit/quarantine.json`, and `flake-hunter chaos` writes a replay capsule when a run fails. `flake-hunter` and `sdetkit attack` are new in 2.1.0, which is not on PyPI yet: `python -m pip install "git+https://github.com/sherif69-sa/DevS69-sdetkit"` installs them from `main`.

The tools the checks run write what they write when you run them yourself, such as `.pytest_cache` and `.ruff_cache`. The install lane of `sdetkit attack` runs `pip install` on the checkout, and pip builds the package in the checkout: a setuptools project gets its `build/` and `*.egg-info` folders there, as with any `pip install .`. `npm pack` runs the package's `prepack`, `prepare` and `postpack` scripts in the checkout, as it always does, and writes the package to a temporary folder. cargo packages and builds the crate in a temporary folder, and the lane puts back a `Cargo.lock` that cargo changed.

Experimental commands are not held to this rule. These change files in your project:

- `repo fix` rewrites trailing whitespace and line endings, unless you pass `--check` or `--dry-run`.
- `repo init` (also `init`) and `repo apply --preset` write the preset's files, and `--write-config` writes `.sdetkit/config.toml`, unless you pass `--dry-run`.
- `repo fix-audit --apply`, `dev fix --apply` and `dev precommit install --apply` write the files they planned; `dev precommit install` writes `.pre-commit-config.yaml`.
- `repo pr-fix --apply` creates a branch, checks it out, writes the fixes and commits them; with `--open-pr` it also pushes the branch and opens a pull request.
- `repo baseline create`, `repo baseline check --update` and `repo audit --update-baseline` write the audit baseline.
- `maintenance --fix` runs `ruff check --fix .`, `ruff format .` and, when pre-commit is installed, its trailing-whitespace and end-of-file hooks. When the security check fails it also runs `security fix --apply`; the environment variable `SDETKIT_MAINTENANCE_SECURITY_AUTOFIX`, set to anything but `0`, turns that step on without `--fix`.
- `ops run --profile ci --apply` runs `security fix --apply`.
- `patch SPEC` applies a patch spec, unless you pass `--check` or `--dry-run`.
- `auto-fix --apply`, and its old name `heal --apply`, apply the fix they found.
- `quarantine add` and `quarantine graduate` write `.sdetkit/quarantine.json`.
- `verify mutation --path` writes each mutant into the project's file while the tests run on it, and puts the file back after.
- `polyglot` deletes the JUnit and JaCoCo reports an earlier run left in a Java project before it runs the tests there.
- `cassette-get --record PATH` writes the cassette.

Many experimental commands also write their reports and their history under `build/`, `.sdetkit/` or `artifacts/` in the folder they run from, when you do not name another place. For example: `repo audit` (`.sdetkit/cache/`), `maintenance` (`.sdetkit/out/`), `ops` (`.sdetkit/` and `artifacts/`), `diagnose run` and `diagnose decide` (`build/sdetkit/remediation-loop/` and `.sdetkit/memory/`), `adoption-surface` and `workflow-governance-report` (`build/sdetkit/`), `index build` (`build/sdetkit-index/`), `adaptive` (`.sdetkit/adaptive.db`), `evidence pack` (`.sdetkit/out/evidence.zip`), `policy snapshot` (`.sdetkit/policies/`) and `report` (`.sdetkit/audit-history/`). `chaos` writes a replay capsule to `.sdetkit/capsules/` when a run fails.

Among the tools of the [MCP server](mcp.md), three are made to change your files, and only when asked: `auto_fix` and `heal_workspace` with `apply` set, and `manage_test_quarantine` with the `add` or `graduate` action. A tool that runs a command also writes what that command writes: `hunt_flakes` writes flake-hunter's replay capsule when a test fails, and `run_mutation` with a `path` writes its mutants into that file while the tests run, as `verify mutation --path` does. `heal_workspace`, `manage_test_quarantine` and `hunt_flakes` are new in 2.1.0.

## What the experimental commands promise

- `diagnose run --prove` tries a candidate fix only in a throwaway copy of the repository and proves it in a second copy. It does not change your source files: it writes its report under `build/sdetkit/remediation-loop/` and a record under `.sdetkit/memory/`, in the folder it runs from. `diagnose decide --approve` records the decision in the same places and applies nothing.
- `sdetkit serve` and `sdetkit ops serve` need a bearer token on every request except the health check. They listen on `127.0.0.1` and refuse requests addressed to other host names. Listening on another interface needs `--allow-remote`. See the [tool server](tool-server.md#safety-model).
- `ops` workflows block command steps that ask for a shell unless the workflow's policy sets `allow_shell`, and keep file writes inside the artifacts directory unless it sets `allow_artifact_escape`.

## Security gate policy behavior

`python -m sdetkit security` enforces red-flag policy for:

- dangerous execution APIs
- insecure deserialization and YAML loading
- weak hashes
- obvious path traversal / unsafe writes
- secret leakage patterns
- network calls without timeouts
- debug prints in `src/` (except for an explicit allowlist of operational CLI modules)

Allowlists:

- inline: `# sdetkit: allow-security <RULE_ID>`
- repo file: `tools/security_allowlist.json`
- module-level debug print exceptions: `PRINT_ALLOWED_MODULE_SUFFIXES` in `src/sdetkit/gates/security_gate.py`

Baseline regression gate:

- baseline file: `--baseline <path>` (default: tools/security.baseline.json in the working directory); `python -m sdetkit security baseline --output <path>` writes one
- checks fail only on new findings when baseline exists
- checks fail on all violations when baseline is missing

## Verification

```bash
python -m sdetkit security check --baseline tools/security.baseline.json --format text
python -m sdetkit doctor --ascii
```
