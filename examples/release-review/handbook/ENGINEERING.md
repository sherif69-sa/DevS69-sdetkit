# SDETKit engineering handbook

**A practical guide for reviewers, test authors and release engineers**

A release decision needs an answer to three questions. Which checks applied? What did they actually run? What would have failed if the change had been wrong?

This guide uses paths relative to the SDETKit repository. The changes to JUnit handling and the six experimental reporting commands belong to the proposed update. Install the updated checkout or its development wheel before trying those commands. The procedures below include manual review. Running a report command alone cannot establish that a product is ready for release.

| Starting point | Go to |
| --- | --- |
| CI has already run | [Compare reports](#1-compare-reports-without-rerunning-the-project) |
| Review a proposed fix | [Prove the change](#2-prove-the-change-in-a-disposable-checkout) |
| Design tests for an interface | [Map behavior](#3-map-behavior-before-writing-more-tests) |
| Decide whether a green test is meaningful | [Test the tests](#4-test-the-tests) |
| Diagnose an intermittent or disputed failure | [Triage the run](#5-triage-the-run) |
| Add a new project check | [Extend a lane](#6-extend-a-lane) |
| Collect release evidence | [Prepare the review](#7-prepare-the-review) |
| Plan the next version | [Release map](RELEASE-MAP.md) |

## 1. Compare reports without rerunning the project

Start with the complete JUnit XML from a baseline and a candidate. Check the runner, project root, test selection, dependency versions and shard layout first. A change in any of these can explain a difference. Keep a record of both source revisions alongside the files. A digest identifies the bytes of a report. It cannot establish which code produced them.

### Try a regression with unchanged totals

Save the following as `base.xml` in a scratch directory.

```xml
<testsuite name="cart" tests="3" failures="1">
  <testcase classname="cart" name="discount"/>
  <testcase classname="cart" name="rounding"><failure>floor</failure></testcase>
  <testcase classname="cart" name="refund"/>
</testsuite>
```

Save the candidate as `head.xml`.

```xml
<testsuite name="cart" tests="3" failures="1">
  <testcase classname="cart" name="discount"><failure>wrong amount</failure></testcase>
  <testcase classname="cart" name="rounding"/>
  <testcase classname="cart" name="refund"/>
</testsuite>
```

Run this in the scratch directory with the updated package installed.

```bash
python -m sdetkit experimental report junit --base base.xml --head head.xml --format json
```

Both files report two passes and one failure. The comparison should return exit 2 and `FAILED`. Under `runs[0].comparison`, `cart::discount` appears in `regressions` and `cart::rounding` in `fixed`. The failure moved. A gate comparing pass counts alone would miss it.

### Shards and retries

Files following one `--head` belong to the same attempt. Repeat the flag to supply another attempt. Use another comparison entirely for a different revision or environment.

```bash
python -m sdetkit experimental report junit \
  --base base-unit.xml base-integration.xml \
  --head first-unit.xml first-integration.xml \
  --head retry-unit.xml retry-integration.xml \
  --format md
```

If the same test appears twice in separate shards, check the partitioning rule. Two unrelated test suites may emit identical names. Configure stable class or file identities at the producer. Concatenating XML or deleting one result destroys evidence.

| Observed result | Interpretation | Action |
| --- | --- | --- |
| `VERIFIED`, exit 0 | The supplied reports pass the comparison. | Check the original process status, intended suite membership, commit and build identity. |
| `REVIEW`, exit 1 | A case may be missing, skipped or still failing. Runs may disagree. | Read the ID lists and the underlying tests. Resolve each unexplained difference. |
| `FAILED`, exit 2 | A new failure or regression was observed. | Reproduce the named case and compare its behavior on both revisions. |
| `NOT_RUN`, exit 2 | The comparison lacks usable evidence. | Recover complete reports. Check for parse errors, inconsistent totals, duplicate IDs or suites with no executed cases. |

Read the individual runs as well as the combined status. Keep an initial failure even when the retry passes. An inconsistent ID is a lead for investigation. It can mean a changed test selection, a missing shard, nondeterminism or an environment change. Two records containing the same failure do not establish two independent executions. Check the original CI job and attempt IDs.

A test that previously raised a setup error and now reaches a failing assertion has progressed through setup. It remains broken. Look for `error_to_failure` and inspect both logs. Credit recovery only on a final pass.

**Limits.** XML cannot reveal a case absent from both reports. Compare the expected collection inventory too. The comparison reads each report into memory. Use bounded, disjoint shards for large suites and retain the raw files. The comparison reads files directly. The live change verifier in the next section executes project code.

## 2. Prove the change in a disposable checkout

Run project code only in an environment where you would run its tests. Start with a trusted checkout, its documented dependencies and the intended toolchain. Keep evidence outside the checkout. The following Bash example assumes the feature is committed on the current branch and `origin/main` is available locally.

```bash
evidence=$(mktemp -d)
git rev-parse HEAD > "$evidence/head.sha"
git merge-base origin/main HEAD > "$evidence/base.sha"
git status --porcelain > "$evidence/tree.txt"
python -m sdetkit verify change \
  --base "$(cat "$evidence/base.sha")" --head HEAD \
  --base-run full --mutate \
  --out-dir "$evidence/change" --format json > "$evidence/change.json"
```

Keep the command's exit code. A nonzero result is evidence to inspect. For uncommitted changes use `verify change --working-tree` against HEAD. A comparison of commits omits local edits. If the project requires offline execution, prepare dependencies first and use `--network deny` on a Linux worker that supports the required network namespace. Record an unavailable isolation mechanism as a setup failure.

Read `change-verification.json`, `change-verification.md` and the canonical `change.patch` in the output directory. Verify that the patch includes each intended file. A monorepo may need separate runs for projects with independent runners. Check the report's project list and untested changes before assuming coverage.

### Use four observations

| Code | Tests | Question |
| --- | --- | --- |
| Baseline | Original | What already fails, skips or cannot load? |
| Candidate | Original | Did an existing guarantee break? |
| Baseline | New or edited | Can the test actually distinguish the defect from correct behavior? |
| Candidate | New or edited | Does the implementation satisfy the full contract? |

The verifier can rerun supported original pytest modules and report proof from changed tests. Inspect which files it actually ran. Other languages and test layouts can require an independent run of the original tests on the candidate. New compatibility controls can correctly pass on both versions. Label those controls separately from tests that prove a fix.

The default targeted pytest baseline collects tests and reruns selected cases. A collected ID confirms membership only. Use `--base-run full` for a comparison of two complete suites or a claim about all recovered failures. Keep any baseline collection error distinct from an assertion failure. A test that cannot import a newly introduced API can demonstrate that the API was absent, while the candidate still needs a behavioral assertion.

### Read coverage and mutation together

A covered branch was visited. The test may still accept the wrong output. Inspect `changed_coverage` and `mutation` together. For each surviving change, save the altered expression, a distinguishing input and the asserted output. An equivalent mutant needs a written argument or a concrete equivalence check. A mutant that never built, ran only skipped tests or ran out of budget contributes no assertion evidence.

SDETKit's mutation summary includes timed-out mutants in its caught count. Show `killed` and `timed_out` separately in review. Investigate a timeout before claiming a test detects a specific fault. Keep `not_built`, `unfinished` and `not_started` visible beside the score.

## 3. Map behavior before writing more tests

Consider a discount function. The public contract says that eligible orders of at least 100 units get 10% off. An omitted discount setting keeps the original price. A rejected request must leave the stored price unchanged.

| Case | Reproduction | Observation | Wrong implementation ruled out |
| --- | --- | --- | --- |
| Threshold | Eligible order at 99, 100 and 101 | Charge 99, 90 and 90.9 in the agreed monetary representation. | A strict greater-than comparison |
| Eligibility | Ineligible order at 100 | Charge 100. | Discount applied to every order |
| Disabled | Omit the setting and compare the original and changed service. | Preserve the old amount and existing side effects. | Feature enabled by default |
| Rejection | Supply the same invalid input to the API and batch importer. | Both reject it and leave storage and queued work unchanged. | Validation after writing |
| Retry | Interrupt persistence once and replay the same request under the documented retry policy. | Check the final amount and number of accepted operations. | Double discount or lost update |
| Alternate path | Change the rate in a supported configuration source. | Observe the resulting price at the real consumer. | A setting parsed and then ignored |

Use these rows only where the product promises that behavior. Agree on rounding, currency and retry semantics before turning them into assertions. A test author should be able to cite the observable guarantee for every expected value.

### Find the paths a happy-path test missed

1. Identify the public CLI or API, then trace its registry, configuration, dispatcher, adapter and final consumer. A setting can be selected correctly and still be ignored downstream.
2. Map direct calls, wrappers, defaults, aliases and fallback routes. For a multi-step operation try success after failure, failure after success and a failure in the final cleanup. Preserve diagnostic information from earlier attempts.
3. Vary one dimension at a time. Exercise absent, empty, zero, false, whitespace, duplicate values, Unicode, alternate line endings and a large input where the interface accepts them. Pair dimensions where the code branches on both.
4. For a graph traversal, build a chain beyond the first two links, a cycle, a shared child and two disconnected roots. Check both the affected and unaffected sets. For a collection, use values whose order exposes a wrong index calculation.
5. For saved state, start from data written by the previous version. Repeat the operation on one object, a new object with the same identifier and a completely separate object. Check the data after failure and after reopening.
6. Check opt-out behavior against the unchanged version. Compare response, persisted state and visible side effects. Count interactions only when the count is itself a guarantee, such as a single charge, or a performance metric with a measured baseline.
7. For concurrency, use synchronization points to control ordering. Record which worker owns each resource and what happens after cancellation. Use independent temporary directories and a deadline. Avoid sleeps as evidence of ordering.

### Keep doubles faithful

Capture the public shape of a real response from a small local fixture. Preserve omitted fields, nulls, aliases, projections, status codes and error types. Run the same contract test against the double and the real adapter on a supported configuration. A fake that silently adds an identifier or always returns every column can make a correct implementation look broken.

Inject a failure at the shared dependency boundary. Observe the returned error, the state's final value and any jobs already enqueued. An assertion about an internal helper name would reject a different implementation that meets the same guarantee. Compare semantic output unless formatting or order is public behavior.

## 4. Test the tests

Try the [five quality examples](../README.md#check-test-quality-and-review-findings). Use [independent review](REVIEW-GUIDE.md) for the human and AI review process and [the team workflow](TEAM-WORKFLOW.md) to combine all four inputs.

Start with a known-good case and a deliberately incorrect version in a temporary copy. Change exactly one behavior. The unchanged suite should accept the good version and reject the incorrect one for the intended reason.

| Fault to simulate | What a strong test observes |
| --- | --- |
| Replace `>=` with `>` | The threshold case changes. |
| Read the default after accepting an override | The visible output reflects the chosen value. |
| Process only the first item | A distinct later item changes too. |
| Keep only the last error | A failure from an earlier stage remains visible. |
| Return success before persisting | A fresh reader sees the expected stored value. |
| Remove everything in a cleanup step | A sibling resource that must survive is still present. |
| Skip a branch in a repeated call | The next valid operation still runs after cleanup. |
| Swallow a failure in a test helper | The failing case reaches an assertion or a required exception check. |

Before adding a new test, run a second valid design through it. Relax only assumptions the public contract leaves open. Preserve the original failure sample. If a fixture changes, rerun all relevant earlier examples, including known-good cases, and explain every changed ID.

For input generators, save the seed and reduce the smallest failing example. Run the same input against both revisions. Separate pre-existing failures from newly introduced ones. Check properties such as round-trip preservation, stable ordering when promised, repeatability of normalization and consistency between equivalent representations. Record how many generated inputs were invalid or excluded and why.

## 5. Triage the run

Use this order to keep a broken environment from disguising a product defect.

| Symptom | First check | Evidence that resolves it |
| --- | --- | --- |
| All cases skipped | Inspect selection, markers, feature flags and missing dependencies. | A complete run with actual executed cases and a reason for each remaining skip |
| Runner exits with an error but XML looks green | Compare process exit, report timestamp, stderr and the current job ID. | A fresh report produced by this process and its matching exit status |
| Same test fails before and after | Compare the original trace with the candidate trace. | Same cause documented as baseline, or a separate new defect if the cause changed |
| Tests pass alone and fail together | Repeat the original order and seed using the full suite. | A minimal order-dependent pair and a fix that passes in both orders |
| A retry passes | Compare revision, dependency lock, worker count, shard membership and IDs. | An explained environmental change or a reproduced intermittent failure |
| A test disappears | Inspect renames, parameter IDs, collection and CI filters. | A one-to-one mapping or a restored case |
| Timeout or partial shard | Check deadlines, pending work and expected shard inventory. | A complete bounded rerun with every shard accounted for |
| The patch appears unrelated to the failure | Repeat the exact failing command on the base under the same toolchain. | A reproducible baseline result under identical conditions |

Keep a record per attempt. Use a new output directory every time. Capture the commit, patch digest, Python and other runner versions, lockfile digests, selected tests, shard IDs, operating system, effective options, network policy, run time, exit status and report digests. Retain a link to a controlled log if a trace contains sensitive data. Share only the minimal redacted reproducer.

For order problems, begin with `python -m sdetkit flake-hunter --runs 5` on a supported pytest project or `python -m sdetkit attack --lane flakiness` on a supported project. Keep the run order, runner and seed. A changed test list can look like a passing shuffle. Compare membership as well as the failures. Once a cause is identified, repeat the original failing order and one independent order.

## 6. Extend a lane

Use `src/sdetkit/lanes.py` for the record contract and `src/sdetkit/front_door/__init__.py` for registration. Each lane decides whether it applies, runs its engine and translates observations into findings. Keep the implementation in the engine so the standalone command and the combined report agree.

- Check applicability against the repository model. Missing tooling on an applicable project requires a setup action. A project without the relevant technology belongs in the separate list of inapplicable checks.
- Include the command, working directory, return code, duration, output and interpreter in the tool record. Keep raw evidence outside the source tree. A file and line, package and version, or command gives the user a usable location.
- Give each finding a stable rule ID, severity, observed evidence, repair and verification command. Preserve the difference between a blocking failure, a review item and informational context.
- Test an applicable clean project, a project with one known failure, an unavailable tool, a malformed report and an unrelated project. Validate every returned record. Check what the parent command prints and how it exits.
- Test the interaction of two lanes. A blocking failure remains visible alongside a missing check. The combined priority is `NO_SHIP`, `NOT_RUN`, `REVIEW`, then `SHIP`.

Run focused contract tests from the repository root.

```bash
python -m pytest -q tests/test_lanes_contract.py \
  tests/test_front_door_attack.py tests/test_front_door_release_profile.py
```

For a verification change, also run `tests/test_change_verifier.py`, `tests/test_original_tests.py`, `tests/test_changed_mutation.py`, `tests/test_doctor_diagnoses.py` and the proposed `tests/test_junit_evidence.py`. A focused run is one part of release qualification.

## 7. Prepare the review

Use the updated package to display the review catalog.

```bash
python -m sdetkit experimental report checks --format md
python -m sdetkit experimental report checks --help
```

For each group, assign a reviewer, gather the named evidence, and write the actual result. A review record can establish that documentation and evidence are present. A person still needs to verify that each attachment supports the claim.

From a clean checkout of the candidate, initialize one record per revision. Work outside the source tree so the record does not become part of the change being reviewed.

```bash
review_dir=$(mktemp -d)
python -m sdetkit experimental report checks --init \
  --revision "$(git rev-parse HEAD)" > "$review_dir/review.json"
```

Keep the source identifiers and catalog digest generated by the command. Record what was observed, including any limits on the test environment. Store evidence under the review directory. When checking the review, resolve the intended commit independently. Reading the expected revision from the review itself would allow a stale record to validate against itself.

```bash
python -m sdetkit experimental report checks \
  --review "$review_dir/review.json" \
  --revision "$(git rev-parse HEAD)" --format json
```

A blank record should produce `INCOMPLETE` and exit 2. A recorded failure produces `BLOCKED` and exit 2. A pending judgment produces `REVIEW` and exit 1 when all remaining groups pass. `COMPLETE` and exit 0 describe the review record. Publishing still requires the release qualification process.

### When evidence expires

| Change since the previous review | What to check again |
| --- | --- |
| Production code | Affected routes, neighboring entry points, compatibility controls, change coverage and mutations |
| Tests, fixtures or shared helpers | Expected collection, baseline and candidate outcomes, known incorrect implementations and alternative valid implementations |
| Dependency lock, runtime or build context | Clean installation, import location, supported versions, regression suite and artifact contents |
| CI filters, included source paths or runner options | Effective commands, file membership, excluded cases, shard coverage and exit-code handling |
| JUnit reader or report reduction alone | Reprocess retained raw inputs first, then validate the complete path with fresh real output. |
| Catalog or release policy | Create a current review, identify changed expectations and repeat affected checks. |

Keep previous evidence with the original revision. If a new reviewer uses an old result as context, record what remained identical and what was rerun.

For a full project review, keep the release profile unfiltered. Selecting only a single lane narrows the question. Run the commands below independently in a trusted project environment. Preserve the exit code for each.

```bash
python -m sdetkit gate fast --format json --stable-json
python -m sdetkit doctor --format json
python -m sdetkit attack --format json
python -m sdetkit attack --profile release --format json
```

Verify required network conditions separately. Package installation can contact package registries even when optional online lookups are off. Plan a reproducible dependency source and record any incomplete step.

### Example handoff for the discount regression

| Field | Example review entry |
| --- | --- |
| Expected | An eligible 100-unit order costs 90 units. |
| Observed | The candidate charged 100. The baseline charged 90. |
| Reproduction | Run the threshold case in isolation, then the complete cart suite. |
| Control | An ineligible 100-unit order retained the full price on both revisions. |
| Disposition | Hold the change while the threshold regression is open. |
| To close | Restore the inclusive boundary. Recheck both controls, the failing suite and the corresponding mutation. Attach fresh reports to the corrected revision. |

Use the [release map](RELEASE-MAP.md) to place these results in the wider qualification process. A correct local result still needs an installed-package test and the relevant CI evidence.
