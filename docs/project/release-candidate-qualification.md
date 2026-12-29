# Release candidate qualification

This path proves repository and package readiness **before** a release tag exists and without publishing anything.

The workflow is `.github/workflows/release-candidate.yml`.

## What it proves

The workflow:

1. resolves the package version and checked-out source SHA;
2. validates the synthetic candidate tag `v<project.version>` against release metadata and the changelog;
3. runs the coverage and strict documentation gates;
4. builds the wheel and source distribution exactly once;
5. validates package metadata and wheel contents;
6. installs and exercises that exact wheel on Python 3.11 and 3.12;
7. emits candidate, distribution-manifest, per-Python qualification, and final-verdict artifacts.

Each qualification job checks the downloaded wheel and source archive against the
build manifest before installing anything from the download. It checks the commit,
version, tag, filenames, byte counts and SHA-256 digests. Extra files fail the check.

Both strict gates must report `SHIP` on the clean candidate commit. Required steps
must run and pass. Doctor must identify the expected package and Python version
and run at least one check. Optional checks can remain explicitly unrun. The final
job reads the downloaded reports again and checks them against both records.

## What it cannot do

The workflow has read-only repository permissions. It does not request an OIDC token and does not:

- create or move a tag;
- publish to PyPI or TestPyPI;
- create a GitHub Release;
- attest a public release;
- mark external publishing settings as verified;
- authorize publication.

Every candidate status and verdict artifact contains:

```text
external_settings_verified=false
publish_authorized=false
publication_attempted=false
tag_created=false
```

## Run it

It runs automatically when relevant release surfaces change in a pull request and again when those changes reach `main`. A maintainer may also run **Release Candidate Qualification** manually from GitHub Actions.

Expected artifact names:

```text
release-candidate-distributions
release-candidate-qualification-py3.11
release-candidate-qualification-py3.12
release-candidate-verdict
```

## Promotion boundary

For 2.1.0, compare the source SHA in `distribution-manifest.json` with the commit you
intend to tag. Review both wheel qualification jobs and the [field corpus](../field-corpus.md).
The corpus builds its own wheel once and verifies its digest in each job. Compare the two
builds by source commit. Each workflow records the identity of the files it actually tested.

Before creating `v2.1.0`, a maintainer must independently verify:

1. the protected GitHub environment is named `pypi` and has the intended reviewers and deployment rules;
2. the PyPI Trusted Publisher is bound to owner `sherif69-sa`, repository `DevS69-sdetkit`, workflow `release.yml`, and environment `pypi`.

Only the tagged `.github/workflows/release.yml` path may request publishing authority. Public release completion still requires Trusted Publishing, attestations, public-index digest/install verification, and creation of the GitHub Release after PyPI verification.
