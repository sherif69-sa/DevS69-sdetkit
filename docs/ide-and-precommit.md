# IDE + pre-commit integration

## Run the gate as a pre-commit hook

This repository publishes a [pre-commit](https://pre-commit.com) hook, `sdetkit-gate`, that runs `sdetkit gate fast` before each push. Add it to your `.pre-commit-config.yaml`:

```yaml
repos:
  - repo: https://github.com/sherif69-sa/DevS69-sdetkit
    rev: v2.0.0
    hooks:
      - id: sdetkit-gate
```

Then install the pre-push hook:

```bash
pre-commit install --hook-type pre-push
```

What it does:

- It runs `gate fast` once on the whole repository, whatever files changed: the same steps, verdict and next command as on the command line.
- The push stops when the gate exits non-zero: a check failed (`NO_SHIP`), or a check could not run (`NOT_RUN` with `classification: environment`, for example when the project is not installed where the tests ran). The output names the failing step, the first failure and the command to run next.
- It runs at `pre-push` because the gate runs your tests. To run it on every commit instead, add `stages: [pre-commit]` under the hook; to run it on demand, use `pre-commit run sdetkit-gate --hook-stage manual --all-files`.
- Options go in `args`, for example `args: [--only, "ruff,mypy"]` for a quicker check, or `args: [--skip, pytest]`.

Which interpreter runs your checks: pre-commit installs SDETKit in an environment of its own, so the gate looks for yours. It uses the repository's `.venv` or `venv`, Poetry's or Pipenv's environment, and otherwise the first `python` on `PATH` outside pre-commit's environment, which is your activated virtualenv when you have one. When that interpreter does not have the project installed, or has no pytest, the gate reports `NOT_RUN` with the command that sets the environment up, not a test failure. When your environment has no ruff or mypy, add them to the hook with `additional_dependencies: [ruff, mypy]`. See [which Python runs your checks](cli.md#which-python-runs-your-checks).

CI's `Pre-commit hook (self)` job runs this hook with `pre-commit try-repo` on every change to this repository: on a project whose tests pass, one whose test fails, and one with no environment.

## Experimental: a repository audit hook and IDE diagnostics

The rest of this page uses `dev` and `repo`, which are experimental: they are not yet proven against planted defects, their output and options may change, and what they print is not a verdict. On `main` they print a line saying so on stderr, and they also run as `sdetkit experimental dev ...` and `sdetkit experimental repo ...`. They write files in your repository, as each section says. The `experimental` command is new in 2.1.0, which is not on PyPI yet; `python -m pip install "git+https://github.com/sherif69-sa/DevS69-sdetkit"` installs it from `main`.

### Write a local hook with `dev precommit install`

Plan first, then write:

- Dry run: `sdetkit dev precommit install . --dry-run --diff`
- Write `.pre-commit-config.yaml`: `sdetkit dev precommit install . --apply`

Without `--apply` nothing is written. The hook it adds runs, by default:

- `sdetkit repo audit --pack core --changed-only --fail-on error`

You can choose the profile, packs and mode:

- `sdetkit dev precommit install . --profile enterprise --pack core,security --mode full --apply`

Hook modes:

- `changed-only` (default): audits the changed files: unstaged, staged and untracked ones, and those changed since `HEAD~1` (`--since-ref`).
- `full`: audits the whole repository; slower.

In monorepos, keep pre-commit on `changed-only` and run a full audit on a schedule or in CI.

### IDE diagnostics output

`repo audit` can write IDE diagnostics as JSON:

- `sdetkit repo audit --ide generic --ide-output .sdetkit/diag.json`
- `sdetkit repo audit --ide vscode --ide-output .sdetkit/diag.json`

Output schema (one diagnostic from a repository without a `SECURITY.md`):

```json
{
  "schema_version": "sdetkit.ide.diagnostics.v1",
  "diagnostics": [
    {
      "code": "CORE_MISSING_SECURITY_MD",
      "col": 1,
      "fixable": true,
      "line": 1,
      "message": "missing required file: SECURITY.md",
      "path": "SECURITY.md",
      "severity": "error"
    }
  ]
}
```

By default, suppressed findings are left out. Use `--include-suppressed` to see everything in IDE tooling.

SARIF is also available:

- `sdetkit repo audit --format sarif --output .sdetkit/repo-audit.sarif --force`

`repo audit` exits `1` when a finding reaches its fail-on level (`--fail-on`, or the configured `fail_on`). It keeps a cache under `.sdetkit/cache/`, or the folder `--cache-dir` names. `--no-cache` turns off its cache of rule results, but it still writes its list of the repository's files there.

### VS Code task example

```json
{
  "label": "sdetkit: audit changed",
  "type": "shell",
  "command": "sdetkit repo audit --pack core --changed-only --ide vscode --ide-output .sdetkit/diag.json"
}
```

### Monorepo tips

- For project-level audits, pair `--all-projects` with `--ide-output` for one diagnostics file across the projects.
- Keep baseline and policy files per project where practical.
- Use `sdetkit dev audit` for day-to-day local checks and `sdetkit dev fix` to preview fixes; `sdetkit dev fix --apply` writes them.
