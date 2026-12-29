# SDETKit release map

**Decision for the next candidate**
Qualify the exact package that will ship. Keep the new report commands experimental while the existing verifier and doctor changes go through the same regression, corpus and packaging checks as any other verdict change.

This is an implementation guide for the proposed update against `759618267b25abd7a3b2ef4212b917edd115ed22`. The repository's `PRODUCT_PLAN.md`, especially its **Now** section, owns the work queue. Recheck it after integrating any newer changes. Status below describes that source snapshot. It does not certify a published release or a current CI run.

## 1. Starting position

| Area | What the checkout already provides | What still needs proof |
| --- | --- | --- |
| Project verdict | Eight registered lanes, a common finding contract and a release profile | Every applicable check must account for missing, incomplete and contradictory results. |
| Change review | Before-and-after tests, original pytest replay, changed-line coverage, mutation analysis and an attestation record | Coverage of bad changes under multiple runner versions and realistic inputs |
| Real repositories | Eight pinned projects in four ecosystems with human-reviewed decisions | Known-bad revisions and their fixes, more ecosystems, installed-wheel parity after this update |
| Regression examples | Five language matrices and a generated proof page | Separate offline and network-assisted results for each category, with reasons for misses |
| Packaging | Candidate distribution manifest, installed-wheel qualification and separate publication workflow | Fresh results for any changed source, then a maintainer's publication review |
| Adoption | CLI, CI integrations, examples and documentation | Consistent behavior between source, wheel, machine-readable output and the public quick start |

The source declares version `2.1.0`. Its documentation treats that version as a candidate and identifies `2.0.0` as the published baseline at the time of the snapshot. The proposed ZIP changes source code. It does not update package indexes, Git tags, CI results or public installation pins.

## 2. Order of delivery

| Order | Destination | Deliverable | Evidence required to close |
| --- | --- | --- | --- |
| 1 | Proposed update | Trustworthy JUnit results in the existing commands, a saved-run comparison, a test quality plan, review procedures and a combined summary | Regression tests fail on unchanged code where applicable, pass on the updated tree and work from the installed package. |
| 2 | 2.1.0 · Q7 | Qualify the release candidate | Both installed-wheel jobs pass, the corpus evidence matches the candidate source commit, and the maintainer checks publication settings. |
| 3 | 2.2.0 · Q8 | Grow to at least 15 repositories across at least six languages | Every ecosystem has a reproducible failing commit and a verified fix. Both attack profiles have an independently reviewed expectation on every pin. |
| 4 | Q9 and ongoing | Publish separate offline and online evidence | A missing lookup is visible. Every rate can be reconstructed from named fixtures and applicable rows. Start with the lowest measured offline category. |
| 5 | 3.0.0 | Reach at least 30 repositories across seven languages and the offline quality target | An installed release matches every reviewed decision in a green weekly run. Each applicable category reaches at least 90% offline. |
| 6 | 3.0.x and later | Refine documentation and add requested runtime checks | Every promoted capability has real fixtures, working diagnostics and a supported environment. Runtime work begins with a specific customer use case. |

A newly reproduced wrong decision takes priority over a planned expansion. Fix the smallest common cause, add its counterexample, then resume the queue. Do not trade an incorrect block on a healthy project for a false pass on a faulty one.

### Interpreting the plan

The current **Now** section sets the larger 30-project goal and the 90% per-category target. Older milestone tables describe smaller intermediate counts. Use the current goals for release planning. Keep any stricter requirement for full coverage of a claimed capability in the compatibility matrix. For example, a category-wide 92% detection rate cannot prove that a particular language adapter supports a feature it consistently misses.

## 3. Review the proposed changes

### A. Interpret test results consistently

Read `src/sdetkit/junit.py`, `change_verifier.py`, `tool_readers.py`, `doctor_tools.py` and `changed_mutation.py` under `src/sdetkit/`. Run the following from a checkout with the proposed update.

```bash
python -m pytest -q tests/test_junit_evidence.py tests/test_change_verifier.py \
  tests/test_doctor_diagnoses.py tests/test_changed_mutation.py \
  tests/test_original_tests.py
```

Review the behavior across a real passing suite, a suite that skips every test, a failed process with no case failure, malformed and incomplete reports, duplicate IDs and legitimate teardown errors. A failed baseline should be distinguished from a regression. A skipped test must never be counted as a repaired failure. Check the parent verdict as well as the reader's internal result.

For the runner adapters, include `tests/test_verify_change_go.py`, `tests/test_verify_change_js.py` and `tests/test_verify_change_java.py`. Preserve a small representative output fixture when a new tool version changes its formatting. A compiler error should retain its diagnostic, and the same test reported in two temporary clones should have the same project-relative ID.

### B. Compare reports at the public interface

