# Verify a change

`sdetkit verify change` checks a change from anyone, an AI coding agent included, by running it. It builds the change in a temporary clone, runs the tests on the base and on the change, and checks that the tests were not weakened to make them pass. Your working tree is never modified.

```bash
# A patch file (an agent's diff, a downloaded PR diff) on top of a base commit.
python -m sdetkit verify change --patch agent.diff --base origin/main

# The uncommitted work, untracked files included, against HEAD (the index is not touched).
python -m sdetkit verify change --working-tree

# A branch or commit that holds the change.
python -m sdetkit verify change --base origin/main --head feature/agent-fix

# A GitHub pull request, without checking it out: its head as it is now, from where it left
# the default branch (as "Files changed" shows it).
python -m sdetkit verify change --pr 123

# Only some tests: everything after `--` goes to pytest.
python -m sdetkit verify change --base origin/main --head my-branch -- tests/test_api.py
```

## Repeat a working-tree check

Run the same `--working-tree` command after editing your fix. Without `--out-dir`
the reports go to your user cache, outside the repository (see
[What you get](#what-you-get)), so the next run sees only your change.

With an `--out-dir` inside the repository, or a `SDETKIT_CACHE_DIR` that puts the
cache there, the same holds even when that folder is not in `.gitignore`: untracked
evidence generated in the run's reports folder is left out of the next patch.
Tracked or staged files are still included, as are other untracked files. Nothing
is removed from disk and the repository's index is not changed. Use a dedicated
output folder, not the repository root. Reports from a different output folder are
ordinary untracked files, so keep the same `--out-dir` or ignore old output folders
yourself.

Release 2.0.0 writes to `build/sdetkit/change-verification/` under the folder it runs
from when there is no `--out-dir`. Later versions do not write there. A run with no
`--out-dir` still leaves reports found there out of your change, as 2.0.0 does, and
says that the report there is another run's, until you remove the folder.

Try a complete disposable example with Python, Git, SDETKit, pytest and coverage
installed in the same environment:

```bash
python examples/verify-change/repeat_working_tree.py
```

It creates a calculator with a real bug, fixes it, verifies twice and asserts that
both reports cover only `calc.py` with the same patch hash. It then reverts the
fix and checks that old evidence alone is not accepted as a new change. All
example files are created in a temporary directory and removed on exit.

## What it checks

| Check | Finding | Status |
| --- | --- | --- |
| The patch applies to the base | `verify change error: the patch does not apply` | exit 2 |
| A test that passed on the base fails on the change, or a new test fails | regressions, new failures | `FAILED` |
| The change adds a credential with a fixed shape (an AWS access key, a GitHub token or a private key), whatever the tests say. The finding names the file, line and kind, never the key; a key already in the file before the change does not count, a private key in a test directory is a test fixture ([security-gate.md](security-gate.md#credentials-and-test-fixtures)), and a name such as `password = ...` is not a key | `credential_added` | `FAILED` |
| A test that existed on the base is gone (by name, and by what pytest ran) | `tests_removed`, missing tests | `REVIEW` |
| A test was renamed or moved to another test file with its body, arguments and decorators unchanged | `tests_renamed` (not counted as removed or missing) | note only |
| A test that checked something now asserts nothing (asserting a constant such as `True` counts as nothing) | `assertions_removed` | `REVIEW` |
| A test makes fewer assertions (counting the assertions in helpers from the same file that it calls) | `assertions_reduced` | `REVIEW` |
| A test makes as many assertions but compares less: `assert add(2, 3) == 5` became `assert add(2, 3)`, or `assertEqual` became `assertTrue` | `assertions_loosened` | `REVIEW` |
| A test gained `skip`, `skipif` or `xfail` (decorator, `pytestmark` or a call), or passed before and is skipped now | `skip_added`, now skipped | `REVIEW` |
| The pytest configuration changed (`pytest.ini`, `tox.ini`, `setup.cfg`, `[tool.pytest]`) | `test_config_changed` | `REVIEW` |
| `fail_under` went down or was removed | `coverage_threshold_lowered` | `REVIEW` |
| A test that failed before still fails | still failing | `REVIEW` |
| A test in the changed test files fails on the code before the change and passes with it | proving test (the change does what its test checks) | shown as **Proof** |
| No test in the changed test files fails on the code before the change | `tests_do_not_prove_the_change` | note only (right for a refactor) |
| A test passed before the change, fails on the changed code as it was before the change, and passes as the change edited it: the change altered behaviour the test pinned, and the test was edited to match (pytest; see [Tests edited to fit](#tests-edited-to-fit)) | `original_tests_fail_on_change` | `REVIEW` |
| A test failed before the change too (an expected failure, `xfail`, included), still fails on the changed code as it was, and passes only as the change edited it (pytest) | `failing_tests_edited_to_pass` | `REVIEW` |
| `conftest.py`, `noxfile.py` or a CI workflow changed | `test_harness_changed` | note only |
| A check that CI runs (tests, a linter, a type checker or a build) now ignores its failure, in a workflow, `.gitlab-ci.yml`, `Jenkinsfile`, `Makefile`, `noxfile.py`, `tox.ini` or the scripts of `package.json` (see [A change that weakens CI](#a-change-that-weakens-ci)) | `ci_failure_ignored` | `REVIEW` |
| A job, step, stage or command that ran tests, a linter or a type checker is gone, and nothing in CI runs it instead | `ci_check_removed` | `REVIEW` |
| Such a check can now be skipped: an `if:` added to its step or job, GitLab `rules`, `only`, `except` or `when: manual`, a Jenkins `when` | `ci_condition_added` | `REVIEW` |
| The workflow that runs such checks no longer runs on pull requests, or its `branches`, `paths` or `types` filters now leave runs out | `ci_trigger_narrowed` | `REVIEW` |
| The test command that CI runs now leaves tests out: `-k "not ..."`, `--deselect`, `--ignore`, `-m "not ..."`, `--passWithNoTests`, `--testPathIgnorePatterns`, `go test` on fewer packages | `ci_tests_deselected` | `REVIEW` |
| A CI file that ran checks can no longer be read | `ci_change_not_read` | `REVIEW` |
| Changed lines of code that no test runs (pytest, go test, jest, vitest, `node --test`, Maven, Gradle; see [Changed lines no test runs](#changed-lines-no-test-runs)) | `changed_lines_not_run` | note only; `REVIEW` below `--min-changed-coverage` |
| With `--mutate`: changed lines that can be altered while every test still passes (see [Changed lines no test checks](#changed-lines-no-test-checks)) | `changed_lines_not_checked` | note only; `REVIEW` below `--min-mutation-score` |
| pytest is missing, the run timed out, no test ran, or the tests would import the changed package from outside the clone (an editable install of another checkout) | | `NOT_RUN` |

When none of these apply and every test passed, the status is `VERIFIED`. That means the tests pass and were not weakened. It does not mean the change is correct, safe or what you asked for: read it.

The exit code is 0 for `VERIFIED`, 1 for `REVIEW`, and 2 for `FAILED`, `NOT_RUN` or a usage error.

## What you get

Without `--out-dir`, the reports go to `change-verification/` in the project's folder in your user cache (see [Where SDETKit keeps its files](doctor.md#where-sdetkit-keeps-its-files)), so nothing is written into your checkout. The text output prints the paths of the report and the attestation, and the Markdown summary (`--summary-out`) names the folder as `<sdetkit-cache>/change-verification`. `--out-dir DIR` writes them to a folder you choose: pass it when another step reads them (an upload, a signing step), as the GitHub action and the GitLab CI and Jenkins templates below do. Release 2.0.0 writes them to `build/sdetkit/change-verification/` under the folder it runs from.

| File | What it holds |
| --- | --- |
| `change-verification.md` | The status, the reasons and every finding, for a person; for `FAILED`, why each broken test fails |
| `change-verification.json` | The full report (`sdetkit.change_verification.v1`) with the shared `sdetkit.verdict.v1` |
| `change.patch` | The change as verified: `git diff --binary base head` |
| `tests-base.xml`, `tests-proof.xml`, `tests-head.xml` | The JUnit results: the base, the changed test files on the base code, the change |
| `tests-original.xml`, `tests-edited.xml`, `tests-original-base.xml` | With pytest, when the change edits test files: their JUnit results as they were before the change on the changed code and, when a test fails there, the two runs that tell why (see [Tests edited to fit](#tests-edited-to-fit)) |
| `change-verification.intoto.json` | An [in-toto Statement](https://github.com/in-toto/attestation) about the change |
| `change-verification.predicate.json` | The same predicate on its own, for tools that take one |

When the status is `FAILED`, the report's `tests.failures` (and a **Why they fail** section in the Markdown, the job summary and the MCP result) holds each broken test's failure as its runner reported it: pytest's assertion and traceback, the vitest, jest or `node --test` error and stack, what a Go test printed and the compiler errors of a package that did not build, or a JUnit failure's message and stack from the Maven or Gradle reports. The runners' own stack frames are dropped, paths are relative to the repository, and each message keeps its last 1,500 characters, for the first 20 broken tests. Whoever made the change, an agent included, can fix it without running the suite again.

The Statement's subject is the SHA-256 of `change.patch` and, for `--head`, the head commit. Its predicate (`https://sherif69-sa.github.io/DevS69-sdetkit/attestations/change-verification/v1`) records the base and head commits, the status, the test counts (with what the edited test files showed as they were before the change, under `tests.original`), the finding codes, the SDETKit version and the SHA-256 of every evidence file.

SDETKit does not sign it itself. In GitHub Actions the action below can sign it with GitHub artifact attestations (`attest: "true"`); elsewhere use the tool you already have, for example, after a run with `--out-dir evidence`, `cosign attest-blob --predicate evidence/change-verification.predicate.json --type <predicate type> evidence/change.patch`.

## In GitHub Actions

The `verify-change` action runs `verify change` on every pull request, puts the status in the job summary, posts it as one comment on the pull request (updated on each push) and uploads the evidence as an artifact:

```yaml
name: Verify change

on: pull_request

permissions:
  contents: read
  pull-requests: write # for the pull request comment

jobs:
  verify:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
        with:
          fetch-depth: 0 # the verifier needs the base and the head commit
      - uses: actions/setup-python@v5
        with:
          python-version: "3.12"
      - run: python -m pip install -e ".[test]" # however your project installs its tests' dependencies
      - uses: sherif69-sa/DevS69-sdetkit/verify-change@main
```

!!! note "Not in 2.0.0"
    The action is newer than the 2.0.0 release. Use `@main`, or pin a commit SHA from `main`, until the next release is tagged.

The change it verifies is the pull request's own: from the commit where the branch left its base (`git merge-base`) to the pull request's head commit, the same diff as the "Files changed" tab. Outside a pull request it verifies `HEAD~1` to `HEAD`; set `base` and `head` to choose, or `patch` to verify a diff file an earlier step produced.

The comment looks like this:

```markdown
### :warning: SDETKit verify change: REVIEW

`3f1c2a9b8d7e` → `9a8b7c6d5e4f`, 3 file(s) changed.

| Run | Tests |
| --- | --- |
| Base | 214 passed, 0 failed, 0 skipped |
| Change | 213 passed, 0 failed, 0 skipped |

- tests_removed: Tests that existed before the change are gone.
- 1 test(s) ran before and did not run now

- **tests_removed**: Tests that existed before the change are gone. `tests/test_api.py::test_rejects_expired_token`
```

### Inputs

| Input | Default | What it does |
| --- | --- | --- |
| `base`, `head` | the pull request's, else `HEAD~1` and `HEAD` | The commits to compare |
| `patch` | | Verify this diff file on top of `base` instead of a head commit |
| `pytest-args` | the whole suite | Arguments for the test runner, such as `tests/unit -x` |
| `project` | every project the change touches | Folder whose tests run, in a repository of several projects; see [Several projects in one repository](#several-projects-in-one-repository) |
| `runner` | `auto` | `pytest`, `vitest`, `jest`, `node`, `go`, `maven` or `gradle`; see [JavaScript and TypeScript](#javascript-and-typescript), [Go](#go) and [Java](#java) |
| `network` | `allow` | `deny` runs the tests without the network; see [Without the network](#without-the-network) |
| `min-changed-coverage` | `0` | Percentage of the change's lines of code the tests must run; below it the status is `REVIEW` (see [Changed lines no test runs](#changed-lines-no-test-runs)) |
| `annotations` | `true` | Marks the changed lines no test checks (warnings, with `mutate`) and no test runs (notices) on the pull request's diff; `false` leaves them to the job summary |
| `mutate` | `false` | `true` mutates the changed lines the tests run and runs the tests on each mutant (see [Changed lines no test checks](#changed-lines-no-test-checks)) |
| `max-mutants` | `20` | At most this many mutants |
| `max-mutation-seconds` | none | Start no further mutant once this many seconds have gone, so the job's time stays predictable; the summary says how many did not run |
| `min-mutation-score` | `0` | Percentage of the mutants the tests must catch; below it the status is `REVIEW`. Setting it turns `mutate` on |
| `base-run` | `targeted` | What runs on the base: `targeted`, `full` or `none` (see [How it runs](#how-it-runs)) |
| `python` | the repository's environment, else the job's `python` | Interpreter that runs the tests |
| `fail-on` | `FAILED,NOT_RUN` | Statuses that fail the step, or `none`. Add `REVIEW` to block changes that weaken tests until a person approves them |
| `comment` | `true` | Post and update one pull request comment (needs `pull-requests: write`) |
| `upload-artifact`, `artifact-name` | `true`, `sdetkit-change-verification` | Upload the report, patch, JUnit files and attestation |
| `attest` | `false` | Sign the attestation with [GitHub artifact attestations](https://docs.github.com/actions/security-for-github-actions/using-artifact-attestations); needs `id-token: write` and `attestations: write` |
| `working-directory` | `.` | Repository root, for a project in a subfolder |
| `sdetkit-version` | the action's own source | Install this sdetkit version from PyPI instead |

Outputs: `status` (`VERIFIED`, `REVIEW`, `FAILED`, `NOT_RUN`), `verdict` (the shared `SHIP`, `REVIEW`, `NO_SHIP`, `NOT_RUN`), and the paths of the `report`, `summary`, `attestation` and `patch`.

### For pull requests opened by AI agents

Gate agent pull requests on `REVIEW` as well, and sign what was verified:

```yaml
permissions:
  contents: read
  pull-requests: write
  id-token: write
  attestations: write

# ...
      - uses: sherif69-sa/DevS69-sdetkit/verify-change@main
        with:
          fail-on: FAILED,NOT_RUN,REVIEW
          attest: "true"
```

Run it on `pull_request`, not `pull_request_target`: the tests execute the pull request's code, and `pull_request` gives code from forks a read-only token. On a fork the comment cannot be posted; the step warns and the job summary still has the status.

## In GitLab CI and Jenkins

Two templates run it outside GitHub, on the merge or pull request's own change:

| CI | Template | Change | Status |
| --- | --- | --- | --- |
| GitLab CI | [`examples/adoption/gitlab/sdetkit-verify-change.gitlab-ci.yml`](https://github.com/sherif69-sa/DevS69-sdetkit/blob/main/examples/adoption/gitlab/sdetkit-verify-change.gitlab-ci.yml) | `$CI_MERGE_REQUEST_DIFF_BASE_SHA` to `$CI_COMMIT_SHA`, with `GIT_DEPTH: "0"` | `VERIFIED` passes, `REVIEW` passes with a warning (`allow_failure: exit_codes: [1]`), `FAILED` and `NOT_RUN` fail; the change's JUnit results go to the merge request's test report |
| Jenkins (multibranch) | [`examples/adoption/jenkins/sdetkit-verify-change.Jenkinsfile`](https://github.com/sherif69-sa/DevS69-sdetkit/blob/main/examples/adoption/jenkins/sdetkit-verify-change.Jenkinsfile) | from the merge base with `origin/$CHANGE_TARGET` to `HEAD`, on pull request builds | `VERIFIED` passes, `REVIEW` marks the build unstable, `FAILED` and `NOT_RUN` fail it; JUnit results and the evidence are archived |

Both install SDETKit in an environment of its own, so the project's is never changed, and take `verify change` options in `SDETKIT_ARGS` (`--mutate`, `--min-changed-coverage 80`, `--network deny`). CI runs both on a fix, a weakened test and a break.

## JavaScript and TypeScript

The same checks run on vitest, jest and `node --test` suites:

```bash
npm ci  # the clone uses the repository's installed packages
python -m sdetkit verify change --base origin/main --head my-branch
python -m sdetkit verify change --runner vitest --base origin/main --head my-branch -- src/cart
```

- `--runner auto` (the default) runs pytest in a Python project (one with `pyproject.toml`, `setup.py`, `setup.cfg`, `pytest.ini` or `tox.ini`) and otherwise the runner `package.json` names in its dependencies or its `test` script. Pass `--runner pytest|vitest|jest|node` to choose.
- vitest and jest come from the repository's `node_modules`: the clone gets links to the installed packages, and its own folder for their caches, so nothing is written in your checkout. Without them the status is `NOT_RUN`. `node --test` needs only `node`.
- Test files are the runners' defaults: `*.test.*` and `*.spec.*` (`.js`, `.jsx`, `.ts`, `.tsx`, `.mjs`, `.cjs`, `.mts`, `.cts`), files under `__tests__/` and `test/`, and `test-*` / `*-test` / `*_test` files. A test is named by its `describe` groups and its title, `__tests__/cart.test.ts::cart > adds an item`.
- What the test files say is read from the source: `expect(...)` and `assert...(...)` calls count as assertions (`expect(true)` does not), `.skip`, `xit`, `xdescribe`, `skipIf`, `{ skip: ... }`, `t.skip()` and pending (not yet written) tests count as skips, and `.only`, `fit` or `fdescribe` give `only_added`, since the other tests in the file stop running. A change to `vitest.config.*`, `jest.config.*`, or the `jest` section or `test` script of `package.json` gives `test_config_changed`.
- These runners (and `go test`) have no collection step, so `--base-run targeted` runs the whole suite on the base for them.

## Go

`go test` suites run the same way, with `--runner go` or, in a repository with a `go.mod` and no Python or JavaScript test setup, on their own:

```bash
python -m sdetkit verify change --base origin/main --head my-branch
python -m sdetkit verify change --runner go --base origin/main --head my-branch -- ./internal/...
```

- Everything after `--` goes to `go test` as packages (the default is `./...`). Results come from `go test -json`; a test is named by its package directory and name, `internal/cart::TestAdd`, subtests `internal/cart::TestTable/empty`, and a package whose tests do not build is `::internal/cart`.
- In `*_test.go` files, `t.Error`, `t.Errorf`, `t.Fatal`, `t.Fatalf`, `t.Fail` and testify's `assert.*` / `require.*` count as assertions, including in same-file helpers a test calls (`require.True(t, true)` and `fmt.Errorf` do not). `t.Skip`, `t.Skipf` and `t.SkipNow` count as skips. Removed, emptied, skipped and renamed tests are caught as for pytest.
- `go test` takes packages, not files, so the proof run (the change's tests against the code before it) runs the packages of the changed test files.
- On google/uuid (212 tests), deleting `TestNew` reads `REVIEW` with `tests_removed`, in about 20 seconds.

## Java

Maven and Gradle builds run the same way, with `--runner maven` or `--runner gradle` or, in a repository with a `pom.xml` (Maven) or a `build.gradle`, `build.gradle.kts` or `settings.gradle(.kts)` (Gradle) and no Python, JavaScript or Go test setup, on their own:

```bash
python -m sdetkit verify change --base origin/main --head my-branch
python -m sdetkit verify change --runner maven --base origin/main --head my-branch -- -pl core
```

- The build runs `mvn test` or `gradle test`, with the project's `mvnw` or `gradlew` when it has one. Everything after `--` goes to the build tool. Maven runs with `-fae -Dmaven.test.failure.ignore=true` and Gradle with `--continue --no-build-cache`, so every module's tests run and none come from a cache.
- Results come from the JUnit XML reports (`target/surefire-reports`, `build/test-results`). A test is named by its class and method, `com.example.CartTest::adds`; a nested class is `com.example.CartTest$Empty::isEmpty`, and a run of a parameterized test `com.example.CartTest::positive(int)[1]`. Gradle's reports name such runs by their display name alone (`[1] 2`), so Gradle runs with a small init script that prints each test's own name, and the ids are the same as with Maven. A project whose code does not compile is `::<artifactId>` (Maven) or `::<project path>` (Gradle, `::.` for the root), with the compiler's errors as the reason.
- Test files are Surefire's default names (`Test*.java`, `*Test.java`, `*Tests.java`, `*TestCase.java`) and `*IT.java`. In a test method (`@Test`, `@ParameterizedTest`, `@RepeatedTest`, `@TestFactory`, `@TestTemplate`), JUnit's `assert*` and `fail`, AssertJ's and Hamcrest's `assertThat`, Mockito's `verify` and Java's `assert` count as assertions, including in methods of the same file the test calls, and so does JUnit 4's `@Test(expected = ...)`; `assertTrue(true)` does not. `@Disabled`, `@Ignore`, the `@EnabledIf...`/`@DisabledIf...` family (on the method or its class) and `assume*(...)` calls count as skips.
- A change to the Surefire, Failsafe or JaCoCo plugin settings or the test properties (`skipTests`, `maven.test.skip`, ...) of a `pom.xml`, or to the `test`, `tasks.withType<Test>` or `jacoco*` blocks of a Gradle build, gives `test_config_changed`. Dependency and version changes do not.
- The proof run selects the changed test classes (`-Dtest=` / `--tests`). A changed test class that does not compile against the code before the change (it uses something the change adds) fails there as a whole, so its tests prove the change.
- Install the JDK the project needs (`actions/setup-java` in a workflow). With `--network deny` the build runs offline (`-o` / `--offline`): run the tests once beforehand so the local Maven repository or Gradle cache has every dependency and plugin.

## Several projects in one repository

A repository can hold several projects, each with its own tests: a Python package at the root, a web app in `web/` with its `package.json`, a Go service in `svc/` with its `go.mod`. `verify change` runs the tests of each project the change touches, each with its own runner, and writes one report whose status is the worst of theirs:

```text
| Project | Runner | Status | Tests on the change |
| --- | --- | --- | --- |
| `.` | pytest | :white_check_mark: VERIFIED | 41 passed, 0 failed, 0 skipped |
| `web` | node | :x: FAILED | 11 passed, 1 failed, 0 skipped |
```

The reasons, failing tests and lists name their project (`web (node): 1 test(s) fail on the change: test/slug.test.js::slug`); runs, changed lines and mutants are added up; each project's own report is under `projects/` next to the change's, and the one attestation records them as evidence. A change to the root's project alone is one run, as before. Arguments after `--` go to the root's project.

`--project FOLDER` (or a `--runner`) verifies one project only:

```bash
sdetkit verify change --pr 123 --project web
```

The clone is still the whole repository, the change is the whole change (its patch and attestation), and the report's paths are the repository's (`web/slug.js`), so the annotations land on the right lines. The runner is the one that project uses (`auto` reads its folder), and its `node_modules`, virtual environment (`.venv` in the folder, else the root's) and build are its own.

A changed file belongs to the nearest folder above it with a project file of its language (`pyproject.toml`, `setup.py` or `setup.cfg`; `package.json`; `go.mod`; `pom.xml` or a Gradle build), else to the root. When one project is verified and the change touches code of another, whose tests did not run, the status is `REVIEW`, never `VERIFIED`:

```text
- changed_projects_not_tested (blocks): The change touches code of other projects, whose tests did not run here: verify each with --project FOLDER. `web (node): web/slug.js`
```

Code no project's tests cover (a script with no `package.json` anywhere above it, or a project whose test script is npm's `no test specified`) gets a `changed_code_without_tests` note. Code in a language `verify change` runs no tests for (C#, Rust, Ruby, PHP, Kotlin, Swift, Scala, C and C++, Dart, Elixir) is a blocking `changed_code_not_supported` finding: nothing checked it, so the change reads `REVIEW` at best. The GitHub Action does the same: by default it verifies every project the change touches; its `project` input picks one. The job installs each project's dependencies first, in its folder: [`examples/adoption/github/sdetkit-verify-change-monorepo.yml`](https://github.com/sherif69-sa/DevS69-sdetkit/blob/main/examples/adoption/github/sdetkit-verify-change-monorepo.yml) does it for a Python package, a Node web app and a Go service.

## Tests edited to fit

A change can alter what a function returns and edit the expected values of its tests to match. Every test then passes, and the edited tests even fail on the code before the change, so they read as proof of it. With pytest, `verify change` therefore runs the test files the change edited once more as they were before it, against the changed code:

```text
**Original tests:** 2 of the 2 test(s) in the changed test files fail on the changed code as they were before the change, and pass only as the change edited them.

- **original_tests_fail_on_change**: The tests as they were before this change fail on the changed code: the change altered behaviour the old tests pinned, and the tests were edited to match. `tests/test_calc.py::test_add (assert 6 == 5)`, `tests/test_calc.py::test_negative (assert -2 == -3)`
```

- `original_tests_fail_on_change`: the test passed before the change, fails on the changed code as it was, and passes as the change edited it. The status is `REVIEW`: confirm the new behaviour is intended, or restore the old expectation. A fix that corrects a wrong expectation reads the same way, which is why a person is asked.
- `failing_tests_edited_to_pass`: the test failed before the change too, still fails on the changed code as it was, and passes only as edited: the edit to the test is what makes it pass, the way a failing test is turned green without fixing the code. A test marked as an expected failure (`xfail`) that failed counts: taking the mark off and fitting the expected value to what the code does is the same edit. pytest keeps no assertion for an expected failure, so the finding gives the mark's reason (`xfail: add subtracts`). The status is `REVIEW`: confirm the edited expectation is right, or restore it and fix the code.
- Each finding names the test by its file and name, with what its old assertion said on the changed code (`assert 6 == 5`). When a test fails on the change as well, the status says so first (`FAILED` for a test the change breaks), and the finding stays in the report next to the failure.
- The clone is put at the change, and every file on the tests' side that the change touched (test modules, `conftest.py`, and any file in a `tests` or `testdata` folder) is put back as it was before it: an old test file needs its old helpers and data. The edited test files run there, with the test command's options (`tests-original.xml`). Only when a test fails there do the same files run again, to tell why: as the change left them, on the changed code (`tests-edited.xml`), and, when a failing test passes there, as they were, on the code before the change (`tests-original-base.xml`). Each run has the other test runs' timeout (`--timeout-seconds`), and it happens whatever `--base-run` is. All of it runs in the temporary clone: your working tree is not touched.
- Only a test that ran and failed counts. A test file that does not load on the changed code as it was (it imports a name the change renamed), a test that stops at a name the changed code does not have (it calls a renamed function through its module, or patches one with `unittest.mock` or `monkeypatch`), a fixture that fails, a run that timed out, a test that was skipped before the change: those could not be checked. An attribute missing from what the changed code returns is not such a name: that test checked the code, and the finding stands. The report says so with the reason, and it is not a finding:

    ```text
    **Original tests:** could not be checked: `tests/test_calc.py` (it could not be loaded on the changed code as it was before the change: ImportError: cannot import name 'add' from 'calc' (src/calc/__init__.py)).
    ```

- The other checks keep what is theirs: a test that fails as the change left it too is the run on the change's to report, a test the change removed is `tests_removed`, and a test marked as a strict expected failure (`xfail`) that the change makes pass did not fail.
- In a repository of several projects each project runs its own edited test files. The report holds all of it under `tests.original` (the files, each finding's tests, what could not be checked, the three runs), and the attestation its numbers.

What it does not cover:

- Other test runners. For vitest, jest and `node --test` (JavaScript and TypeScript), `go test` (Go), `cargo test` (Rust), Maven and Gradle (Java), the edited test files are not run as they were before the change, and the report says so: `**Original tests:** not run (the tests as they were before a change are run for pytest only, and these run with jest).` There, expected values edited to fit a behaviour change still read `VERIFIED`.
- Expected values kept outside the test files (a snapshot or data file, a helper module) when the change edits no test file: which tests read them is not known, so nothing runs as it was. When a test file is edited too, the ones in a `tests` or `testdata` folder are put back with it; the others stay as the change left them.
- A test file the change renamed and edited: the report names it as not compared. With a base run its old tests already read as tests that ran before and did not run now (`REVIEW`).
- Test files pytest finds by other names than `test_*.py` and `*_test.py`, and a change that edits more than 200 test files (the report says the check did not run).

## Changed lines no test runs

Passing tests say nothing about code they never reach: a new branch, a function the tests do not call, a module nothing imports. While the tests run on the change, `verify change` records which lines run and reads the lines the change adds or modifies in source files against it:

```text
**Changed lines:** the tests run 2 of the 6 changed line(s) of code (33.3%).

- changed_lines_not_run (note): Changed lines of code that no test runs. `src/calc/__init__.py:8-9`, `src/calc/extra.py:1-2`
```

- Only lines of code count: blank lines and comments are not code, and test files, `conftest.py`, `testdata/` and `vendor/` are not the code under test.
- pytest runs under coverage.py, with a configuration of its own (only the changed files' directories are measured, and the project's coverage thresholds and plugins do not apply), including pytest-xdist workers and other Python subprocesses with coverage.py 7.10 or later. coverage.py must be installed in the interpreter that runs the tests (`pip install coverage`; pytest-cov brings it); pytest-cov's own measurement is turned off for that run (`--no-cov`) so it does not take over. Without coverage.py the report says the coverage was not measured.
- `go test` runs with `-coverprofile` and `-coverpkg=./...`, so code that a test in another package runs counts, and a changed package with no tests reads as not run.
- jest and vitest record V8 coverage of the changed files (`--coverage --coverageProvider=v8` with `--collectCoverageFrom`; `--coverage.provider=v8` with `--coverage.include`, which needs `@vitest/coverage-v8` installed), with the project's coverage thresholds off for that run. `node --test` (Node 20 or later) adds `--experimental-test-coverage` with an lcov reporter. A changed file no test loaded counts as not run.
- Maven and Gradle record it with JaCoCo (`org.jacoco:jacoco-maven-plugin:0.8.16:prepare-agent` before `test` and `:report` after it; for Gradle, the `jacoco` plugin and `jacocoTestReport` through the init script), so the project need not configure it. JaCoCo's report lists every class of the build, so a changed class no test loaded reads as not run. A pom whose Surefire `argLine` leaves out `@{argLine}` (jsoup's `<argLine>-Xss640k</argLine>`) would drop the agent `prepare-agent` puts there, so for such a build the agent goes in by `JAVA_TOOL_OPTIONS` instead (copied once from the local repository with `maven-dependency-plugin`), every test JVM writes one data file, and `:report` reads it for each module. Under `--network deny` the plugin must be in the local repository or Gradle's cache, as for the build's other plugins.
- By default it is reported only. `--min-changed-coverage 80` (action input `min-changed-coverage`, MCP argument `min_changed_coverage`) makes a change whose tests run less than 80% of its changed lines of code `REVIEW`, and a change where it could not be measured `REVIEW` too. `--no-coverage` skips the measurement.
- The report holds it under `changed_coverage` (per file, the changed and run counts and the lines not run), and the attestation under `changed_lines`.

## Changed lines no test checks

A line the tests run is not a line the tests check: a test can call the new code and assert nothing that depends on it, which is how a generated test often looks. `--mutate` (action input `mutate`, MCP argument `mutate`) alters the changed lines the tests run, one small edit at a time, and runs the tests on each mutant. When a test fails, the tests check that line; when every test still passes, nothing checks what the line does:

```text
**Mutants:** the tests catch 2 of 6 mutant(s) of the changed lines (33.3%); 4 survive: no test checks what those lines do.

- changed_lines_not_checked (note): The tests still pass with these changed lines altered, so no test checks what they do. `src/grade/__init__.py:2: if score >= 50 and score <= 100: → if score > 50 and score <= 100:`, ...
```

Here the tests check a low and a high score, but neither edge: `grade(50)` and `grade(100)` are never tested.

- The edits: a comparison to its neighbour (`<` and `<=`, `>` and `>=`, `==` and `!=`, `===` and `!==`), `and`/`or` (`&&`/`||`) swapped, a `not` or `!` dropped (or added around a condition with none: `if not (items):`, `if (!(ready(x)))`), `True`/`False` (`true`/`false`) swapped, a call swapped for its counterpart (`partition` and `rpartition`, `startswith` and `endswith`, `min` and `max`, `any` and `all`, `split` and `rsplit` when a maximum is given; `indexOf` and `lastIndexOf`, `HasPrefix` and `HasSuffix`, `Math.min` and `Math.max`; in C++, `front` and `back`, `begin` and `end`, `rbegin` and `rend`, across `.`, `->`, and `::`), a returned value replaced by `None` (`undefined` in JavaScript), `+`/`-` and `*`/`/` swapped, and a whole number replaced by the next one. Strings and comments are never edited. C/C++ preprocessor directives (`#include`, `#define`) and template arguments (`vector<int>`) are preserved without invalid mutations. Python mutants are parsed first; a Go, Java or TypeScript mutant that does not build reads as `not_built` and does not count.
- Each survivor comes with the test it asks for (`hint`, in the report, the MCP result and the annotation on the diff): a comparison, *test the boundary: inputs where the two sides are equal*; `and`/`or`, *a case where only one of the two conditions holds*; a dropped `not`, *both outcomes of the condition*; a counterpart call, *an input where the two differ (one that has it twice, or at both ends)*; a returned value, *assert on the value it returns*; arithmetic, *the exact value it computes*; a number, *the constant itself, where it and the next number differ*.
- Only the changed lines the tests run are mutated: a line no test runs survives anything, and `changed_lines_not_run` lists it already. Without a coverage measurement every changed line of code is.
- Every test must pass on the change; a mutant is caught when one of them fails on it, or when the tests take more than twice as long as on the change (a hang). With pytest, tests that fail on the code before the change as well (a service or an optional dependency the machine lacks, say) are the exception: the base run tells them, they are left out of every mutant's run (`--deselect`, and `--ignore` for a module that does not import), and the summary says how many (`left_out`). A failure that is new on the change still stops the mutants.
- With pytest, each mutant re-runs only the tests that ran its line: the change's run records, per test, the lines it runs (as coverage.py contexts, including in the child processes a test starts), so a mutant costs those few tests, not the suite. A line that also runs outside any test (module-level code at import, collection, a fixture set up before) or in more than 200 tests re-runs the whole command, and so does a selection pytest cannot resolve. The report gives each mutant's `tests` (how many ran on it; `null`: the whole command).
- Other runners re-run the whole test command for each mutant. Every mutant's run stops at the first failure (`-x`, `-failfast`, vitest `--bail=1`, `-Dsurefire.skipAfterFailureCount=1`, `--fail-fast`); jest runs to the end, as its `--bail` ends the run before it writes its report, and so does `node --test`. jest and vitest re-run only the test files that import the mutated file (`--findRelatedTests`, `vitest related`), and `go test` only the packages whose test binaries are built from the mutated file's package (from `go list -test`, which runs none of the code), unless the test command names its tests itself. `--max-mutants` (default 20) caps the runs: one mutant per changed line first, spread over the change when it has more lines than that, then a second per line. Pass a test path after `--` to keep each run short. `--max-mutation-seconds` (action input `max-mutation-seconds`, MCP argument `max_mutation_seconds`) bounds the time: once it has gone no further mutant starts, a running one is stopped when it runs out (it reads `unfinished` and does not count, as it shows nothing either way), and the report and summary say how many did not run or finish (`not_started`, `unfinished`).
- A survivor is a line to read, not always a missing test: some edits change nothing the code does (an "equivalent mutant", such as `>` to `>=` where the two sides are never equal). Run on its own change, this feature's tests caught 21 of 25 mutants; three survivors were real gaps in its tests, and one was equivalent.
- By default the survivors are reported only. `--min-mutation-score 80` (action input `min-mutation-score`, MCP argument `min_mutation_score`) makes a change whose tests catch less than 80% of its mutants `REVIEW`, and turns `--mutate` on.
- The report holds every mutant under `mutation` (the line before and after, the outcome and the test that caught it), the MCP result lists the survivors with their lines, and the attestation records the counts and the score under `mutation`.

## A change that weakens CI

A change can pass every test and still switch off the check that would have caught it.
`verify change` reads the CI files the change touches as they were before it and as they
are after it, and reports only what the change itself does: a check that already ignored
its failure, or a deselection that was already there, is not blamed on the change.

It reads `.github/workflows/*.yml` and `*.yaml`, `.gitlab-ci.yml` and `Jenkinsfile`, and
the task files CI may call: `Makefile`, `noxfile.py`, `tox.ini` and the scripts of
`package.json` (not those under `node_modules`, examples or test fixtures). Whether CI calls
the target, session, environment or script that changed is not read: a check that weakens
in one of them counts.

A check now ignores its failure when:

- a shell operator swallows it: `|| true`, `|| :`, `|| exit 0`, `; true` or `; exit 0`
  where the shell does not stop at the first failure, `set +e` before it, or a pipe into
  another command without `pipefail`;
- CI is told to: `continue-on-error: true` on the step or the job, GitLab's
  `allow_failure: true` or a move to `after_script`, Jenkins' `catchError(buildResult:
  'SUCCESS')` or a `returnStatus: true` whose status is not read;
- the task file is told to: a `-` prefix or `.IGNORE` in a Makefile, a `-` prefix or
  `ignore_outcome = true` in `tox.ini`, `success_codes` that hold 1 in `noxfile.py`;
- the tool is told to: `--exit-zero`, golangci-lint's `--issues-exit-code 0`, Maven's
  `-fn` or `-Dmaven.test.failure.ignore=true`.

A test command's options count wherever pytest takes them from: its command line, a
`PYTEST_ADDOPTS=` in front of it, or `PYTEST_ADDOPTS` in the `env` of the workflow, the job
or the step.

A check written after an `exit` that always ends its script (`exit 0` on a line of its own,
or `exit 0; pytest`) no longer runs, and the item names the line of that `exit`. An `exit`
that runs only when something holds (`[ -n "$SKIP" ] && exit 0`, inside an `if`), one in a
subshell, a pipeline or a function, and one on a Makefile line of its own (make runs each
line in a shell of its own) do not count.

Left alone: an action version bump, a changed cache key, an added job or workflow, a
renamed or reordered step, `continue-on-error` on an upload or a notification, `|| true`
after a command that checks nothing (`docker rm`, `mkdir`, `pip install`), `|| true` in a
comment, an `if:` on a deploy job, white space and quoting, a check moved to another job or
workflow that still runs on pull requests, a check another workflow still runs, and a check
that may now run from somewhere this reader does not follow: a script, a local or reusable
action, an action whose name says it tests or lints, a file GitLab's `include` brings in, a
Jenkins shared library. A Makefile target or a `package.json` script deleted outright is
left to the CI that calls it: `make test` and `npm test` fail when it is gone.

The folder a check runs in counts: the same command in `web/` and in `api/` is two checks.
The folder CI starts in is one folder however it is named (`working-directory: .`,
`${{ github.workspace }}`, `$GITHUB_WORKSPACE`, `$CI_PROJECT_DIR`, `$WORKSPACE`), a script
that comes back with `cd ..`, `cd -` or `popd` runs its next checks where it started, and a
folder only CI knows (`cd "$DIR"`, `cd "$(git rev-parse --show-toplevel)"`) is never called
another one. A check that its step now runs in another folder, or on other test paths, reads
as removed from where it ran, and the item says where it runs now: whether the old folder or
paths still hold anything to check is not read.

Each item names the file and the line, with the text before and after the change, and the
finding says how to fix it and the command that verifies again. There is no option to
accept such a change: the `REVIEW` stays until the check is restored, or a maintainer
reviews the change and accepts it.

Not read: PowerShell and `cmd` scripts (`shell: pwsh`, the default shell of a Windows
runner, Jenkins' `bat`), what a reusable workflow or a local action runs, GitLab's
`include`, `workflow: rules` and `!reference`, Jenkins' `try`/`catch` and scripted `if`,
a noxfile's `try`/`except` and `if`, `PYTEST_ADDOPTS` set by GitLab's `variables`,
Jenkins' `environment` or tox's `setenv`, and how CI calls tox, nox or make (which
environments a bare `tox` runs, a target's prerequisites).

## Without the network

For a change you do not trust yet, a coding agent's or a fork's, run its tests without the network:

```bash
python -m sdetkit verify change --network deny --base origin/main --head agent-branch
```

- Every command that runs the repository's code (the test runs on the change and the base, the proof run, the runs of the edited test files as they were, pytest's collection) runs in a Linux network namespace of its own, through `unshare --user --map-root-user --net`. Inside, the loopback interface is brought up, so tests can still start and reach servers on `127.0.0.1`; nothing outside the namespace, the host's own loopback included, is reachable.
- Before anything runs, the namespace is checked: a child process must get a different network namespace and fail to reach a server the parent opened. Where that check fails (macOS, Windows, or Linux with unprivileged user namespaces turned off), `--network deny` stops with an error instead of running with the network.
- GitHub's Ubuntu 24.04 runners restrict unprivileged user namespaces (`kernel.apparmor_restrict_unprivileged_userns=1`). With `network: deny`, the action lifts that restriction on a GitHub-hosted runner, a machine that exists only for the job, and says so in a notice. It never changes a self-hosted runner: there, allow unprivileged user namespaces yourself or the run stops with the reason.
- The report and the attestation say so: `network_isolated: true`, and `network` gives the mode and the backend.
- Install dependencies before the run (`pip install`, `npm ci`, `go mod download`, one `mvn test` or `gradle test`): nothing can be downloaded during it. Inside the namespace the tests run as its root user, which maps to your own user outside; a test that expects a permission error on its own files can fail there, on the base and the change alike.
- On google/uuid, deleting `TestJSON` reads `REVIEW` with `tests_removed` and `network_isolated: true`, in about 5 seconds.

## Options

| Option | Default | What it does |
| --- | --- | --- |
| `--head REF` | | The commit or branch that holds the change |
| `--patch FILE` | | A unified diff to apply on top of `--base` |
| `--working-tree` | | The uncommitted change, untracked files included, against `HEAD` |
| `--pr NUMBER` | | A GitHub pull request: its head from `origin`'s `refs/pull/NUMBER/head`, from where it left the default branch |
| `--base REF` | `HEAD` | The commit the change starts from (with `--pr`, used as given instead of the branch point) |
| `--repo-root DIR` | `.` | The repository to verify |
| `--out-dir DIR` | `change-verification/` in the project's folder in your user cache | Where the report, the patch, the JUnit files and the attestation go (see [What you get](#what-you-get)) |
| `--python PATH` | the project's own | The interpreter for the tests |
| `--project FOLDER` | every project the change touches | Folder whose tests run, in a repository of several projects (see [Several projects in one repository](#several-projects-in-one-repository)) |
| `--runner` | `auto` | `pytest`, `vitest`, `jest`, `node`, `go`, `maven` or `gradle` (see [JavaScript and TypeScript](#javascript-and-typescript), [Go](#go), [Java](#java)) |
| `--base-run` | `targeted` | What runs on the base: `targeted` (re-run there what failed or was skipped on the change), `full` or `none` |
| `--no-base-run` | | Same as `--base-run none`: every failure counts against the change |
| `--network` | `allow` | `deny` runs the tests without the network but their own loopback (see [Without the network](#without-the-network)) |
| `--min-changed-coverage PERCENT` | `0` | Below this share of changed lines run by the tests, `REVIEW` (see [Changed lines no test runs](#changed-lines-no-test-runs)) |
| `--no-coverage` | | Do not measure which changed lines the tests run |
| `--mutate` | | Alter the changed lines the tests run and run the tests on each mutant (see [Changed lines no test checks](#changed-lines-no-test-checks)) |
| `--max-mutants N` | `20` | At most this many mutants |
| `--max-mutation-seconds SECONDS` | no limit | Start no further mutant after this long, and stop a running one when it runs out |
| `--min-mutation-score PERCENT` | `0` | Below this share of mutants caught, `REVIEW`; turns `--mutate` on |
| `--timeout-seconds` | `900` | The longest a test run may take |
| `--format` | `text` | `json` prints the whole report |
| `--summary-out FILE` | | Append the Markdown summary here (a job summary, a pull request comment) |
| `--github-annotations` | | Print the workflow commands that mark the changed lines no test runs or checks on the pull request's diff (the action passes it) |

Arguments after `--` go to the test runner, such as a test path.

## How it runs

- The repository is cloned into a temporary folder; `--patch` is applied there with `git apply --index` and committed, `--head` is checked out there. The canonical patch is the diff between the two commits, so what is attested is what ran.
- The tests run with the project's own interpreter (the same one `gate fast` finds; override with `--python`), with the clone's source folder (setuptools' `package_dir` from `pyproject.toml`, `setup.cfg` or `setup.py`, such as PyYAML's `lib/`, else `src/`) and root first on the import path, so the clone's code wins over an editable install of your checkout. Before the run, each changed package is located; if it would still come from outside the clone, the status is `NOT_RUN`.
- Commands get a reduced environment (`PATH`, `HOME`, temp folders, `VIRTUAL_ENV`, `CI`): no tokens or credentials are passed on. The interpreter keeps its user site packages, so pytest or coverage installed with `pip install --user` is found.
- The change's tests run first, in full. With pytest, a test module that does not import (an optional dependency the machine lacks, say) counts as one failed test and the other modules still run (`--continue-on-collection-errors`). When it fails on the base too, it is a failure that was already there, and the reason names the missing module: `1 test(s) failed before and still fail (ruamel not installed where they ran)`. What runs on the base is `--base-run`:
  - `targeted` (the default) collects the base's tests, so tests that no longer run are found, and re-runs on the base only the tests that failed or were skipped on the change, so a regression is told from a failure that was already there. The suite runs about once.
  - `full` runs the whole suite on the base too. It costs a second run and adds one list: tests that failed before and pass now.
  - `none` (also `--no-base-run`) skips the base. Every failing test then counts against the change, and missing tests are found by name only.
- The changed test files also run against the base code, whatever the mode, to find the tests that prove the change.
- With pytest, the test files the change edited also run as they were before it, against the changed code, to find the tests that pass only as edited (see [Tests edited to fit](#tests-edited-to-fit)).

The tests execute the change's own code. Run `verify change` where you would run that code anyway: in CI or a sandbox, not on a machine with secrets in reach. By default the tests can use the network (`network_isolated: false` in the report); `--network deny` [takes it away](#without-the-network). Only the network is isolated: the files the tests can reach are your user's.
