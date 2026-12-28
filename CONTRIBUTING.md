# Contributing to DevS69 SDETKit

Thank you for your interest in improving SDETKit. Bug reports, documentation fixes, tests and code changes are all welcome. This guide covers how to set up a development environment, the checks a change has to pass, and how pull requests are reviewed.

By participating, you agree to follow the [Code of Conduct](CODE_OF_CONDUCT.md). To report a security vulnerability, follow the [Security Policy](SECURITY.md) instead of opening an issue.

## Contents

- [Ways to contribute](#ways-to-contribute)
- [Development setup](#development-setup)
- [Making a change](#making-a-change)
- [Validating your change](#validating-your-change)
- [Submitting a pull request](#submitting-a-pull-request)
- [Dependencies and lockfiles](#dependencies-and-lockfiles)
- [Repository automation secrets](#repository-automation-secrets)

## Ways to contribute

- **Report a bug.** Use the [bug report form](https://github.com/sherif69-sa/DevS69-sdetkit/issues/new/choose). Attach `build/gate-fast.json`, `build/release-preflight.json` and the output of `python -m sdetkit doctor` when you can; [SUPPORT.md](SUPPORT.md) lists what helps triage.
- **Propose a feature.** Use the feature request form and describe the problem before the solution.
- **Improve the docs.** Clarify wording, fix examples that drift from the CLI, or repair broken links in `docs/` and `README.md`.
- **Add tests** for existing behavior under `tests/`.
- **Fix an issue.** Issues labelled `good first issue` are scoped to one area with clear acceptance criteria; `help wanted` issues may need more context.

### Good first contributions

For a first pull request, prefer documentation, targeted tests, or lint and type fixes that do not change behavior. Changes to the CLI's command surface, the feature registry, or cross-cutting refactors need more context; please open an issue to discuss them first. [docs/starter-work-inventory.md](docs/starter-work-inventory.md) lists concrete starting points, and [docs/first-contribution-quickstart.md](docs/first-contribution-quickstart.md) is a condensed version of this guide.

## Development setup

SDETKit supports Python 3.11 and newer.

```bash
git clone https://github.com/<your-username>/DevS69-sdetkit.git
cd DevS69-sdetkit
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -U pip
python -m pip install -e .[dev,test,docs]
pre-commit install
```

Alternatively, `make install` creates `.venv` and installs the package with the pinned test and documentation requirements; `make help` lists the other developer targets. [docs/project-structure.md](docs/project-structure.md) explains where files belong.

## Making a change

1. Create a branch from `main`, named for the change: `fix/<topic>`, `feat/<topic>` or `docs/<topic>`.
2. Keep the change focused: one concern per pull request is far easier to review.
3. Add or update tests for any behavior change. The test suite fails if a test modifies a tracked file, so write test output to temporary directories.
4. Update the documentation when you change commands, options or output.
5. Add an entry under `## Unreleased` in [CHANGELOG.md](CHANGELOG.md) for user-visible changes.

### Changes to the command surface

If your change adds or renames a top-level command, changes its tier or stability, or changes command examples, update the feature registry in the same pull request:

```bash
# after editing src/sdetkit/data/feature_registry.json
python scripts/sync_feature_registry_docs.py
python scripts/sync_feature_registry_docs.py --check
python -m pytest -q tests/test_feature_registry.py -o addopts=
```

### Commit messages

Write commit messages that say what changed and why, in the imperative mood ("Fix lockfile detection for Pipenv", not "Fixed stuff"). Reference the issue a commit resolves.

## Validating your change

Run the same checks CI runs before you open a pull request:

```bash
python -m pre_commit run -a        # ruff, ruff format, mypy and file hygiene
bash quality.sh cov                # tests with the coverage gate
mkdocs build                       # documentation
```

For changes that affect packaging, also run:

```bash
python -m build
python -m twine check dist/*
```

For documentation-only changes, `python -m pre_commit run -a` and `mkdocs build` are enough.

SDETKit should pass its own release-confidence path. Run it on your branch and check the verdict:

```bash
python -m sdetkit gate fast
python -m sdetkit gate release
python -m sdetkit doctor
```

`quality.sh cov` uses `COV_MODE=standard` (coverage must be at least 85%). `COV_MODE=strict` (95%) is the merge and release bar, and `COV_MODE=legacy` (80%) remains available during migration. By default it measures the critical reliability modules only. CI runs `COV_SCOPE=full COV_FAIL_UNDER=95 bash quality.sh cov`, which measures the whole package: the critical modules must reach 95% and the whole package must not drop below the baseline in [`docs/contracts/quality-truth-baseline.v1.json`](docs/contracts/quality-truth-baseline.v1.json).

## Submitting a pull request

1. Push your branch and open a pull request against `main`.
2. Fill in the [pull request template](.github/PULL_REQUEST_TEMPLATE.md): what changed and why, the risk, how you tested it, and how to roll it back.
3. Make sure CI is green. The required checks are `ci`, `maintenance-autopilot`, `sdetkit attack` and `Record qualification verdict` ([`docs/contracts/required-checks.v1.json`](docs/contracts/required-checks.v1.json)).
4. A maintainer reviews every pull request. Expect questions or requests for changes; push follow-up commits to the same branch rather than opening a new pull request.

Before requesting review, check that:

- [ ] `python -m pre_commit run -a` passes.
- [ ] `bash quality.sh cov` passes, or the pull request explains why it was not run.
- [ ] `python -m build` and `python -m twine check dist/*` pass for packaging changes.
- [ ] `mkdocs build` passes for documentation changes.
- [ ] `CHANGELOG.md` is updated for user-visible changes.

## Dependencies and lockfiles

`uv.lock` pins the full dependency tree of `pyproject.toml`. After changing a dependency in `pyproject.toml` or a pin in `constraints-ci.txt`, refresh it and commit the result:

```bash
make lock
```

`make lock` holds every package pinned in `constraints-ci.txt` at its pin, and every package the lock contains that only `requirements*.txt` pins (PyYAML, pygments, idna, mutmut), so an update of either file moves the lock with it. It also sets the ruff and mypy hook revs in `.pre-commit-config.yaml` to their pins (`scripts/sync_pre_commit_revs.py`), and rewrites the hash-checked install sets in `locks/` from the lock (`scripts/export_locked_requirements.py`). CI fails when `uv.lock` no longer matches `pyproject.toml` or disagrees with `constraints-ci.txt` or `requirements*.txt`, or when `locks/` disagrees with `uv.lock`.

Every workflow, `Dockerfile.runtime` and `scripts/bootstrap.sh` install with `python -m pip install --require-hashes -r locks/<set>.txt`, then the project with `python -m pip install --no-deps --no-build-isolation -e .` (`Dockerfile.runtime` builds and installs a wheel the same way). A tool a workflow needs goes in a `pyproject.toml` dependency group (and a pin in `constraints-ci.txt`), then in a set in `scripts/export_locked_requirements.py`; never `pip install tool==version` in a workflow.

Dependabot's pip updates change `pyproject.toml` and `constraints-ci.txt` but not `uv.lock`, `locks/` or the hook revs. The `refresh-lock` job in `.github/workflows/dependency-auto-merge.yml` runs the same refresh on those pull requests and pushes the result. Dependabot stops rebasing a pull request once someone else has pushed to it; comment `@dependabot recreate` to start it over.

Branch protection requires a pull request to be up to date with `main` before it merges, and auto-merge does not update a pull request that is behind. So after every push to `main`, the `update-behind` job of the same workflow merges `main` into each open Dependabot pull request that has auto-merge on; its checks run again, and auto-merge finishes when they pass. A pull request whose merge conflicts gets a warning in the job log: comment `@dependabot recreate` on it.

## Repository automation secrets

Maintainers configure two optional tokens. A push or pull request made with a workflow's own `GITHUB_TOKEN` does not start CI, so these workflows use their own token when it is present.

| Secret | Where to store it | Permissions | Used by |
| --- | --- | --- | --- |
| `DEPENDENCY_LOCK_TOKEN` | Settings → Secrets and variables → **Dependabot**, and the same token under **Actions** | Contents, Pull requests and Workflows: read and write | `refresh-lock` in `dependency-auto-merge.yml`, which pushes refreshed lockfiles to Dependabot pull requests (Dependabot secret), and `update-behind`, which merges `main` into Dependabot pull requests that are behind it (Actions secret) |
| `PRE_COMMIT_AUTOUPDATE_TOKEN` | Settings → Secrets and variables → **Actions** | Contents and Pull requests: read and write | `pre-commit-autoupdate.yml`, which opens the weekly `pre-commit-hooks` update |

Use a fine-grained personal access token or a GitHub App installation token scoped to this repository. Workflows that Dependabot triggers can only read Dependabot secrets, and other workflows only Actions secrets, so `DEPENDENCY_LOCK_TOKEN` is stored in both. It needs Workflows write because merging `main` can bring in workflow changes; GitHub refuses those pushes otherwise. Without the Dependabot secret, the `refresh-lock` job comments with the command to run instead; without the Actions secret, `update-behind` says so in its log and Dependabot pull requests behind `main` wait for a manual update; without `PRE_COMMIT_AUTOUPDATE_TOKEN`, the autoupdate pull request still opens, with a warning that CI will not run. The ruff and mypy hook revs are not autoupdated: they follow their pins in `constraints-ci.txt`.

## License

By contributing, you agree that your contributions are licensed under the [Apache License 2.0](LICENSE), the license of this project.


### Dependency update triage

Small dependency updates are grouped separately from major updates. Major changes
remain individual review items; a green run is evidence, not a promise that every
future update is compatible.

Run `make lock` on the update branch to synchronize `uv.lock`, the Ruff/mypy hook
revisions and the hash-checked install sets in `locks/`. The refresh helper accepts only the
listed dependency files, including its own generated pin changes. It can run when
the repository owner updates an existing Dependabot branch, not just when the bot
is the actor. Resolution failures must be fixed before merging; do not reduce
coverage thresholds to hide dependency contract failures.

The current docs-tool hold preserves support for Python 3.11.0 through 3.11.4:
mkdocs-material 9.8.2 requires pymdown-extensions 13.1, whose minimum is 3.11.5.
Review these holds when deciding the project's supported Python range. This is
not a security-update exemption; assess relevant advisories separately.

Auto-merge remains limited to patch/minor metadata and is subject to all required
branch checks. The repository must allow auto-merge. A repair push still needs an
existing Dependabot `DEPENDENCY_LOCK_TOKEN` capable of triggering CI. Do not
broaden a token silently; review repository-scoped permissions
with the owner. Without it, run and push `make lock` manually. Grouping and tests
do not replace review for unsupported Python versions or major updates.
