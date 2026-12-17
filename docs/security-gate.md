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
  - previews the [three rewrites](#what-security-fix-rewrites) as a unified diff and writes nothing. It shows the diff of the first five files it would change, then the number of files. This is the default.
- `python -m sdetkit security fix --apply`
  - writes the three rewrites into the `.py` files under `--root`.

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

## What `security fix` rewrites

`security fix` reads the project's `.py` files under `--root`: the ones `security scan` reads (it skips `.git`, `.venv`, `build`, `dist`, `node_modules`, caches and files over 1 MB, among others), but never one in a virtual environment (a folder that holds `pyvenv.cfg`, such as `venv/` or `.tox/py312/`) or a `site-packages` folder. It makes three rewrites, no others:

- PyYAML unsafe loader calls -> `yaml.safe_load(...)`, where the call passes the text and nothing else. A call that names a loader is left alone.
- A `timeout=10` keyword on a call to `requests.get`, `requests.post`, `requests.put`, `requests.patch`, `requests.delete`, `requests.head` or `requests.request` that has no timeout. `--timeout N` sets the number.
- `shell=False` in a `subprocess` call that `security scan` reports as `SEC_SUBPROCESS_SHELL_TRUE`, where the command is a list or tuple written in the call that starts with a program name, such as `["git", "status"]`, and the call does not set `executable=`.

Without the shell, such a call runs the same program with the list's items as its arguments. On Linux and macOS that is a change in what runs: with the shell on, only the first item reached the shell as the command, and the other items went to the shell, not to the program. Read the preview before you run `--apply`.

The other subprocess calls the scan reports stay on the shell, and the output lists them under "needs a person" with their file and line: a command in a string, one built at run time, one whose first item the shell would expand (a space, a variable, `~` and the like), and any call that sets `executable=`. On Linux and macOS, without the shell, a command in a string is taken as the name of one program, so the call would fail. To take such a call off the shell, pass the command as a list, program first.

A subprocess call that the inline allow comment (`# sdetkit: allow-security SEC_SUBPROCESS_SHELL_TRUE`) or the allowlist covers is left alone and not listed. That is how to keep the shell where a call needs it. On Windows, a `.cmd` or `.bat` program named without its extension, such as `npm`, and a builtin of `cmd.exe`, such as `dir`, are found only through the shell, and so is a shell builtin such as `cd` on Linux and macOS: allow such calls before you run `--apply`.

A file that does not parse is left as it is. `--run-ruff` runs `ruff check --fix` on `--root` after the rewrites, and only together with `--apply`. Dynamic code execution, such as `eval` and `exec`, is reported as `SEC_DANGEROUS_EVAL` and never rewritten.

## Info-level findings

By default, `sdetkit security check` excludes info-level findings from `new_findings` and summaries.
Use `--include-info` to include them (for example, to surface `SEC_DEBUG_PRINT` notes).
