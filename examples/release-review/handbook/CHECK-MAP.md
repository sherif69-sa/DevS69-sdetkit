# Where each release check comes from

**28 groups · 196 procedures · 7 procedures per group**

The engineering lessons here came from debugging real discrepancies. A suite appeared to pass after tests disappeared. A corrected fixture exposed a second defect. An option reached the right configuration object but never reached the program that used it. The catalog turns each class of failure into a repeatable review.

This map compares the source at `759618267b25abd7a3b2ef4212b917edd115ed22` with the proposed SDETKit update. The catalog lives in `src/sdetkit/data/release_checks.v1.json`. Use the group ID in each heading to find its seven procedures, suggested commands, evidence and corrective actions.

## What actually runs

| Operation | Automatic behavior | What the reviewer owns |
| --- | --- | --- |
| `doctor`, `verify change` and mutation testing | Existing checks run when invoked on an applicable project. The update changes how they handle missing or contradictory results. | Confirm that they tested the intended project, options, revision and suite. |
| `experimental report junit` | Reads supplied reports, compares cases across attempts and records file digests. | Verify the jobs and build inputs. Explain missing cases and inconsistent outcomes. |
| `experimental report checks` | Displays procedures, produces a review form or checks the structure and evidence digests of a supplied record. | Run the relevant procedures, record observations and evaluate the attachments. |
| `experimental report quality` | Checks labeled test outcomes, requirement mappings and resolutions for human and AI findings. | Establish correct labels, complete coverage and authentic reproductions. |
| `experimental report audit` | Checks the plan before execution, then evaluates eight sets of observations against it. | Review the required behaviors and the completeness of the supplied data. |
| `experimental report integrity` | Compares test IDs, exit codes and job conclusions across the candidate and three runner controls. | Confirm how the controls were produced. |
| `experimental report release` | Combines the four review attachments and checks XML identity. With both optional plans it also compares runner, test and selection fingerprints. | Verify the producer, job configuration and distribution. |
| CI and release workflows | Existing workflow triggers determine which jobs run. | Review qualification results and decide whether to promote a candidate. |

**The 196 procedures are engineering instructions.** Opening the form or checking its recorded evidence executes none of their example shell commands. The added test cases below identify specific automated behaviors. They do not prove every catalog procedure ran against a release candidate.

The labels **Changed** and **New** identify executable product changes. **Review** means this group gains a documented procedure and evidence record, with the underlying engineering judgment still required. Existing checks may provide part of the evidence for either kind of group.

## Scope, contract and reproducibility

### 01 · `scope` · Change scope and ownership

- **Lesson and risk.** A fix covered the main route but left equivalent operations in sibling modules untouched. A successful local test could hide inconsistent behavior between entry points.
- **Existing.** `verify change` identifies affected projects and code it could not test. A Git diff exposes changes to CI and other files beside the implementation.
- **Review.** Map the user operation to every affected consumer. Keep the original reproduction, one unaffected control and an explanation of each changed path. Check untracked files separately. A diff cannot decide whether scope is appropriate.

### 02 · `contract` · Requirements and acceptance criteria

- **Lesson and risk.** A test required one internal call signature even though an alternative design returned the correct result. That would reject a compatible implementation.
- **Existing.** Test integrity checks detect some weakened assertions. They cannot infer the intended requirement from source code.
- **Review.** Keep a table of requirement ID, observable outcome, test ID and acceptable alternatives. Ask an independent reader to predict an unfamiliar case. Resolve differences before treating the test as a blocker.

### 03 · `baseline` · Revision identity and reproducibility

- **Lesson and risk.** Replaying a changed selection gave different totals without changing production behavior. A failed baseline also made a comparison appear cleaner than it was.
- **Existing.** Change verification records source revisions and patch identity. The targeted pytest baseline can collect IDs without executing every case.
- **Changed.** Baseline timeouts, unusable reports and certain unexplained runner failures prevent verification. Preserve full commit IDs, selected tests, lockfile hashes and both original logs. Check the environment independently. See J03, J14, J16 and R02 below.

### 04 · `environment` · Build, installation and runtime isolation

