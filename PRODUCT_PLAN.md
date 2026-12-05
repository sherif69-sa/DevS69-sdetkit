# sdetkit product plan: the full picture

Written 2026-12-05 from a full read of the code (all 72 commands, about 110,000 lines), the whole docs site (160 pages) and the field test of 2026-12-04 on eight real repositories. The owner is Shiko. Every agent working on sdetkit reads this file and `AGENTS.md` before it starts.

Line numbers below are from main at a8f47c7f. Check each one on current main before you change it.

---

## 1. What sdetkit is meant to be

**sdetkit attacks a project before it ships.** It goes at a repository from every side and ends in three things:
- one honest verdict;
- every real problem it found, with evidence and a fix you can run;
- a plain list of what it could not test.

The sides are:
- the project's own checks;
- its tests;
- its code;
- its dependencies;
- its install;
- later, the running app and its database.

It uses proven engines where they exist, and its own code where it is stronger.

**What a company buys:** "Before we released, sdetkit attacked our product the way a hostile tester would, in every language we use. It told us what is broken, what is weak, how to fix each one, and what nobody tested." The run takes minutes, on the company's own machine or CI, and their code never leaves them.

### The three promises (never traded away)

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
| `polyglot` | Runs the test tools of 4 ecosystems. It has a false PASS (Phase 0). |
| `bisect` | Separate git worktree per commit. Its verdict is flawed: a commit where the test did not exist yet gets blamed. |
| Field corpus | Every Monday, CI runs sdetkit on 8 real repositories at fixed commits and fails if a verdict changes (`docs/field-corpus.md`). |

### 2.2 Commands that print a false SHIP (Phase 0 fixes them first)

These break promise 1. Each one was seen on a scratch project with a planted failing test.

| Command | What is wrong | Where |
|---|---|---|
| `cockpit`, `radar`, `scan` | Printed SHIP 100/100 where `gate fast` said NO_SHIP. They run only `doctor --checkup`, never the tests. The "mutation engine active" panel is a fixed dict. | `cockpit.py` ~767-777 (mutation dict), ~796-814 (verdict) |
| `release-room dossier` | Uses the cockpit verdict, so it printed SHIP 100/100 too. | `release_room.py` ~286-310 |
| `ship` | Runs `gate fast` with `--skip ci_templates,pytest,tests`, so a failing test can ship. Its risk tier is the number of uncommitted files times 5%. | `safety_gate.py` ~524 |
| `boost` | Its security check returns nothing (a stub), and it prints SHIP at score 85 or more. | `boost.py` ~147-148, ~182-184 |
| `polyglot` | PASS when one suite passes and the other languages' tools are unavailable. | `test_bootstrap.py` ~460-468 |
| `advise` | Printed SHIP with no log on a failing project. Keyword matching turns a plain `KeyError` into a BLOCKER. | `investigate.py` ~959-963 |
| `heal`, `auto-fix` | The default "dry run" runs `ruff --fix` on the real files and then restores them. The restore can change LF line endings to CRLF. | `auto_fix.py` ~400-420, ~111-117 |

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
- `kv`, `trend`, `slo`, `shadow`, `serve`, `inspect-compare`, `inspect-project`, `readiness`, `adaptive`, `ci`, `review`, `boost`, `index`, `kits`
- `intelligence` (except `upgrade-audit`), `integration`, `forensics`, `contract`, `example`, `notify`
- `release`, `evidence`, `report`, `ship`, `advise`, `release-room`, `mission-control`
- `adoption-proof-recommendations`, `adoption-repo-topology`, `fit`, `adoption`, `init`, `dev`
- `cockpit`, `radar`, `scan`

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

- **OpenSSF Scorecard: 7.9.** About 8.7 is reachable after more signed releases.
- **The OpenSSF Best Practices badge** needs Shiko to register at bestpractices.dev.
- **Code-Review and Contributors** need a second person reviewing PRs.

---

## 3. The target shape

### 3.1 Few commands that never lie

**The front door.** One command runs every attack that applies and writes one report. Its name is Shiko's choice; the working name is `sdetkit attack`.

**Kept in the main help** (about 10):
- the front door
- `gate fast`, `gate release`
- `doctor`
- `verify change`
- `investigate` (including `triage-ci`)
- `flake-hunter`
- `security`
- `mcp`

**Everything else** moves under `sdetkit experimental <command>` (hidden from the main help, marked experimental in its output) or is removed. Shiko approves the list first.

### 3.2 The attacks

