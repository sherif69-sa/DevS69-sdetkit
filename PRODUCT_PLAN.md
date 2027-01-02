# sdetkit product plan: every direction, one honest verdict

Written 2026-12-05. It draws on:
- a full read of the code (all 72 commands, about 110,000 lines);
- the whole docs site (160 pages);
- the field tests of 2026-12-04 on eight real repositories;
- the CHANGELOG and the last 25 merged PRs (#2572 to #2597).

The owner is Shiko. Every agent working on sdetkit reads this file and `AGENTS.md` before it starts.

**Start with [Now](#now-status-and-work-queue)** for the current work queue and decisions that need Shiko. The 2026-12-17 audit covered the plan, docs, workflows, market and front page. Sections 1 to 6 hold the design, contracts and record. Phases 0 and 1 are history. Check line numbers from `1c89631a` against current main before editing.

**In short.** sdetkit attacks a repository from every side that applies before it ships:
- its own checks, its tests, its code, its dependencies and its security;
- its install and environment, its CI failures and its flaky tests;
- later, the running app and the database.

It ends in one honest verdict (SHIP, REVIEW, NOT_RUN or NO_SHIP), every real problem with its evidence, a fix and a verify command, and a plain list of what was not tested.

The original December 5 audit counted about 10 real, 25 partial and 35 shallow commands, with seven paths to a false SHIP. See [current findings](#where-it-stands) for what remains open.

The order of work, so that every direction feeds one shared evidence contract:
- **Phase 0:** remove every false pass.
- **Phase 1:** fix the open field findings and hide what is shallow.
- **Phase 2:** build the front door that runs every attack.
- **Phase 3:** deepen each attack across languages.
- **Phase 4:** prove it with planted defects and real repositories.
- **Phase 5:** make the docs and releases trustworthy.
- **Phase 6:** attack the running app and the database when a customer asks.

The targets: release 2.1.0 ships the front door with zero false SHIP paths. Release 3.0.0 ships every repository-level attack, deep in Python, JavaScript/TypeScript, Go, Rust and Java.

---

<a id="now-status-and-work-queue-2026-12-17"></a>

## Now: status and work queue

**Checked 2027-01-01 against #2769 (`bd18153e`) for the 2.1.0 release.** Take the first queue item without an open pull request, unless Shiko names another. Record each completed item here and in [section 6](#6-status-board).

### Starting or resuming in Codex Cloud

1. Read `AGENTS.md`. Run `git status -sb` and `git rev-parse HEAD` in the repository. Preserve existing work. A saved environment can be older than GitHub.
2. When remote access is available, run `git fetch origin` and compare `git rev-parse origin/main` with HEAD. Review `git show origin/main:PRODUCT_PLAN.md` and `git show origin/main:AGENTS.md` before branching from `origin/main`. Check for work merged since the last plan edit with `git log --oneline "$(git log -1 --format=%H origin/main -- PRODUCT_PLAN.md)..origin/main"`. On an existing branch, inspect `git log --oneline HEAD..origin/main`.
3. Check `gh pr list --limit 100` and `git ls-remote --heads origin`. A single-branch fetch can leave `git branch -r` incomplete. Check the latest weekly result with `gh run list --workflow field-corpus.yml --branch main --event schedule --limit 1`. If access fails, report the checkout SHA and which checks were unavailable. Leave ownership and freshness unverified until confirmed.
4. Run the environment install script on first setup, when tools are missing or when `locks/`, `pyproject.toml`, `uv.lock` or `scripts/bootstrap.sh` change. It calls `bash scripts/bootstrap.sh`. Inspect any incomplete virtual environment first because bootstrap can replace it.
5. In a fresh shell use the saved environment's startup commands. The tests detect `VIRTUAL_ENV`, so put `.venv/bin` on `PATH` directly for cloud tests. Check `go version`, `python -m pip check` and `sdetkit --help`. Give Go subprocesses a writable `HOME`. Follow [AGENTS.md](AGENTS.md) for full verification.

### The finish line

By 3.0.0, on a public corpus of at least 30 real repositories in 7 languages (Python, JavaScript/TypeScript, Go, Rust, Java, C#, C++), each language with at least one known-bad commit, the released `sdetkit attack --profile release` matches the hand-checked verdict on every entry in a green weekly run on main. The planted matrix catches at least 90% of every category that applies, offline.

- **A false SHIP:** SHIP where a check that applies failed or did not run, or where the hand-checked verdict is not SHIP.
- **A false NO_SHIP:** NO_SHIP, or a blocker, on a project whose hand-checked verdict is SHIP.

Checkpoints:
- **2.1.0:** no known path to SHIP when nothing ran, and the corpus green.
- **2.2.0:** attack matches the corpus on 15 repositories in at least 6 languages.

### Where it stands

| Measure | Now | Source |
|---|---|---|
| Real-repository corpus | Fifteen repositories across Python, JavaScript (Node), Rust, Go, Java and C++. Eleven have a hand-checked SHIP, three require REVIEW and one is NO_SHIP. Q8 separately replays six regression pairs. | `tests/field_corpus/corpus.toml`, `expected/` |
| Latest weekly corpus run on main | All eight records matched in the [28 December run](https://github.com/sherif69-sa/DevS69-sdetkit/actions/runs/52315128953) at `a105f665`. That run covered `gate fast` and `doctor` before #2701 added both attack profiles. | `field-corpus.yml` |
| The front door on real repositories | Both profiles agree with hand review on 15 pins. The two Go order failures and skipped Java tests remain visible. A failing Go package blocks zek despite its seven passing tests. | [Verdicts and reasons](docs/field-corpus.md#the-corpus-today) |
| Reviewed findings | Both profiles retain the minor findings on attrs, HTTPX and Requests. The original scanner counts, doctor checks and hand verdicts are unchanged. | [Lane evidence](docs/lanes.md#code_security) |
| Planted matrix | 105 cases across five languages. The catalog expects 74 detections by default, nine more with Maven dependencies and seven more with online lookups. Fifteen cases remain gaps. | [Planted defects](docs/planted-defect-proof.md) |
| Lanes | 8 built: project_checks, test_strength, test_integrity, flakiness, code_security, dependencies, install (Python, npm, Rust), repo_health | `src/sdetkit/front_door/__init__.py` |
| Release | [v2.1.0](https://github.com/sherif69-sa/DevS69-sdetkit/releases/tag/v2.1.0) was published on 2027-01-01. The [installed wheel run](https://github.com/sherif69-sa/DevS69-sdetkit/actions/runs/53067385867) matched all eight expected decisions at the tagged revision. | [Public verification](docs/release-verification.md) |
| Trust signals | Scorecard 8.1 (2026-12-16); OpenSSF Best Practices passing (project 17932, 2026-12-10) | api.scorecard.dev, bestpractices.dev |

### The queue

The order: a red corpus or a known false verdict on main first, then false-SHIP paths, then measuring the front door on real repositories, then the release, then the lowest planted category counted offline, then the rest.

| # | Item | Done when | State |
|---|---|---|---|
| Q1 | **No SHIP when nothing ran.** `attack` with no lane that applies, or with a `--lane` that is not built (ci_failure, running_app, database), reads NOT_RUN and exits 2; the false-SHIP sweep runs `attack` and `attack --profile release` | `tests/test_front_door_attack.py` (the no-lane cases) and `tests/test_no_ship_on_the_planted_slice.py` pass | done: #2689 |
| Q2 | **Run the field corpus on changes that can affect verdicts.** Track weekly failures in a single issue and close it after recovery. | A dispatch on main and a matching pull request both pass the corpus check. | Done in #2690 and #2696. See [main](https://github.com/sherif69-sa/DevS69-sdetkit/actions/runs/49952557810) and [PR](https://github.com/sherif69-sa/DevS69-sdetkit/actions/runs/50089365533) runs. |
| Q3 | **One work order.** This section, and `AGENTS.md` pointing at it | agents start from the queue | done: #2691 |
| Q4 | **Measure both attack profiles on real repositories.** Record each decision, exit code, lane status and sorted rule IDs. Compare both profiles with the hand-checked verdict. | `tests/test_field_corpus.py` rejects a missing attack block or an unexplained discrepancy. | Done in #2701. Q13 resolves the recorded discrepancies. |
| Q5 | **No false NO_SHIP on healthy projects.** In repo_health, CI hygiene and missing governance files are at most minor. No CI at all is major. Code security treats SEC_EMPTY_EXCEPT, SEC_POTENTIAL_UNSAFE_WRITE, SEC_POTENTIAL_PATH_TRAVERSAL and SEC_HIGH_ENTROPY_STRING as minor and recognizes lockfile integrity hashes. The clean planted project runs only its tests in CI. | Check Click, uuid and Commander against their hand-checked verdicts. | #2692 corrected the two lanes. Q13 aligns both full profiles with hand review. The expected result for uuid is REVIEW because test order matters. |
| Q6 | **Detect weakened checks and keep reports outside the project.** For supported pytest edits, run the original tests on the changed code. A failure of the old tests on the new code triggers REVIEW when the edited expectations mask it. A weakened CI test step reads REVIEW or FAILED. | Regression tests cover both cases and the project tree stays clean. | Done. #2697 moved reports to the user cache, #2700 detects weakened CI and #2699 checks the original tests. |
| Q13 | **Match the hand-checked verdicts.** Review the remaining differences on attrs, HTTPX and Requests. | For each profile, match hand review or explain a genuine NOT_RUN with evidence. Guard every fix against a false SHIP. | Done for the eight current pins. #2734 corrected the attrs build, #2735 exposed the uuid panic, #2737 supplied histories and test tools, and #2741 checked Rust test order. The last three reviews now have call-specific evidence and a check for a single empty test log. Both profiles agree on all eight. |
| Q7 | **Release 2.1.0.** Correct the 2.0.0 changelog entries for the cockpit, verify change and MCP. Update the installation pins. Publish with provenance after the Phase 2 exit gate. | The installed 2.1.0 package reproduces the corpus verdicts. | Done. The [release workflow](https://github.com/sherif69-sa/DevS69-sdetkit/actions/runs/53116597497) published the owner-signed tag after protected approval. The public downloads matched the manifest. The [verification record](docs/release-verification.md) covers five installs and the limits of the evidence. The original PyPI description is frozen with the files. |
| Q8 | **Grow the corpus:** 15 repositories in 6 or more languages by 2.2.0, each ecosystem with one known-bad commit (its CI failed on a named test, and the next commit fixed it); 30 or more in 7 languages by 3.0.0 | `corpus.toml` | The matrix contains 15 repositories in six languages. The 2.2.0 source candidate is unpublished and still needs qualification. Verify the first expanded scheduled run before closing qualification. Qualification must reject matching records for an older wheel and incomplete distribution manifests. [Six offline regression pairs](tests/field_corpus/regressions/README.md) cover Python, Node, Go, Rust, Java and C++. Four repaired production behavior and two corrected test fixtures. The Java trial found that compiler setup could be mistaken for a regression and that ignored Maven failures could pass the matrix. The CTest trial exposed an empty run misreported as a pass by the gate and Doctor. Doctor now checks literal Maven quality goals in GitHub Actions, including a project default when the command supplies no goal. The mutation budget tests cover expiry before the first attempt and between attempts. The weekly matrix includes Apache Commons CLI. Its clean Maven install and four commands preserve the 916 executions and 61 skipped tests as REVIEW. UTF8-CPP runs seeded CTest orders. The fmt control verifies the repair of four failed precision cases. Gate and Doctor now honor literal Cargo workspace selections. Cargo workspace order checks now compare the selected packages and binaries on a pinned nightly toolchain. Mixed tests exercise Python, Node and Go in separate working directories. |
| Q9 | **Count the planted matrix honestly** offline and online per category. The release profile names unchecked pins and requires complete advisory evidence. | The proof page shows both counts. | Advisory evidence implemented for release checks. Network queries remain explicit under SECURITY.md. Only selected public corpus entries request OSV. License rechecks preserve the lookup mode and flag unresolved versions. npm lookups use exact names. A registry outage keeps confirmed local blockers visible. The proof page separates default, Maven and lookup cases by category. CI checks each expected result. Dependencies have the lowest expected coverage without lookups at 11 of 20. |
| Q10 | **One true front page.** Use the same pitch in the package, README, docs home and site metadata. Lead with a real `attack` result. Distinguish source features from the release, point to current evidence and explain what can edit files. | `tests/test_one_pitch.py` | Done. The README example checks the bundled project. Both pages link to the live corpus and planted proof. |
| Q11 | **Keep the docs and agent tools consistent with the code.** Generate the MCP tool list, keep one roadmap and remove unreferenced artifacts from `docs/artifacts` and `plans/*.json`. | The MCP tool list matches the server. Public page removals require Shiko’s approval. | Partial. #2698 added MCP attack and experimental labels. #2711 and #2712 updated the docs. #2703 cleaned the root and kept `ROADMAP.md` pointing here. The MCP and pytest guides now follow the cached replay path and project test selection. The `docs/artifacts` review remains open. |
| Q12 | **CI that guards the core and costs less:** the full suite on 3.11 and 3.13 too; the 45-minute slow-lanes job nightly and on a label; dependency auto-merge with a concurrency group; fewer duplicate workflows | the workflows' tests | Slow lanes landed in #2717 and dependency concurrency in #2695. The cassette alias test now restores the real helpers before the next test runs. The default suite runs on 3.11 and 3.13 alongside 3.12 coverage. The fast jobs fetch the PR merge commit’s parents for the changed-file gate. CI requires a full release version beside each pinned action. Workflow consolidation remains open. |

**Q12 dependency refresh (#2764).** A lock export can undo some or all requested changes. Check the original Python pins and their environment markers after export. A refreshed branch must run again on its new revision before this workflow can request auto-merge.

**Q8 Java setup and test evidence.** On [Commons Lang](https://github.com/apache/commons-lang/commit/ccd181e1ec1903807e35ea24c0a52d63eda410d6), the published 2.1.0 gate reported REVIEW with 112,778 passes and 29 skips using a full JDK. A JDK without release 8 support failed before running a test. Report NOT_RUN for that setup failure. Preserve real compiler and test failures even if Maven exits zero. The 628-case `TypeUtilsTest` replay found both regressions in the parent and retained the skip on each revision. Qualifying the entire project for both profiles remains open.

**Q8 corpus scope.** The new pins cover a Maven project, a CMake project, Go projects with GitLab CI and Jenkins configurations, and a second Rust crate. Running their commands on Linux does not establish that an external CI service ran. The mixed project and Cargo workspace trials below supplement the weekly pins.

**Q8 mixed suites.** The [three-language trial](https://github.com/CeerDecy/novita-ci-demo/tree/f4823ee9868e67c37719a56fe71b95b0bf8c0306) exercised all 14 upstream tests across separate Python, Node and Go directories. The [Open Location Code](https://github.com/google/open-location-code/tree/448c1cb287d259c30c453474383a31467b632ac6) control used upstream Python and Go tests plus a Node adapter over the shared CSV vectors. The order lane previously missed both the JavaScript and Go defects when pytest passed. The control exercises three individual changes to the validity rule and a clean revision. It covers a selected subset of the repository. The upstream Bazel and browser configurations remain outside this comparison.

**Q8 Cargo workspace order.** Outside the weekly matrix, [ffpix](https://github.com/word-sys/ffpix/tree/487a3cdb9e9cc6c02e8d410852409412fc4829fe) exercised 73 tests in three binaries across two crates. One seven-run comparison passed. Another found four failures of the same concurrent cache test and reported REVIEW. The test also failed in three of 30 isolated repetitions. The evidence establishes intermittency without attributing it to execution order. Keep this pin out of the recurring comparisons until there is a stable expectation.

**Q8 CTest execution.** In a reduced CMake project, CTest in the build directory returned 8 for a failing binary. Running it from the root found no tests and used to produce SHIP. The gate and Doctor now keep literal workflow directories and require actual results for every CTest invocation. On [TinyXML-2](https://github.com/leethomason/tinyxml2/commit/8224e427b655b83dae5e2298f1e6919523a78737) each tool ran four preconfigured builds with 528 checks passing per build. Clean configuration and selection of the other project checks remain open. The weekly C++ check uses UTF8-CPP instead. It exercises a fresh out-of-tree build and two CTest selections, including seeded test orders.

**Q8 Maven quality configuration.** The [Commons CLI workflow](https://github.com/apache/commons-cli/blob/d74613321325f6081fa0206c4ab608ab65d80e2e/.github/workflows/maven.yml) passes options to Maven. Its [POM](https://github.com/apache/commons-cli/blob/d74613321325f6081fa0206c4ab608ab65d80e2e/pom.xml) supplies the Checkstyle goal. Doctor recognizes that configuration without counting comments, printed commands or a default overridden by an explicit goal. This is a configuration check only. A claim that a job ran or passed still requires execution evidence. Inherited or dynamically computed goals need review.

**Q8 Go setup.** In the Go YAML trial, disabled module lookup prevented two nested packages from building. The default Go reader now reports that specific setup failure as NOT_RUN. The projects in the weekly matrix are unchanged.

**Q7 signed release tags (#2769).** Verify the event tag against the repository owner’s registered SSH signing keys before building. Require complete gate and Doctor evidence from each installed wheel job before attestation. Keep environment protection and approval separate.

**Q7 maintenance warnings.** Reproduce the eight fixture warnings in #2592. Check the same command arguments and qualified names, generate the sample checksum at runtime, and validate the recorded report path. Require both planted warnings to remain visible and verify the zero-warning maintenance threshold.

**Q7 corpus installation.** Give pip the verified wheel’s file URL and SHA-256 so it rejects a replacement between verification and installation. Keep the separate check of the installed distribution and imported package.

**Q7 package verification.** The installed 2.1.0 candidate reported no changes for an empty project because it lacked all eight repository preset files. The fix in #2763 includes the full preset and checks the files written by the installed CLI against the source templates. The release workflow checked the installed package again.

**Q7 pytest subtests and release evidence.** Compare individual pytest subtests in Doctor and change verification, including children missing after a change. Keep strict JUnit totals. Require passing records for the Windows drive-path case and the six network cases without separate execution evidence. The merged revision was requalified.

**Q7 installed integration tests.** Run the installed hook after building a wheel. Keep the checkout off the sample project's Python path and the outer test runner's options out of the GitLab and Jenkins fixtures. Build each template in a separate directory, give Doctor a known project interpreter, and keep the parent virtual environment and JUnit path out of nested test runs. A passing fixture must still return SHIP, a broken test NO_SHIP and a missing environment NOT_RUN.

**Q8 Maven trial.** Apache Commons CLI exposed two ways for Maven to exit successfully without a passing suite. The reader in #2761 checks Surefire totals in `gate fast` and `doctor`. Missing execution gives NOT_RUN, ignored failures give NO_SHIP, and partial skips or retries require REVIEW. Release checks rerun Maven when cached totals, commands or verdicts are missing or inconsistent. The Commons CLI pin now exercises the clean install and compares both profiles with that review.

**Flakiness on main.** [#2709](https://github.com/sherif69-sa/DevS69-sdetkit/pull/2709) covers hangs and skipped tests in shuffled runs. If all shuffles skip every test or return no results without timing out, report NOT_RUN. If one otherwise passing order skips a test that the other runs completed, report REVIEW. Replay order-dependent failures with the full suite and the original seed. #2710 preserves project test selection and keeps replay files outside the project.

**Deferred beyond 2.1.0.** new lane breadth (more install ecosystems after #2688, Maven look-alikes, sdetkit's own vulnerability tables), Phase 6, the attack composite action and the Marketplace and MCP registry listings. Visibility before correctness would advertise known false verdicts.

### Waiting on Shiko

1. **Marketplace listing.** Decide whether to list the action separately. The signed 2.1.0 release, protected PyPI deployment and release immutability are complete.
2. **The exit code of `gate fast`'s "nothing to check" NOT_RUN:** 2, like attack (recommended), or 0 as today. It affects the pre-commit hook on new repositories.
3. **Agent permissions.** Decide whether agents should open PRs and enable squash auto-merge by default. The current rules in `AGENTS.md` apply pending that decision. Shiko retains control of releases, dependencies, command removal, branch protection and repository settings.
4. **The languages in the goal:** keep C# and C++ (then their planted matrices and corpus entries), or narrow to five.
5. **Repository settings:** the empty wiki and a social preview image. Done on 2026-12-17 with Shiko's yes: the About text and topics, and merged branches delete themselves (173 old ones removed). The profile README's flagship text waits for his merge (sherif69-sa/sherif69-sa#11).
6. **Branch protection.** Decide whether to replace the bridge-fed `ci` with the aggregator and remove maintenance-autopilot from required checks. Field corpus now runs on selected paths. Requiring it on every PR would block changes outside those paths.
7. **Removals:** the kvcli, apigetcli and sdetkit-test-bootstrap-* scripts, the telegram and whatsapp extras, the running_app and database lane ids, and the experimental commands that feed no lane.
8. **Deleting public docs pages:** the competing roadmaps, business_execution and the duplicate start pages.
9. **A second reviewer** (Scorecard's Code-Review check), and PyPI's "Development Status" at "4 - Beta" until 3.0.0.

---

## 1. What sdetkit is meant to be

### 1.1 One sentence

sdetkit attacks a project before it ships, from every direction that applies. It tells you one honest verdict, every real problem with its fix, and what nobody tested.

It uses proven engines where they exist, and its own code where it is stronger.

### 1.2 What one run gives

| Output | What it is | Where it comes from today |
|---|---|---|
| Verdict | SHIP, REVIEW, NOT_RUN or NO_SHIP, from `build_verdict` and the checks that really ran | `gate`, `doctor` and `verify change` already share it |
| Findings | Ranked blocker, major or minor. Each has a file and line (or a package or a command), evidence, a fix command and a verify command | doctor's prescriptions, `verify change` reasons |
| Not tested | Each attack that could not run here, why, and the command that would make it run | NOT_RUN reasons in `gate` and `doctor` |
| Bugs your tests would not catch | Surviving mutants, each with its file and line | `changed_mutation.py` inside `verify change` |
| Artifacts | JSON (`sdetkit.verdict.v1`), a Markdown summary, a PR comment, a signed attestation | Each command makes its own today; not yet combined |

### 1.3 What a company buys

"Before we released, sdetkit attacked our product the way a hostile tester would, in every language we use. It told us what is broken, what is weak, how to fix each one, and what nobody tested."

The run takes minutes, on the company's own machine or CI, and their code never leaves them.

### 1.4 The three promises (never traded away)

1. **Never a false pass.**
   - SHIP means every check that applies to this project ran against it and passed.
   - A check that did not run, or could not run, is NOT_RUN. It never counts as passed.
2. **Real problems only.**
   - Every finding names a file and line, a package or a command, and shows the evidence.
   - It comes with a fix and a command that proves the fix.
   - A finding that cannot meet that bar is not shown as a problem.
3. **Hands off the customer's project.**
   - sdetkit does not change the project unless the user asks for a fix.
   - Its output goes outside the project, or to one place the user chose.

---

## 2. Where we are (2026-12-05)

About **10 of the 72 commands are real**: they run real checks and catch real problems. About **25 are partial**: real, but narrow, mostly Python only or simple pattern matching. About **35 are shallow**: a big name over small logic.

### 2.1 The real core: keep it and make it deeper

| Command | What it really does |
|---|---|
| `gate fast` | Runs the project's own ruff, ruff format, mypy and pytest in the project's own environment, only where the project configures them. Also runs package.json lint, format and type scripts, and Go, Rust, Java, .NET, C++ and JS test suites. NOT_RUN when a tool is missing. |
| `gate release` | `doctor --release`, the security scan and `gate fast`, combined into one verdict. |
| `doctor` | Turns tool output into file:line findings, each with a fix command and a verify command. Reads JS, Rust and Go test output. |
| `verify change` | The deepest code in the repo. Clones the project, runs the tests at base and head, catches weakened tests, measures coverage of the changed lines (coverage.py, istanbul, lcov, JaCoCo, go cover), plants bugs in the changed lines (mutation, `changed_mutation.py`) and writes a signed attestation. |
| `flake-hunter` | Reruns the tests with different hash seeds to catch flaky ones. |
| `triage-ci`, `investigate failure` | Finds the first real failure in a CI log, across many ecosystems. |
| `adoption-surface` | Maps languages, test commands and CI systems. `gate` builds its suite list from it. |
| `prune`, `verify-mocks` | AST checks for tests that assert nothing, unused fixtures and broken mocks. |
| `polyglot` | Runs the test tools of 4 ecosystems. It has a false PASS (Phase 0.5). |
| `bisect` | Checks each commit in its own git worktree. It can blame the wrong commit (Phase 0.9). |
| Field corpus | Every Monday, CI runs sdetkit on 8 real repositories at fixed commits and fails if a verdict changes (`docs/field-corpus.md`). The recorded verdicts: click, httpx, commander, semver and uuid read SHIP; attrs and typer read NO_SHIP (a failing pytest; typer's is very likely false, item 1.12); requests reads NOT_RUN (ruff is not installed). The expected records come from the workflow's own run of 2026-12-07. |

### 2.2 Commands that print a false SHIP (Phase 0 fixes them first)

These break promise 1. Each one was seen on a scratch project with a planted failing test. The first row was checked again on 1c89631a: `gate fast` reads NO_SHIP, and cockpit, radar and scan read SHIP 100/100.

| Command | What is wrong | Where |
|---|---|---|
| `cockpit`, `radar`, `scan` | Print SHIP 100/100 where `gate fast` says NO_SHIP. They run only `doctor --checkup`, never the tests. The "mutation engine active" panel is a fixed dict. | `cockpit.py` ~766-777 (mutation dict), ~796-814 (verdict) |
| `release-room dossier` | Uses the cockpit verdict, so it prints SHIP 100/100 too. | `release_room.py` ~286-310 |
| `ship` | Runs `gate fast` with `--skip ci_templates,pytest,tests`, so a failing test can ship. Its risk tier is the number of uncommitted files times 5%. | `safety_gate.py` ~524 |
| `boost` | Its security check returns nothing (a stub), and it prints SHIP at a score of 85 or more. | `boost.py` ~147-148, ~182-184 |
| `polyglot` | PASS when one suite passes and the other languages' tools are unavailable. | `test_bootstrap.py` ~460-468 |
| `advise` | Printed SHIP with no log on a failing project. Keyword matching turns a plain `KeyError` into a BLOCKER. | `investigate.py` ~959-963 |
| `heal`, `auto-fix` | The default "dry run" runs `ruff --fix` on the real files and then restores them. The restore can change LF line endings to CRLF. | `auto_fix.py` ~400-420, ~111-117 |

`bisect` prints no SHIP, but it can blame the wrong commit, which breaks the same promise. See Phase 0.9.

### 2.3 Built around sdetkit's own repository, not a customer's

- `doctor --repo` demands `ci.sh`, `quality.sh`, `security.sh` and `scripts/check_repo_layout.py`.
- The doctor checkup runs `pip check` in sdetkit's environment (finding #3).
- `readiness` wants `QUALITY_PLAYBOOK.md` and 250 test scenarios. `review` told a small project to "expand test scenarios from 4 to at least 250".
- `maintenance` requires 22 workflow files that only sdetkit has.
- `ci` checks sdetkit's own templates and always fails on outside repos.
- `boost` says NO-SHIP for any repo without `.github/workflows`, so GitLab and Jenkins repos fail.
- The `security.yml` that `init` writes is one `echo` line, yet it satisfies doctor's CI security check.

### 2.4 Shallow commands (Phase 1 hides them)

These mostly re-read other commands' JSON, check that files exist or print fixed text:
- `kv`, `trend`, `slo`, `shadow`, `serve`, `inspect-compare`, `inspect-project`, `readiness`, `adaptive`, `ci`, `review`, `index`, `kits`
- `intelligence` (except `upgrade-audit`), `integration`, `forensics`, `contract`, `example`, `notify`
- `release`, `evidence`, `report`, `mission-control`
- `adoption-proof-recommendations`, `adoption-repo-topology`, `fit`, `adoption`, `dev`
- the Phase 0 commands until they earn their place back: `cockpit`, `radar`, `scan`, `ship`, `boost`, `advise`, `release-room`

Many overlap:
- Six commands parse a saved failure log.
- Five chain doctor, gate fast and security.
- `heal` and `auto-fix` are one module, exposed four times.
- Two secret scanners use different patterns.
- `verify` re-exposes 20 other commands.

### 2.5 Weak for "every language"

- **The security scan is Python only.** Its text scan skips `.js`, `.ts`, `.go`, `.rs`, `.java` and others (`gates/security_gate.py` ~52-64, `TEXT_EXTENSIONS`), so a planted AWS key in a JS file was not found.
- **Small lookup tables:**
  - The offline vulnerability list has 3 packages.
  - The typosquat list has 9 names.
  - The license table has 45 names.
  - `provenance` writes no SBOM, despite its help text.
- **Other languages are run, not checked.** Outside Python, `gate fast` runs the test suites and JS scripts but no linters or type checkers: no `go vet`, `cargo clippy` or `cargo fmt --check`.
- **flake-hunter never shuffles test order.**
- **Several commands use sdetkit's own Python** instead of the project's: `perf`, `polyglot`, `shadow` and `maintenance`.

### 2.6 The docs site

- **Versions contradict each other.** The home page installs 2.0.0, but Install, Quickstart, the FAQ and other pages still pin 1.2.0, and the FAQ calls 1.2.0 the latest.
- **Counts contradict each other.** MCP tools are given as 6, 17 or 29 (the code has 30). The command count is 40, 46 or 73.
- **The safety story contradicts itself.** One page says sdetkit "never applies" anything, while other pages show `auto-fix --apply` and `heal`.
- **Too much that no buyer needs.** Six command-tier schemes and three or four roadmaps disagree. Internal notes are published (nav cleanup, telemetry proposal, star KPIs).
- **Padding.** The business pages repeat text: 48 identical lines on one page, 52 identical weekly blocks on another.
- **No customers yet.** The adoption walkthroughs are unlabelled hypotheticals.

### 2.7 Trust signals

- **OpenSSF Scorecard: 7.9** then; 8.1 on 2026-12-16. About 8.7 is reachable after more signed releases.
- **The OpenSSF Best Practices badge** needed Shiko to register at bestpractices.dev; it is passing since 2026-12-10 (project 17932).
- **Code-Review and Contributors** need a second person reviewing PRs.

---

## 3. The target shape

### 3.1 The twelve directions

Every direction is a lane. Every lane returns the same record shape (3.4), so the front door can merge them. No lane may return its own private "score" or "pass" that bypasses `build_verdict`.

| # | Direction (lane id) | What it proves | Engine | Today (main, 2026-12-05) | Target |
|---|---|---|---|---|---|
| 1 | The project's own checks (`project_checks`) | The project's configured lint, format, types and tests pass in its own environment | The project's tools, through `gate fast` | Deep in Python. JS/TS lint, format, types and tests run (#2591). Go, Rust, Java, .NET and C++ suites run | Add `go vet`, `gofmt`, `cargo clippy`, `cargo fmt --check`, Gradle and Maven checks |
| 2 | Test strength (`test_strength`) | The tests would catch a planted bug in changed or risky code | Own engine, `changed_mutation.py` | Only inside `verify change --mutate`, changed lines only | Its own attack, with a "risky files" mode for whole-repo runs |
| 3 | Test integrity (`test_integrity`) | A change did not remove, empty, skip, rename away or configure away tests, or lower thresholds | `verify change` | Real across pytest, vitest, jest, `node --test`, `go test`, Maven and Gradle | Keep; feed it into the combined report |
| 4 | Flakiness (`flakiness`) | Tests pass whatever the order, seed and repetition | flake-hunter plus each runner's own shuffle | Seeds only; never shuffles order | Order shuffle per runner (pytest-randomly, `go test -shuffle=on`, `jest --randomize`) |
| 5 | Source code security (`code_security`) | No secrets in any file or in git history; no dangerous code patterns in any language | gitleaks and Semgrep CE (optional engines) plus sdetkit's own Python rules | Python only. `TEXT_EXTENSIONS` skips `.js`, `.ts`, `.go`, `.rs`, `.java`. Two secret scanners with different patterns | One scanner, every text extension, git history; engines optional, NOT_RUN when missing |
| 6 | Dependencies (`dependencies`) | No known vulnerabilities, no disallowed licenses, no look-alike names; an SBOM written | The OSV database (optional engine) plus sdetkit's own tables | 3-package vulnerability list, 9 typosquat names, 45 licenses, no SBOM | The offline OSV database, a CycloneDX SBOM, larger tables, every lockfile format |
| 7 | Install and environment (`install`) | A fresh clone installs from the lockfile into a clean environment and its tests pass | The field corpus's install logic | Corpus only (weekly CI) | Offered to users, with a throwaway venv or container |
| 8 | CI failures (`ci_failure`) | A CI log reduces to its first real failure, with the exact command to re-run it | `triage-ci`, `investigate failure` | Real across many ecosystems; six commands overlap | One implementation, one entry point |
| 9 | Repository health (`repo_health`) | Lockfiles, CI presence, a clean tree, tooling, release metadata | `doctor`, `doctor --release` | Real; some checks assume sdetkit's own layout | Remove the sdetkit-only assumptions (Phase 1.9) |
| 10 | The running app (`running_app`) | Start the app and fuzz its API from its OpenAPI spec | Schemathesis (optional) | Not built | Phase 6, when a customer asks |
| 11 | The database (`database`) | Migrations up, down and up again on a throwaway database; schema drift | The project's migration tool in a container | Not built | Phase 6, when a customer asks |
| 12 | Fix suggestion (`fix`) | Every finding carries a fix command and a verify command | doctor's prescriptions, `diagnose run --prove` | Python first | Every phase extends it to the lane it deepens |

**`fix` is not a lane that runs on its own.** It is the `fix` and `verify` fields every finding carries (3.4). So eleven lanes run: nine at the repository level, plus `running_app` and `database` once they are built.

### 3.2 The engine rule

sdetkit runs a proven external engine when it is installed. When it is missing, sdetkit prints the install command and reads NOT_RUN for that attack, never passed. `gate fast` already works this way for ruff and mypy.

Licenses of the engines named here:
- gitleaks: MIT.
- Semgrep CE: LGPL-2.1, run as a separate program.
- OSV-Scanner: Apache-2.0; works offline from a downloaded database.
- Schemathesis: MIT.

**Dependencies need Shiko's yes.** Every engine stays optional. None becomes a hard dependency without his approval.

### 3.3 The combination rule

The front door merges the lane records with these rules, in this order:

1. Any lane that **failed** (a check in it failed, or it has a blocker finding): **NO_SHIP**.
2. Otherwise, any lane that could not run: **NOT_RUN**, listing every such lane and its setup command.
3. Otherwise, any lane that reads **review** (weakened tests, surviving mutants above the configured tolerance, major findings): **REVIEW**.
4. Otherwise: **SHIP**.

**How NOT_RUN ranks.** NOT_RUN always outranks SHIP. It never outranks NO_SHIP, because a real failure is more useful than a missing tool.

This is the order `combine_verdicts` already uses (`verdict.py` ~27: NO_SHIP, then NOT_RUN, then REVIEW, then SHIP). It matches #2594 (a release step that could not run reads NOT_RUN, not NO_SHIP) and #2586 (a check that could not run fails doctor and gate fast alike).

### 3.4 Shared contracts every lane must obey

These hold every lane together. Phase 0.10 adds them, and Phase 2 runs them on every PR. Every later lane must conform before it enters the front door.

**Lane record (`sdetkit.lane.v1`)**

| Field | Type | Rule |
|---|---|---|
| `lane` | string | One of the eleven running lane ids in 3.1 |
| `status` | enum | `passed`, `failed`, `review`, `not_run` |
| `not_run_reason` | string or null | Required when `not_run`: a plain sentence plus `setup_command` |
| `tool_runs[]` | list | For each tool: command, cwd, rc, duration, stdout and stderr paths, and the interpreter (the project's, never sdetkit's) |
| `findings[]` | list | See the finding record below |
| `evidence_dir` | path | Where the raw outputs live, outside the project tree |
| `engine` | object | `name`, `version`, `installed` (bool), `install_command` |

**Finding (`sdetkit.finding.v1`)**

| Field | Rule |
|---|---|
| `severity` | `blocker`, `major` or `minor` |
| `location` | `{file, line}`, `{package, version}` or `{command}`; never empty |
| `message` | The tool's own words first, then sdetkit's reading |
| `evidence` | Quoted output, a comparison (expected, got) or a mutant diff |
| `fix` | A command or a one-line edit; may be null only for `minor` |
| `verify` | A command that fails now and passes once fixed; required when `fix` is set |
| `rule_id` | A stable id, so the field corpus can diff on it |

**Verdict (`sdetkit.verdict.v1`)**
- It already exists.
- Extend it with `lanes[]` (the lane records), `not_tested[]` (derived from the `not_run` lanes) and `surviving_mutants[]`.
- Adding fields keeps v1. Bump to v2 only if a field changes meaning.
- **Reading it today:** in `gate fast`'s JSON, `verdict` is this object (`gates/gate.py` ~1008, ~1028), so read `["verdict"]["decision"]`. Some older commands, cockpit among them, print a plain string. New code reads either through `verdict_from_output` (`verdict.py`).

### 3.5 The conformance test

One test module, `tests/test_lanes_contract.py`, loads every registered lane and runs it on three fixture projects: a clean one, one with a planted failure, and one with a tool missing. It asserts:
- exactly one of the four statuses;
- a `not_run` lane has a setup command;
- every finding has a location and evidence;
- no lane ever returns `passed` with zero tool runs.

A new lane must pass this test before it can be registered. This test is what stops the next false SHIP from being born.

### 3.6 The front door and the main help

**The front door.** One command runs every lane that applies and writes one report. Its name is Shiko's choice; the working name is `sdetkit attack`.

**The main help lists about 10 commands:**
- the front door
- `gate fast`, `gate release`
- `doctor`
- `verify change`
- `investigate` (including `triage-ci`)
- `flake-hunter`
- `security`
- `mcp`
- `experimental`

**Everything else** moves under `sdetkit experimental <command>` (hidden from the main help, marked experimental in its output) or is removed. Shiko approves the list first.

### 3.7 The report

1. The verdict, from `build_verdict` and the checks that really ran.
2. Problems ranked by risk (blocker, major, minor). Each has its evidence, its fix and its verify command.
3. **Not tested:** each lane that could not run here, why, and its setup command.
4. **Bugs your tests would not catch:** the surviving mutants, each with its file and line.
5. Formats:
   - JSON (`sdetkit.verdict.v1` with `lanes[]`)
   - a Markdown summary
   - a pull request comment through the GitHub Action
   - a signed attestation
   - HTML only if a customer asks

### 3.8 The planted-defect matrix: proof that it catches everything

"It catches every real problem" has to be a number, not a slogan.

**What it is.** `tests/planted/` holds one minimal repository per language: Python, JS/TS, Go, Rust and Java. Each gets one planted defect per lane:
- a failing test;
- a failing test hidden behind a test-loading error;
- a weakened assertion, a skipped test and a lowered threshold;
- a test that fails only in another order;
- a secret in a file, and a secret in git history;
- a vulnerable dependency pin, a look-alike package name and a disallowed license;
- a lockfile that breaks a fresh install;
- a lint error and a type error;
- a surviving mutant.

**How it runs.** CI runs the front door with `--profile release` on each repository. It asserts the expected finding `rule_id` appears and the verdict is NO_SHIP or REVIEW, as specified.

**The result** reads "caught X of Y planted problems, by category, with 0 false SHIPs". It runs weekly next to the corpus, and the numbers go on the proof page. A catch rate that goes down fails the job.

**The first slice** (one failing test, one secret, one missing tool) is built in Phase 0.8.

### 3.9 The quality bar (Shiko, 2026-12-09)

sdetkit is a real product in every part, not a demo. Every change is measured against this bar, and each rule is enforced by a test, not by intent.

**Strict verdicts**

1. **No SHIP without proof.** A SHIP names the tool runs behind it: commands, exit codes, test counts. A SHIP with no tool run behind it is a bug, and the lane contract rejects it (`passed` already needs a tool run; the combined verdict will too).
2. **A strict release profile.** `sdetkit attack --profile release` cannot read SHIP unless every lane that applies ran. A lane that could not run makes it NOT_RUN, never SHIP.
3. **The planted-defect matrix is a hard gate.** A lane registers only once it catches its planted defects (3.8). The catch rate is published and can only go up, in all five languages.
4. **Nothing passes quietly.** A missing tool, a skipped step or an unreadable report is NOT_RUN with the reason and the setup command, never silence.

**Design**

5. **One contract.** Every lane goes through the record shape (3.4) and the conformance test (3.5). `sdetkit.verdict.v1`, `sdetkit.lane.v1` and `sdetkit.finding.v1` get published JSON Schema files, and every output is validated against them in tests.
6. **One CLI style.** The same flags everywhere (`--root`, `--format`, `--out`), the same exit codes (0 SHIP, 1 REVIEW, 2 NO_SHIP or NOT_RUN), help text that says only what the code does (1.11), and command docs generated from the parsers so they cannot drift.
7. **A small surface.** The main help lists 3.6's commands. Experimental commands and old names leave after one release, unless 3.10 finishes them first.

**sdetkit holds itself to the same bar**

8. **Dogfooding.** `sdetkit attack` runs on every sdetkit pull request, as a required check, through the GitHub Action.
9. **Every CI check that guards main is required,** including the wheel qualification (a failing one let a broken change into main on 2026-12-09, fixed by #2633).
10. **sdetkit's own core is mutation-tested:** `verdict`, `lanes`, `change_verifier` and the front door. Its tests must catch planted bugs too.

### 3.10 Finish or retire: nothing stays a toy

Every feature that exists is either finished to the bar in 3.9 or retired. "Finished" means: it does what its help text says, in every language it claims, with a planted defect it catches and a test that proves it. The list, from 2.1, 2.5, 3.1 and the planted matrix (3.8):

| Part | Today | Finished means |
|---|---|---|
| `code_security` | Every text file (#2632), Python code rules only, files only | Secrets in git history; dangerous patterns for JS/TS, Go, Rust and Java; gitleaks and Semgrep optional, NOT_RUN when missing |
| `dependencies` | 3-package vulnerability list, 9 look-alike names, a license table with no copyleft package, no SBOM | The offline OSV database, larger look-alike and license tables (copyleft included), a CycloneDX SBOM, every lockfile format; vulnerabilities move here from `code_security` |
| `project_checks` | Lint and types only in Python | `go vet`, `gofmt`, `cargo clippy`, `cargo fmt --check`, Gradle and Maven checks |
| `test_integrity` | Real in seven runners; missed a loosened assertion (#2643) | Every weakening in 3.8 planted and caught, in every runner it supports |
| `test_strength` | Only inside `verify change --mutate`, changed lines only | Its own lane, and a "risky files" mode for whole-repo runs |
| `flakiness` | flake-hunter reruns with seeds, never shuffles order | Order shuffle per runner (pytest-randomly, `go test -shuffle=on`, `jest --randomize`) |
| `install` | Field corpus only | A lane: a fresh clone installs from the lockfile in a throwaway environment and its tests pass |
| `ci_failure` | One parser, one entry point (#2631) | A lane, when a log is passed to `attack` |
| `repo_health` | Real; readiness, `ci` templates and boost still assume sdetkit's layout (1.9) | No sdetkit-only expectation anywhere |
| Commands that use sdetkit's own Python | `perf`, `polyglot`, `shadow`, `maintenance` | The project's interpreter, as `gate fast` and `doctor` use (1.5) |
| The 64 experimental commands | Hidden and stamped (1.8, 1.11) | Each one either finished to this bar and back in the main help, or retired after one release with Shiko's yes per command |

The order follows the planted matrix: the next part to finish is the one whose planted defect is not caught yet.

---

## 4. The road, in order

Each phase ends with an exit gate that must pass before the next phase starts. The week estimates assume Shiko plus coding agents working in parallel on separate branches under `AGENTS.md`. They are estimates, not commitments.

### Phase 0: remove every false SHIP (now, about 1 to 2 weeks)

This starts in the week of 2026-12-07. Shiko chose it on 2026-12-05. Nothing else ships until it is done.

Each item gets its own branch and PR, titled `Phase 0.n: ...`, and a test that fails on main and passes with the fix.

**0.1 cockpit, radar, scan** (branch `fix/cockpit-false-ship`)
- **Wrong:**
  - They print SHIP 100/100 where `gate fast` reads NO_SHIP. They run only `doctor --checkup`, never the tests.
  - The mutation panel is a fixed dict that reads `"status": "active"`.
- **Fix:**
  1. The verdict comes from the same plan `gate fast` runs, fed into `build_verdict`. Run it, or read its artifact when that is for this exact commit and tree. If a quick mode skips the tests, the tests step is `not_run` ("skipped by --quick") and the verdict is NOT_RUN, never SHIP.
  2. Delete the fixed mutation dict. Until Phase 3 makes mutation its own lane, the panel reads `{"status": "not_run", "not_run_reason": "mutation runs inside verify change --mutate; run it against a base to fill this panel"}`.
  3. radar and scan use cockpit's verdict record. They do not compute their own.
  4. No score above the verdict: 100/100 next to NO_SHIP is not allowed. Derive the score from the findings, or drop it.
- **Proof:** the test below.
  - On main at 1c89631a, all four cases fail for the right reason: three print SHIP while `gate fast` reads NO_SHIP, and the panel reads `active`.
  - The planted project has no `[project]` table on purpose. With one, `gate fast` reads NOT_RUN ("planted is not installed"), and the test would fail for the wrong reason.
- **Real repository:**
  - Run `cockpit --format json` on attrs at its corpus pin, before and after the fix. It reads NO_SHIP from a failing pytest in `tests/field_corpus/expected/`. Show both verdicts in the PR. typer also reads NO_SHIP, but that verdict is very likely false (1.12).
  - Not requests: it reads NOT_RUN there.

The test is `tests/test_cockpit_verdict_truth.py`, merged in #2607. (A copy of it stood here and had drifted from the real file.)

**0.2 release-room dossier**
- **Wrong:** it inherits cockpit's false verdict.
- **Fix:** it uses the 0.1 verdict record.
- **Proof:** its own test: the same planted project reads NO_SHIP.

**0.3 ship**
- **Wrong:**
  - It runs `gate fast --skip ci_templates,pytest,tests`.
  - Its risk tier is the number of uncommitted files times 5%.
- **Fix:**
  - Remove the skip, or never print SHIP: at most REVIEW, with "tests not run" as the reason.
  - Base the risk tier on the findings and the diff against the base branch, or remove it.
- **Proof:** a planted failing test cannot ship.

**0.4 boost**
- **Wrong:**
  - Its security check is a stub.
  - It prints SHIP at a score of 85 or more without running the tests.
- **Fix:**
  - boost is a risk ranking, not a gate. It prints no SHIP and no NO-SHIP.
  - The security check calls the real security scan, or is removed.
- **Proof:** on a planted secret and on a planted failing test, boost prints no SHIP.

**0.5 polyglot**
- **Wrong:** PASS when one suite passes and the other languages' tools are missing.
- **Fix:** a language whose tool is missing reads `not_run`, and the overall result is NOT_RUN, unless something failed (then FAIL).
- **Proof:** a Python-only toolchain on a Python and Go fixture reads NOT_RUN.

**0.6 advise**
- **Wrong:**
  - SHIP with no log.
  - A keyword match turns a plain `KeyError` into a BLOCKER.
- **Fix:**
  - No log or other evidence reads NOT_RUN.
  - Severity comes only from parsed structure, never from a keyword.
- **Proof:** a run with no log reads NOT_RUN, and a `KeyError` in a passing log is not a blocker.

**0.7 heal, auto-fix**
- **Wrong:**
  - The "dry run" runs `ruff --fix` on the real files, then restores them.
  - The restore can flip LF to CRLF.
- **Fix:**
  - The dry run works on a throwaway copy, the same pattern as `diagnose run --prove`.
  - Any restore writes back the exact original bytes.
- **Proof:** the working-tree hash is identical before and after a dry run, on LF and CRLF fixtures.

**0.8 The sweep and the first planted slice**
- Find every place that prints SHIP. Each must come from `build_verdict` with the checks that ran.
- Build the first slice of the planted-defect matrix (3.8): one failing test, one secret, one missing tool.
- Add one contract test that runs every verdict-printing command on that slice and asserts none of them says SHIP.

**0.9 bisect**
- **Wrong** (seen in the code, `flake_hunter/flaky_bisect.py`; reproduce it first):
  - A commit where the test file does not exist yet reads "broken" and gets blamed (~141-146).
  - When `git worktree add` fails, it runs the hunt on the current files instead of that commit (~117-126).
- **Fix:**
  - A commit without the test file reads `not_run` for that commit, and bisect goes on.
  - A commit it could not check out reads `not_run`, and is never tested on other files.
- **Proof:**
  - A fixture history with the test added mid-range blames the right commit.
  - A failed checkout never produces a culprit.

**0.10 The lane contract**
- Add `sdetkit.lane.v1` and `sdetkit.finding.v1` (3.4): the record types and their validation.
- Add the conformance test (3.5) with its three fixture projects.
- Phase 2 registers the lanes and runs the test on every PR.

**Exit gate:** the 0.8 contract test passes in CI. On the first planted slice, every command that prints a verdict reads NO_SHIP or NOT_RUN. Zero SHIPs.

### Phase 1: cut to what is true (now, about 1 to 2 weeks)

**Part A: the open field findings** from the field tests of 2026-12-04 and the first CI run of the weekly corpus on 2026-12-07. They need no approval list, so agents can start here while Shiko reviews the Part B lists. Each one is its own branch. Reproduce it on current main first.

- **1.1 (#6)** A failing test hidden behind a test-loading error was missed and mislabelled. It is the closest to a false pass, so it goes first.
- **1.2 (the rest of #2)** Four false security findings on click. Inside `gate release`, the `gate fast` step fails where `gate fast` on its own passes.
- **1.3 (#4)** Diagnosis stops at the symptom. On attrs it advised editing code when the cause was a shallow clone's version.
- **1.4 (#7)** Shown commands contain this machine's absolute paths.
  - On CI they also show the wrong interpreter. `_display` (`doctor_tools.py` ~179-200) follows the link of the venv's python. When the venv was made from the `python` on PATH, the shown command reads `python -m pytest -q`, which runs outside the project's environment. The corpus records of 2026-12-07 show it.
  - The fix shows the project's interpreter relative to the project (`.venv/bin/python`) without following the link, and updates the corpus records.
- **1.5 (#9)** The "not installed in the interpreter that ran it" message is confusing.
- **1.6 (#8)** Stop writing into the customer's project. `.sdetkit/` and `build/` go to a user cache directory or to `--out`.
- **1.12 (#19)** sdetkit runs a project's tests differently from the project's own test script, so tests that pass there fail here.
  - typer's `scripts/test.sh` sets `TERMINAL_WIDTH=3000` and `_TYPER_FORCE_DISABLE_TERMINAL=1`; its comment says the second overrides `GITHUB_ACTIONS`.
  - sdetkit runs a bare `pytest -q`. On CI it reports 171 failing tests in 59 files, against 2 on WSL, so typer's NO_SHIP is very likely false. Reproduce it first.
  - The fix either runs the tests with the environment the project's own test script or CI sets, or names that difference in the finding. A failure that comes from sdetkit's way of running the tests is not a code failure.

**Part B: the command surface.** Shiko approves each list before its PR.

- **1.7** Add the `sdetkit experimental <command>` namespace. It is hidden from the main help, and its output is stamped experimental.
- **1.8** Move the shallow list (2.4) there.
  - Removing a command, rather than moving it, needs Shiko's approval for each command.
  - Before moving one, check that the GitHub Action, the docs and the tests do not call it.
- **1.9** Unhook the sdetkit-only expectations (2.3), finding #3 included:
  - `doctor --repo` (`ci.sh`, `quality.sh`, `security.sh`, `check_repo_layout.py`);
  - `pip check` in sdetkit's environment;
  - readiness's 250 scenarios;
  - maintenance's 22 workflows;
  - the ci templates;
  - boost's `.github/workflows` requirement;
  - the one-line `security.yml` from `init`.

  Each becomes either a generic check, or NOT_RUN with the reason "sdetkit-internal check, not applicable".
- **1.10** Collapse the duplicates:
  - six log parsers into one `investigate`;
  - five doctor, gate and security chains into the front door;
  - `heal` and `auto-fix` into one command;
  - two secret scanners into one;
  - `verify` stops re-exposing 20 commands.

  The old names stay as thin aliases for one release, with a deprecation line.
- **1.11** Make every help text say only what the code does, and cut the main help to the list in 3.6, with a snapshot test on `--help`. Today's mismatches:
  - mcp says "8 tools" but has 30;
  - `release room` promises PDF;
  - `dev` promises IDE integration;
  - `prune` never prunes;
  - `chaos` claims "memory pressure", with a default of 0 MB;
  - `ship` claims air-gap isolation;
  - `shadow` claims "autonomous multi-environment";
  - `provenance` claims "SBOM";
  - `replay` claims "deterministic".

**Exit gate:**
- findings 1.1 to 1.6 and 1.12 are closed, each with its test;
- `python -m sdetkit --help` matches the approved list;
- every experimental command prints its stamp;
- no command demands a file that only sdetkit has.

### Phase 2: the front door (next, about 2 to 3 weeks)

It is an orchestrator, not new logic. It registers lanes, runs the ones that apply, merges their records by the rule in 3.3 and writes one report.

- **2.1 The lane registry.** Each lane is a module exposing `applies(repo_model) -> bool` and `run(repo_model, ctx) -> LaneRecord`. `adoption-surface` builds `repo_model`.
- **2.2 Wrap the existing engines as lanes:**
  - `project_checks` (gate fast);
  - `repo_health` (doctor);
  - `test_integrity` and `test_strength` (verify change, when `--base` is given or the working tree is dirty);
  - `flakiness` (flake-hunter);
  - `code_security` (the security scan);
  - `dependencies` (the existing scan);
  - `ci_failure` (only when a log is passed).
- **2.3 The combined report** (3.7): JSON `sdetkit.verdict.v1` with `lanes[]`, the Markdown summary in four sections, and the PR comment through the existing GitHub Action.
- **2.4 Profiles:**
  - `--profile fast`: project checks, repo health and secrets.
  - `--profile release`: everything that applies, with mutation on the changed lines.
  - `--profile pr`: everything, plus `verify change` against the base.
  - `--only` and `--skip` take lane ids.
- **2.5 gate release stays as it is in this phase.**
  - The front door runs its steps as lanes.
  - `gate release`, its goldens, the corpus records and the GitHub Action do not change.
  - Once the exit gate below holds, Shiko decides whether `gate release` becomes an alias of the front door's `--profile release`.
  - `gate fast` stays the fast path.
- **2.6 MCP:** add the front door as a tool next to `verify_change` and `gate_fast`, with the same record shape.
- **2.7** The conformance test (3.5) runs in CI on every PR.

**Exit gate:**
- `attack --profile release` must match the hand-checked verdict for each field-corpus commit. A reproduced record can still describe an incorrect verdict.
- The record diff is committed as the new expected file.

### Phase 3: deepen every attack across languages (next, about 4 to 6 weeks, lanes in parallel)

- **Project checks.**
  - Add `go vet`, `gofmt -l`, `cargo clippy`, `cargo fmt --check`, and Gradle `check` and Maven `verify` where they are configured.
  - Run them with the project's toolchain, never sdetkit's Python. `perf`, `polyglot`, `shadow` and `maintenance` still use sdetkit's.
  - **Accept:** a planted `go vet` error and a planted clippy warning in the corpus repos (uuid, semver) become findings with file and line.
- **Test strength.**
  - Expose mutation as its own lane.
  - The whole-repo mode is limited to files changed in the last N commits, or named by `--files`.
  - Operator tables already exist for Python, JS, Java and Go.
  - **Accept:** the surviving-mutant list on commons-cli reproduces the `argCount > 1` case.
- **Flakiness.**
  - Shuffle the order per runner, with a configurable repeat count.
  - A test that fails under shuffle is a major finding, with the seed and order to reproduce it.
  - **Accept:** a planted order-dependent test is caught on pytest, jest and go fixtures.
- **Code security.**
  - One scanner, covering every text extension.
  - Git history through gitleaks when it is installed.
  - Semgrep CE as an optional engine, run as a separate process.
  - sdetkit's own Python rules are kept.
  - **Accept:** a planted AWS key is found in `.js`, `.go`, `.rs` and `.java` files, and in a past commit.
- **Dependencies.**
  - The offline OSV database: the download command is printed, and the lane reads NOT_RUN when it is absent.
  - A CycloneDX SBOM.
  - A typosquat table grown from a real list, and a larger license table.
  - Every lockfile format the fuzzers already cover.
  - **Accept:** a known-vulnerable pin in each of `requirements.txt`, `package-lock.json`, `go.sum` and `Cargo.lock` produces a finding with the package, version, advisory id and fix version.
- **Install.**
  - A fresh clone to a temp folder.
  - Install from the lockfile into a throwaway venv, `node_modules` or `target`, then run `project_checks`.
  - A container is optional.
  - **Accept:** the corpus repos read the same verdict from the install lane as from the weekly job.
- **CI failure.**
  - One parser, covering GitHub Actions, GitLab and Jenkins log formats.
  - It gives the first failure plus the command to re-run it.
  - **Accept:** the existing fixtures pass, plus one new fixture per CI system.
- **Fix suggestion.**
  - Extend the prescriptions to JS/TS (`eslint --fix`, safe fixes only), Go (`gofmt`, `go mod tidy`) and Rust (`cargo fmt`, and `cargo fix --allow-dirty` in a copy only).
  - **Accept:** each fix's verify command fails before the fix and passes after it, on a fixture.

**Exit gate:**
- The full planted-defect matrix (3.8) is green: every planted defect is found in every language where its lane claims support.
- The compatibility matrix (4.3) is published, with no "supported" cell that lacks a passing fixture.

### Phase 4: prove it (next, runs alongside Phase 3)

- **4.1 The planted-defect matrix** (3.8) runs in CI.
- **4.2 The field corpus grows from 8 to 15 repositories:**
  - one Java project (commons-cli, already used by hand);
  - one Rust workspace;
  - one monorepo (Python, JS and Go);
  - one GitLab-CI project;
  - one Jenkins project.

  It then grows toward 30+ real applications for the finish line in 5.5: a Django or FastAPI app, a Next.js app, a Go service, a Rust CLI, a Java Spring Boot service, a .NET app and a C++ CMake project. The weekly job does not change.
- **4.3 A compatibility matrix page,** generated from the planted-defect results. Each lane and language reads supported, beta or not supported. A cell can say "supported" only if its fixture passes in CI.
- **4.4 Fuzzing** is extended to the new parsers: OSV output, SBOM, Semgrep JSON and shuffle output.
- **4.5 Trust signals:**
  - the OpenSSF Best Practices badge: passing since 2026-12-10 (project 17932);
  - Scorecard from 8.1 (2026-12-16) to about 8.7, with more signed releases;
  - a second reviewer on PRs, when one exists.

### Phase 5: docs and release truth (next, about 1 week; can start during Phase 1)

Every change to a public page of the docs site needs Shiko's yes.

- **5.1 One version everywhere.** Install, Quickstart, the FAQ and every page pin the same release as the home page (2.1.0). A test greps the docs for stale pins.
- **5.2 One count everywhere.** The MCP tool count and the command count are generated from the code into the docs at build time, never typed.
- **5.3 Explain what can change.** Name each command that writes files and the option that enables it. Show the preview or diff command where one exists. Project tools may write their own files during a check.
- **5.4 Cut:**
  - six tier schemes become one;
  - three or four roadmaps become this file only;
  - internal notes (nav cleanup, telemetry proposal, star KPIs) leave the public site;
  - the business pages with 48 or 52 repeated blocks are deleted or rewritten.
- **5.5 Label the adoption walkthroughs as hypothetical** until a named customer exists.
- **5.6 The docs structure:**
  - **Start:** 5 minutes, the front door.
  - **Operate:** what the verdicts mean, the not-tested list, fixing.
  - **Lanes:** one page per direction, with its engine and its matrix row.
  - **Integrate:** GitHub, GitLab, Jenkins, MCP.
  - **Reference:** CLI, artifacts, schemas.
  - **Trust:** security policy, provenance, corpus, Scorecard.
- **5.7 Releases.**
  - 2.1.0 comes after the Phase 2 exit gate, and 3.0.0 after the Phase 3 and Phase 4 exit gates.
  - Each release has signed provenance, a verification log and a CHANGELOG entry per lane.
  - Shiko publishes releases; agents never do.
- **5.8 The first offer is a service:** a "release readiness check".
  - sdetkit runs on the company's repository in its own CI.
  - The company gets the report and the fixes.
  - The GitHub Action stays on every PR.
  - With permission, each customer's lessons feed the corpus. Private code is never published.

### Phase 6: the running app and the database (later, when a customer asks)

- **The running app.**
  - Engine: Schemathesis (MIT), optional.
  - It detects an OpenAPI spec and takes the start command from `[tool.sdetkit.app]` or a Procfile.
  - It fuzzes for 5xx responses, schema violations and response-time outliers.
  - Each finding carries the failing request as a curl command, which is its verify command.
- **The database.**
  - Engine: the project's migration tool (Alembic, Django, Prisma, Flyway, golang-migrate) in a container.
  - It runs migrations up, down and up again on a throwaway database, and checks for drift between the models and the schema.
  - Each finding carries the migration id and the SQL that failed.

Both lanes obey the lane contract from day one. They enter the planted-defect matrix before they leave experimental.

---

## 5. Priorities, milestones and the finish line

### 5.1 Priority scoring

ICE = Impact × Confidence × Ease ÷ 10. Ease is rated for Shiko plus agents. Confidence is high where the field tests of 2026-12-04 already showed the defect.

Priority is set by dependency as well as by score: the Must items gate a later phase.

| # | Item | Impact | Conf | Ease | ICE | Priority | Horizon |
|---|---|---|---|---|---|---|---|
| 1 | Phase 0.1 to 0.9: the false SHIP and false blame fixes | 10 | 10 | 7 | 70.0 | Must | Now |
| 2 | Phase 0.10: lane contract and conformance test (3.4, 3.5) | 9 | 9 | 7 | 56.7 | Must | Now |
| 3 | Phase 1.1 to 1.6 and 1.12: the open field findings | 8 | 10 | 7 | 56.0 | Must | Now |
| 4 | Phase 1.7, 1.8 and 1.11: experimental namespace and help list | 7 | 9 | 8 | 50.4 | Must | Now |
| 5 | Phase 1.9: unhook the sdetkit-only checks | 8 | 9 | 6 | 43.2 | Must | Now |
| 6 | Phase 2: the front door | 10 | 8 | 5 | 40.0 | Must | Next |
| 7 | Phase 4.1: the planted-defect matrix | 9 | 8 | 5 | 36.0 | Must | Next |
| 8 | Phase 5.1 to 5.3: docs version, counts, safety story | 7 | 9 | 7 | 44.1 | Should | Now |
| 9 | Phase 3: code security in every language, plus history | 9 | 8 | 5 | 36.0 | Should | Next |
| 10 | Phase 3: dependencies through OSV, plus an SBOM | 8 | 7 | 5 | 28.0 | Should | Next |
| 11 | Phase 3: project checks (go vet, clippy, cargo fmt) | 7 | 8 | 6 | 33.6 | Should | Next |
| 12 | Phase 3: flakiness order shuffle | 6 | 8 | 7 | 33.6 | Should | Next |
| 13 | Phase 3: the install lane for users | 7 | 7 | 5 | 24.5 | Could | Next |
| 14 | Phase 3: test strength as its own lane | 7 | 7 | 4 | 19.6 | Could | Next |
| 15 | Phase 4.2: corpus to 15 repositories | 6 | 8 | 6 | 28.8 | Should | Next |
| 16 | Phase 1.10: collapse the duplicates | 5 | 9 | 5 | 22.5 | Could | Next |
| 17 | Phase 4.5: trust signals (badge, Scorecard) | 5 | 7 | 8 | 28.0 | Should | Next |
| 18 | Phase 6: the running app lane | 8 | 4 | 3 | 9.6 | Not yet | Later |
| 19 | Phase 6: the database lane | 8 | 4 | 3 | 9.6 | Not yet | Later |

### 5.2 Milestones and releases

| Milestone | Contents | Exit gate | Release |
|---|---|---|---|
| M0 Truth | Phase 0 complete, the lane contract merged | Zero false SHIPs on the first planted slice | 2.0.1 (verdict fixes only) |
| M1 Clean surface | Phase 1 complete, Phase 5.1 to 5.3 | The approved help list; the docs pin one version | 2.0.2 |
| M2 Front door | Phase 2 complete | The release profile matches each hand-checked corpus verdict | 2.1.0 |
| M3 Every language | Phases 3 and 4 complete | The planted matrix is green; the compatibility matrix is published | 3.0.0 |
| M4 Docs and trust | Phase 5 complete, the badge registered | The docs site rebuilt on the 5.6 structure | 3.0.x |
| M5 Runtime | Phase 6, on request | The lanes pass the contract and the planted matrix | 3.1.0 |

### 5.3 Success metrics

| Metric | Today | M2 target | M3 target | How it is measured |
|---|---|---|---|---|
| Commands that can print a false SHIP | 7 | 0 | 0 | The planted slice in CI |
| Lanes conforming to `sdetkit.lane.v1` | 0 | 8 | 9 (plus 2 experimental) | The conformance test |
| Languages "supported" in code security | 1 | 1 | 5 | The compatibility matrix |
| Offline vulnerability coverage | 3 packages | 3 | The OSV database | The dependency lane's fixture |
| Field corpus repositories | 8 | 8 | 15 | `corpus.toml` |
| Planted defects caught / planted | none yet | 15 / 15 (Python) | 70 / 70 (5 languages × 14) | The `tests/planted/` CI job |
| Docs pages with a stale version pin | several | 0 | 0 | The docs grep test |
| OpenSSF Scorecard | 7.9 (8.1 on 2026-12-16) | 8.2 | 8.7 | The weekly Scorecard run |
| PyPI downloads, last 30 days | 552 | 1,000 | 3,000 | pypistats (an estimate; growth follows the 2.1.0 and 3.0.0 posts) |

### 5.4 Risks and what we do about them

| Risk | Likelihood | Impact | What we do |
|---|---|---|---|
| A new lane sneaks in a private pass path | Medium | High | The conformance test blocks its registration; `AGENTS.md`'s rule "never a false pass" |
| External engines (gitleaks, Semgrep, OSV) add install friction | High | Medium | They stay optional and read NOT_RUN with the install command; never a hard dependency without approval |
| Phase 3 lanes drift in record shape | Medium | High | The schema is versioned; the conformance test runs on every PR |
| Windows-only test failures hide a real regression | High | Medium | The full suite on Linux before a push (`AGENTS.md`); compare with main |
| The docs promise what the code does not do | Medium | High | Counts and versions generated from the code; the rule "no claim the code does not do" |
| Shiko is the only one who merges, so agents wait on approval | High | Medium | One item per branch, small PRs, the status board in section 6 |
| Scope creeps back to 72 commands | Medium | High | Anything new starts under `experimental` and earns the main help through the planted matrix |
| The field corpus breaks on upstream dependency releases | Medium | Low | `PIP_CONSTRAINT` per repository already pins; `--unpinned --update` only on purpose |

### 5.5 The product Shiko dreams of is done when

1. **Proven at scale.** On 30+ real repositories in 7 languages, there is no known false SHIP and no known false NO_SHIP.
2. **The benchmark is high and public.** The planted-defect matrix catches at least 90% of every category, with zero false SHIPs, and the numbers are public.
3. **Every finding is actionable.** It has evidence, a fix and a command that proves the fix.
4. **Gaps are named.** Every lane that could not run says so, with the command that would make it run.
5. **The project is left alone.** sdetkit never changes it unless asked.
6. **The docs tell the truth.** A new visitor reaches a first verdict in five minutes from one page, and every claim on the site matches the code.
7. **Someone pays for it.** At least one company pays for it.

---

## 6. Status board

**What is in progress** is shown by the open pull requests and branches (`gh pr list`, `git branch -r`). Check them before you start, so no two agents take the same item. Each PR names its item in its title, for example `Phase 0.1: cockpit never says SHIP without tests`.

**What is finished** is recorded in the table below. The PR that finishes an item marks its own row done. When two PRs both edit the table, keep both rows when you bring a branch up to date.

**Waiting on Shiko:** see [Now](#now-status-and-work-queue). The 2026-12-05 list is settled: the front door is `sdetkit attack` (#2641), and Best Practices is passing.

| Item | State | PR |
|---|---|---|
| 0.1 cockpit, radar, scan | done | #2607 |
| 0.2 release-room dossier | done | #2620 |
| 0.3 ship | done | #2608 |
| 0.4 boost | done | #2609 |
| 0.5 polyglot | done | #2610 |
| 0.6 advise | done | #2611 |
| 0.7 heal, auto-fix dry run | done | #2612 |
| 0.8 SHIP sweep, first planted slice and contract test | done | #2621 |
| 0.8b verify change fails a change that commits a credential | done | #2624 |
| 0.9 bisect blames the right commit | done | #2613 |
| 0.10 lane contract and conformance test | done | #2614 |
| 1.1 #6 failing test behind a loading error | done | #2615 |
| 1.2 the rest of #2 (click security findings, nested gate fast) | done | #2618 |
| 1.3 #4 diagnosis past the symptom | done | #2619 |
| 1.4 #7 no absolute paths in shown commands | done | #2616 |
| 1.5 #9 clearer "not installed" message | done | #2599 |
| 1.6 #8 no writes into the project | done | #2626 |
| 1.12 #19 run the tests the way the project runs them | done | #2617 |
| 1.7 experimental namespace | done | #2625 |
| 1.8 move the shallow commands | done | #2627 |
| 1.9 unhook sdetkit-only checks | part: doctor --repo, --deps, --ci, maintenance, init (#2628); readiness, ci templates and boost left | |
| 1.10 collapse duplicates | part: verify's 21 copies (#2629), heal into auto-fix (#2630), one log parser (#2631), one secret scanner (#2632); front door left | |
| 1.11 honest help texts and main help list | done | #2635 |
| 2.1 the lane registry | done | #2636 |
| 2.2 wrap the engines as lanes | part: project_checks (#2637), repo_health (#2638), code_security (#2639), dependencies (#2640), test_integrity (#2642), test_strength, flakiness, install | |
| 2.3 the front door command and its report | part: `sdetkit attack` (#2641); Markdown PR comment and attestation left | |
| 3.8 the planted-defect matrix | Partial. The [generated table](docs/planted-defect-proof.md) lists 90 catches in 105 cases and the remaining gaps. Some dependency and Java build cases require network access. | #2644, #2642, #2715, #2716 |
| 2.2 install lane, npm half | done | #2687 |
| 2.2 install lane, Rust half | done | #2688 |
| corpus: semver's clippy step, Maven download cache | done | #2686, #2685 |
| Q1 attack never SHIP when no lane ran | done | #2689 |
| Q2 requests: test fixture keys listed, not counted; the corpus is green on main again (run 49952557810) | done | #2690 |
| Q3 the Now section and the queue | done | #2691 |
| Q5 healthy projects read SHIP: CI without a linter or scanner and missing governance files are minor in repo_health, no CI at all is major; four code-smell scan rules are minor in code_security; lockfile integrity values are not secrets | done | #2692 |
| Q2 field corpus on relevant PRs and one issue for weekly failures | done | #2696 |
| Q6 reports in the user cache, weakened CI checks and original pytest expectations | Done | #2697, #2700, #2699 |
| Q12 action versions | Corrected three version comments on the existing pins. The workflow contract rejects missing or partial versions. | `tests/test_workflow_contracts.py`, `scripts/check_workflow_contracts.py` |
| Q12 Python compatibility | The full 3.11 and 3.13 suites keep separate JUnit results. Coverage stays on 3.12 and the fast jobs keep their changed-file gate. | `tests/test_ci_python_full_matrix.py`, `tests/test_ci_workflow_premerge_gate.py` |
| Q12 slow lanes on relevant changes, label or schedule and concurrency for dependency updates | Done for these two parts. The cassette replay and alias tests also pass in either order on the same worker. | #2717, #2695 |
| Q12 dependency refresh | Merged in #2764. Guard against lost upgrades, including partial reversions on later workflow runs. | `scripts/check_dependency_refresh.py`, `tests/test_dependency_refresh.py` |
| Flakiness when shuffled runs hang or skip tests, pytest selection and replay files | Done | #2709, #2710 |
| Q4 both attack profiles measured against hand review | Done. The corpus records each discrepancy. | #2701 |
| Q10 shared pitch and runnable first example | Done. The four descriptions agree. The README reproduces a release blocker, and the docs explain the difference between cached evidence and file edits. | `tests/test_one_pitch.py` |
| Q11 MCP attack, generated tool list, docs and root cleanup | Partial. The MCP tools and guides explain how to replay a failed pytest run. Review remaining docs artifacts. | #2698, #2711, #2712, #2703 |
| Q8 mutation deadline | Check the exact start boundary with a controlled clock. The real action must report REVIEW when the budget prevents a complete run. | `tests/test_changed_mutation.py`, `tests/test_verify_change_action.py` |
| Q9 license verification | Repeat the deps.dev lookup when verifying a license violation found online. Locally detected risks keep an offline verification command. Unverified online lookups cannot clear a risk, and same-name packages in other ecosystems cannot hide it. Keep npm punctuation distinct from Python name normalization. Retain local blockers and list unresolved pins in the CLI and saved report when the first request fails. | `tests/test_provenance_licenses_online.py` |
| Q9 planted evidence | Count by defect category, keep the 15 gaps in the denominator and verify test identities separately for default and network runs. Seven paired controls check what offline scans miss. | [Proof page](docs/planted-defect-proof.md), `tests/contract/check_planted_proof.py`, `tests/test_planted_evidence.py` |
| Q9 dependency evidence | Bind both the OSV lookup and release decision to exact package names, ecosystems and versions. A stale or incomplete scan leaves an explicit gap. A confirmed blocker still wins. | `tests/test_front_door_dependencies.py`, `tests/test_osv.py`, `tests/test_field_corpus.py` |
| Q8 qualification evidence | Record both distribution identities in Python qualification v2. Keep v1 records for history and rerun both jobs for current qualification. Reject invalid digests and sizes, including the same malformed wheel in both Python records. | `tests/test_release_candidate_qualification_evidence.py` |
| Q8 mixed suites | Run each detected Python, Node and Go suite in its own workspace. Keep failures visible beside missing results and preserve the replay directory. | `tests/test_mixed_workspace_suites.py`, `tests/test_mixed_suite_order.py` |
| Q8 release candidate | Keep the unpublished 2.2.0 source version separate from verified 2.1.0 installs. Require the expanded scheduled run and exact-wheel qualification before release. | `tests/test_current_product_delta_contract.py`, `docs/project/release-candidate-qualification.md` |
| Q8 Cargo workspace order | Verify the default and whole-workspace selections against Cargo metadata and each executed test binary. Repeated names in different crates remain distinct. The default package cannot stand in for declared members, including below a nested root. | `tests/test_cargo_workspace_order.py`, `tests/test_ci_python_full_matrix.py` |
| Q8 Cargo workspace selection | A passing root crate cannot cover a failing member. Keep whole-workspace runs, flag unresolved selections and reject incomplete results. | `tests/test_cargo_workspace_selection.py`, `tests/test_field_corpus_workflow.py` |
| Q8 weekly matrix | Check all four decisions for 15 distinct projects. Distinguish a build error in zek from a named failure or an unavailable module. | `tests/test_field_corpus.py`, `tests/test_go_order.py`, `tests/test_front_door_shuffled.py` |
| Q8 weekly Java project | Install Commons CLI on JDK 21, check all four decisions and retain executed suite counts. | `tests/test_field_corpus.py`, `tests/field_corpus/expected/commons-cli.json` |
| Q8 Java setup and test evidence | Distinguish an unsupported Maven compiler target from a failed test in the gate, Doctor, change verification, test order and project matrix. A blocked run cannot prove a fix. | `tests/test_maven_test_evidence.py`, `tests/test_verify_change_java.py`, `tests/test_front_door_shuffled.py`, `tests/test_polyglot_missing_tool.py` |
| Q8 regression pairs | Check the named failure and recovery in each direction, with optional verification of the parent and child Git objects. Keep these controls separate from weekly qualification. | `scripts/check_field_regressions.py`, `tests/test_field_regressions.py` |
| Q8 Java regression | Replay two parameterized Commons Lang failures and a stable control from Maven Surefire. The weekly project list is unchanged. | `tests/field_corpus/regressions/commons-lang/` |
| Q8 C++ qualification | Build and install UTF8-CPP, compare seeded CTest orders and replay four fmt failures with two stable controls. | `tests/test_ctest_qualification.py`, `tests/test_field_regressions.py` |
| Q8 CTest execution | Keep literal working directories. A zero exit with no executed case is NOT_RUN. Preserve failures through retries and recheck cached results. | `tests/test_ctest_evidence.py`, `tests/test_adoption_surface_cpp.py` |
| Q8 Maven quality configuration | Recognize literal workflow goals and safe POM defaults. Check explicit overrides and skipped tools. | `tests/test_repo_model.py` |
| Q8 repeated Go tests | Preserve failed, skipped and interrupted attempts when a later attempt passes. | #2756 |
| Q8 corpus replay | Reject mismatched pins or artifacts before updating an expected result. Older evidence without a source pin is diagnostic only. | `scripts/field_corpus.py`, `tests/test_field_corpus.py` |
| Q8 offline Go modules | Distinguish missing dependencies with `GOPROXY=off` from compiler and test failures. Keep both outcomes blocking. | `src/sdetkit/suite_readers.py`, `tests/test_go_order.py` |
| Q8 Maven test evidence | Keep skipped runs and ignored failures out of SHIP. Carry partial results through the release summary. | `tests/test_maven_test_evidence.py`, `tests/test_gate_release_not_run.py` |
| Q13 attack verdicts on the real corpus | Done for all eight pinned commits. Both profiles retain the evidence behind the Python findings. The seeded Go order still reproduces the panic in uuid. See the [recorded verdicts](docs/field-corpus.md#the-corpus-today) and [lane rules](docs/lanes.md#code_security). | #2709, #2710, #2713, #2714, #2715, #2716, #2733, #2734, #2735, #2737, #2741, #2743 |
| Q7 public verification | Record the published files, provenance checks and installation results. Check the rendered package links and use the verified pins in the documentation. | [Release log](docs/release-verification.md), `tests/test_one_pitch.py`, `tests/test_current_product_delta_contract.py` |
| Q7 signed release tags | Merged in #2769. Bind the annotated tag to the owner and event revision. Validate the fast gate, release gate and Doctor reports against the build manifest on both Python versions. | `tests/test_release_tag_signature.py`, `tests/test_tagged_release_evidence.py` |
| Q7 maintenance warnings | Exercise high-entropy and unsafe path detections in sample projects. Keep the source fixtures clear of those warnings without suppressing the rules. | `tests/test_front_door_code_security.py`, `tests/test_doctor_suites.py`, `tests/test_front_door_shuffled_rust.py`, `tests/test_front_door_project_checks.py`, `tests/test_secrets_name_guess_reads_values.py` |
| Q7 corpus installation | Pin the verified wheel in a fresh requirements file. Confirm pip installs it and rejects changed bytes under the same filename. | `scripts/check_corpus_install.py`, `tests/test_field_corpus.py` |
| Q7 installed repository preset | Require the complete preset before writing any files. Check all eight installed outputs against the repository templates. | `tests/contract/check_installed_wheel.py`, `tests/test_repo_audit.py` |
| Q7 pytest subtests and release evidence | Preserve separate parent and child outcomes, check required Windows and live network cases by identity, and reject incomplete reports. | `src/sdetkit/pytest_subtests/`, `tests/test_pytest_subtests.py`, `tests/contract/check_required_pytest.py`, `tests/test_ci_python_full_matrix.py` |
| Q7 installed integration tests | Exercise the hook after a package build and both pipeline templates under parallel pytest. Check Doctor with an active virtual environment and protect the outer JUnit path. | `tests/installed_project.py`, `tests/test_precommit_hook.py`, `tests/test_ci_pipeline_templates.py`, `tests/test_ci_verify_change_templates.py`, `tests/doctor_test_support.py`, `tests/test_doctor_enterprise_profile.py`, `tests/test_real_repo_adoption_contracts.py`, `tests/test_failure_behind_collection_error.py` |
| Q7 experimental release review | Shipped as experimental in 2.1.0. Compare individual test results, calibrate tests with valid and defective controls, and check the audit, runner and review evidence for one candidate. A completed review cannot authorize publication. | [Examples and qualification steps](examples/release-review/README.md), `tests/test_release_checks.py`, `tests/test_runner_integrity.py` |
| Q7 prepare 2.1.0 | Qualification covered the candidate metadata, changelog and wheel installation. Each corpus job checks the same wheel against the source commit and digest. The [published files](docs/release-verification.md) are verified and the public install examples now use 2.1.0. | [Release checklist](docs/releasing.md#release-checklist) |
| Q7 incomplete install checks | Python and npm report a timeout as untested. A separate packaging failure still blocks the release, with both results visible. | `tests/test_front_door_install.py`, `tests/test_front_door_install_npm.py` |
| Q7 release evidence | Both qualification workflows check the wheel and source distribution before installation. A candidate verdict requires the original gate and doctor reports. PyPI verification records installation failures. | `tests/test_release_manifest_identity.py`, `tests/test_release_candidate_qualification_evidence.py`, `tests/test_release_distribution_scripts.py` |
| Q7 pytest discovery | The flakiness lane checks root pytest configurations including `pytest.ini` and the pytest sections of shared INI files. Changes to project discovery trigger the corpus. | `tests/test_pytest_config_discovery.py`, `tests/test_field_corpus_workflow.py` |
| Q7 release checks | Commands that write JSON reports use separate output paths on every run. An interrupted gate or flakiness check cannot reuse a previous or concurrent pass. Flakiness requires every planned run to pass. | `tests/test_front_door_flakiness.py`, `tests/test_front_door_project_checks.py` |
