# Review a change using saved CI reports

Install the updated checkout, then run these examples from the repository root. The reporting commands are experimental. They read local files and leave the checkout alone.

## Start before the first test run

Follow [the audit walkthrough](handbook/AUDIT.md) to run preflight on a draft, inspect the expected cases, and compare real results to that same plan. The [engineering review index](handbook/ENGINEERING-COVERAGE.md) gives 201 investigations with the evidence each one needs. Distinguish a plan ready to test from results ready for independent review.

## Check the runner

Use the [runner integrity walkthrough](handbook/INTEGRITY.md) to compare the candidate with known passing, failing and cancelled controls. For the combined release review, pass both the recorded audit and the integrity plan.

## Team resources

Use the [team workflow](handbook/TEAM-WORKFLOW.md) for the sequence from a developer's change to a release review. The [check map](handbook/CHECK-MAP.md) relates failure patterns to automated tests. The [engineering handbook](handbook/ENGINEERING.md), [independent review guide](handbook/REVIEW-GUIDE.md) and [printable checklist](handbook/CHECKLIST.md) cover manual investigations. See the [release map](handbook/RELEASE-MAP.md) for remaining qualification work.

## Record pytest subtests

Pytest 9.2 can count multiple subtests under one XML case. Install SDETKit
in the test environment and run this on **each revision**, keeping separate
output files for the comparison.

```bash
python -m pytest -p sdetkit.pytest_subtests --junitxml=results.xml
```

The plugin gives each child its own XML record. Use stable, distinct labels
and simple parameter values. The child suffix contains a digest of the
context and an occurrence number. Repeated labels rely on execution order,
and unstable object representations can change identity. Failure messages
may contain sensitive values. Review them before sharing.

Doctor and change verification load the plugin for pytest automatically.
Rerun a failed child by selecting its parent. Targeted verification can run
the full baseline for unittest classes and tests using `subtests` or
`request`. Collection cannot enumerate their children. Use full verification
for dynamic fixture lookups in helpers and for release evidence. Keep inconsistent historical XML as unusable evidence
and regenerate it from the original revision. Never edit its totals.

## Spot a regression that pass counts miss

```bash
python -m sdetkit experimental report junit \
  --base examples/release-review/base.xml \
  --head examples/release-review/head.xml --format json
```

Both runs passed two of three tests. The result is `FAILED` with exit code 2. The discount calculation broke and rounding recovered. Check `runs[0].comparison.regressions` and `runs[0].comparison.fixed`. Test names and file digests appear in JSON. Captured output and raw stack traces stay in the source XML.

The checklist uses short file names. For the supplied example, use the paths above or run its JUnit commands from `examples/release-review/`. The optional `retry.xml` must come from a separate attempt with the same selection. Omit the second `--head` if there was no retry. Run the pytest commands from the repository root.

Use `--base unit.xml integration.xml` for two disjoint shards. Group the candidate shards the same way. Repeat `--head` for attempts on the same revision. Supply complete attempts and preserve the original CI process status. A later successful run leaves the earlier failure visible. The command cannot infer the commit, environment or original process exit code from XML.

| Comparison | Exit | Interpretation |
|---|---:|---|
| VERIFIED | 0 | The supplied reports show no regression. |
| REVIEW | 1 | Check missing, skipped, inconsistent or previously failing cases. |
| FAILED | 2 | A new failure or regression needs investigation. |
| NOT_RUN | 2 | Required evidence is unusable or no cases executed. |

A test ID uses its class name and test name. A file name can stand in for a missing class. Name each case and keep identities unique across shards. Use standard JUnit result tags and accurate suite totals. Unsupported extensions, contradictory results and ambiguous duplicates require review of the original report. A setup error and an assertion failure are different observations. Turning an error into a failing assertion does not fix the test.

## Prepare a review for a specific revision

```bash
REVIEW_DIR=$(mktemp -d)
printf 'Review directory: %s\n' "$REVIEW_DIR"
python -m sdetkit experimental report checks --format html > "$REVIEW_DIR/review.html"
python -m sdetkit experimental report checks --format md > "$REVIEW_DIR/checks.md"
git rev-parse HEAD
```

Open the HTML file in a modern browser. Enter the commit being reviewed. Follow each applicable procedure, record the result and choose a local evidence file for the group. Include a rationale in the observation if a step is inapplicable. Keep the group open if the evidence is insufficient. Export the JSON record before closing the page. Place the record and the evidence files together. The form saves file names and SHA-256 digests. It never copies attachments.

Save the browser export as `review.json` in the printed directory. For a text-only review, start with a blank record in that directory. Run this block from the trusted candidate checkout only when starting a new record. The subshell protects an existing export from being overwritten.

```bash
(
  set -eC
  : "${REVIEW_DIR:?Set REVIEW_DIR to the printed directory}"
  revision=$(git rev-parse HEAD)
  python -m sdetkit experimental report checks --init \
    --revision "$revision" > "$REVIEW_DIR/review.json"
)
```

Fill in each group's status, note, completed zero-based indexes, relative evidence path and file digest. Keep the original schema, catalog digest, revision and group IDs. Validate either kind of record from the candidate checkout.

