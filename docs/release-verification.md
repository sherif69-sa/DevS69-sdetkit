# Public release verification records

This page is the repository's **post-release credibility log**.

Use it only for real, completed verification runs after a tag is published and the release artifacts are independently verified. Do not pre-fill this page with hypothetical results.

## Status

The current verified public release is `v2.1.0`.

## v2.1.0 — 2027-01-01

The [PyPI package](https://pypi.org/project/sdetkit/2.1.0/) and [immutable GitHub release](https://github.com/sherif69-sa/DevS69-sdetkit/releases/tag/v2.1.0) were verified against the [release workflow](https://github.com/sherif69-sa/DevS69-sdetkit/actions/runs/53116597497) for owner-signed tag `v2.1.0` (tag object `ae62a71b62bbb3cd259d50044740cfbd133ff10c`) at source `bd18153ec06cb766f8df522950719998317b15fb`. Both distributions matched the build manifest. GitHub Actions provenance and the two PyPI publish attestations verified against the expected workflow and distribution hashes. The separate GitHub release statement matched all assets. Its additional signature check was unavailable in the verification environment.

| File | Bytes | SHA-256 |
|---|---:|---|
| [sdetkit-2.1.0-py3-none-any.whl](https://github.com/sherif69-sa/DevS69-sdetkit/releases/download/v2.1.0/sdetkit-2.1.0-py3-none-any.whl) | 1,379,722 | `299e248d874085fecf9c1f92ab31d2e3aea6c5d906720bdc96907ec50332bb3b` |
| [sdetkit-2.1.0.intoto.jsonl](https://github.com/sherif69-sa/DevS69-sdetkit/releases/download/v2.1.0/sdetkit-2.1.0.intoto.jsonl) | 10,715 | `f2dbab7f6d232799d1e0c107d00352ec593cfb56ac7141351acc7cd031cf1adc` |
| [sdetkit-2.1.0.tar.gz](https://github.com/sherif69-sa/DevS69-sdetkit/releases/download/v2.1.0/sdetkit-2.1.0.tar.gz) | 2,176,059 | `7458da9d6823631d34867bfc249947429c7f356babd8fc90f9101ac83ac5857f` |

Fresh Debian 13 x86-64 environments with pip 26.3.1 installed the wheel on Python 3.11.18, 3.12.14 and 3.13.5. The source installation and upgrade from 2.0.0 also passed on Python 3.12.14. All five environments passed dependency checks, CLI help, installed-package contracts and 11 demonstration scenarios including expected failures. The verifier checked the public filenames and SHA-256 values before the clean installation. To reproduce, use a clean checkout of v2.1.0 and the distribution manifest from the release-distributions workflow artifact.

```bash
python3.12 -m venv .venv
. .venv/bin/activate
python -I scripts/verify_pypi_release.py --version 2.1.0 --manifest build/release/distribution-manifest.json --out verification.json --install
python -m pip check
python -m sdetkit --help
python -I tests/contract/check_installed_wheel.py --python "$PWD/.venv/bin/python" --repo-root "$PWD"
```

In separate fresh environments use `python -m pip install --no-binary=sdetkit sdetkit==2.1.0` for the source installation, or install `sdetkit==2.0.0` and run `python -m pip install --upgrade sdetkit==2.1.0` for the upgrade.

[Installation support](https://github.com/sherif69-sa/DevS69-sdetkit/blob/v2.1.0/SUPPORT.md) is available through the [issue tracker](https://github.com/sherif69-sa/DevS69-sdetkit/issues).

The [field corpus run on this revision](https://github.com/sherif69-sa/DevS69-sdetkit/actions/runs/53067385867) matched all eight human verdicts, including REVIEW for uuid.

**Documentation in the published files.** The embedded description still calls 2.1.0 a candidate, recommends 2.0.0 and uses links relative to the source repository. The bundled product summary also predates publication. Use the [current install guide](install.md) and check `python -m sdetkit --version`. The original files and their hashes are unchanged.

## v2.0.0 — 2026-11-16

- Package/version verified: `sdetkit==2.0.0`
- Tag: `v2.0.0`
- Source SHA: `5b2b409910406cb7e637b7116436552824107e38`
- Verifier: `sherif69-sa`
- Independent environment:
  - OS: Ubuntu Linux (GitHub Actions clean-room runner)
  - Python: 3.11 and 3.12
  - Installer: pip 24.0+
- Release workflow run: `43872699294`
- PyPI publication: Trusted Publishing succeeded
- GitHub provenance: in-toto build provenance attestation succeeded
- Exact-wheel qualification: Python 3.11 and 3.12 succeeded

Install and verification commands run:

```bash
python3 -m venv /tmp/sdetkit-2.0.0-release/venv
/tmp/sdetkit-2.0.0-release/venv/bin/python -m pip install \
  --no-cache-dir \
  --index-url https://pypi.org/simple/ \
  "sdetkit==2.0.0"
/tmp/sdetkit-2.0.0-release/venv/bin/python -m sdetkit --help
/tmp/sdetkit-2.0.0-release/venv/bin/python -m pip show sdetkit
```

Public distribution verification:

| File | SHA-256 |
|---|---|
| `sdetkit-2.0.0-py3-none-any.whl` | `8f3e5e1b8f1109b4a3df2232b5268af6c0cf4f24150319503449e8e31719a9d7` |
| `sdetkit-2.0.0.tar.gz` | `6d0883074504d51371644e1daee9bb28bc012ac80a20216a924258b8986c0af7` |

The public PyPI JSON filenames and hashes matched the immutable release manifest exactly. The clean environment installed `sdetkit==2.0.0`, `python -m sdetkit --help` exited successfully, and `pip show` reported `Version: 2.0.0`.

Release references:

- PyPI: <https://pypi.org/project/sdetkit/2.0.0/>
- GitHub Release: <https://github.com/sherif69-sa/DevS69-sdetkit/releases/tag/v2.0.0>

## v1.2.0 — 2026-07-18

- Package/version verified: `sdetkit==1.2.0`
- Tag: `v1.2.0`
- Source SHA: `5165a82f8cd2ab3ce6be29737a2afdad58ea85a5`
- Verifier: `sherif69-sa`
- Independent environment:
  - OS: WSL Linux
  - Python: 3.10
  - Installer: pip version was not captured in the retained terminal output
- Release workflow run: `29619221288`
- PyPI publication: Trusted Publishing succeeded
- GitHub provenance: succeeded
- Exact-wheel qualification: Python 3.10, 3.11, and 3.12 succeeded

Install and verification commands run:

```bash
python3 -m venv /tmp/sdetkit-1.2.0-release-recovery/venv
/tmp/sdetkit-1.2.0-release-recovery/venv/bin/python -m pip install \
  --no-cache-dir \
  --index-url https://pypi.org/simple/ \
  "sdetkit==1.2.0"
/tmp/sdetkit-1.2.0-release-recovery/venv/bin/python -m sdetkit --help
/tmp/sdetkit-1.2.0-release-recovery/venv/bin/python -m pip show sdetkit
```

Public distribution verification:

| File | SHA-256 |
|---|---|
| `sdetkit-1.2.0-py3-none-any.whl` | `1686c1ea8fc17748ed30bec1a8c7a2b79e2c1f714a6918f9b97647d2f5369b96` |
| `sdetkit-1.2.0.tar.gz` | `e6e1759a8e7c716ea4a6c51f50aa16d422caa56ce9ff218c073056c4b3c2eea9` |

The public PyPI JSON filenames and hashes matched the immutable release manifest exactly. The clean environment installed `sdetkit==1.2.0`, `python -m sdetkit --help` exited successfully, and `pip show` reported `Version: 1.2.0`.

Release references:

- PyPI: <https://pypi.org/project/sdetkit/1.2.0/>
- GitHub Release: <https://github.com/sherif69-sa/DevS69-sdetkit/releases/tag/v1.2.0>
- Source tag: <https://github.com/sherif69-sa/DevS69-sdetkit/tree/v1.2.0>
- Post-release recovery: [PR #2114](https://github.com/sherif69-sa/DevS69-sdetkit/pull/2114)

### Recovery note

The release workflow published the exact distributions successfully, but its first post-publish verification attempt failed before contacting PyPI because the clean `verify-pypi` runner had not checked out the repository and therefore could not open `scripts/verify_pypi_release.py`. Independent manifest and clean-install verification then completed successfully, and the GitHub Release was created from the exact workflow artifacts. The workflow contract is patched in the accompanying post-release recovery PR so future releases check out the exact tag before executing repository-owned verification scripts.

## Evidence quality bar

Each entry should include only the essentials external users care about:

1. Exact released package version.
2. Exact install command.
3. Environment details that were actually captured.
4. One post-install command proving usability (`python -m sdetkit --help`).
5. Distribution hashes, public references, and a plain failure/support path.

If installation fails, open a bug using the issue tracker and include the OS, Python and pip versions, full install output, and command history.
