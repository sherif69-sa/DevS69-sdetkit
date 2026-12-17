# Security Gate

The `sdetkit security` command provides an offline-first, deterministic security control tower.

## Commands

- `python -m sdetkit security scan`
  - offline by default; runs secret scan, risky-pattern scan, offline dependency vuln scan, and CycloneDX SBOM generation.
- `python -m sdetkit security baseline --root . --output tools/security.baseline.json`
- `python -m sdetkit security check --root . --baseline tools/security.baseline.json --format text`
- `python -m sdetkit security report --format sarif --output build/security.sarif`
  - exports SARIF 2.1.0 with stable rule IDs and remediation help text.
- `python -m sdetkit security check --baseline tools/security.baseline.json`
  - regression gate against a baseline.
- `python -m sdetkit security baseline --output tools/security.baseline.json`
  - writes a baseline snapshot.
- `python -m sdetkit security fix --dry-run`
  - safe deterministic fix preview with unified diff.
- `python -m sdetkit security fix --apply`
  - applies safe fixes only.

## Thresholds and exit codes

- `--fail-on none|low|medium|high|critical` (default: `medium`)
  - Findings have three levels: `info`, `warn` and `error`.
  - `low` fails on any finding, `medium` on `warn` and `error`, and `high` and `critical` on `error`.
  - `--fail-on warn` and `--fail-on error` are the same as `medium` and `high`.
- exit code `0`: no finding at/above threshold
- exit code `1`: finding(s) at/above threshold
- exit code `2`: usage/config error

## Credentials and test fixtures

`security scan --secrets-only` reads every text file for credentials with a fixed shape: AWS access and secret keys, GitHub tokens and PEM private keys. `gate fast`, `doctor` and `polyglot` run this scan, and any credential it counts fails them. `security scan --history` also reads the git history, because a deleted key stays in every clone.

A private key in a test directory is a test fixture: TLS and signing tests need a key, and projects commit a throwaway one for them (requests keeps four under `tests/certs/`). A test directory is one of these, above the file, matched without regard to case:

- a directory named `testdata`, `test_data`, `test-data`, `__tests__` or `__fixtures__`, which mean tests wherever they are;
- a directory named `test`, `tests`, `spec` or `specs` that holds code (a `.py`, `.js`, `.ts`, `.go`, `.rs`, `.java`, `.rb` file and the like, at any depth). These names also name a deployment's `test` environment, such as `deploy/test/` or `k8s/overlays/test/`, whose keys are live and which holds configuration, not code: a key there is counted.

Such a key is reported as `SEC_TEST_FIXTURE_KEY` at info level. It is listed but not counted:

- `gate fast` passes the secrets step and adds a note, in its text output, its Markdown summary and the step's record: `not counted, as test fixtures: the private keys in tests/certs/server.key`. A credential that fails the step is listed before the note.
- `doctor` names the files in the secrets scan's detail.
- `security scan` lists it (the text output lists the counted findings first) and exits 0 at the default `--fail-on`.
- `sdetkit attack` lists it as a minor finding.
- `--history`, `verify change`, `polyglot` and `policy snapshot` leave it out.
- An allow comment or an allowlist entry made for it as `SEC_SECRET_PATTERN`, the rule it had before, still covers it.

A key that protects anything real must not live in a test directory. Every other credential is counted wherever it is: a token in a test is as live as one anywhere else.

## Offline vs online

Offline is the default mode and never requires network. With `--online`, the scan looks up every pinned dependency's known vulnerabilities in [OSV](https://osv.dev): Python pins (lockfiles and `==` requirements), `package-lock.json`, `go.mod` and `go.sum`, `Cargo.lock` and `pom.xml`. Each finding is `SEC_DEP_VULN` with the advisory id and its CVE, a summary and the fixed version; critical and high advisories are errors, moderate ones warnings, low ones info. A project with no pinned dependency makes no request; when OSV cannot be reached, the scan fails and says so. `sdetkit attack --online` runs the code security lane this way.

## Output formats

Use `--format text|json|sarif` and optional `--output <path>`.

- `text`: concise summary
- `json`: structured payload (`findings`, `counts`, `sbom`)
- `sarif`: GitHub code-scanning compatible

## Safe auto-fix scope

`security fix` currently auto-fixes conservative patterns only:

- PyYAML unsafe loader calls -> `yaml.safe_load(...)`
- simple one-line requests timeout insertion

Not auto-applied:

- risky/ambiguous subprocess rewrites
- dynamic code execution transforms

## Info-level findings

By default, `sdetkit security check` excludes info-level findings from `new_findings` and summaries.
Use `--include-info` to include them (for example, to surface `SEC_DEBUG_PRINT` notes).