| # | Attack | What it does | Engine | Today | Phase |
|---|---|---|---|---|---|
| 1 | Run what it has | All suites, linters and type checks, in every language | Project's own tools | Python deep; other languages run tests only | 3 adds go vet, clippy, cargo fmt and others |
| 2 | Attack the tests | Plant bugs in changed and risky code; a surviving bug means a test that would not catch it | Own engine (`changed_mutation.py`) | Hidden inside `verify change` | 3 |
| 3 | Shake the tests | Random order, random seeds, repeated runs | flake-hunter plus each runner's own shuffle (`go test -shuffle=on`, `jest --randomize`, pytest-randomly when installed) | Seeds only | 3 |
| 4 | Attack the code | Secrets in every file and in git history; dangerous code in every language | gitleaks (MIT) for secrets, Semgrep CE (LGPL-2.1, run as a separate program), plus sdetkit's own Python rules | Python only | 3 |
| 5 | Attack the dependencies | Known vulnerabilities, licenses, look-alike package names | OSV database (OSV-Scanner, Apache-2.0, works offline from a downloaded database) | 3-package list | 3 |
| 6 | Attack the install | Fresh clone, install from the lockfile into a clean environment, run the tests | The field-corpus runner's install logic | Corpus only | 3 offers it to users |
| 7 | Attack the running app | Start it and fuzz its API from its OpenAPI spec | Schemathesis (MIT) | Not built | 6, when a customer asks |
| 8 | Attack the database | Migrations up, down and up again on a throwaway database; schema drift | The project's migration tool in a container | Not built | 6, when a customer asks |
| 9 | Suggest the fix | Every finding carries a fix and a verify command | doctor's prescriptions | Python first | Every phase |

**The engine rule.** sdetkit runs a proven engine when it is installed. When it is missing, sdetkit prints the install command and reads NOT_RUN for that attack, never passed. That is the pattern `gate` already uses for ruff and mypy.

**Dependencies need Shiko's yes.** Every new engine stays optional and none becomes a hard dependency without his approval.

### 3.3 The report

1. The verdict (SHIP, REVIEW, NOT_RUN, NO_SHIP), from `build_verdict` and the checks that really ran.
2. Problems ranked by risk (blocker, major, minor). Each has its evidence, its fix and its verify command.
3. **Not tested:** each attack that could not run here, and why.
4. **Bugs your tests would not catch:** the surviving mutants, each with its file and line.
5. Formats:
   - JSON (the `sdetkit.verdict.v1` schema)
   - a Markdown summary
   - a pull request comment through the GitHub Action
   - HTML only if a customer asks

### 3.4 How we prove it catches everything: the planted-bug benchmark

"It catches every real problem" has to be a number, not a slogan:
1. Take copies of the corpus repositories.
2. Plant known problems of each kind in them:
   - a failing test;
   - a failing test hidden behind a test-loading error;
   - a type error and a lint error;
   - a secret in a JS, Go, Rust or YAML file;
   - a vulnerable dependency pin;
   - a test that fails only in another order;
   - a weakened test;
   - lockfile drift that breaks a fresh install;
   - an unsafe code pattern in each language.
3. Run sdetkit and count what it caught.

The result reads "caught X of Y planted problems, by category, with 0 false SHIPs". It runs weekly next to the corpus, and the numbers go on the proof page. A catch rate that goes down fails the job.

---

## 4. The road, in order

Each phase ends with a test that must pass before the next phase starts.

### Phase 0: stop the false SHIPs

This starts in the week of 2026-12-07. Shiko chose it on 2026-12-05.

Each item gets its own branch and PR, and a test that fails on main and passes with the fix (the planted failing test, run through the command).

- **0.1 cockpit, radar, scan:**
  - The verdict comes from `gate fast` (run it, or read its artifact when that is for this exact commit and tree). Without it, the verdict is NOT_RUN.
  - Remove the fixed mutation panel, or show real data.
  - The score must not read 100 when tests did not run.
- **0.2 release-room dossier:** fixed by 0.1, but it needs its own test.
- **0.3 ship:**
  - Run the tests, or never print SHIP: at most REVIEW, with "tests not run" as the reason.
  - Base the risk tier on the diff against the base branch, not on the count of uncommitted files.
- **0.4 boost:** it is a risk ranking, not a gate. It prints no SHIP or NO-SHIP. Remove the security stub, or make it real.
- **0.5 polyglot:** an applicable suite whose tool is unavailable makes the whole result NOT_RUN, unless something failed (then FAIL).
- **0.6 advise:**
  - Without a log or other evidence, the verdict is NOT_RUN.
  - A BLOCKER needs evidence beyond a keyword.
- **0.7 heal, auto-fix:**
  - The dry run works on a temporary copy and never touches the real files.
  - Any restore writes back the exact original bytes.
  - The test checks the file bytes are identical after a dry run.
- **0.8 The sweep:**
  - Find every place that prints SHIP. Each must come from `build_verdict` with the checks that ran.
  - Add one contract test that runs every verdict-printing command on a project with a planted failing test and asserts that none of them says SHIP.

**Exit:** that contract test passes in CI.

### Phase 1: cut to what is true