Review `src/sdetkit/report.py` and `src/sdetkit/junit_comparison.py`. Try the [worked example](ENGINEERING.md#try-a-regression-with-unchanged-totals) and then a real report pair from a trusted checkout.

- Verify the same inputs produce the same JSON. The result should be usable without installing the tested project's dependencies.
- Keep a complete retry and a partial retry. Verify the named differences and that a later pass leaves the earlier failure visible.
- Compare cases with identical method names under different owners. Verify the IDs identify the intended test. For a genuinely ambiguous ID, fix the producer rather than invent an arbitrary match.
- Compare two shards from each attempt. Watch for duplicated IDs across shards. Validate file digests against the archived artifacts.

The correct unit of comparison is an observed test ID on comparable runs. The saved-run command cannot establish that two revisions used the same CI policy. Keep that determination in the review record.

### C. Review completion and packaging

Run `python -m pytest -q tests/test_release_checks.py tests/test_review_quality.py`. Exercise the five [quality fixtures](../README.md) and the combined summary. Confirm that an incorrect rejection, a missed defect and an unresolved review cannot produce a green decision. Inspect `src/sdetkit/release_checks.py` and the packaged `src/sdetkit/data/release_checks.v1.json`. Expect the catalog, initialization and evidence review modes to work from a new environment outside the checkout. A completed review still requires a person to judge the relevance of each attachment.

Try a blank review, a complete small example, a changed evidence file and a review tied to another revision. Keep the failed verification examples in regression tests. If the catalog changes, recheck the newly affected procedures. Preserve the original review for its original candidate.

These experiments belong under `experimental report` while their behavior is evaluated. Before promoting a command, document supported inputs, error behavior, output version, exit codes, exclusions, intended users and the impact on existing scripts. Add a clean control and representative defects to CI. Check public help, examples and the command inventory together.

## 4. Qualify 2.1.0

The current queue records an earlier wheel that matched all eight reviewed results. That wheel predates the proposed changes. Treat the next candidate as a new build with new evidence.

### Local and CI preflight

In a fresh Linux checkout with the locked environment installed, run the project checks. Keep logs and exit codes for each command.

```bash
ruff check .
ruff format --check .
mypy src
python scripts/check_quality_truth_baseline.py
python -m pytest -q
```

Run `python scripts/check_generated_artifacts_freshness.py` in a clean checkout of the committed candidate. A dirty working tree changes the result of the release check used by the examples. Compare failing cases against the unchanged baseline with matching dependencies, interpreter and runner versions. Keep baseline failures visible until resolved.

The quality inventory should measure all new modules. Register new type-checked modules and update the measured contract without reducing thresholds. Verify that new JSON resources survive installation. A file present in a source checkout can be absent from a wheel.

### Distribution qualification

Read `.github/workflows/release-candidate.yml`, `scripts/build_release_candidate_qualification.py` and `docs/project/release-candidate-qualification.md`. The release workflow has a different responsibility from this qualification workflow.

1. Confirm the intended source SHA, version, changelog and proposed tag agree. Check the strict documentation and coverage gates.
2. Build the candidate wheel and source distribution once in the candidate workflow. Save the manifest with filenames, byte counts and SHA-256 digests.
3. Verify the downloaded files on both Python 3.11 and 3.12 before installing. Check that each environment executes the candidate package from outside the source tree.
4. Inspect the strict gate results and the underlying reports. Check that required steps ran and the reported interpreter and distribution match the candidate.
5. Check the field corpus on the same source commit. The corpus workflow builds its own wheel. Use each workflow's manifest for byte identity and the source commit for comparison between workflows.
6. Require a fresh result if an artifact changes after qualification. Investigate a mismatched download before repeating the job.

Run the contract tests with `python -m pytest -q tests/test_release_candidate_qualification_contract.py tests/test_release_candidate_qualification_evidence.py`.

### Publication boundary

A maintainer verifies the protected `pypi` environment, reviewer rules and the Trusted Publisher binding to the intended repository and `release.yml` workflow. Publication, signing and promotion of installation pins are separate decisions. After publication, compare public distribution digests, perform a clean install, run the documented quick start and verify release provenance before directing users to the new version.

If the candidate fails, keep the previous public installation instructions intact. Retain the failing manifest and logs, fix the cause, build a new candidate and repeat qualification. Never reuse results for different bytes.

## 5. Build a stronger corpus for 2.2.0

At the source snapshot, the inventory contains Click, attrs, HTTPX, Requests, Typer, Commander, semver and uuid. The expected decisions are seven `SHIP` and one `REVIEW`. The uuid order-dependent failure is a useful control. Preserve it when improving flakiness reporting.

Use `tests/field_corpus/corpus.toml` for pinned inputs and human expectations. Machine observations live in `tests/field_corpus/expected/`. A match proves that a recorded result reproduced. A separate check against `hand_checked` establishes whether the result was correct.

```bash
python scripts/field_corpus.py --list-json
python -m pytest -q tests/test_field_corpus.py tests/test_field_corpus_workflow.py
```

To run one entry, choose an isolated Linux worker with the required tools and network access. The runner fetches code, installs dependencies and runs the project's commands. Give it a dedicated work directory because it replaces its own clones.

```bash
work=$(mktemp -d)
python scripts/field_corpus.py --only click \
  --workdir "$work/clones" --out-dir "$work/results"
```

Avoid `--update` while diagnosing discrepancies. That option replaces expected observations. For a change limited to reducing existing results, use `--from-raw` with a saved output directory. A change to the tested package or execution policy requires a fresh run.

### Admission criteria for each new repository

1. Select a project with a reproducible setup, allowed use and a meaningful test suite. Record the commit, runtime version, locked dependencies, required tags and history depth.
2. Find a revision whose own CI identifies a specific failing test and a follow-up revision that fixes it. Exclude infrastructure outages and failures caused by the evaluator's setup.
3. Reproduce both outcomes in matched environments. Record the named case, its expected and observed behavior and any setup difference needed to reproduce it.
4. Decide the expected project verdict independently. Save the reasoning before comparing SDETKit's output.
5. Capture `gate fast`, `doctor`, `attack` and `attack --profile release`. Compare exit code, command, applicable checks, skipped checks, findings, severity and reasons. Verify each command leaves the checkout usable by the next one.
6. Require a regression test for each unexplained disagreement. Review any change to expected records separately from the implementation change.

To grow from eight to fifteen, add seven distinct repositories and at least two additional languages. A starting mix could include a Java library, a C# service, a Rust workspace, a multi-package JavaScript project, a Python web application, a Go service and a C++ library. Validate the toolchains and language scope before assigning these slots. Two commits from one project contribute one repository to the breadth target.

## 6. Measure detection honestly

The generated snapshot in `docs/planted-defect-proof.md` records the following mixed-mode totals. Those counts do not establish the offline rate.

| Ecosystem | Recorded catches | First investigation |
| --- | ---: | --- |
| Python | 20 / 20 | Add regressions for incomplete test runs and verify the healthy control. |
| JavaScript | 18 / 21 | Exercise configured lint and type tools in a prepared, offline fixture. |
| Go | 16 / 21 | Separate unsupported fixture semantics from gaps in CI threshold detection and installation. |
| Rust | 19 / 22 | Record toolchain requirements for shuffling and verify coverage support before advertising it. |
| Java | 17 / 21 | Verify configured build checks, installation behavior and unsupported dependency checks. |

Use `tests/planted_matrix.py`, `tests/planted_matrix_js.py` and `tests/planted_matrix_langs.py` as the source. Test the clean fixture first. Introduce one defect at a time and require the expected lane and rule ID. An incidental failure in an unrelated lane is a miss. Update the source fixtures and use `python scripts/render_planted_proof.py --check` to verify the generated page.

### Proposed measurement record

Record the language, category, fixture ID, expected rule, actual rule, mode, toolchain and observation. Distinguish `caught`, `missed`, `not_run` and `inapplicable`. Require a written reason for the last two. Keep applicable but unexecuted rows in the denominator.

For each category and mode, compute `caught / (caught + missed + not_run)`. Show the count beside the percentage. If a category has no applicable cases, display that fact and leave its rate unset. For example, 18 catches, one miss and one unrun fixture yield 18/20 or 90%. The unrun fixture remains actionable. A clean-control failure invalidates the affected measurement until investigated.

Q9 requires explicit handling of unknown dependency pins. At this snapshot, `src/sdetkit/front_door/code_security.py` and `dependencies.py` serve distinct purposes. The former performs the advisory lookup, while the latter checks dependency policy and provenance. Define which lane reports each missing lookup before implementing the change. Expose unresolved pins and a way to complete the check. Keep the network policy explicit. The current `--profile release` path alone does not enable `--online`. A change to automatic lookups needs a documented behavior decision and tests for unavailable network access.

## 7. What waits for 3.0.0 and later

- **Compatibility.** Add only capabilities with a clean control, a failing fixture, a corrected fixture and a reproducible toolchain. Separate supported, experimental and unavailable combinations. Confirm whether C# and C++ remain in scope before publishing a seven-language support claim.
- **Installation.** Test installation and first use in a fresh environment. Compare the imported package and command location to the intended artifact. Keep a separate result for missing toolchains and unreachable package sources.
- **CI.** Use `tests/test_ci_weakening.py` to guard actual test selection and failure handling. Keep full suites visible after workflow consolidation. Verify required checks run on the relevant paths before changing branch protection.
- **Documentation.** Keep package metadata, public examples, help and generated tables synchronized. Check `tests/test_one_pitch.py`, `tests/test_main_help_list.py` and `tests/test_planted_proof_page.py`. Keep experimental examples labeled and public version pins tied to verified releases.
- **Runtime features.** Defer application and database checks until a real integration requires them. Specify a disposable environment, fixtures, cleanup, timeout and a repeatable failure before registering a lane.
- **Maintainer decisions.** Changes to public APIs, required workflows, branch protection, publishing, public documentation removals and the empty-project exit code for `gate fast` remain independent decisions. Record each decision in the existing plan.

A release review closes when the team can reproduce the verdict from the candidate package, identify every missing check and explain every difference from the previous release. Keep the [engineering handbook](ENGINEERING.md) alongside the review for repeatable diagnosis.
