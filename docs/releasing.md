# Releasing sdetkit

This project uses semantic versioning and a tag-driven, fail-closed release workflow.

Current baseline release: **v2.1.0**.

See the [verification log](release-verification.md) for the published files and clean install.
For the next release, keep the public examples on the verified version throughout
[candidate qualification](project/release-candidate-qualification.md). Update the published
contract, package pins, Action examples and verification log together after public verification.

## Version bump rules

- **PATCH** (`x.y.Z`): bug fixes, documentation-only operational improvements, and non-breaking internal changes.
- **MINOR** (`x.Y.z`): backward-compatible features.
- **MAJOR** (`X.y.z`): breaking public API, CLI, or artifact-contract changes.

## One-time publisher configuration

Production publishing requires:

- a protected GitHub environment named `pypi`;
- a PyPI Trusted Publisher bound to `sherif69-sa/DevS69-sdetkit`;
- workflow filename `release.yml` (stored at `.github/workflows/release.yml`);
- GitHub environment `pypi`.

The workflow uses OIDC and does not consume a long-lived PyPI API token. Missing publisher configuration causes publication to fail; it cannot produce a successful GitHub Release without a verified PyPI publication.

## Release checklist

1. Update `version` in `pyproject.toml`.
2. Add a matching version section to `CHANGELOG.md`.
3. Refresh current product-delta and release-candidate evidence.
4. Run local quality and packaging checks:

   ```bash
   python -m pre_commit run -a
   COV_FAIL_UNDER=95 bash quality.sh cov
   NO_MKDOCS_2_WARNING=1 python -m mkdocs build --strict
   python -m build
   python -m twine check dist/*
   python -m check_wheel_contents --ignore W009 dist/*.whl
   ```

5. Run release metadata preflight:

   ```bash
   make first-proof-verify
   make release-preflight
   ```

6. Commit release metadata and merge only after required checks are green.
7. The owner signs the annotated `vX.Y.Z` tag on the reviewed commit with a registered
   SSH signing key and pushes it. See the [maintainer instructions](project/release-process.md#maintainer-path).
8. Review the exact source SHA and distribution manifest, then approve the protected `pypi` environment deployment.
9. Confirm the release workflow completed in order:
   - build once;
   - exact-wheel qualification on Python 3.11 and 3.12;
   - GitHub provenance attestation;
   - PyPI Trusted Publishing and publish attestations;
   - public PyPI filename, digest, and installation verification;
   - GitHub Release creation.
10. Run an independent clean-environment verification:

    ```bash
    python -m venv .venv-release-verify
    . .venv-release-verify/bin/activate
    python -m pip install -U pip
    python -m pip install --index-url https://pypi.org/simple/ sdetkit==X.Y.Z
    python -m sdetkit --help
    python -m pip show sdetkit
    ```

## CI release safeguards

Every pull request validates packaging integrity with build, Twine, wheel-content, and isolated installed-wheel contracts.

The tag-only release workflow adds stronger controls:

- manual inputs are environment-bound and validated as `vX.Y.Z` before shell use;
- wheel and sdist are built once and recorded in a SHA-256 manifest;
- the exact wheel is qualified on every supported Python version;
- publish authority is protected behind the `pypi` environment;
- job-level `id-token: write` is limited to attestation and publication;
- PyPI filenames and SHA-256 digests must match the build manifest;
- public installation must pass before the GitHub Release is created;
- missing publication proof fails closed.

The `verify-pypi` job must check out `${{ needs.build.outputs.tag }}` before running repository-owned verification scripts. This preserves exact-tag provenance and prevents a clean runner from failing because `scripts/verify_pypi_release.py` is absent.

## Publishing boundary

Publishing is handled only by `.github/workflows/release.yml` using PyPI Trusted Publishing. The official PyPA action receives a short-lived OIDC credential and uploads attestations for the exact distributions.

The following are not publication proof:

- a successful build;
- a successful TestPyPI rehearsal;
- a pending `pypi` environment approval;
- a skipped or failed publish job;
- a GitHub artifact containing distributions;
- a local install from `dist/`.

The verification report records `files_ok` separately from `install_status`. With
`--install`, success requires both matching public files and a successful install.
A missing file can be a delay while PyPI updates its index. A duplicate, a yanked
file or a digest mismatch stops verification. An interrupted check leaves no
success claim from an earlier attempt.

## Record public verification evidence

After publication and independent verification, add a factual record to `docs/release-verification.md` with:

- exact version, tag, and source SHA;
- distribution hashes;
- exact validation commands;
- verifier OS, Python, and pip versions when captured;
- PyPI and GitHub Release references;
- attestation status;
- support path if installation fails.

Do not add a public verification record until the release exists and clean-room verification has completed.

## Optional TestPyPI rehearsal

A TestPyPI rehearsal may use a separate Trusted Publisher and protected environment. It is intentionally separate from the production workflow and does not authorize a production release.