- **Lesson and risk.** A build succeeded locally because a required file was already present. A fresh worker missed it. Other failures disappeared when suites received private writable temporary directories.
- **Existing.** The install lane exercises Python, npm and Rust packaging. Doctor identifies missing tools. Candidate jobs test installed distributions.
- **Review.** Compare tracked files, build context, wheel contents and actual imports from outside the checkout. Keep a clean install log and one missing-prerequisite result. Verify the new JSON and HTML assets in the installed wheel. A source-tree import cannot establish packaging completeness.

### 05 · `harness` · Test runner integrity

- **Lesson and risk.** A runner returned successfully after skipping every case. Another execution produced a nonzero exit with no corresponding failing case. Either could give a misleading green result.
- **Existing.** CI weakening checks inspect changed test steps. Original-test replay checks supported changes to pytest files.
- **Changed.** The verifier checks for an unexecuted suite and contradictory exits. Doctor removes obsolete XML before a collection retry and recognizes an unusable successful run. Keep each command, exit, original XML and the job conclusion. Test the actual wrapper with passing and failing controls. See J01, J02 and J06.

## Implementation and behavior

### 06 · `implementation` · Implementation quality for fixes and new features

- **Lesson and risk.** Fixing one of several readers left the same malformed input interpreted differently elsewhere.
- **Existing.** Ruff, mypy and `scripts/check_quality_truth_baseline.py` check code quality and the declared type-checking inventory.
- **Changed.** A shared reader in `src/sdetkit/junit.py` now serves multiple consumers. Inspect the callers that normalize IDs and format findings. Save a matched set of input files, reader outcomes and diagnostics. Other report formats still need their own checks. See J07–J08.

### 07 · `code-review` · Code review by failure mode

- **Lesson and risk.** A fix can look complete inside a helper while an actual caller drops the option, a cache key merges versions or cleanup discards the original error.
- **Review.** Trace both a fix and a new feature from entry to final read. Keep a measured scale check and compare recovery after a second failure. See the independent review guide.

### 08 · `compatibility` · Compatibility and defaults

- **Lesson and risk.** An opt-in feature caused extra work on requests that never enabled it. Returning the old value did not guarantee unchanged side effects.
- **Existing.** Full baseline execution and supported original-test replay expose some behavioral changes.
- **Review.** Compare defaults, explicit false, enabled cases and old data. Record returned values, persisted state, calls and warnings. Verify intentional changes to skipped-test reporting against existing integrations. No automatic comparison proves compatibility for all downstream consumers.

### 09 · `boundaries` · Data boundaries and invariants

- **Lesson and risk.** A namespaced element escaped detection, and duplicate identities let a later success replace a failure. Simple examples missed both cases.
- **Existing.** The verifier already parsed pytest XML and compared case IDs.
- **Changed.** The reader handles namespaces, checks declared totals and rejects ambiguous case evidence. Keep minimal XML for each supported edge and a valid neighboring control. Separately test domain-specific limits and round trips. See J07, J08 and J12.

### 10 · `integration` · Routing and downstream behavior

- **Lesson and risk.** An option appeared in a manifest but a later script read a different input. Inspecting the manifest alone credited a feature the user never received.
- **Existing.** Project checks exercise configured commands. Field records capture effective commands and findings.
- **Review.** Give two providers distinguishable results. Follow direct, aliased and fallback calls through the actual executable. Save the chosen provider, consumed inputs and final result. Confirm a later record in a batch changes when its input changes.

### 11 · `state` · State, concurrency and recovery

- **Lesson and risk.** A guard intended to prevent duplicate work also suppressed a valid second operation. Cleanup errors hid the original cause.
- **Existing.** Real-run tests and isolated verification can exercise repeated operations in a temporary checkout.
- **Changed in a limited case.** The pytest reader preserves a legitimate assertion failure plus a teardown error for the same test. See J12. Application retries, rollback and concurrent ownership remain manual design reviews. Keep an event timeline, post-failure state and a successful independent second operation.

### 12 · `fixtures` · Test doubles and fixture fidelity

- **Lesson and risk.** A fake exposed a field absent from a real response. A correct implementation failed only against the invented input.
- **Existing.** Original-test replay compares behavior before and after test edits. A faithful protocol still needs an independent reference.
- **Review.** Compare the fixture to a sanitized real response. Include missing fields, aliases, projections and errors. Change one fixture assumption and replay the same cases. Save the before-and-after ID list and the contract that supports the correction.

## Test strength and execution evidence

### 13 · `regression` · Regression coverage and change proof

