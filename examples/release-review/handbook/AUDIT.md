# Audit a change before release review

Start with a question such as “Would the tests catch a missing discount on both the app and the website?” Write down the expected outputs and the test that should detect the defect. Then compare those expectations with the actual job artifacts.

The SDETKit reporting commands read local evidence. They do not run your application, start workers, call an AI service, upload files or publish a release. The separate coverage example below runs project tests and belongs on a trusted worker.

## Try the example

Use a POSIX shell from the root of the updated repository with SDETKit installed in the active environment. Run these blocks in the same shell. The example contains synthetic reports with a fixed revision. Copy it so your recorded manifest stays outside the checkout.

```bash
work=$(mktemp -d)
cp -R examples/release-review/audit/. "$work/"
revision=aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa
python -m sdetkit experimental report audit \
  --manifest "$work/draft.json" --revision "$revision" --preflight
```

### Before running tests

A successful preflight reports `READY_TO_TEST`. Preflight inspects Python test syntax and potential assertion problems, the complete grid of expected results, planned mutations and their target tests, the selected snapshot and the primary candidate's patch identity. It can run before collecting observed results or runtime measurements. It cannot establish that a test actually ran or that an expected result is correct.

Inspect `requirements.json` in the copy. Two channels and five amounts give ten price cases. Two locales, two quantities and two tax settings give eight receipt cases. Omitting one expected combination leaves a gap even when the other seventeen cases are correct.

For a real run, prepare the candidate's patch, environment, tests and selection files first. Include the runtime policy and previous findings when referenced. Every mutation target, including each shared test, must appear in the scenario expectations. Save a successful preflight before starting the jobs.

```bash
python -m sdetkit experimental report audit \
  --manifest "$work/draft.json" --revision "$revision" --preflight --format json \
  > "$work/preflight.json"
```

To bind collection to that plan, read the saved digest into a shell variable. The recording command below uses that digest. The baseline and primary report paths are fixed before testing. You can supply the observed exit codes afterwards and append retries. Review the original plan and repeat preflight if the expected behavior changes.

```bash
plan_sha256=$(python -c 'import json, sys
data = json.load(sys.stdin)
if data["status"] != "READY_TO_TEST":
    raise SystemExit("Resolve the preflight findings first")
print(data["plan_sha256"])' < "$work/preflight.json")
```

### After running tests

The example already contains the observations. Record the plan and file fingerprints, then evaluate the recorded manifest.

```bash
python -m sdetkit experimental report audit \
  --manifest "$work/draft.json" --revision "$revision" --record --expect-plan "$plan_sha256" > "$work/audit.json"
python -m sdetkit experimental report audit \
  --manifest "$work/audit.json" --revision "$revision" --format json
```

Expect `VERIFIED` for the intact example. Inspect the individual sections and `reasons`. The planned `drop-discount` defect should be caught by `cart::discount`. Recording creates an inventory only. Always run verification separately. Keep the original draft, fingerprinted manifest and evaluation result in distinct files.

For a quick negative control, make another copy and substitute the passing report for the defective run in that copy only.

```bash
control=$(mktemp -d)
cp -R "$work/." "$control/"
cp "$control/head.xml" "$control/defective.xml"
python -m sdetkit experimental report audit \
  --manifest "$control/audit.json" --revision "$revision" --format text
```

Expect a nonzero exit. The changed bytes invalidate the recorded collection and the mutant's declared failing exit no longer agrees with the XML. Inspect both reasons. Retain the original copy for comparison.

## Collect evidence for a real change

Start with a new evidence directory for each revision. In the [team workflow](TEAM-WORKFLOW.md), keep this collection under `$REVIEW_DIR/audit/` when assembling the review. Use the example's `draft.json` as a schema reference and replace all synthetic data. In a clean checkout of the candidate, use `revision=$(git rev-parse HEAD)` and put that full lowercase commit ID in the plan and each attempt. Use paths relative to the manifest directory with forward slashes. Keep regular files inside that directory and avoid links, parent traversals and overlapping snapshot roots.

