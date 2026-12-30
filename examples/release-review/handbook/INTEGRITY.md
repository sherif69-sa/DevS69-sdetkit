# Check whether the test runner preserves failures

A passing job can hide a failing test if a wrapper returns success after the test process failed. Compare the candidate with three controls through the same runner and wrapper. The controls show how that path handles a healthy example, a known defect and an interrupted run.

## Try the saved example

From the updated repository root, use the Python environment containing the updated SDETKit installation.

```bash
python -m sdetkit experimental report integrity \
  --plan examples/release-review/audit/integrity.json \
  --revision aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa --format json
```

The example uses a synthetic revision. Both cart tests pass on the candidate and the healthy control. In the defective control, only `cart::discount` fails. The cancelled run supplies no completed XML. The expected result is `VERIFIED`, exit 0 and `release_authorized: false`. This command reads local files and launches no test jobs.

## Collect evidence for a real revision

### 1. Define the selection before running it

Start a fresh evidence directory and use the sample as a guide to the fields of `integrity.json`. Keep `schema_version` set to `sdetkit.runner_plan.v1`. Record the full commit ID from the candidate checkout in `revision` and each run. Preserve the source and configuration of the control fixtures separately so a reviewer can reproduce the healthy and defective behaviors.

- Put all expected candidate case IDs in `candidate_tests`. Derive them from a separate collection step or reviewed inventory. Taking the list from a finished report could hide a dropped test.
- Put the expected cases for both controls in `control_tests`. A small control suite may exercise a specific behavior while the candidate runs a broader suite.
- Put exactly the control case IDs that should fail on the deliberate defect in `expected_failures`. Use a nonempty subset of `control_tests`.

Use unique, case-sensitive IDs. A JUnit case with `classname="cart"` and `name="discount"` becomes `cart::discount`. Preserve parameter values and spelling. A setup error or a different failing assertion does not establish that the planned defect was detected.

### 2. Record the common inputs

Keep the following three files within the evidence directory. For each entry in `inputs`, supply a relative `path` and the lowercase SHA-256 digest of the original file bytes in `sha256`. Use forward slashes and avoid links. Keep credentials and raw environment dumps out of these records.

| Input | What to retain |
| --- | --- |
| `runner` | Runner, wrapper and plugin versions, execution options and the relevant environment settings. |
| `tests` | Test source or a stable inventory of test and fixture paths with their individual content digests. |
| `selection` | The selection rules, including filters and the mapping from roles to suites. |

Compute `inputs_sha256` over the complete `inputs` object after setting all three file digests. Include the relative paths. Use the compact, sorted JSON representation shown below. Formatting the surrounding plan differently will not change this digest.

The following read-only example prints the file hashes and combined digest. Run it against the sample first. Then point `root` at your own evidence directory. It assumes you have already entered the paths in the plan.

```python
import hashlib
import json
from pathlib import Path

root = Path("examples/release-review/audit")
plan = json.loads((root / "integrity.json").read_text(encoding="utf-8"))
inputs = plan["inputs"]
for name, item in inputs.items():
    item["sha256"] = hashlib.sha256((root / item["path"]).read_bytes()).hexdigest()
    print(name, item["sha256"])

encoded = json.dumps(inputs, sort_keys=True, separators=(",", ":")).encode()
print("inputs_sha256", hashlib.sha256(encoded).hexdigest())
for role, run in plan["runs"].items():
    if run["xml"] is not None:
        print(role, hashlib.sha256((root / run["xml"]).read_bytes()).hexdigest())
```

Retain the input digest with each run at collection time. Verify that all four used the same inputs. If an input changed, preserve the earlier collection and repeat the affected comparison under consistent conditions. Replacing an old digest with a new one would hide the difference.

### 3. Capture four distinct runs

Use an isolated test environment. Give each run a unique `id` tied to its original job record. For the healthy and defective controls, use approved test fixtures with known outcomes. For interruption, use a recorded cancellation from a dedicated control job. Leave active project jobs alone.