- **Lesson and risk.** Two runs had equal pass counts because one previously failing case recovered while a different case regressed. Repairing a setup helper also exposed a later assertion failure.
- **Existing.** `verify change` compares test IDs between revisions and checks whether changed tests demonstrate a difference.
- **New.** Compare saved baseline and candidate XML without running the project again. Separate missing IDs, recoveries, new failures, skips and errors. Keep the raw files and machine-readable transitions. Verify why a case disappeared before accepting a rename. See J04, J09 and J10.

### 14 · `assertions` · Test design and observable outcomes

- **Lesson and risk.** A cleanup test checked only that an item was removed. A faulty implementation deleting every sibling still passed.
- **Existing.** Test integrity detects removed assertions, some loosened comparisons, added skips and weakened CI steps.
- **Review.** Require both the intended effect and the invariant that must survive. Keep a plausible wrong result the assertion rejects and a different valid implementation it accepts. Check that the assertion actually executes on the relevant branch.

### 15 · `traceability` · Test quality and coverage gaps

- **Lesson and risk.** A line was reached in CI even though an incorrect result at that line would pass every assertion.
- **New.** Map each stated requirement to specific test IDs. The quality plan checks that they execute on all three inputs and detect a real difference. It cannot infer omitted requirements. See Q01–Q03.

### 16 · `mutation` · Changed-line coverage and mutation testing

- **Lesson and risk.** A test reached a changed line but ignored its result. In another run, skipped cases made a mutation look as if it had survived real tests.
- **Existing.** Changed-line coverage and `verify change --mutate` expose uncovered lines and surviving mutations.
- **Changed.** An all-skipped mutation run or an unexplained nonzero exit without a failing case cannot demonstrate survival. See J05. Save the operator, changed line, test IDs and separate outcome counts. Review equivalent mutations, timeouts and behaviors the available operators cannot represent.

### 17 · `stability` · Flakiness and resource limits

- **Lesson and risk.** Shared filenames caused apparent test failures. A subsequent run used a different test selection and seemed to recover.
- **Existing.** `flake-hunter` and the flakiness lane vary test order on supported runners and retain replay information.
- **New supporting evidence.** Repeated `--head` groups identify differences between saved attempts. That observation alone cannot diagnose a flaky test. Keep seeds, worker count, suite membership, timing, resource limits and an isolated replay. See J09.

### 18 · `reports` · JUnit reports, shards and retries

- **Lesson and risk.** A merged report could omit a shard or contain the same case twice. A clean retry could obscure the first failing run.
- **Existing.** Per-run JUnit files and the verifier's evidence hashes were available for individual changes.
- **New.** `experimental report junit` accepts disjoint shards per attempt, checks report structure, retains input digests and reports discrepancies. Byte-identical copies of a failing shard do not count as distinct sources for `repeated_failures`. Reconcile the expected shard list with the supplied files. A shard missing from both inputs cannot be inferred from their content. See J07–J12 and J15.

## Delivery and feedback

### 19 · `dependencies` · Dependency and data handling review

- **Lesson and risk.** A local environment supplied undeclared packages. Diagnostic output also carried machine-specific information inappropriate for a public artifact.
- **Existing.** Dependency and code security lanes inspect supported project files. The install lane checks selected package ecosystems.
- **Review.** Preserve a dependency diff, lockfile hashes, audit coverage and a reviewed distribution inventory. The saved comparison summarizes IDs and counts without reproducing full failure text. Test names and filenames can still contain sensitive values. Check them before sharing. Offline coverage remains a separate release concern.

### 20 · `ci` · CI integration and failure diagnostics

- **Lesson and risk.** A runner emitted a file URL in place of a path. Another sent compiler diagnostics to a different stream. The report lost the stable test ID or showed only a generic build failure.
- **Existing.** The verifier reads runner-specific output and produces JSON and human-readable reports.
- **Changed.** The Node reader handles local file URLs and retains a failure over a later pass for a duplicate display name. The Go reader can associate older compiler stderr with its package. Keep the original event stream, project-relative ID and package diagnostics. Check the actual CI image separately. See J13.
- **CI selection.** The proposed `.github/workflows/front-door.yml` edit adds the shared JUnit reader to the paths that trigger the slow checks. The existing `tests/test_front_door_workflow.py::test_every_file_the_slow_lanes_load_or_install_starts_them` guards the dependency list. The edit does not schedule a full manual release review.