Keep all eight keys under `checks`. During full verification, a section other than `replay` that genuinely cannot apply can use a value such as `{"not_applicable":"This change has no Python source."}` to request human review. Exclusions can prevent a successful preflight. Missing evidence for an applicable check needs investigation.

### 1. Inspect the tests with `assertions`

List each Python test source once. Include the files containing the actual test functions. Inspect the reported file, line, rule and proposed remedy. A check inside a loop may never run. Assert the expected row count and repeat with an empty response. A callback may never fire. Count invocations and inspect its output. Review broad exception handling, unverified outcomes, patches used from threads and SQL alias extraction after case conversion.

These are static warnings. A helper may perform a valid assertion the scanner cannot see. Reproduce the concern before editing a test. See [Engineering checks](ENGINEERING-COVERAGE.md) for paired controls.

### 2. Compare the original suite with `snapshot`

Save an untouched source tree as `base` and the actual restored test tree as `snapshot`. Use two separate directories. List nonoverlapping paths in `required`, including fixtures and runner configuration. An empty list selects the entire tree. Check missing and changed files first, then investigate additions that might affect collection. A possible rename is a clue. Confirm whether the runner still discovers the same tests.

### 3. Preserve each run in `replay`

Save baseline JUnit XML and the actual process exit status. Run the candidate and preserve its XML separately. The primary candidate must include every baseline case. It may add cases. Later attempts must contain the primary case set.

Record a unique `id`, `role`, `revision`, `xml`, integer `exit` and paths to four nonempty artifacts per attempt.

| Artifact | Save |
| --- | --- |
| `patch` | Exact patch bytes tested, including the full diff for the primary candidate. |
| `environment` | Stable worker description with runtime, dependency, plugin and configuration versions. |
| `tests` | For one reviewed source, use the same path as in `assertions`. Otherwise provide a JSON inventory such as `{"files":{"base/tests/test_cart.py":"<sha256>"}}` with exactly the reviewed paths and the lowercase SHA-256 of each file. Save additional fixtures in the snapshot. |
| `selection` | Runner options, filters and a stable list of selected case IDs. |

Start with a `candidate`. Another candidate requires different patch bytes. A `retry` matches a previous candidate patch. A `repair` records an intervention and cannot erase an earlier failure. Give every attempt its own XML path and keep the last three input artifacts byte-identical across comparable attempts. Start a separate comparison when those inputs change.

Keep the original exit code even on failure. The comparison expects 0 for success and 1 for assertion failures. Runner errors, contradictory exits and entirely skipped runs are inconclusive. Distinct patch bytes cannot establish independent authorship.

### 4. Measure changed paths with `branches`

Point `diff` at the primary candidate's patch and `coverage` at coverage.py JSON generated with branch measurement enabled. For a standalone pytest collection, use an isolated candidate checkout with a fresh coverage data file. Set `evidence` to the absolute directory containing the new draft and `base_commit` to the reviewed base revision. Prepare the diff before preflight.

```bash
git diff --no-ext-diff "$base_commit" "$revision" > "$evidence/change.diff"
```

After successful preflight, use this block for a standalone collection with a fresh `head.xml` path. If the team verifier already produced the primary XML, omit `--junitxml="$evidence/head.xml"` to preserve that file. Collect coverage with the same selection.

```bash
test_exit=0
python -m coverage run --branch -m pytest --junitxml="$evidence/head.xml" || test_exit=$?
printf 'Candidate exit %s\n' "$test_exit"
python -m coverage json -o "$evidence/coverage.json"
```

Use your project's actual test selection. Capture the test exit before any later command. If the job uses subprocesses, combine their data before exporting JSON. Match repository-relative paths. Examine missing exits even where the line itself executed. Review unclassified lines against the source and check for a stale report.

### 5. Compare public results with `scenarios`

