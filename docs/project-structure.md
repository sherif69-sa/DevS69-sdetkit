# Project structure

This page is the quickest way to understand **where things are**, **where new files should go**, and **which paths matter most first**.

## High-level layout

```text
.
|-- .github/          GitHub workflows, Dependabot settings, issue templates
|-- docs/             the documentation site (MkDocs); project docs in docs/project/
|-- examples/         adopter samples, reference CI templates (examples/ci/), the adoption fixture
|-- locks/            hash-checked install sets, exported from uv.lock
|-- scripts/          maintainer scripts: bootstrap.sh, the check_*.py contract checks, releases
|-- src/sdetkit/      the package: CLI and library code
|-- tests/            the test suite, with its fixtures, goldens and fuzz corpus
|-- tools/            the security gate's allowlist, the ops workflow templates, workflow scripts
|-- verify-change/    the published verify-change GitHub Action
|-- action.yml        the published root GitHub Action
|-- ci.sh, quality.sh, security.sh               the runners CI and contributors use
|-- pyproject.toml, uv.lock, constraints-ci.txt  packaging, the lock and its pins
|-- mkdocs.yml        the docs site configuration
`-- README.md, CONTRIBUTING.md, CHANGELOG.md and the other root documents below
```

## What to read first (by role)

| If you are... | Start here | Then read |
| --- | --- | --- |
| New contributor | `README.md` | `CONTRIBUTING.md`, `docs/project-structure.md` |
| CLI user | `docs/cli.md` | `docs/doctor.md`, `docs/repo-audit.md` |
| Maintainer | `quality.sh` | `scripts/bootstrap.sh`, `pyproject.toml`, `Makefile` |
| Release owner | `docs/project/release-process.md` | `docs/releasing.md`, `CHANGELOG.md` |
| Docs editor | `docs/index.md` | `mkdocs.yml`, `docs/contributing.md` |

## Root directory guide

The root holds 40 entries, each one there because a tool, GitHub or a published link reads it there. `scripts/check_repo_layout.py` keeps the list (`ROOT_ALLOWLIST`, one reason per entry) and fails when git tracks a root entry that is not on it, or when a listed entry is gone. `ci.sh`, `quality.sh` and `security.sh` run the script first, and `sdetkit doctor --repo` runs it (this repository's `gate fast` runs `doctor --repo`). To add a root entry, add it to `ROOT_ALLOWLIST` with its reason, and to the tables below, in the same change; anything else goes in a folder.

### Folders

| Folder | What it holds |
| --- | --- |
| `.github/` | Workflows, Dependabot settings and issue templates: GitHub reads them only here. |
| `docs/` | The documentation site source that `mkdocs.yml` builds. |
| `examples/` | Adopter samples, the reference CI templates (`examples/ci/`) and the real-repo adoption fixture. |
| `locks/` | Hash-checked install sets that every workflow, `scripts/bootstrap.sh` and `Dockerfile.runtime` install from. |
| `scripts/` | Maintainer scripts that CI, `make` and the root runners call. |
| `src/` | The `sdetkit` package (setuptools `package-dir`). |
| `tests/` | The test suite (pytest `testpaths`), with its fixtures (`tests/fixtures/`), goldens (`tests/golden/`) and fuzz harnesses (`tests/fuzz/`). |
| `tools/` | sdetkit reads its security allowlist (`tools/security_allowlist.json`, the `--allowlist` default) and the `sdetkit ops` workflow templates (`tools/workflows/templates/`) from here; the branch-protection and maintenance-autopilot workflows run its scripts. |
| `verify-change/` | The published verify-change action (`uses: sherif69-sa/DevS69-sdetkit/verify-change@v2.1.0`). |

### Documents

| File | Why it is at the root |
| --- | --- |
| `README.md` | The GitHub and PyPI front page. |
| `CHANGELOG.md` | PyPI's Changelog link points here; `sdetkit readiness` reads it at the root. |
| `CONTRIBUTING.md` | GitHub links it on new issues and pull requests; readiness checks it. |
| `CODE_OF_CONDUCT.md` | GitHub community file; doctor and readiness look for it at the root. |
| `SECURITY.md` | GitHub's security policy; readiness and doctor look for it at the root. |
| `SUPPORT.md` | GitHub community file linked from new issues; readiness checks it. |
| `LICENSE` | The license; `pyproject.toml` ships it as `license-files`. |
| `AGENTS.md` | Coding agents read their rules from the root. |
| `PRODUCT_PLAN.md` | The plan and work queue that `AGENTS.md` sends every session to. |
| `ROADMAP.md` | Keeps existing roadmap links working and points readers to the queue in `PRODUCT_PLAN.md`. |
| `RELEASE.md` | A pointer to the [release process](project/release-process.md); readiness reads its release checklist at the root. |
| `QUALITY_PLAYBOOK.md` | A pointer to the [quality playbook](project/quality-playbook.md); readiness reads its quality gate policy at the root. |
| `WORKFLOW.md` | A pointer to the operator workflow, kept for old links. |

### Configuration, runners and published entry points

| File | Why it is at the root |
| --- | --- |
| `pyproject.toml` | Packaging and tool configuration. |
| `uv.lock` | uv reads the lock at the root; `locks/` is exported from it. |
| `constraints-ci.txt` | Exact pins that `make lock` holds `uv.lock` to; Dependabot updates them. |
| `requirements-test.txt`, `requirements-docs.txt` | Test and docs pins that pip-audit scans; dependency groups in `pyproject.toml` mirror them. |
| `mkdocs.yml` | MkDocs reads its configuration from the root (`pages.yml` builds the site). |
| `Makefile` | `make lock`, `make gate-fast` and the other developer entry points. |
| `ci.sh` | Runner `ci.yml` calls; `doctor --repo` requires it, and the Tekton reference template runs it. |
| `quality.sh` | Runner `ci.yml` and the release workflows call; `doctor --repo` requires it. |
| `security.sh` | Security runner; `doctor --repo` requires it, and the Tekton reference template runs it. |
| `action.yml` | The published GitHub Action (`uses: sherif69-sa/DevS69-sdetkit@<tag>`). |
| `.pre-commit-hooks.yaml` | The published pre-commit hooks; pre-commit reads it at the root. |
| `Dockerfile.runtime` | The documented adopter image (`docker build -f Dockerfile.runtime .`). |
| `.dockerignore` | Docker reads it only at the build-context root. |
| `.pre-commit-config.yaml` | pre-commit reads it from the root; `doctor --repo` requires it. |
| `.editorconfig` | Editors read it from the root. |
| `.gitattributes` | Git's line-ending rules for the whole checkout. |
| `.gitignore` | Git's ignore rules for the whole checkout. |

### Prefer subdirectories for everything else

| Content type | Preferred location |
| --- | --- |
| Runtime Python code | `src/sdetkit/` |
| Tests | `tests/` |
| Test fixtures, frozen evidence and golden outputs | `tests/fixtures/`, `tests/golden/` |
| Long-form documentation | `docs/` (project-level docs in `docs/project/`) |
| Contracts and schemas | `docs/contracts/` |
| Examples, sample payloads and reference CI templates | `examples/` (CI templates in `examples/ci/`) |
| Generated outputs/evidence | `.sdetkit/out/` or `build/` (both ignored by git) |
| Maintainer scripts | `scripts/` |

## Placement rules of thumb

1. Add a **new root entry only** if a tool, GitHub or a published link can read it nowhere else, and give it a line in `ROOT_ALLOWLIST`.
2. Add **new code** under `src/sdetkit/` and mirror its coverage in `tests/`.
3. Add **deep explanations** under `docs/` and link from `README.md` instead of expanding root docs forever.
4. Put **generated content** in `.sdetkit/out/` or `build/`, not beside hand-maintained source files.
5. Put **templates/examples** in `examples/`, not mixed with production code.

## Key source modules (`src/sdetkit/`)

- `cli/`: top-level command router (`cli/__init__.py`)
- `_entrypoints.py`: console script entrypoints (`kvcli`, `apigetcli`)
- `__main__.py`: `python -m sdetkit` launcher
- `apiclient.py`: high-level request operations
- `netclient.py`: network utilities (pagination/retries/breaker behavior)
- `doctor.py`: diagnostics, scoring, and recommendations
- `repo.py`: repository audit and policy checks
- `patch.py`: deterministic patch features
- `atomicio.py`: safe atomic file IO helpers
- `textutil.py`: small text helpers

## Repo hygiene checklist

Use this before introducing a new file or folder:

- Is this file **project-wide**? If not, keep it out of the root.
- Does a tool **read it only at the root**? If not, it goes in a folder; if so, add it to `ROOT_ALLOWLIST` with that reason.
- Is this file **written by humans**? If not, prefer `.sdetkit/out/` or `build/`.
- Is this content **documentation**? If yes, prefer `docs/`.
- Is this content **an example/template**? If yes, prefer `examples/`.
- Can the change be explained by linking from an existing page instead of adding another root file?

## Repository cleanup policy

For naming guidance and a repeatable hygiene checklist, see [`docs/repo-cleanup-plan.md`](repo-cleanup-plan.md).