### 21 · `decision` · Test calibration with valid and defective examples

- **Lesson and risk.** A missing tool and a fully skipped run both left no failing assertions. Neither proved that the project passed. Conversely, a defect in a fixture could wrongly block a healthy change.
- **Existing.** The planted fixtures and field corpus compare observed decisions against known cases and independently reviewed projects.
- **Changed.** The updated verifier and doctor handle additional incomplete runs. See J01–J06. Keep healthy, faulty and unavailable-tool controls for every affected entry point. Recheck both attack profiles. Passing unit tests cannot certify the current field corpus.

### 22 · `false-positives` · False positives and incorrect rejections

- **Lesson and risk.** An assertion on an internal helper call rejected a second implementation that met the public contract.
- **New.** Run the same assertions on an independently validated alternative. A failure on a labeled valid case is a possible false alarm. Confirm the label and the reason before changing a test. See Q02.

### 23 · `false-negatives` · False negatives and incorrect passes

- **Lesson and risk.** A passing example checked only the first element, only a default or only one direction of an operation.
- **New.** Label a single faulty variant and record the test expected to reject it. If all mapped cases pass, investigate the missed defect. Neither an error nor an unrelated failure establishes detection. See Q02 and Q03.

### 24 · `ai-review` · AI-assisted code and test review

- **Lesson and risk.** An automated finding may cite the wrong method or describe an unsupported requirement. A plausible claim can also reveal a real gap.
- **New.** The quality plan records source, affected requirement, location, reviewer dispositions and evidence digests. It checks for duplicate reviewer IDs and observations. A conflict stays open until a separate reviewer resolves it. See Q04 and Q06. The team verifies reviewer identities and evidence content.

### 25 · `interfaces` · CLI, API and documentation consistency

- **Lesson and risk.** A helper returned the expected data while the public command selected another path. Examples could also describe behavior available only in the checkout.
- **Existing.** Help, command inventory, documentation and integration tests protect public entry points.
- **New.** The report commands provide JUnit comparison and a release catalog. The catalog can generate an offline HTML form and JSON review template. Save rendered examples and return codes from the installed package. Verify browser interaction separately from template rendering. See J09, J10 and R01.

### 26 · `qualification` · Release candidate qualification

- **Lesson and risk.** A build was refreshed after validation. The previous report could describe a different package with the same version.
- **Existing.** The candidate workflow checks manifests, artifacts and installed-wheel results. Publication is a separate operation.
- **Review.** Require the intended source revision and actual distribution digests. Recheck packaged assets and tests outside the checkout. Preserve the two interpreter reports, field corpus comparison and rollback exercise. External publication settings, publication and rollback are outside the proposed review validator.

### 27 · `independent-qa` · Independent release candidate validation

- **Lesson and risk.** An apparently clean release used a result from a different build or lost a failing suite in aggregation.
- **New.** Repeat acceptance tests on the installed package. The combined report checks project coverage, change identity, XML alignment and the quality plan. Inspect raw job logs and match the actual distribution to the manifest. See R07–R10.

### 28 · `follow-up` · Evidence freshness and continuous improvement

- **Lesson and risk.** A green record survived a change to a test, input or procedure. A repeated failure consumed time because the original reproduction was never made reusable.
- **Existing.** Repository regression tests, field records and packaging manifests preserve examples and artifact identity.
- **New.** The catalog validator checks the supplied revision, catalog digest, group coverage, recorded completion and attached evidence digests. See R02–R06. A reviewer must assess the contents, resolve pending findings and add a lasting regression case. A matching hash cannot prove that the attachment answers the question.

## Test index for the proposed changes

Run these tests from the updated repository with its test dependencies installed.

```bash
python -m pytest -q tests/test_junit_evidence.py tests/test_release_checks.py tests/test_review_quality.py
```

The IDs below point to test functions. Each parametrized function can exercise several cases. To run one function append `::` and its exact name to the file path.

