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
  - `low` fails on any counted finding, `medium` on `warn` and `error`, and `high` and `critical` on `error`.
  - `--fail-on warn` and `--fail-on error` are the same as `medium` and `high`.
  - A finding the scan lists and does not count (see [Listed, not counted](#listed-not-counted)) fails no threshold.
- exit code `0`: no counted finding at/above threshold
- exit code `1`: counted finding(s) at/above threshold
- exit code `2`: usage/config error

## Credentials and test fixtures

`security scan --secrets-only` reads every text file for credentials with a fixed shape: AWS access and secret keys, GitHub tokens and PEM private keys. `gate fast`, `doctor` and `polyglot` run this scan, and any credential it counts fails them. `security scan --history` also reads the git history, because a deleted key stays in every clone.

A private key in a test directory is a test fixture: TLS and signing tests need a key, and projects commit a throwaway one for them (requests keeps four under `tests/certs/`). A test directory is one of these, above the file, matched without regard to case:

- a directory named `testdata`, `test_data`, `test-data`, `__tests__` or `__fixtures__`, which mean tests wherever they are;
- a directory named `test`, `tests`, `spec` or `specs` that holds code (a `.py`, `.js`, `.ts`, `.go`, `.rs`, `.java`, `.rb` file and the like, at any depth). These names also name a deployment's `test` environment, such as `deploy/test/` or `k8s/overlays/test/`, whose keys are live and which holds configuration, not code: a key there is counted.

Such a key is reported as `SEC_TEST_FIXTURE_KEY` at info level. It is listed but not counted:

- `gate fast` passes the secrets step and adds a note, in its text output, its Markdown summary and the step's record: `not counted, as test fixtures: the private keys in tests/certs/server.key`. A credential that fails the step is listed before the note.
- `doctor` names the files in the secrets scan's detail.
- `security scan` lists it (the text output lists the counted findings first, and marks it `(not counted)`) and exits 0 at every `--fail-on`; `security enforce` keeps it out of its budgets.
- `sdetkit attack` lists it as a minor finding.
- `--history`, `verify change`, `polyglot` and `policy snapshot` leave it out.
- An allow comment or an allowlist entry made for it as `SEC_SECRET_PATTERN`, the rule it had before, still covers it.

A key that protects anything real must not live in a test directory. Every other credential with a fixed shape is counted wherever it is: a token in a test is as live as one anywhere else.

## Credentials guessed by name

The full scan (without `--secrets-only`) also guesses at credentials by name, in `.py`, `.md`, `.txt`, `.json`, `.yaml`, `.yml`, `.toml`, `.ini`, `.cfg`, `.env` and `.sh` files: a line with `password = ...`, `API_TOKEN=...` or `api_key: ...`. Each guess is `SEC_SECRET_PATTERN`, an error.

- **In Python, a guess needs a value.** In a `.py` file, and in a `python`, `py` or `pycon` block of a Markdown file, the value is a string literal bound to the name: by an assignment, an annotated assignment with a value, a keyword argument or a parameter default. A name, a call, an attribute, a subscript or a bare annotation is no value: `self.password = password`, `token = b64encode(userpass).decode()` and `password: Annotated[str, ...]` are not credentials. In a comment or another string, the text after the name is a value when it holds a digit or looks random; in a docstring, when it looks random. In a `.py` file that does not parse, a quoted value counts, and an unquoted one that holds a digit or looks random. In a `.py` file with a form feed (whitespace to Python, a line break to the scan), every guess reads as text.
- **Every other file reads as before.** An unquoted value counts there, because that is how a `.env` file, a shell script or YAML holds a secret: `DB_PASSWORD=...`, `export API_TOKEN=...`, `password: ...`.
- **A random literal bound to a credential name is a credential.** `SECRET_KEY`, `client_secret`, `private_key`, `access_key`, `auth_token`, `passwd`, `pwd`, a name with `pass` or `pw` as a word (`DB_PASS`), and a longer name made of words that include `token`, `secret`, `password` or `api_key` (`GITHUB_TOKEN`, `apiKey`, `JWT_SECRET_KEY`; not `tokenizer` or `max_tokens`), bound to a random-looking literal in Python, or in a key-value line of a `.env`, `.yaml`, `.toml`, `.ini`, `.cfg` or `.json` file, is `SEC_SECRET_PATTERN`: `Potential hardcoded credential: a random-looking value bound to SECRET_KEY`. The finding names the variable, never the value. In Python the literal may be the default of a lookup (`os.getenv("SECRET_KEY", "...")`) or the `default=` of any call (python-decouple's `config("SECRET_KEY", default="...")`, django-environ's `env(...)` and `env.str(...)`), the value `os.environ.setdefault("SECRET_KEY", "...")` sets, the value a wrapper is given (`SecretStr("...")`, pydantic's `Field("...")`), either side of `or` or of a conditional, or a string `.encode()` is called on. A word-like value, a value made of capitalized words (`ResetPasswordConfirmation2`), a URL, a path or a dotted name made of words (`/etc/ssl/private/server-2024.key`, `myapp.auth.TokenBackend2`), the lookup itself (`os.environ["SECRET_KEY"]`) and a name that describes the credential (`TOKEN_URL`, `SECRET_KEY_NAME`, `PASSWORD_RESET_TEMPLATE`, `PASSWORD_CHARS`, `TOKEN_ALPHABET`) are not. Nor is a password hash (Django's `pbkdf2_sha256$...`, which `dumpdata` writes for each user, Werkzeug's `pbkdf2:sha256:...$...`, and crypt's `$2b$...`, `$6$...` and `$argon2id$...`), a page cursor (`NextToken`, `nextPageToken`, `continuationToken`, `resumeToken`) or an anti-forgery token (`csrfmiddlewaretoken`, `XSRF-TOKEN`): none logs anyone in. `PAGE_ACCESS_TOKEN` and `WTF_CSRF_SECRET_KEY` are credentials. In a dotted name, a name of 40 or more characters that looks random must be made of words (in snake_case or CamelCase, with short words, numbers and up to three acronyms), so a word and a dot before a long random token (a Vault token, `hvs.` and 91 characters; a Terraform Cloud one, `atlasv1.` and 67) do not make it a name. A base64 key is not a path because it holds `/`: between its slashes it mixes the cases inside a word. Of 10,000 seeded random tokens per alphabet and length, no base62 token reads as words or a path; of standard base64 tokens, about 6 read as a path at 16 characters, 2 at 20 and none at 32.

A value looks random when one of its words has 16 or more characters, a letter, and a digit or both cases, or holds a uuid or hex in hyphenated groups. A slug in one case (words joined by hyphens or underscores) with two or more words of four or more letters (`pypi-wubalubadubdub-deadbeef1234`, `test_password_123`) is word-like, and so are `password123`, `CircleOfLife` and `secretpassword`.

**Made-up values in tests and docs.** Tests log in to mock servers with passwords they make up, and docs show placeholder tokens. A guess in a test directory (as above) or a docs location (a `.md`, `.rst` or `.adoc` file, or a file under a `docs`, `doc`, `docs_src` or `examples` directory) whose value is word-like is `SEC_TEST_FIXTURE_CREDENTIAL` at info level: listed, not counted, with the fix "Nothing, if the value was made up for the tests or docs; if it is real, remove it, rotate it, and load it from the environment." A named env file (`.env`, `.env.*`, `*.env`) is never a test or docs location. A random-looking value stays a counted error anywhere; in a test or docs file its fix says how to keep a value the tests made up: replace it with a word-like dummy, or accept it with `# sdetkit: allow-security SEC_SECRET_PATTERN` on its line or an entry in `tools/security_allowlist.json`. An allow comment or allowlist entry made for a guess as `SEC_SECRET_PATTERN` still covers it as `SEC_TEST_FIXTURE_CREDENTIAL`.

What this leaves open: a real password that is word-like (shorter than 16 characters, one case without a digit, or words joined by hyphens or underscores in one case), committed in a test or docs file, is listed with its file and line, not counted. Of the named env files, the guess reads `.env`, `.env.local` and `.env.production`, not `.env.staging` or another `.env.*` file. A random literal bound to a credential name in a shell script (`export SECRET_KEY=...`), or given as a command-line option's default (`add_argument("--token", default=...)`), counts only when a guess by name reads it.

## Python files the code rules cannot read

A `.py` file that does not parse (a template, Python 2, a syntax error) is read by no code rule, and one that is not UTF-8 text, or holds a NUL byte, by no rule at all. A file that starts with a UTF-8 byte order mark, which Python runs, is read without the mark. Each is `SEC_FILE_NOT_PARSED` at info level, once per file, with the line the parser stopped at: listed, not counted, so a scan says what it did not read instead of passing it in silence.

## Listed, not counted

A finding the scan lists and does not count has `"counted": false` in the JSON output: `SEC_TEST_FIXTURE_KEY`, `SEC_TEST_FIXTURE_CREDENTIAL` and `SEC_FILE_NOT_PARSED`. Every count reads the flag, not the rule:

- `security scan --fail-on` and `security check --fail-on` fail on counted findings only. The text output lists the counted findings first and marks the others `(not counted)`.
- `security enforce` counts only counted findings against its budgets (`--max-info` defaults to 0) and reports the others as `not_counted`.
- `policy snapshot` and the ops `security.check` action leave them out (`security.scan` reports `total` and `counted`), and `sdetkit attack`'s code security lane reports them as one minor finding per rule.
- A scan JSON written before the flag existed (`security enforce --scan-json`, `security check --scan-json`) counts every finding, as it did then.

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
