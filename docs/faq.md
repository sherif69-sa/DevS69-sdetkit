# Frequently asked questions

## What is `sdetkit attack`?

The one command that runs every check that applies to a project and gives one verdict. It is new in 2.1.0: the 2.0.0 release on PyPI does not have it, so [install from `main`](install.md#install-from-main-for-what-is-new-in-210) to use it now.

It runs the checks in lanes: the project's own checks (`gate fast`), whether the tests catch a bug in the change, whether the change weakened the tests, flaky tests, code security, dependencies, the package as a user installs it, and the repository's health. Each lane that does not apply to the project is left out and named. The report lists every problem with its evidence (each one above minor also has a fix and the command that verifies it), and every lane that could not run, with the command that sets it up. It exits `0` on `SHIP`, `1` on `REVIEW`, and `2` on `NO_SHIP` or `NOT_RUN`.

```bash
python -m pip install "git+https://github.com/sherif69-sa/DevS69-sdetkit"
python -m sdetkit attack
```

## What do the four verdicts mean?

Every run ends in one decision:

- **`SHIP`**: every check that applies ran against this repository and passed.
- **`REVIEW`**: nothing blocks, but a person should look first, for example at a finding that does not block.
- **`NOT_RUN`**: the checks could not run against this repository, so nothing was proven either way.
- **`NO_SHIP`**: a check failed.

In the JSON reports the decision is `verdict.decision` for `gate` and `doctor`, and `decision` for `sdetkit attack`. Doctor's verdict is new in 2.1.0: in 2.0.0, doctor's JSON has no verdict. The [home page](index.md#one-verdict-per-run) has a table of what to do for each.

## Why did I get `NOT_RUN`?

Because nothing was proven about your code: either the checks could not run in this environment, or there was nothing to check. `gate fast` reports `NOT_RUN` when:

- pytest could not import your own package (the project is not installed where the tests ran);
- the tests ran in SDETKit's own interpreter, with no project environment, and a dependency was missing;
- the tests imported another installed release of your project instead of the checkout;
- mypy failed only inside installed packages, or the project and its dependencies are not installed at all;
- the project environment has no pytest;
- a non-Python suite's tool (for example `go` or `npm`) is not installed;
- there was nothing to check: the repository has no tests and no ruff or mypy configuration, as in a brand-new repository. `verdict.next_action` then says what to add.

Otherwise `next_action.next_command` gives the setup command for your repository, such as `uv sync && python -m sdetkit gate fast`. The [external repository proof](external-repo-proof.md) shows this on fresh clones of seven open-source projects, and [install](install.md#what-your-project-needs-installed) lists what each kind of project needs.

## Does SDETKit change my repository?

The stable commands change your files only with these options: `gate fast --fix` (or `--fix-only`) and `doctor --treat` (or `--treat-only`, or `--apply-plan`) run `ruff check --fix` and `ruff format`, and `security fix --apply` makes three rewrites in `.py` files.

What the stable commands record about a project (the latest gate run, the evidence of `sdetkit attack`, the reports of `verify change`) goes to one folder per project in your user cache, and a report goes into the project only where an option such as `--out` points. The user cache is new in 2.1.0: 2.0.0 writes these records under `.sdetkit/` and `build/` in the project. A few things are written into the project all the same: when a test fails in one of its runs, `flake-hunter` (new in 2.1.0, and run by the flakiness lane of `sdetkit attack`) writes a replay capsule to `.sdetkit/capsules/`; doctor's upgrade audit, when an option turns it on, keeps PyPI's answers in `.sdetkit/cache/`; and the hidden `gate baseline check` and `doctor baseline check` commands leave an empty `.sdetkit/` folder behind.

The checks run your project's own tools, which write what they write when you run them yourself, such as `.pytest_cache` and `.ruff_cache`. Experimental commands are not held to this rule: several write into the folder they run from. The [security model](security-model.md#what-writes-into-your-project) lists every command that writes into a project.

## Does it run my code?

Yes: `gate fast` and `sdetkit attack` run your repository's own tests and tools, exactly as you would. Run them on code you would run `pytest` on, and use an isolated environment for code you do not trust. The [security model](security-model.md) describes what SDETKit runs and reads.

## Does it need network access?

`gate fast`, `gate release`, `doctor` and `security scan` make no network requests of their own, and the security scan reads your lockfiles locally. Some options do. Doctor's upgrade audit asks PyPI for the latest versions unless you add `--upgrade-audit-offline`: `doctor --upgrade-audit` runs it, and so do `doctor --all`, `--release-full` and `--enterprise`, and `gate release --release-full`. `security scan --online` asks [OSV](https://osv.dev) about every pinned dependency. Your own tests may still use the network.

`sdetkit attack` makes no network request of its own without `--online`. The tools it runs may: pip, npm and cargo download what your package needs in the install lane, and your own tests run as they are.

## Which Python runs my checks?

The project's own environment: `--python`, then `.venv` or `venv` in the repository, then Poetry's or Pipenv's environment, then an activated virtualenv (in the pre-commit hook, the `python` on `PATH`), then SDETKit's interpreter. See [configuration](configuration.md#which-python-runs-the-checks).

## Why did the gate check these files and not others?

It follows your repository's own settings: `files` in your mypy configuration, then your pre-commit hooks, then `tox.ini`, then a default. [Configuration](configuration.md#how-gate-fast-chooses-what-to-check) lists the order, and each step's `targets_from` says which source it used.

## How do I run or skip one step?

```bash
python -m sdetkit gate fast --list-steps
python -m sdetkit gate fast --only pytest
python -m sdetkit gate fast --skip mypy
```

To change a step permanently, set `pytest_args`, `mypy_args` or `ruff_paths` under `[tool.sdetkit.gate]` in `pyproject.toml` ([configuration](configuration.md)).

## What exit codes does the gate use?

`gate fast` and `gate release` exit `0` when every step passed and `2` when a step failed or could not run. A check that could not run against the repository, such as tests without the project installed or a non-Python suite whose tool is not installed, reads `NOT_RUN` and exits `2`, so a broken CI setup never turns green. One `NOT_RUN` exits `0`: a repository with nothing to check (no tests, and no ruff or mypy configuration). In 2.0.0, a non-Python suite whose tool is not installed also exits `0` with `NOT_RUN`; its exit `2` is new in 2.1.0. Read `verdict.decision`, not only the exit code.

`sdetkit attack` exits `0` on `SHIP`, `1` on `REVIEW`, and `2` on `NO_SHIP` or `NOT_RUN`.

## A gate failed. How do I fix it?

Start from the report's next command (`next_action.next_command` in the JSON, the `next:` line in the text): it names the first failure, the file and the command that reproduces it. For a saved CI log, `python -m sdetkit investigate failure --log <file> --format markdown` finds the first real failure under the wrapper noise. [First-failure triage](first-failure-triage.md) gives the order to work in.

## Does it work outside Python?

Yes. `gate fast` recognises Python, JavaScript/TypeScript, Go, Java, Rust, .NET and C++ test suites and runs each workspace's own test command (for example `go test ./...`, `npm test` or `cargo test`). ruff, mypy and pytest run only where the repository has Python. [Install](install.md#what-your-project-needs-installed) lists the tools each language needs.

## Which version should I install?

2.0.0, the latest release on PyPI: `pip install sdetkit==2.0.0`. These docs follow `main`, which holds what is new in 2.1.0: `sdetkit attack`, `sdetkit flake-hunter` and the changes listed under `Unreleased` in the [changelog](changelog.md). To use them before 2.1.0 is published, [install from `main`](install.md).

## How do I use it in CI?

The [GitHub Action](gate-action.md) runs `gate fast` on every pull request with the 2.0.0 release. The [recommended CI flow](recommended-ci-flow.md) adds `sdetkit attack` (new in 2.1.0), `verify change` for pull requests from coding agents, and `gate release` before a release. [GitLab CI](integrations/gitlab-reference-pack.md) and [Jenkins](integrations/jenkins-reference-pack.md) have reference packs.

## Where do I report a bug or a vulnerability?

Bugs: [open an issue](https://github.com/sherif69-sa/DevS69-sdetkit/issues/new/choose) with the report of the run (for example from `python -m sdetkit gate fast --format json --out build/gate-fast.json`) and the output of `python -m sdetkit doctor`. Vulnerabilities: report them privately as described in the [security policy](https://github.com/sherif69-sa/DevS69-sdetkit/blob/main/SECURITY.md).