| ID | Function in `tests/test_junit_evidence.py` | Behavior under test |
| --- | --- | --- |
| J01 | `test_skipping_every_test_cannot_verify_a_change` | An all-skipped result cannot verify a change across the listed runner inputs. |
| J02 | `test_runner_failure_without_a_failed_case_is_not_green` | An unexplained failing process remains visible. |
| J03 | `test_unavailable_baseline_cannot_verify_a_change` | An unavailable baseline differs from a valid targeted collection. |
| J04 | `test_skipping_a_failing_test_is_not_recovery` | A skipped former failure requires attention. |
| J05 | `test_a_skipped_mutation_run_proves_nothing` | Survival requires usable evidence. |
| J06 | `test_a_real_pytest_run_with_no_executed_cases` | Real pytest and doctor handle an all-skipped suite. |
| J07 | `test_invalid_evidence_never_overwrites_a_failure` | Ambiguous, incomplete and malformed reports cannot supply a clean result. |
| J08 | `test_namespaced_errors_are_failures` | Namespaced error details survive parsing. |
| J09 | `test_compare_saved_runs_including_a_retry_and_two_shards` | A retry preserves earlier failures, file hashes and inconsistent IDs. |
| J10 | `test_outcome_transitions` | Status, exit and case transitions agree. |
| J11 | `test_duplicate_shards_and_unreadable_baselines` | Invalid report inputs produce an incomplete comparison. |
| J12 | `test_real_pytest_teardown_error_keeps_both_causes` | One test can fail in its body and again during cleanup. |
| J13 | `test_node_urls_and_go_compiler_output_are_bound_to_the_right_test` | Synthetic runner events retain the correct project paths and package errors. |
| J14 | `test_unreadable_full_baseline_requires_a_rerun` | A full baseline without usable outcomes cannot verify a change. |
| J15 | `test_reusing_a_shard_does_not_invent_a_second_failure` | A copied shard cannot establish a repeated failure. |
| J16 | `test_vitest_report_with_incomplete_results_cannot_verify_a_change` | A simulated Vitest report with missing results blocks verification. |

| ID | Function in `tests/test_release_checks.py` | Behavior under test |
| --- | --- | --- |
| R01 | `test_catalog_is_available_from_the_cli_and_template` | Catalog groups appear in templates and rendered output. |
| R02 | `test_template_requires_current_evidence_for_each_check` | A changed revision or changed file invalidates completion. |
| R03 | `test_inconsistent_evidence_blocks_the_review` | Missing rows, duplicated IDs, unexpected IDs and invalid evidence are rejected. |
| R04 | `test_review_and_failure_remain_visible` | Review and blocking outcomes stay distinct. |
| R05 | `test_missing_or_ambiguous_steps` | Missing, repeated or invalid procedure indexes cannot establish completion. |
| R06 | `test_incomplete_or_invalid_review_gives_a_diagnostic` | Invalid input produces a useful incomplete result. |
| R07 | `test_release_summary_requires_machine_and_human_evidence` | Only a completed record with consistent machine reports is ready for review. |
| R08 | `test_failed_change_with_no_collected_tests_stays_blocked` | A failed change that stopped collecting tests remains blocked. |
| R09 | `test_release_summary_joins_the_verifiers_own_xml` | An actual verifier fixture produces matching XML and change reports. |
| R10 | `test_release_summary_cannot_hide_missing_or_contradictory_inputs` | Omissions, stale reports, hidden failures and contradictory results prevent clearance. |

| ID | Function in `tests/test_review_quality.py` | Behavior under test |
| --- | --- | --- |
| Q01 | `test_quality_control_pair_accepts_the_alternative_and_detects_the_defect` | A valid alternative passes and mapped tests catch a defect. |
| Q02 | `test_quality_distinguishes_false_alarms_missed_defects_and_broken_runs` | Separate an incorrect rejection, missed defect and incomplete execution. |
| Q03 | `test_quality_incomplete_evidence_never_passes` | Reject stale, incomplete or unrelated controls. |
| Q04 | `test_ai_findings_need_independent_review_and_disagreements_stay_open` | Require two reviews and an independent resolution for a dispute. |
| Q05 | `test_observed_failure_outweighs_a_skipped_control` | Preserve a failure when another observation is missing. |
| Q06 | `test_human_finding_cannot_be_outvoted_by_the_same_reviewer` | Repeated identities and unknown requirements cannot resolve a finding. |

**Verification boundary.** This index records test coverage in source. Use the actual run logs for pass counts, skips, environment limitations and failures. Product-specific semantics, cross-version compatibility, complete real-project qualification and release approval remain unverified by this map.

For worked examples see [Engineering handbook](ENGINEERING.md). For milestone targets and publication checks see [Release map](RELEASE-MAP.md).
