# Independent pull request and QA review

Use this guide when a pull request changes behavior, changes the tests used to judge it, or does both. The review should answer two questions. Can a user still encounter a defect after CI passes? Can a valid implementation fail the proposed checks?

The examples below are illustrative. Replace their inputs and expected results with the contract for your project. Use [the team workflow](TEAM-WORKFLOW.md) to collect the reports and [the check map](CHECK-MAP.md) to locate a check.

## 1. Start with independent expectations

Record the base and candidate commit IDs, the issue revision, the test selection, the runner and dependency versions, and any flags that affect the result. Use a clean checkout and a disposable working directory for each experiment. Run unfamiliar code only in an approved test environment.

Give each reviewer a different first question. Have them record their answers before reading the author's explanation or another review.

| Reviewer | Start with | Deliver |
|---|---|---|
| Requirements | Issue, public docs and current behavior | Examples of expected results, compatibility requirements and choices left open |
| Test quality | Requirements, proposed tests and original project | One plausible defect the tests could miss and one valid design they could reject |
| Implementation | Requirements, source diff and actual callers | A trace of each affected user operation, including failures and cleanup |
| Independent QA | Candidate, public requirements and installation instructions | Results from a fresh installation, including at least one example absent from the pull request |

Small teams can do these passes in sequence. Label a self-review honestly. Ask a second person to resolve contested behavior before accepting it as a requirement.

## 2. Trace the promise to the observation

Make one row per observable outcome. A single sentence can promise a return value, a state change and a guarantee about failures. Separate them so a test of the return value cannot hide a missing state check.

| Requirement and source | Entry point and precondition | Expected observation | Test ID or manual reproduction | Gap |
|---|---|---|---|---|
| R1 · Issue says retries preserve an order | Submit an existing order ID after a timeout | Same order ID returned | `test_retry_returns_order` | None observed |
| R2 · Issue says one shipment per order | Retry after the first write succeeds | Exactly one shipment in storage after restart | No test yet | A duplicate write could pass R1 |

Classify the basis of each row as explicit, established by existing behavior, or undecided. Cite the source. If an external standard applies, record its version and the exact rule. When two interpretations produce different answers, give the owner the smallest input that separates them. Keep the question open until they decide.

For broad terms such as “every,” enumerate the relevant callers, values, stored formats and exits. Trace the actual dispatch path. A command can normalize options, load defaults or refresh a cache before reaching the helper under test. Include at least one case through that public entry point.

## 3. Review the implementation under realistic conditions

Read the changed line together with the caller that supplies its inputs and the consumer that uses its result. Follow delegated work into the called library. Check what its success signal actually guarantees. For example, accepting a queued write does not establish that the write survived a restart.

Choose the experiments that could change your decision.

- **Defaults and boundaries.** Compare omitted, explicitly disabled, empty and invalid inputs. For expiry rules use a controlled clock immediately before, at and after the deadline. Include a date well beyond it.
- **Shared state.** Reuse the same object after a second, different update. Then create a fresh instance and read the persisted result. Check a second owner that shares the resource.
- **Recovery.** Fail each operation after the previous one succeeded. Inspect partial writes, notifications, cleanup and the error returned to the caller. When error precedence matters, reverse the order of the failures.
- **Concurrency.** Use a barrier to pause between the read and the write. Let another worker change the state, then resume. Verify the final state through a fresh read. Record the schedule so another reviewer can repeat it.
- **Compatibility.** Compare unchanged operations on both revisions under the same settings. Check supported runtime versions, user permissions and the installed package. Identify which combinations remain untested.

When you find a defect, search for other callers, adapters or copied logic that use the same assumption. Reproduce each affected route before describing the scope.

## 4. Check whether the tests can distinguish right from wrong

**Look for a missed defect.** In a disposable copy, make one realistic mistake. For example, omit an update in one caller, reverse a boundary comparison or replace accumulated state with the last result. First demonstrate the wrong behavior through a public operation. Run the proposed test, then the affected suite. If the suite passes, save the change and the reproduction together. A build failure, timeout or skipped test leaves the experiment inconclusive.

**Look for a false alarm.** Try an alternative implementation that preserves the promised behavior. Watch for tests that depend on a private field, exact message wording, an unspecified sort order or the number of internal calls. Compare each test double with a real response produced under the same options. Check the version, field names, absent fields, units and types. A fake that invents a mandatory field can reject working code.

