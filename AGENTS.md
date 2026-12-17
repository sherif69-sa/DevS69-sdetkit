# Working on sdetkit: rules for any coding agent

This file is for any agent working in this repository: Antigravity, Claude Code or others. The owner is Shiko.

Read `PRODUCT_PLAN.md` first: its **Now** section at the top holds the status, the one work queue and what waits on Shiko; the rest is the design, the contracts and the record. Take the first queue item that has no open pull request, unless Shiko names another.

## The product rule above every other rule

**Never a false pass.**
- SHIP means every check that applies to the project ran against it and passed.
- A check that did not run is NOT_RUN, never passed.
- Every finding shows its evidence and a fix you can run.
- sdetkit does not change the user's project unless the user asks.

A change that makes sdetkit look better while breaking this rule is wrong, however good it looks.

## How to work

1. **One item per branch.**
   - Start each item on a new branch from an up-to-date `main`: `git fetch origin && git switch -c <type>/<short-name> origin/main`.
   - Never work on `main` directly.
2. **Before you change code,** prove the problem. Write a test that fails on main because of the problem, then make it pass with the fix.
3. **Keep the change to that one item.** No drive-by refactors, renames or formatting of unrelated files.
4. **Ask Shiko before you:**
   - commit, push or open a pull request (say what changed and how you verified it);
   - add a dependency;
   - change a CI workflow;
   - remove a command;
   - change a public page of the docs site.

   **Shiko alone merges.**
5. **To bring a branch up to date,** merge `main` into it. Never rebase a pushed branch, never force-push.
6. **Before you start,** check the open pull requests and branches (`gh pr list`, `git branch -r`) so you don't take an item someone else is on. Name the item in your PR title, for example `Q4: attack in the corpus`. Mark it in the queue and in section 6 of `PRODUCT_PLAN.md` in the same PR.
7. **When the item is done,** report in plain words:
   - what was wrong;
   - what you changed;
   - which test proves it;
   - the result of every check below.

## Verify before you say "done"

Run all of these on the branch and report their results:

```bash
bash scripts/bootstrap.sh && . .venv/bin/activate   # first time only
ruff check .
ruff format --check .
mypy src
python scripts/check_quality_truth_baseline.py
python -m pytest -q                                   # the full suite
```

**Then:**
- **Commit locally,** then run `python scripts/check_generated_artifacts_freshness.py` on the clean tree (see the traps below).
- **Run the full suite on Linux** (WSL or a Linux CI run) before asking for a push. Dozens of tests fail on Windows only, and a new failure can hide among them.
- **Compare with `main`:** a failure counts as yours unless it also fails on `main` in the same environment.
- **For a change to a verdict,** run the command on a real project too (a clone of one of the repositories in `tests/field_corpus/corpus.toml`) and show the before and after.

## Known traps in this repository

- **Goldens need a clean tree.** The real-repo golden check (`scripts/regenerate_real_repo_adoption_goldens.py --check`) runs `gate release` on `examples/adoption/real-repo`. With uncommitted changes, that release fails on the clean-tree check, which matches the golden by accident and hides real drift. Commit first, then run it.
- **Never run `regenerate_real_repo_adoption_goldens.py` without `--check`.** It writes this machine's commit SHA into the goldens.
- **A test that skips on a dirty tree never runs locally,** but runs in CI. `test_bootstrap_idempotency` is one.
- **`templates/ci` is a git symlink.** Archives made on Windows break `test_ci_templates_bootstrap`; that failure is environment-only.
- **WSL baseline: 8 tests fail there and pass in CI** (on main too):
  - `test_checks_registry` adaptive profile, `test_external_first_run_contract` (twice) and `test_maintenance_cli` fix mode;
  - `test_bootstrap_idempotency` (WSL's bare `python` is 3.10);
  - two `test_serve_api` timeouts and `test_shadow` `execute_shadow_profile_success`.

  A ninth failure there is worth checking against main.
- **CI's toolchains are newer than WSL's** (node 22+, recent Rust). A reader of tool output needs fixtures for the newest output formats.

## Never

- Commit to `main`, merge, force-push, enable auto-merge, or publish a release.
- Type, paste or store credentials, tokens or keys.
- Touch `.claude/worktrees/`. Those are other sessions' checkouts.
- Put a claim in the docs or a help text that the code does not do.
- Hide a failure by skipping, loosening or deleting a test.