Capture the test process status in `exit`, the outer command status in `wrapper_exit` and the actual CI result in `job`. Use integers for both exit codes and a JSON boolean for `timed_out`. Collect these independently. Shell pipelines and cleanup steps can replace the original status. Retain the first result before any retry. Job IDs must remain unique even when compared without regard to case.

| Key in `runs` | JUnit evidence | `exit` | `wrapper_exit` | `job` | `timed_out` |
| --- | --- | --- | --- | --- | --- |
| `candidate` | All candidate cases pass. | 0 | 0 | `passed` | `false` |
| `positive` | All control cases pass in a separate run. | 0 | 0 | `passed` | `false` |
| `negative` | Exactly the planned control cases fail by assertion. The rest pass. | 1 | 1 | `failed` | `false` |
| `interrupted` | Both `xml` and `sha256` are JSON `null`. | 130 | 130 | `cancelled` | `false` |

Store separate, original XML files for the three completed jobs. Set each `xml` to its relative path and `sha256` to its file digest. Keep the cancellation log as supporting evidence. Never attach a previous job's XML to an interrupted run. A timeout, missing exit status or different cancellation convention needs investigation. Preserve the actual outcome even if it differs from this table.

### 4. Check the result

Set the shell variable `evidence` to the absolute directory containing `integrity.json`. In the [team workflow](TEAM-WORKFLOW.md), use `evidence="$REVIEW_DIR/audit"` after setting `REVIEW_DIR` to the absolute review directory. Run this from the clean candidate checkout.

```bash
revision=$(git rev-parse HEAD)
python -m sdetkit experimental report integrity \
  --plan "$evidence/integrity.json" --revision "$revision" --format json
```

Inspect each entry in `checks` and read the reported reasons. The integrity command exits 0 for `VERIFIED` and 2 for either other result. A known defect reported as a successful job is a blocking contradiction. A missing file prevents a complete evaluation. Both can occur in one collection. Investigate the contradiction even while recovering missing evidence.

- **VERIFIED** means the supplied controls and candidate satisfy the checks. Inspect the original job logs before accepting the conclusion.
- **INCOMPLETE** means the records do not support a complete comparison. Locate the missing or inconsistent artifacts.
- **BLOCKED** means the evidence shows a problem. Reproduce it through the same wrapper and repeat the controls after correction.

## Include the controls in a release review

The optional `--integrity` argument accepts the plan file. Use it alongside the [engineering audit](AUDIT.md) when both collections are available. Prepare the completed [team review](TEAM-WORKFLOW.md) and its attachments first. The candidate XML must match the primary candidate report in the release comparison. The audit also uses the same baseline XML.

Set `REVIEW_DIR` to the absolute directory containing `review.json`. Keep `audit.json`, `integrity.json` and their inputs in the `audit/` subdirectory. Run this from the trusted candidate checkout. For a review with runner controls alone, omit the `--audit` line. The omitted assessment will be absent from the result.

```bash
revision=$(git rev-parse HEAD)
python -m sdetkit experimental report release \
  --review "$REVIEW_DIR/review.json" --revision "$revision" \
  --audit "$REVIEW_DIR/audit/audit.json" \
  --integrity "$REVIEW_DIR/audit/integrity.json" --format md
```

## What the evidence covers

A control suite samples the selected runner path. A passing result gives no evidence about untested wrappers, operating systems, job configurations, timeouts or other failure modes. Repeat the controls for materially different execution paths. Review the original failure message to confirm that the intended defect caused it.

Job labels and revision strings are declarations. File digests detect differences against the recorded values. Neither authenticates the job producer. Independently verify the job identities, checkout, runner configuration and report provenance. These commands leave publication and release approval to the team.

## Distinct observations

Keep the original reports for each job. A copy under a new name cannot establish an independent run. If two jobs emit byte-identical XML, the result remains `INCOMPLETE` even when the jobs really ran separately. Preserve those artifacts. Collect a fresh run with the runner's own job metadata in the XML if supported, and check the original job logs. Do not edit a saved report to change its digest. Different bytes alone cannot prove where a file came from.