Define each requirement's `id`, `axes` and `expected` rows before executing it. Each combination needs one `when`, typed `output` and linked `test` using the primary JUnit identity. Capture the real public operation's result separately in `observations.rows` with `requirement`, `when` and `output`. Preserve nested values and types. JSON `true`, `1` and `1.0` are distinct.

Optionally point `scenarios.reference` to a separate observation file from a direct execution, such as a native library call with the same settings. Both files are checked against the contract. Investigate requirements that fail on every eligible candidate, including shared fixture errors. A linked passing test cannot prove the producer captured the stated output.

### 6. Track decisions with `history`

Keep `previous` and `current` files with a `findings` list. Retain stable IDs. A current `fixed` finding needs a passing `test` and a nonempty local `evidence` file. Keep unresolved issues `open`. Investigate dropped or reopened findings.

To track assertion decisions, include an `expectations` list in both history files. Each entry needs `id`, `decision` (`required` or `rejected`), `test` and `reason`. Required tests should pass. Check rejected expectations against the actual selection and investigate reversals or reassigned tests. Never invent a historical finding to populate the files.

### 7. Observe workers with `runtime`

Set the policy before running the workload. Specify `max_argument_bytes`, `max_peak_bytes`, `max_duration`, `min_parallel` and expected `state_after`. An optional `checkpoint` requires the minimum parallelism at a particular instant, such as cancellation.

Record every worker's unique ID and workspace, start and finish on a common clock, argument bytes, peak bytes, remaining resource count and observed final state. Use consistent time units. A worker counts at the checkpoint when `start <= checkpoint < finish`. Adjacent intervals do not overlap. Confirm that zero resources remain after teardown using the worker supervisor or job logs.

### 8. Challenge the suite with `mutations`

Plan a distinct `id` and nonempty `tests` list for each deliberately introduced defect. Optional `shared_tests` in the plan file adds common targets to every mutant. All targets must pass on the primary candidate. Apply one defect at a time to a disposable copy and retain exactly one run per ID with its own XML and observed exit.

At least one target must fail by assertion. Missing or skipped targets, unrelated failures and runner errors cannot establish detection. If all targets pass, inspect the surviving defect and add a distinguishing example where appropriate. Verify the cause of each failure in the original logs.

## Interpret the result and include it in review

For a real collection, set `work` to your evidence directory and `revision` to the trusted checkout's full commit ID. Follow the preflight and fingerprint steps above **before** running the tests. Use that saved fingerprint for recording after collection, then verify the recorded manifest. If a planned input changes, create a fresh collection and retain the earlier evidence.

| Verification result | Exit | Next step |
| --- | --- | --- |
| `VERIFIED` | 0 | Inspect evidence provenance and decide whether coverage is adequate. |
| `REVIEW` | 1 | Investigate warnings, exclusions and disputed decisions. |
| `INCOMPLETE` | 2 | Recover missing or inconsistent inputs and repeat the affected checks. |
| `BLOCKED` | 2 | Reproduce the defect, correct it and collect evidence again. |

To include an audit, prepare the checklist and its attachments using the [team workflow](TEAM-WORKFLOW.md). Set `REVIEW_DIR` to the absolute directory containing the completed `review.json`. Put the recorded manifest and its inputs in the `audit/` subdirectory, preserving their relative paths. Use the same baseline and primary candidate XML bytes for the audit and the first JUnit comparison. The synthetic example alone cannot supply a complete project review.

Run this from the trusted candidate checkout to include the audit alone. The [runner integrity guide](INTEGRITY.md#include-the-controls-in-a-release-review) shows how to include both optional assessments.

```bash
revision=$(git rev-parse HEAD)
python -m sdetkit experimental report release \
  --review "$REVIEW_DIR/review.json" --revision "$revision" \
  --audit "$REVIEW_DIR/audit/audit.json" --format md
```

The release report reevaluates the supplied audit and checks the primary XML alignment. Even `READY_FOR_REVIEW` leaves the release decision with the team. No command in this guide grants publication approval.
