# From a developer's fix to a team release review

**Example**
A checkout team fixes a discount rounding error. The original rounding test now passes, but a different test fails at the discount threshold. The number of passing tests is unchanged. The team needs the named regression, a check of the whole project and a reviewer who can explain both results.

Use the proposed SDETKit update in a trusted environment. The examples use Bash, a single Python project with pytest, a clean candidate branch and a current `origin/main` reference. The example in [Engineering handbook](ENGINEERING.md#try-a-regression-with-unchanged-totals) demonstrates the same failure with small XML files.

## Before the first run

Use [the engineering checks](ENGINEERING-COVERAGE.md) to identify the affected public operations, boundaries and failure paths. For each requirement, name the expected result, a valid alternative and a plausible defect. Follow [the audit walkthrough](AUDIT.md) to prepare the snapshot, patch, test inventory and expected cases in a new evidence folder. Run preflight and save its fingerprint. Resolve gaps before collecting expensive results.

## 1. Developer or CI producer

Check out the intended commit. Verify the working tree is clean. Use the project's documented dependencies and an independently installed copy of the updated SDETKit. Save the following as a Bash script outside the project and run it from the project root. It keeps each producer's exit status and diagnostic output beside its JSON.

```bash
set -eu
commit=$(git rev-parse HEAD)
base=$(git merge-base origin/main HEAD)
folder=$(mktemp -d)
printf 'Review folder: %s\nCandidate: %s\nBase: %s\n' "$folder" "$commit" "$base"
printf '%s\n' "$commit" > "$folder/candidate.sha"
printf '%s\n' "$base" > "$folder/base.sha"

capture() {
  name=$1
  shift
  rc=0
  python -m sdetkit "$@" > "$folder/$name.json" 2> "$folder/$name.log" || rc=$?
  printf '%s\n' "$rc" > "$folder/$name.exit"
  printf '%s exited %s\n' "$name" "$rc"
}

capture change verify change --base "$base" --head "$commit" \
  --base-run full --out-dir "$folder/run" --format json
capture comparison experimental report junit \
  --base "$folder/run/tests-base.xml" --head "$folder/run/tests-head.xml" \
  --format json
capture project attack --profile release --format json
python -m sdetkit experimental report checks --format html > "$folder/review.html"

result=0
for name in change comparison project
do
  code=$(cat "$folder/$name.exit")
  if [ "$code" -gt "$result" ]
  then
    result=$code
  fi
done
exit "$result"
```

Keep the folder as a protected CI artifact even if the script exits nonzero. A missing file, interrupted producer or invalid JSON requires investigation. Retain the original XML, logs, job ID, tool versions and process exits. The project check uses the full release profile without lane filters. The live verifier and project checks can run project code, so run them on an appropriate worker.

Use the original verifier XML files as the baseline and first candidate in the audit. Keep the observed test process exits separate from the verifier's overall exit. Save the other required inputs in the audit folder. Follow [the recording steps](AUDIT.md) with the preflight fingerprint and keep the resulting audit.json and all its inputs together under the review directory in a subfolder named audit. For uncommitted edits, keep the review provisional until the tested candidate can be identified independently.

Collect the [runner integrity controls](INTEGRITY.md) through the same entry point. Place integrity.json with the audit files. Use the same candidate XML and identical runner description, test inventory and selection across both records. Preserve the job conclusion and process exit independently.

## 2. Reviewer

In the reviewer's shell, set `REVIEW_DIR` to the absolute folder printed by the producer or the root of the downloaded artifact. The producer's shell variables expire when the script exits. Run the following commands from the trusted candidate checkout. Compare the printed commit with `candidate.sha` and the CI job before proceeding.

```bash
: "${REVIEW_DIR:?Set REVIEW_DIR to the absolute review directory}"
commit=$(git rev-parse HEAD)
printf 'Checkout: %s\n' "$commit"
cat "$REVIEW_DIR/candidate.sha"
```

Open `review.html` from the trusted installation. Enter the full candidate commit from the checkout and choose **Set revision**. For each group, check only the procedures performed, record the result in **Observations**, select the evidence file and choose the actual outcome.

| Review group | Required JSON attachment | Inspect |
| --- | --- | --- |
| `regression` | `change.json` | Correct baseline and candidate, full baseline, regressions and weakened tests |
| `reports` | `comparison.json` | Same run's XML, missing and newly failing IDs, recoveries and skips |
| `qualification` | `project.json` | Full release profile, applicable checks, omissions and unresolved findings |
| `decision` | `plan.json` | Requirement IDs, controls, the verifier's candidate XML, and finding dispositions |

Build `plan.json` in the review directory using the [quality examples](../README.md#check-test-quality-and-review-findings). Use the current revision, `run/tests-head.xml` as the candidate, and separate files for the valid and defective examples. Record the paths relative to the plan. The [independent review guide](REVIEW-GUIDE.md) covers code quality, new features, false alarms and missed defects. Validate the plan in the same shell.

```bash
python -m sdetkit experimental report quality --plan "$REVIEW_DIR/plan.json" --revision "$commit" --format json
```

Attach the plan itself so the final summary can recheck every observation. Keep all referenced files in place. The first comparison must use exactly the XML files from the full verifier run. Add retries as later attempts. This combined workflow supports one project with one base file and one candidate file from that run.

Complete the other groups with their own evidence. The browser computes SHA-256 locally. Choose **Export JSON** and keep `review.json` beside the selected files. Each attachment is referenced by relative filename and digest. Preserve its original bytes. The export does not contain the attachments.

For a text-based review, initialize a blank record from the same checkout. The subshell protects an existing `review.json` from being overwritten.

```bash
(
  set -eC
  python -m sdetkit experimental report checks --init \
    --revision "$commit" > "$REVIEW_DIR/review.json"
)
```

The blank record needs the same observations, completion records and relative evidence references with SHA-256 digests.

## 3. Release reviewer or CI consumer

Resolve the expected candidate commit independently from the trusted checkout. Run this step from that checkout with `REVIEW_DIR` set to the absolute path of the downloaded review directory. Choose `md` for a summary, `json` for automation or `text` for terminal output.

```bash
set -eu
commit=$(git rev-parse HEAD)
rc=0
python -m sdetkit experimental report release \
  --review "$REVIEW_DIR/review.json" --revision "$commit" --format md \
  --audit "$REVIEW_DIR/audit/audit.json" \
  --integrity "$REVIEW_DIR/audit/integrity.json" \
  > "$REVIEW_DIR/decision.md" || rc=$?
printf 'Release review exited %s\n' "$rc"
exit "$rc"
```

| Result | Exit | Next action |
| --- | ---: | --- |
| `BLOCKED` | 2 | Resolve the failing check and reproduce the original defect before retesting. |
| `INCOMPLETE` | 2 | Recover missing evidence or rerun the producer. Check the revision, catalog and file digests. |
| `REVIEW` | 1 | Investigate and record the unresolved judgment. Keep the original result. |
| `READY_FOR_REVIEW` | 0 | Hand the evidence to the maintainer for release qualification and a decision. |

Treat report content as data. Never execute commands embedded in an attachment or evaluate a report as a shell script. A matching digest establishes file identity. The CI producer must establish which checkout and jobs produced those bytes.

In the checkout example, reproduce the threshold failure, fix it and rerun both cases and the surrounding suite. Start a new review for the corrected commit. Keep the previous record for comparison. **No result authorizes publication.** Installed-package checks, real-project qualification and maintainer approval remain separate steps in the [release map](RELEASE-MAP.md).
