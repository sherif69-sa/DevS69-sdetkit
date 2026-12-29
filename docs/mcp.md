# Coding agents (MCP)

`sdetkit mcp` serves SDETKit to coding agents over the [Model Context Protocol](https://modelcontextprotocol.io/), so an agent can check its own work before it commits or opens a pull request: did the change pass the repository's tests, without weakening them?

It is a stdio server with no extra dependencies. An agent starts with `attack`, the front door, runs `gate_fast` while it works, and calls `verify_change` before it commits. [Tools](#tools) lists every tool the server serves; a tool whose command is not yet proven against planted defects is marked experimental.

## Add it to an agent

Claude Code:

```bash
claude mcp add sdetkit -- python -m sdetkit mcp
```

Any client that reads an MCP server list (Cursor, VS Code, Codex and others) takes the same command:

```json
{
  "mcpServers": {
    "sdetkit": {
      "command": "python",
      "args": ["-m", "sdetkit", "mcp"]
    }
  }
}
```

Use the interpreter SDETKit is installed in. The tools run in the folder the agent starts the server in, unless a call names `repo_root`.

## Tools

This table is written from the server's own list by `python scripts/sync_mcp_tools_docs.py`: every tool the server lists for an agent, in the order it lists them, with the description the agent reads. A test fails when the table and the served list differ.

<!-- mcp-tools:table:start -->

| Tool | Runs | What it does |
| --- | --- | --- |
| [`attack`](#attack) | `sdetkit attack` | Run every check that applies to the project and write one verdict: SHIP, REVIEW, NOT_RUN or NO_SHIP. Returns the verdict, the problems with the blockers first (each with its evidence, its fix and the command that verifies it), every lane that could not run and why, and the surviving mutants (bugs the tests would not catch). It runs the project's own tests and tools. REVIEW and NOT_RUN are not a pass. |
| [`verify_change`](#verify_change) | `sdetkit verify change` | Run the repository's tests before and after a change in a temporary clone and check that no test was removed, emptied, skipped or configured away. With no `head` or `patch`, it verifies the uncommitted work (untracked files included) against HEAD: call it before you commit or open a pull request. Answers VERIFIED, REVIEW, FAILED or NOT_RUN, the reasons, which of the change's tests fail without it and, for FAILED, why each broken test fails, and which changed lines of code no test runs. The repository's working tree is not modified. |
| [`gate_fast`](#gate_fast) | `sdetkit gate fast` | Run the repository's own checks (ruff, mypy, pytest, and other test suites it configures) and return one verdict (SHIP, REVIEW, NOT_RUN or NO_SHIP), the first failure and the command to run next. |
| [`doctor`](#doctor) | `sdetkit doctor --checkup` | Run the setup checkup of `sdetkit doctor`: environment, packaging and repository checks, not the project's tests, linter or type checker. It runs no project code. Each boolean argument adds checks. Returns whether every check passed, the score, the failed checks, the judgment, the recommendations and the next action. |
| [`diagnose_failure`](#diagnose_failure) | `sdetkit investigate failure` | Classify a failure log (test output, a traceback or a CI log) with `sdetkit investigate failure`. Give `log_text` or `log_path`, not both. Returns the classification, a summary, the confidence, the proof commands to run and the next actions. |
| [`hunt_flakes`](#hunt_flakes) | `sdetkit flake-hunter` | Run pytest repeatedly and compare the outcomes. With shuffle enabled, the first run keeps collection order, the second reverses it and later runs use seeded orders. Check the verdict even when the tool succeeds. After a completed failure, look for the saved file in the project’s user cache via `replay_capsule`. |
| [`run_mutation`](#run_mutation) | `sdetkit verify mutation` | Experimental: Run mutation analysis on specific files or working tree. |
| [`auto_fix`](#auto_fix) | `sdetkit auto-fix` | Experimental: Automatically apply verified safe fixes from diagnosis. It previews the fix unless `apply` is true. |
| [`select_impacted_tests`](#select_impacted_tests) | `sdetkit test-impact` | Experimental: Predict and select impacted tests via AST dependency graph traversal. |
| [`manage_test_quarantine`](#manage_test_quarantine) | `sdetkit quarantine` | Experimental: Manage test quarantine, TTL expirations, shadow test runs, and flake graduation. |
| [`evaluate_blast_radius`](#evaluate_blast_radius) | `sdetkit blast-radius` | Experimental: Score architectural blast radius, fan-out risk, and test strategy. |
| [`heal_workspace`](#heal_workspace) | `sdetkit auto-fix --verify` | Experimental: Automatically apply verified safe fixes from diagnosis. It previews the fix and the quarantine unless `apply` is true; with `apply` it also runs the tests the changed files affect, unless `verify` is false. |
| [`inject_chaos`](#inject_chaos) | `sdetkit chaos` | Experimental: Rerun tests with injected latency, thread switching or faults (memory with --memory-mb) to expose flaky behaviour. |
| [`shard_test_suite`](#shard_test_suite) | `sdetkit shard` | Experimental: Duration-weighted predictive test sharding and AST subtree caching. |
| [`query_reliability_trends`](#query_reliability_trends) | `sdetkit trend` | Experimental: Release reliability telemetry, drift trend radar, and velocity index. |
| [`classify_flake_risk`](#classify_flake_risk) | `sdetkit genome` | Experimental: Static AST analysis of test smells, concurrency anti-patterns, and flake genome. |
| [`run_polyglot_tests`](#run_polyglot_tests) | `sdetkit polyglot` | Experimental: Unified polyglot multi-language test runner matrix (Python, Go, JS/TS, Java). |
| [`profile_performance_regression`](#profile_performance_regression) | `sdetkit perf` | Experimental: Benchmark test execution latency, P50/P90/P99 percentiles, and performance regressions. |
| [`audit_supply_chain_provenance`](#audit_supply_chain_provenance) | `sdetkit provenance` | Experimental: Audit dependency lockfiles: unpinned versions and license policy. |
| [`extract_agent_context`](#extract_agent_context) | `sdetkit context` | Experimental: Slice raw failure logs into token-optimized AST prompts for AI agents. |
| [`generate_release_dossier`](#generate_release_dossier) | `sdetkit release-room` | Experimental: Release evidence dossier and operator plan. |
| [`bisect_flaky_test`](#bisect_flaky_test) | `sdetkit bisect` | Experimental: Bisect git commit history to pinpoint commit and author introducing test flakiness. |
| [`evaluate_reliability_slo`](#evaluate_reliability_slo) | `sdetkit slo` | Experimental: Evaluate continuous reliability SLOs, pipeline error budgets, and quality policies. |
| [`cluster_failure_signatures`](#cluster_failure_signatures) | `sdetkit cluster` | Experimental: Cluster failure signatures and graph shared root causes across test runs. |
| [`run_shadow_qualification`](#run_shadow_qualification) | `sdetkit shadow` | Experimental: Rerun the tests under several environment-variable profiles and report where results diverge. |
| [`evaluate_release_ship_gate`](#evaluate_release_ship_gate) | `sdetkit ship` | Experimental: Risk-tiered release gate; with --offline-strict it audits outbound network traffic during the run. |
| [`query_ci_cache_and_finops`](#query_ci_cache_and_finops) | `sdetkit trend --finops`, `sdetkit shard --cache` | Experimental: Release reliability telemetry, drift trend radar, and velocity index; Duration-weighted predictive test sharding and AST subtree caching. `action` runs `sdetkit trend --finops` (`finops_ledger`, the default) or `sdetkit shard --cache` (`inspect_cache`, `shard_status`). |
| [`advise_operational_remediation`](#advise_operational_remediation) | `sdetkit advise` | Experimental: Deterministic operational advisor and prescriptive remediation engine. |
| [`replay_test_capsule`](#replay_test_capsule) | `sdetkit replay` | Experimental: Rerun a test failure from a replay capsule with its recorded seed and settings. |
| [`audit_test_suite_bloat`](#audit_test_suite_bloat) | `sdetkit prune` | Experimental: Report test suite bloat: slow tests, zero-assertion tests and zombie fixtures (changes nothing). |
| [`audit_mock_purity`](#audit_mock_purity) | `sdetkit verify-mocks` | Experimental: Audit test mock purity, uncalled assertions, unspecced mocks, and leaked patches. |

<!-- mcp-tools:table:end -->

### `attack`

Runs `sdetkit attack`, the front door: every lane that applies to the project runs, and their results merge into one verdict. Call it first. The [planted-defect proof](planted-defect-proof.md) lists what the lanes catch.

| Argument | What it does |
| --- | --- |
| `repo_root` | The project to check (default: the server's working directory) |
| `lanes` | Run only these lanes: a list of lane ids, such as `["repo_health", "code_security"]`. The tool's schema lists the ids |
| `skip_lanes` | Leave these lanes out, for example `["test_strength"]` on a suite too slow to mutate on every change. The report lists them as skipped |
| `profile` | `default` or `release`. With `release` there is no `SHIP` unless every lane a release needs ran |

The result text is the report `sdetkit attack --format md` prints. The structured result carries `verdict` (`SHIP`, `REVIEW`, `NOT_RUN` or `NO_SHIP`), `reasons`, `next_action`, `findings` (every lane's findings, blockers first, each with its `lane`, `severity`, `location`, `message`, `evidence`, `fix`, `verify` and `rule_id`), `not_tested` (each lane that could not run, why, and the command that sets it up), `surviving_mutants`, `lanes` (each lane's status and the folder that keeps its evidence), `not_applicable`, `skipped` and `profile`.

The tool never reads better than the command. `REVIEW` and `NOT_RUN` come back as they are, and only `SHIP` is a pass. An argument the tool does not know, an unknown lane id or another profile is refused before anything runs, so a misspelt argument cannot run another attack than the one asked for. When the command leaves no report, when its exit code is not the one of the verdict in its report, or when it does not finish in time, the result is `NOT_RUN` and an error. The lanes keep their evidence in the user's cache folder, not in the project. The tool never passes `--online`, so no lane makes a network request of its own.

### `verify_change`

Runs [`sdetkit verify change`](verify-change.md). With no arguments it verifies the agent's uncommitted work against `HEAD`: modified files, staged files and new untracked files, built through a throwaway git index, so the repository's own index and working tree are not touched. Pass `head` (and `base`) to verify commits instead, or `patch` for a diff file.

| Argument | What it does |
| --- | --- |
| `repo_root` | Repository to check |
| `base`, `head` | Commits to compare, instead of the uncommitted work |
| `pr` | A GitHub pull request number, instead: its head from `origin`, from where it left the default branch (or from `base`); see [verify a change](verify-change.md) |
| `patch` | A diff file to verify on top of `base` |
| `pytest_args` | Arguments for the test runner, such as test paths |
| `project` | Folder whose tests run, in a repository of several projects (default: every project the change touches) |
| `runner` | `auto` (default), `pytest`, `vitest`, `jest`, `node`, `go`, `maven` or `gradle`; see [JavaScript and TypeScript](verify-change.md#javascript-and-typescript), [Go](verify-change.md#go) and [Java](verify-change.md#java) |
| `network` | `allow` (default) or `deny`: run the tests with no network but their own loopback; see [Without the network](verify-change.md#without-the-network) |
| `min_changed_coverage` | Percentage of the changed lines of code the tests must run, from 0 (default: reported only) to 100; see [Changed lines no test runs](verify-change.md#changed-lines-no-test-runs) |
| `mutate` | `true` alters the changed lines the tests run, one operator or constant at a time, and runs the tests on each mutant, to find the lines no test checks; see [Changed lines no test checks](verify-change.md#changed-lines-no-test-checks) |
| `max_mutants` | At most this many mutants (default 20) |
| `max_mutation_seconds` | Start no further mutant after this many seconds (default: no limit) |
| `min_mutation_score` | Percentage of the mutants the tests must catch, from 0 (default: reported only) to 100; setting it turns `mutate` on |

The result text is the same summary the [verify-change action](verify-change.md#in-github-actions) posts on a pull request. The structured result carries `status` (`VERIFIED`, `REVIEW`, `FAILED`, `NOT_RUN`), `verdict`, `reasons`, `next_action`, `findings`, `proving_tests`, the change's tests that fail without it, and `failures`: for a `FAILED` change, each broken test's failure message, so the agent can fix its work without running the tests again, `changed_lines`: the share of the changed lines of code the tests run and, per file, the lines no test runs, so the agent can add the tests they need, and with `mutate`, `mutation`: the share of mutants the tests catch and each surviving one (`path`, `line`, `before`, `after`, and `hint`: the test it asks for, such as *test the boundary: inputs where the two sides are equal*), a line the agent's tests run but do not check. When the tests pass, `next_action` also names up to three of those lines of each kind (`Then add tests for the changed lines no test runs (src/a.py:8-9) and the changed lines no test checks (src/a.py:2).`), so the agent's next step is the tests it is missing.

### `gate_fast`

Runs [`sdetkit gate fast`](gate-action.md) (the repository's lint, format, types and tests) in `repo_root` and returns the verdict (`SHIP`, `REVIEW`, `NOT_RUN`, `NO_SHIP`), its reasons, the first failure with the command to run next, and the failed steps. `only` limits it to some steps, such as `ruff,pytest`.

### `doctor`

Runs [`sdetkit doctor --checkup`](doctor.md): the setup checkup (environment, packaging and repository checks), not the project's tests, linter or type checker. It runs no project code. It returns whether every check passed, the score, the failed checks, the judgment, the recommendations and the next action.

| Argument | What it does |
| --- | --- |
| `repo_root` | Repository to check (default: the server's working directory) |
| `release` | Run release-specific metadata and clean-tree validation |
| `repo` | Validate gate scripts, templates, and pre-commit hooks |
| `ci` | Verify CI workflows and security governance files |
| `deps` | Validate dependency consistency |
| `ascii` | Verify pure ASCII source files under `src/` and `tools/` |

### `diagnose_failure`

Runs [`sdetkit investigate failure`](adaptive-diagnosis.md) on a failure log (test output, a traceback or a CI log). It returns the classification, a summary, the confidence, the proof commands to run and the next actions. Give `log_text` or `log_path`, not both.

| Argument | What it does |
| --- | --- |
| `repo_root` | Repository to check (default: the server's working directory) |
| `log_text` | Raw text of a traceback, test failure, or CI log |
| `log_path` | Path to a text log file to diagnose (alternative to `log_text`) |

### `hunt_flakes`

[`sdetkit flake-hunter`](flake-hunter.md) compares repeated pytest runs. By default
the first run uses collection order, the second reverses it and the rest use
seeded shuffles. Inspect `structuredContent.verdict` even when `isError` is false.
A hunt can return `not_run` when it cannot verify the test order.

| Argument | What it does |
| --- | --- |
| `repo_root` | Repository to check. Defaults to the server's working directory. |
| `target` | Test file or test ID such as `tests/test_api.py::test_case`. If omitted, the project’s gate selects the tests. |
| `runs` | Number of test iterations, from 2 to 100. Defaults to 5. |
| `shuffle` | Vary the hash seed and execution order. Defaults to `true`. |
| `max_seconds` | Stop starting new runs after this many seconds. A run in progress can finish. |

**Replay a failure**

1. Inspect `runs` for failed tests and timeouts. Check `pytest.runs` to see how
   many tests were selected and deselected.
2. After a completed failure, look for `replay_capsule`. If present, it gives the
   absolute path in the project's user cache. A timeout alone produces no file.
3. Pass that path as `capsule_path` to [`replay_test_capsule`](#replay_test_capsule)
   with the same `repo_root`. The CLI equivalent is in `replay_cmd` when the
   file was saved.

Replay retries the recorded target with its hash seed. A test can pass on its
own when another test caused the failure. Check `output` for the original failure
before treating `REPRODUCED` as confirmation. A timeout or launch error can give
that result too.

## Experimental tools

These tools run commands on the CLI's experimental list (`sdetkit experimental --help`): commands not yet proven against planted defects. Their output and options may change, so do not read their answers as a verdict. The server serves them after the others, each with a description that starts with `Experimental:`. When a command graduates, its tool moves up; its name stays.

The sections below are written from the server's list, like the table above: each description is the command's own help line, and the arguments are the ones the server lists.

<!-- mcp-tools:experimental:start -->

### `run_mutation`

Experimental: Run mutation analysis on specific files or working tree.

Runs `sdetkit verify mutation`.

| Argument | What it does |
| --- | --- |
| `repo_root` | Repository to check (default: the server's working directory). |
| `path` | Path to a file or folder to mutate. If omitted, mutates working tree change. |
| `pytest_args` | Arguments for pytest, such as specific test file paths. |
| `max_mutants` | Maximum number of mutants to synthesize and test (1-200, default 20). |
| `min_mutation_score` | Required mutation score percentage (0-100, default 0). |
| `max_mutation_seconds` | Maximum runtime budget in seconds for mutation testing. |

### `auto_fix`

Experimental: Automatically apply verified safe fixes from diagnosis. It previews the fix unless `apply` is true.

Runs `sdetkit auto-fix`.

| Argument | What it does |
| --- | --- |
| `repo_root` | Root directory of the repository (default: current workspace). |
| `log_text` | Raw error log or traceback text to diagnose and fix. |
| `log_path` | Relative path to a saved failure log file. |
| `apply` | Whether to apply the verified safe fix (default: false / dry-run preview). |
| `rules` | Specific remediation rules to apply: 'all', 'format', 'imports', 'unused_imports', 'whitespace', 'lint'. |
| `diff` | Whether to include unified diff of changes in output (default: false). |

### `select_impacted_tests`

Experimental: Predict and select impacted tests via AST dependency graph traversal.

Runs `sdetkit test-impact`.

| Argument | What it does |
| --- | --- |
| `repo_root` | Repository to check (default: the server's working directory). |
| `files` | Specific changed file paths to analyze (default: detects uncommitted git changes). |
| `base` | Git base reference to diff against (e.g. main, HEAD~1). |
| `run` | Whether to execute the selected impacted tests immediately (default: false). |

### `manage_test_quarantine`

Experimental: Manage test quarantine, TTL expirations, shadow test runs, and flake graduation.

Runs `sdetkit quarantine`.

| Argument | What it does |
| --- | --- |
| `repo_root` | Repository to check (default: the server's working directory). |
| `action` (required) | Quarantine action: add, list, audit, filter, shadow_run, or graduate. One of: `add`, `list`, `audit`, `filter`, `shadow_run`, `graduate`. |
| `test_id` | Test ID (e.g. tests/test_api.py::test_case) for add or graduate actions. |
| `reason` | Reason for quarantining the test. |
| `ttl_days` | Time-to-live in days before quarantine expires (default: 7). |
| `owner` | Responsible engineer or team handle. |
| `issue_url` | Tracking bug/issue URL. |
| `classification` | Failure cause classification (e.g. TIMING_RACE, STATE_POLLUTION). |
| `mode` | Pytest exclusion mode for filter action (default: k). One of: `k`, `ignore`. |
| `runs` | Number of consecutive iterations required for graduation (default: 10). |
| `manifest_path` | Custom path to quarantine manifest JSON. |

### `evaluate_blast_radius`

Experimental: Score architectural blast radius, fan-out risk, and test strategy.

Runs `sdetkit blast-radius`.

| Argument | What it does |
| --- | --- |
| `repo_root` | Repository to check (default: the server's working directory). |
| `files` | Specific changed file paths to analyze (default: detects uncommitted git changes). |
| `base` | Git base reference to diff against (e.g. main, HEAD~1). |

### `heal_workspace`

Experimental: Automatically apply verified safe fixes from diagnosis. It previews the fix and the quarantine unless `apply` is true; with `apply` it also runs the tests the changed files affect, unless `verify` is false.

Runs `sdetkit auto-fix --verify`.

| Argument | What it does |
| --- | --- |
| `repo_root` | Repository to check (default: the server's working directory). |
| `apply` | Whether to apply verified fixes and quarantine (default: false / preview). |
| `verify` | Whether to run impacted test verification post-heal (default: true). |
| `target_test` | Optional test ID to evaluate for flakiness and auto-quarantine. |
| `log_text` | Raw error log or traceback to diagnose and heal. |

### `inject_chaos`

Experimental: Rerun tests with injected latency, thread switching or faults (memory with --memory-mb) to expose flaky behaviour.

Runs `sdetkit chaos`.

| Argument | What it does |
| --- | --- |
| `repo_root` | Repository to check (default: the server's working directory). |
| `target` | Target test ID, file, or path to execute under chaos (default: all tests). |
| `profile` | Chaos injection profile preset (default: combined). One of: `combined`, `latency`, `race`, `memory`, `transient_error`. |
| `latency_ms` | Latency delay in milliseconds injected into sleep and socket ops (default: 50). |
| `jitter_ms` | Variance in milliseconds applied to latency (default: 25). |
| `switch_interval_us` | Thread switch interval in microseconds to force thread interleaving (default: 10). |
| `memory_mb` | Synthetic memory buffer overhead in megabytes (default: 0). |
| `fault_rate` | Transient fault injection rate between 0.0 and 1.0 (default: 0.0). |
| `runs` | Number of chaos iterations to execute (default: 3). |

### `shard_test_suite`

Experimental: Duration-weighted predictive test sharding and AST subtree caching.

Runs `sdetkit shard`.

| Argument | What it does |
| --- | --- |
| `repo_root` | Repository to check (default: the server's working directory). |
| `nodes` | Total number of parallel worker nodes (default: 4). |
| `index` | Target worker node index to allocate and query (0 to nodes-1, default: 0). |
| `use_cache` | Whether to enable AST subtree caching to skip unimpacted tests (default: false). |
| `test_files` | Optional explicit subset of test files to partition. |

### `query_reliability_trends`

Experimental: Release reliability telemetry, drift trend radar, and velocity index.

Runs `sdetkit trend`.

| Argument | What it does |
| --- | --- |
| `repo_root` | Repository to check (default: the server's working directory). |
| `days` | Lookback window in days (default: 30). |
| `metric` | Specific metric trajectory to isolate (default: all). One of: `all`, `health`, `mutation`, `quarantine`, `rvi`. |

### `classify_flake_risk`

Experimental: Static AST analysis of test smells, concurrency anti-patterns, and flake genome.

Runs `sdetkit genome`.

| Argument | What it does |
| --- | --- |
| `repo_root` | Repository to check (default: the server's working directory). |
| `target` | Target test file or directory path to audit (default: tests/). |
| `max_risk` | Maximum allowable flake risk score before flagging error (default: 50). |

### `run_polyglot_tests`

Experimental: Unified polyglot multi-language test runner matrix (Python, Go, JS/TS, Java).

Runs `sdetkit polyglot`.

| Argument | What it does |
| --- | --- |
| `repo_root` | Repository to check (default: the server's working directory). |
| `target` | Target project directory or test path to run (default: discover from root). |
| `languages` | Optional list of languages to filter (e.g. ['python', 'go', 'javascript', 'java']). |
| `fail_fast` | Stop execution upon first failing project (default: false). |
| `timeout` | Timeout in seconds per runner (default: 120). |

### `profile_performance_regression`

Experimental: Benchmark test execution latency, P50/P90/P99 percentiles, and performance regressions.

Runs `sdetkit perf`.

| Argument | What it does |
| --- | --- |
| `repo_root` | Repository to check (default: the server's working directory). |
| `target` | Target test file, folder, or benchmark script (default: tests/). |
| `iterations` | Number of benchmark iterations to run (default: 3). |
| `baseline` | Optional path to golden performance baseline JSON report. |
| `max_regression_percent` | Maximum allowable P50 latency increase percentage before error (default: 15.0). |
| `save_baseline` | Optional path to save current profile as new golden baseline. |
| `timeout` | Timeout in seconds per iteration (default: 60). |

### `audit_supply_chain_provenance`

Experimental: Audit dependency lockfiles: unpinned versions and license policy.

Runs `sdetkit provenance`.

| Argument | What it does |
| --- | --- |
| `repo_root` | Repository to check (default: the server's working directory). |
| `policy` | License policy enforcement level (default: permissive). One of: `permissive`, `allow-copyleft`. |
| `allow_unpinned` | Allow unpinned dependencies without raising warnings (default: false). |

### `extract_agent_context`

Experimental: Slice raw failure logs into token-optimized AST prompts for AI agents.

Runs `sdetkit context`.

| Argument | What it does |
| --- | --- |
| `repo_root` | Repository to check (default: the server's working directory). |
| `log` | Raw test output or failure traceback text. |
| `log_file` | Optional path to failure log file. |
| `max_tokens` | Maximum token budget for prompt payload (default: 1500). |

### `generate_release_dossier`

Experimental: Release evidence dossier and operator plan.

Runs `sdetkit release-room`.

| Argument | What it does |
| --- | --- |
| `repo_root` | Repository to check (default: the server's working directory). |
| `title` | Custom title for executive release dossier (default: SDETKit Executive Release Dossier). |
| `format` | Output report format (default: md). One of: `html`, `json`, `md`, `text`. |
| `step_summary` | Whether to append Markdown summary to GITHUB_STEP_SUMMARY (default: false). |

### `bisect_flaky_test`

Experimental: Bisect git commit history to pinpoint commit and author introducing test flakiness.

Runs `sdetkit bisect`.

| Argument | What it does |
| --- | --- |
| `repo_root` | Repository to check (default: the server's working directory). |
| `target` (required) | Target test id or path (e.g. tests/test_api.py::test_case). |
| `good_ref` | Known good git commit or reference (optional). |
| `bad_ref` | Known bad git commit or reference (default: HEAD). |
| `runs` | Number of test iterations to execute per commit sample (default: 3). |
| `max_commits` | Maximum number of commits in range to search (default: 15). |

### `evaluate_reliability_slo`

Experimental: Evaluate continuous reliability SLOs, pipeline error budgets, and quality policies.

Runs `sdetkit slo`.

| Argument | What it does |
| --- | --- |
| `repo_root` | Repository to check (default: the server's working directory). |
| `runs_path` | Optional path to a test runs JSON file or directory. |
| `policy_path` | Optional path to a custom SLO policy JSON file. |
| `max_flakiness_percent` | Maximum allowed pipeline flakiness rate in percent (e.g. 2.0). |
| `max_p95_latency_seconds` | Maximum allowed P95 CI pipeline latency in seconds (e.g. 1200.0). |
| `min_change_coverage_percent` | Minimum required changed line coverage percent (e.g. 85.0). |
| `format` | Output representation format (default: md). One of: `text`, `json`, `md`. |

### `cluster_failure_signatures`

Experimental: Cluster failure signatures and graph shared root causes across test runs.

Runs `sdetkit cluster`.

| Argument | What it does |
| --- | --- |
| `repo_root` | Repository to check (default: the server's working directory). |
| `input_path` | Optional path to a failed CI log, JSON failure report, or directory. |
| `min_similarity` | Similarity threshold (0.0 to 1.0) for clustering (default: 0.65). |
| `format` | Output representation format (default: md). One of: `text`, `json`, `md`. |

### `run_shadow_qualification`

Experimental: Rerun the tests under several environment-variable profiles and report where results diverge.

Runs `sdetkit shadow`.

| Argument | What it does |
| --- | --- |
| `repo_root` | Repository to check (default: the server's working directory). |
| `target` | Optional target test file or selector (e.g. tests/test_api.py). |
| `profiles` | Optional list of shadow profile names to evaluate (default: baseline, prod_strict, ci_isolated). |
| `timeout_seconds` | Maximum execution timeout in seconds per profile (default: 30.0). |
| `format` | Output representation format (default: md). One of: `text`, `json`, `md`. |

### `evaluate_release_ship_gate`

Experimental: Risk-tiered release gate; with --offline-strict it audits outbound network traffic during the run.

Runs `sdetkit ship`.

| Argument | What it does |
| --- | --- |
| `repo_root` | Repository to check (default: the server's working directory). |
| `tier` | Verification tier (default: auto, dynamically computed from blast radius). One of: `auto`, `1`, `2`, `3`. |
| `blast_radius` | Optional manual blast radius override score (0.0 to 100.0). |
| `offline_strict` | Whether to audit outbound network traffic during the run: connections and DNS lookups that leave the machine are blocked and recorded in the gate's own Python process (default: false). |
| `format` | Output representation format (default: md). One of: `text`, `json`, `md`. |

### `query_ci_cache_and_finops`

Experimental: Release reliability telemetry, drift trend radar, and velocity index; Duration-weighted predictive test sharding and AST subtree caching. `action` runs `sdetkit trend --finops` (`finops_ledger`, the default) or `sdetkit shard --cache` (`inspect_cache`, `shard_status`).

Runs `sdetkit trend --finops` or `sdetkit shard --cache`.

| Argument | What it does |
| --- | --- |
| `repo_root` | Repository to check (default: the server's working directory). |
| `action` | Query action to perform: finops_ledger (default), inspect_cache, or shard_status. One of: `finops_ledger`, `inspect_cache`, `shard_status`. |
| `ci_runner_cost_per_minute` | CI runner compute cost per minute in USD (default: 0.008). |
| `engineer_hourly_rate` | Engineer hourly productivity rate in USD (default: 75.0). |
| `format` | Output representation format (default: md). One of: `text`, `json`, `md`. |

### `advise_operational_remediation`

Experimental: Deterministic operational advisor and prescriptive remediation engine.

Runs `sdetkit advise`.

| Argument | What it does |
| --- | --- |
| `repo_root` | Repository to check (default: the server's working directory). |
| `target` | Optional target test file or directory to diagnose (e.g. tests/test_api.py). |
| `log` | Raw failure output, traceback, or log content to diagnose. |
| `log_path` | Optional path to a test failure or CI log file. |
| `blast_radius` | Optional manual blast radius override score (0.0 to 100.0). |
| `format` | Output representation format (default: md). One of: `text`, `json`, `md`. |

### `replay_test_capsule`

Experimental: Rerun a test failure from a replay capsule with its recorded seed and settings.

Runs `sdetkit replay`.

| Argument | What it does |
| --- | --- |
| `repo_root` | Repository to check (default: the server's working directory). |
| `capsule_path` (required) | Path to the capsule JSON. Use the absolute `replay_capsule` path returned by `hunt_flakes`. |
| `timeout_seconds` | Timeout for the pytest replay in seconds. Defaults to 60. Use whole seconds. |
| `format` | Accepted for compatibility. The tool returns a Markdown summary and structured data. One of: `text`, `json`, `md`. |

### `audit_test_suite_bloat`

Experimental: Report test suite bloat: slow tests, zero-assertion tests and zombie fixtures (changes nothing).

Runs `sdetkit prune`.

| Argument | What it does |
| --- | --- |
| `repo_root` | Repository to check (default: the server's working directory). |
| `targets` | Optional list of test directories or files to audit (default: ['tests']). |
| `min_duration` | Minimum execution duration in seconds to consider for sloth test detection (default: 1.0). |
| `max_bloat_score` | Maximum allowable bloat score (0-100) before flagging an error gate. |
| `strict` | When true, report error if any zero-assertion test or zombie fixture is detected. |
| `format` | Output representation format (default: md). One of: `text`, `json`, `md`. |

### `audit_mock_purity`

Experimental: Audit test mock purity, uncalled assertions, unspecced mocks, and leaked patches.

Runs `sdetkit verify-mocks`.

| Argument | What it does |
| --- | --- |
| `repo_root` | Repository to check (default: the server's working directory). |
| `targets` | Optional list of test directories or files to audit (default: ['tests']). |
| `min_score` | Minimum allowable mock purity score (0-100) before flagging an error gate. |
| `strict` | When true, report error if any mock purity smell is detected. |
| `format` | Output representation format (default: md). One of: `text`, `json`, `md`. |

<!-- mcp-tools:experimental:end -->

## What to tell the agent

The server's instructions already tell agents to start with `attack`, to run `gate_fast` while they work and to call `verify_change` before committing. To make it a rule, add a line to the agent's instructions file (`CLAUDE.md`, `AGENTS.md`):

```markdown
Call the sdetkit `attack` tool on the project and read its verdict: only SHIP is a pass, and
NOT_RUN proves nothing. Before you commit or open a pull request, call the sdetkit
`verify_change` tool and do not proceed unless it reports VERIFIED, or explain each REVIEW
finding. On FAILED, fix the tests it lists under failures and call it again.
```

## Boundaries

- The tools run the repository's own tests and tools, as the agent's own commands would. Most run `python -m sdetkit` with their command in a subprocess and read its report; the others call the command's own function.
- No tool commits, pushes or merges in the repository. The experimental `auto_fix` and `heal_workspace` apply their fixes only with `apply: true`. `--timeout-seconds` defaults to 1800 seconds. It limits the tool subprocess or, for `hunt_flakes`, each pytest invocation. A hunt can take longer across multiple runs.