**Verify the test ran.** Check collection and individual case results. An empty loop, early return, broad exception handler or unselected parameter can leave an assertion untouched. For negative tests, prove the operation reached the decision point and pair it with an input that should succeed.

### Worked bug fix — retrying an order

Suppose a request times out after the shipment is saved. Reproduce the duplicate on the base revision using a controlled timeout after persistence. Retry the same request on the candidate and verify the returned ID, shipment count and queued notifications. Restart the worker and repeat. Submit a different order as a control.

Now temporarily remove the duplicate check from the background retry path alone. If the direct API tests stay green while the worker creates two shipments, add a worker-level regression test. A check that counts internal database calls could reject a valid transaction with two reads. Assert the durable shipment count instead.

### Worked feature — a CSV export option

Suppose a new option omits selected columns while preserving the original order of the remaining columns. Start with three distinct headers and distinct values in each cell. Omit the middle column. Parse the result and check both the header and the values in every row. Include a quoted comma, an empty value and a file containing only headers.

Run the command and library entry points with the option disabled. Compare each with the original output. Try an implementation that removes the header but leaves the data intact. Then try a correct writer that quotes every field. The first should fail. The second should pass if the project promises equivalent CSV content and leaves quoting open. Ask the owner how to handle an unknown column if the contract is silent.

## 5. Use AI to propose cases and verify each claim

Give the reviewer only materials approved for that environment. Remove personal data and credentials. Copy this prompt and replace the bracketed fields.

```text
Review [PR or diff] against [issue and documentation] at [base and candidate IDs].
Use [supported environment] and [approved test commands]. Keep the checkout
unchanged. Put experiments in a disposable copy. Do not publish results.

First list the observable promises and unresolved choices. Trace each public
entry point to its result. Identify a realistic defect that might pass the
tests and a valid implementation the tests could reject. Include an opposite
input and an unchanged control. For each claim give the requirement source,
input, expected result, exact steps, actual output and relevant file location.
Separate executed observations from predictions. Mark anything you could not
run as unverified. Report conflicting evidence and what would refute the claim.
```

Check every citation in the actual revision. Recreate the smallest example independently and compare both versions. Change one input to test the proposed explanation. If the failure disappears when the real fixture replaces the fake, investigate the fixture. If the same failure exists on the base, record it separately and check whether the change increases its impact. Preserve the original claim and the evidence that confirmed, narrowed or refuted it.

## 6. Record findings and make the acceptance decision

Use one record per independent cause. Link related symptoms by test ID.

```text
Finding ID and short title
Affected user operation and impact
Requirement source and exact rule
Base and candidate IDs, environment and test selection
Smallest input, setup and reproduction steps
Expected result and observed results on both revisions
Control result and evidence files
Classification and confidence
Decision, owner and required recheck
Retest revision, result and remaining uncertainty
```

The reviewer who resolves disagreements should rerun the disputed example, read the original logs and explain the decision. Count independent causes. Agreement between reviewers adds little if they all relied on the same broken fixture.

| Evidence | QA action |
|---|---|
| A supported operation violates an agreed requirement | Request a fix and a regression test |
| A plausible, demonstrated defect survives the suite | Request coverage for the missing observation |
| A valid implementation fails a test | Correct the fixture or assertion and replay both valid and defective examples |
| Reports are incomplete, contradictory or stale | Leave acceptance open and obtain the missing evidence |
| Required checks pass and material findings are resolved | Submit the evidence and remaining risks for maintainer review |

## 7. Recheck after changes

Changes to a requirement invalidate conclusions that rely on its meaning. Revisit every use of a redefined term. A source change requires a fresh candidate run, including affected callers and saved reproductions. A test, fixture or selection change requires comparable runs on both revisions. A new dependency, build, permission model or runner setting requires fresh evidence for the affected environment.

Compare test identities across attempts. List missing, skipped, newly failing and recovered cases. A setup error that becomes an assertion failure is still unresolved. Keep the original run alongside any repaired attempt. Attach fresh reports to the new revision and verify their digests.

SDETKit can compare recorded outcomes and check file identity. People remain responsible for interpreting requirements, judging the realism of fixtures, confirming that the reports came from the intended build and authorizing a release.
