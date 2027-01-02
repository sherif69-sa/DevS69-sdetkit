# Current product delta

The [machine-readable release record](contracts/current-product-delta.v1.json) tracks the
latest verified package separately from development on `main`.

## Release truth

| Surface | Current truth |
|---|---|
| Published package | [`sdetkit==2.1.0`](https://pypi.org/project/sdetkit/2.1.0/) |
| Published on | 2027-01-01 |
| Signed tag | [`v2.1.0`](https://github.com/sherif69-sa/DevS69-sdetkit/releases/tag/v2.1.0) |
| Source commit | [`bd18153ec06cb766f8df522950719998317b15fb`](https://github.com/sherif69-sa/DevS69-sdetkit/commit/bd18153ec06cb766f8df522950719998317b15fb) |
| Repository package metadata | `2.2.0` |

[Install the release](install.md#install-the-release) with Python 3.11 or newer.
The PyPI description and the release record inside the published wheel reflect the
pre-publication checkout. Use the [verification log](release-verification.md) for the
public file hashes and installation results.

## 2.2.0 candidate (unpublished)

The source checkout runs detected Python, Node and Go suites in their own directories
and compares Cargo workspace packages and test binaries across seeded runs. Rust order
checks need a supported nightly toolchain. Gate and Doctor now distinguish missing
Java compiler support from test failures and reject empty CTest results.

The [field corpus](field-corpus.md) has expanded to 15 repositories in six languages.
Review both profiles on the expanded scheduled run and complete
[exact-wheel qualification](project/release-candidate-qualification.md) before release.

## What changed in 2.1.0

- [`sdetkit attack`](attack.md) runs the applicable checks and reports one verdict,
  findings and untested areas. Both the default and release profiles match the
  [eight hand-reviewed corpus verdicts at the tag](https://github.com/sherif69-sa/DevS69-sdetkit/blob/v2.1.0/docs/field-corpus.md#the-corpus-today).
- Test order checks record how to replay failures. The [MCP server](mcp.md) adds
  `attack`. Version 2.0.0 already included `verify change` and the original MCP tools.
- Run `sdetkit experimental --help` to identify experimental commands. These include
  `diagnose run`, `diagnose memory`, `repo`, the terminal cockpit and the
  [engineering review reports](https://github.com/sherif69-sa/DevS69-sdetkit/blob/v2.1.0/examples/release-review/README.md).
  The combined evidence review can return `READY_FOR_REVIEW`.
  It cannot authorize publication.

## Released 2.0.0 baseline

The following capability groups formed the 2.0.0 baseline:

- **Release-confidence CLI:** about 40 commands in four groups instead of 191; `gate fast` in any repository through one repository model; one `sdetkit.verdict.v1` verdict across the gate, mission control, the release room and the remediation loop.
- **Local remediation loop:** `diagnose run` from saved CI logs or the latest failing gate run, a fix proved in a throwaway copy, decision cards, and decisions recorded with `diagnose decide`.
- **Trajectory and memory:** RepoMemory accumulates every attempt and feeds proven fix patterns to the patch scorer.
- **First-run reliability:** clean-tree checks ignore SDETKit's own outputs, one lockfile detector recognises uv, Poetry, PDM and Pipenv, and `repo` subcommands accept any repository root.
- **Checks in the project's own environment:** `gate fast` runs ruff, mypy and pytest with the repository's own interpreter and the way its pre-commit hooks and `tox.ini` run them, and reports failures that come from the environment as `NOT_RUN` with the setup command. The [external repository proof](external-repo-proof.md) shows it on seven open-source projects.

2.0.0 removes commands, flags, modules and console scripts; the upgrade notes are in [CHANGELOG.md](https://github.com/sherif69-sa/DevS69-sdetkit/blob/main/CHANGELOG.md).

The stable first path is unchanged:

```bash
python -m sdetkit gate fast
python -m sdetkit gate release
python -m sdetkit doctor
```

## Release verification

The [release workflow](https://github.com/sherif69-sa/DevS69-sdetkit/actions/runs/53116597497)
qualified the tagged build on Python 3.11 and 3.12. Public wheel installs passed on
Linux with Python 3.11, 3.12 and 3.13. The upgrade from 2.0.0 and the source install
both passed on Python 3.12. Each future version needs its own
[candidate qualification](project/release-candidate-qualification.md) and public verification.

## Authority boundary

This document does not authorize automated patching, merging, security dismissal, future publication, or semantic-equivalence claims.