```bash
python -m sdetkit experimental report checks \
  --review "$REVIEW_DIR/review.json" --revision "$(git rev-parse HEAD)" --format json
```

A complete record exits 0. A pending judgment exits 1. Failed checks, incomplete records, stale revisions and missing or changed evidence exit 2. This command checks record completeness and local file identity. A maintainer still needs to judge whether the observations support release. The form does not run the example commands, parse the contents of attachments or sign an approval.

## Check test quality and review findings

A useful test rejects a real defect while allowing a different valid implementation. The [quality example](quality/plan.json) compares a checkout total on the proposed fix, a valid alternative and a version that applies a discount twice. The XML files and reviewer observations are small synthetic fixtures. Their example revision is forty lowercase a characters.

```bash
python -m sdetkit experimental report quality \
  --plan examples/release-review/quality/plan.json \
  --revision aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa --format json
```

| Plan | Expected status | What to inspect |
|---|---|---|
| `plan.json` | VERIFIED | The test accepts the alternative and detects the defective behavior. |
| `false-positive.json` | BLOCKED | A test rejects a valid alternative. Check the contract and any dependence on private details. |
| `false-negative.json` | BLOCKED | The mapped tests let the wrong behavior through. Add a distinguishing assertion. |
| `disputed.json` | REVIEW | Two reviewers disagree about an AI finding. Replay their examples independently. |
| `confirmed.json` | BLOCKED | A third observation confirms the display bug. A green test missed it. |

Copy the plan structure into a new evidence directory and use your actual candidate revision. Replace the candidate reference with the verifier's head XML. Each requirement needs a unique ID, a behavior, the relevant test IDs, and separate XML files for an independently checked valid alternative and a deliberately defective version. Change one behavior at a time. Use the same test selection and environment. Keep a record of what changed in each control. Use paths relative to the plan and full lowercase SHA-256 digests of the original bytes. On Linux, run `sha256sum path/to/report.xml` to obtain each digest.

Use one row per independently testable behavior. A row needs at least one mapped assertion failure on the defective version. An unrelated test failure cannot satisfy this requirement. The candidate and valid implementation must pass the mapped tests. Missing cases, skips, setup errors and changed evidence make a result incomplete. Identical candidate and valid report bytes need review. Results concern only the listed requirements. Check the plan against all acceptance criteria and inspect the failures to verify their causes.

Use an empty `findings` list when there are no recorded issues. Each finding has a unique ID, a requirement ID, a source of `ai` or `human`, a claim, a location and a `reviews` list. Keep allegations open until two different reviewers supply their verdicts, reasons and separately recorded observations. The allowed verdicts are `confirmed`, `dismissed` and `fixed`. Require a fresh reproduction for a fix. A disagreement needs a separate `resolution` from a third reviewer. See [disputed](quality/disputed.json) and [confirmed](quality/confirmed.json). The tool checks the IDs and evidence digests. People must verify reviewer identity, impartiality, the meaning of each file and the correctness of the control labels. It calls no AI service.

Run `python examples/release-review/prepare_quality_plan.py --help` for a starter plan generator. It creates one requirement at a time in a new file, calculates the three digests and leaves existing files alone. Add the other requirements and findings before attaching the plan.

## Combine the project, change, quality and test reports

From a clean candidate checkout, save the three JSON outputs and quality plan beside the exported review. Use the updated installation throughout. Preserve the exit codes and logs even if a producer fails. Only run project checks on a trusted worker.

| Review group | Evidence to attach |
|---|---|
| `regression` | `python -m sdetkit verify change --base <base> --head <commit> --base-run full --out-dir <run-dir> --format json` |
| `reports` | `python -m sdetkit experimental report junit --base <run-dir>/tests-base.xml --head <run-dir>/tests-head.xml --format json` |
| `qualification` | `python -m sdetkit attack --profile release --format json` |
| `decision` | Attach the input plan for `experimental report quality` with its supporting files in place. The summary reevaluates this plan. |

The combined workflow requires a single project with one verifier XML report per side. Replace `<base>` and `<commit>` with the reviewed commit IDs and `<run-dir>` with the verifier output directory. Use the verifier's own base and candidate files for the first comparison. Keep later attempts as additional `--head` groups. Record the job identity and checkout separately for the project report. SDETKit can check attachment digests and compare report contents, but the review still depends on a trustworthy producer.

For the full [team workflow](handbook/TEAM-WORKFLOW.md), put the recorded `audit.json`, the runner plan `integrity.json` and their supporting files under `$REVIEW_DIR/audit/`. Set `REVIEW_DIR` to the absolute path of the completed review directory if you changed shells. Run this command from the trusted candidate checkout.

```bash
python -m sdetkit experimental report release \
  --review "$REVIEW_DIR/review.json" --revision "$(git rev-parse HEAD)" \
  --audit "$REVIEW_DIR/audit/audit.json" \
  --integrity "$REVIEW_DIR/audit/integrity.json" --format md
```

For a narrower review, omit one or both options. Each omitted assessment is skipped even if its file is present. A failure blocks the review even if another check is missing. `BLOCKED` and `INCOMPLETE` exit 2, `REVIEW` exits 1 and `READY_FOR_REVIEW` exits 0. No result authorizes publication.