- **1.1** Hide the shallow and sdetkit-shaped commands under `experimental` (section 2.4). Shiko approves the list first.
- **1.2** Make every help text say only what the code does. Today's mismatches:
  - mcp says "8 tools" but has 30;
  - `release room` promises PDF;
  - `dev` promises IDE integration;
  - `prune` never prunes;
  - `chaos` claims "memory pressure", with a default of 0 MB;
  - `ship` claims air-gap isolation;
  - `shadow` claims "autonomous multi-environment";
  - `provenance` claims "SBOM";
  - `replay` claims "deterministic".
- **1.3** Stop writing into the customer's project (finding #8). `.sdetkit/` and `build/` go to a user cache directory or to `--out`.
- **1.4** For the commands in section 2.3: either read the project's own setup, or keep them for sdetkit's own repository only (as scripts, not product commands).
- **1.5** Make the docs a front door. For Shiko to approve:
  - 2.0.0 everywhere, one quickstart, one verdict vocabulary, one command list;
  - no internal notes in the nav;
  - no repeated padding;
  - no broken tables or links;
  - a nav of about 25 pages;
  - the business pages either rewritten short or moved out of the public site.

**Exit:**
- the main help shows about 10 commands;
- no page calls 1.2.0 the latest;
- no internal note is in the nav;
- the docs build is clean.

### Phase 2: the open field findings

From the 2026-12-04 field test, in this order:
- **#6:** a failing test hidden behind a test-loading error was missed and mislabelled.
- **The rest of #2:** four false security findings on click; the `gate fast` step inside `gate release` fails where `gate fast` on its own passes.
- **#3:** doctor's `pip check` runs in sdetkit's environment, not the project's.
- **#4:** diagnosis stops at the symptom.
- **#7:** shown commands contain this machine's absolute paths.
- **#9:** the "not installed in the interpreter that ran it" message is confusing.

(#8 is in Phase 1.)

### Phase 3: attack depth

Attacks 1 to 6 of section 3.2:
1. Linters and type checkers for Go, Rust and the other languages.
2. Mutation brought out of `verify change`.
3. Order shuffling.
4. Secrets and code checks in every language.
5. The OSV vulnerability database.
6. The fresh-install check.

Each engine is optional, reads NOT_RUN when missing and is proven on the corpus before it ships.

**Exit:** each attack has corpus records and passes its part of the planted-bug benchmark.

### Phase 4: the front door and the report

- The front-door command, the report in section 3.3, and the GitHub Action posting it on every PR.
- One page of docs for it.

### Phase 5: proof at scale

- **The corpus grows from 8 to 30+ repositories,** including real applications, not only libraries:
  - a Django or FastAPI app;
  - a Next.js app;
  - a Go service;
  - a Rust CLI;
  - a Java Spring Boot service;
  - a .NET app;
  - a C++ CMake project.
- **The planted-bug benchmark** runs weekly.
- **A public proof page** shows the numbers.

**Exit:**
- no known false SHIP or false NO_SHIP on the corpus;
- the catch rate per category is published.

### Phase 6: the running app and the database

Attacks 7 and 8, when a paying customer asks for them.

### Phase 7: trust and business

- **Release 2.1.0 after Phases 0 and 1,** signed and with provenance. Every signed release raises Scorecard's Signed-Releases score.
- **The OpenSSF Best Practices badge:** Shiko registers at bestpractices.dev.
- **A second reviewer on PRs,** for Scorecard's Code-Review check.
- **The first offer is a service,** a "release readiness check":
  - sdetkit runs on the company's repo in its own CI;
  - the company gets the report and the fixes;
  - the GitHub Action stays on every PR;
  - with permission, each customer's lessons feed the corpus, and private code is never published.

---

## 5. The product Shiko dreams of is done when

1. **Proven at scale.** On 30+ real repositories in 7 languages, there is no known false SHIP and no known false NO_SHIP.
2. **The benchmark is high and public.** The planted-bug benchmark catches at least 90% of every category, with zero false SHIPs, and the numbers are public.
3. **Every finding is actionable.** It has evidence, a fix and a command that proves the fix.
4. **Gaps are named.** Every attack that could not run says so, with the command that would make it run.
5. **The project is left alone.** sdetkit never changes it unless asked.
6. **The docs tell the truth.** A new visitor reaches a first verdict in five minutes from one page, and every claim on the site matches the code.
7. **Someone pays for it.** At least one company pays for it.

---

## 6. Status board

**What is in progress** is shown by the open pull requests and branches (`gh pr list`, `git branch -r`). Check them before you start, so no two agents take the same item. Each PR names its item in its title, for example `Phase 0.1: cockpit never says SHIP without tests`.

**What is finished** is recorded in the table below. The PR that finishes an item marks its own row done. When two PRs both edit the table, keep both rows when you bring a branch up to date.

| Item | State | PR |
|---|---|---|
| 0.1 cockpit, radar, scan | open | |
| 0.2 release-room dossier | open | |
| 0.3 ship | open | |
| 0.4 boost | open | |
| 0.5 polyglot | open | |
| 0.6 advise | open | |
| 0.7 heal, auto-fix dry run | open | |
| 0.8 SHIP sweep and contract test | open | |
