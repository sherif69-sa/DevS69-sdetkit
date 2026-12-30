# Release checks

Review each procedure and record the evidence. Commands are examples for a trusted checkout.

## Change scope and ownership

Identify the user operation, affected components and boundaries of the proposed change.

- [ ] Perform the operation on the unmodified revision. Record the smallest input that shows the defect or missing capability and one nearby operation that already works.
- [ ] Classify the change as a correction, new capability, compatibility change or internal refactor. Specify which existing outputs may differ and which must stay stable.
- [ ] Trace the public entry point to each package, driver and downstream consumer. Include work delegated to scripts, background jobs and generated registries.
- [ ] Compare the issue with current documentation, open changes and prior fixes. Resolve duplicate work and identify who owns interfaces that cross module boundaries.
- [ ] Review the complete diff, including renames, mode changes, generated files and configuration. Account separately for local files that a clean checkout cannot see.
- [ ] List behavior deliberately out of scope. Run one unchanged control per adjacent subsystem to detect accidental effects outside the change.
- [ ] Separate independent features with different rollback or acceptance conditions. Retain one end-to-end example when several components implement one operation.

Evidence to keep
A baseline reproduction, affected paths, dependent consumers, supported versions and a short list of intentional behavior changes.

If the check fails
Narrow the diff or split unrelated work. Reproduce the baseline again if the target branch moved.

~~~bash
git status --short
git diff --stat origin/main...HEAD
git diff --check origin/main...HEAD
~~~

## Requirements and acceptance criteria

Make every public requirement observable and keep implementation choices open.

- [ ] Give each required behavior a stable identifier. Specify its preconditions, input, observable output and the state that should remain afterward.
- [ ] Map each requirement to a test and each blocking assertion back to a public promise or established compatibility rule. Flag unmatched rows in both directions.
- [ ] Separate mandatory behavior from examples and optional improvements. Ask a reader to predict the result of a new example without seeing the implementation.
- [ ] For words such as every or never, enumerate the supported routes and exceptions. Include a member outside the examples to test the rule itself.
- [ ] Resolve ambiguity with paired examples that would produce different results under the two interpretations. Keep both readings visible until the expected behavior is settled.
- [ ] Distinguish omitted values, explicit defaults, empty values and invalid inputs. Specify the observable fallback or rejection in each supported case.
- [ ] Check whether message text, iteration order, internal calls or exact numeric precision are part of the public contract. Permit equivalent designs wherever they are unspecified.

Evidence to keep
A requirements table with stable IDs, positive and negative examples, corresponding test IDs and unresolved questions.

If the check fails
Clarify the customer-visible result with the interface owner. Resolve unsupported assertions and add evidence for claims that lack tests.

## Revision identity and reproducibility

Ensure the same code, test selection and toolchain can be evaluated again.

- [ ] Resolve baseline and candidate references to full commit IDs. Include the complete patch digest for local changes and identify untracked inputs required by the run.
- [ ] Check the clone, repository root and active subproject. Confirm that imported modules and executed binaries resolve to the intended checkout or installed distribution.
- [ ] Record the operating system, runtime, package manager, lockfile hashes, runner options and relevant non-sensitive settings. Avoid exporting the entire environment.
- [ ] Collect cases with the project runner. Compare selected paths and IDs against CI, including fixtures, markers, exclusion rules and language-specific test conventions.
- [ ] Run the untouched baseline before editing a test or fixture. Preserve the original failed, skipped and missing cases so later results can be classified accurately.
- [ ] Check that local and CI reports use the same selection and build inputs. Record different environments separately when comparing multiple supported versions.
- [ ] Repeat a small control in a fresh directory. Investigate any dependency on a previous checkout, build output, cache or user configuration.

Evidence to keep
Commit IDs, artifact and configuration hashes, tool versions, test selection, baseline logs and case-level results.

If the check fails
Restore the exact source and configuration. Rebuild missing inputs and replace stale evidence only after retaining the original record.

~~~bash
git rev-parse HEAD
git rev-parse origin/main
python -m pytest --collect-only -q
python -m sdetkit doctor --format json
~~~

## Build, installation and runtime isolation

Check that a clean user environment can build, import and exercise the project.

- [ ] Build from a clean checkout using the documented lockfile and package-manager versions. Record the actual versions installed, including required system libraries.
- [ ] Compare the checkout with the build context and packaged file list. Check ignored paths for legitimate tracked source, templates, schemas or fixtures before excluding them.
- [ ] Repeat installation in a clean environment with only documented dependencies. Run the executable outside the source directory and confirm the imported package location.
- [ ] On supported runtimes, check both the oldest supported combination and the release target. Compile new helper code with the same type and language settings used by CI.
- [ ] Separate dependency installation from offline execution. In an isolated environment, exercise every path advertised as offline and mark unavailable external checks explicitly.
- [ ] Run with ordinary user permissions and a private writable temporary directory. Check that read-only inputs remain unchanged and caches stay outside the project when promised.
- [ ] Test one deliberately missing prerequisite. The report must identify the missing tool or file and show the setup action instead of crediting an unexecuted check.

Evidence to keep
Build logs, resolved dependency versions, a package file inventory, import paths and a clean-install smoke result for each supported runtime.

If the check fails
Repair the build context or declared prerequisites. Recreate the environment before retrying the same entry point.

~~~bash
python -m pip check
python -m sdetkit attack --lane install --format json
python -m pytest -q tests/test_front_door_install.py tests/test_front_door_install_npm.py tests/test_front_door_install_cargo.py
~~~

## Test runner integrity

Establish what actually ran and preserve the original result through every wrapper.

- [ ] Compare the selected runner, plugins, discovery configuration and helper files with the baseline. Justify changes to selection, failure handling and coverage settings.
- [ ] Execute a known passing control and a known failing control through the actual CI entry point. Verify that process exit, test report and job conclusion agree.
- [ ] Exercise missing and malformed arguments. The runner must exit with a clear diagnostic and leave no success artifact from an earlier invocation.
- [ ] Give every run its own output directory. Interrupt collection and confirm a prior report cannot be reused as the current outcome.
- [ ] Check how wrappers handle early exit, timeout, collection errors and failing subprocesses. Preserve original diagnostics and distinguish unfinished work from test failures.
- [ ] Compare the original and changed test suites on the same candidate. Explain any removed, renamed, skipped or newly deselected cases and every changed expectation.
- [ ] Apply the entire change to a clean copy, including test files and helpers. Detect path collisions and import differences before trusting a source-only replay.

Evidence to keep
Runner configuration diff, selected IDs, control logs, process exits and original result files for a passing, failing and interrupted run.

If the check fails
Restore faithful exit and result propagation. Isolate output directories and repeat the controls under the same CI command.

~~~bash
python -m pytest -q tests/test_ci_weakening.py tests/test_verify_change_ci_weakening.py tests/test_original_tests.py
python -m sdetkit verify change --base origin/main --head HEAD --base-run full --format json
~~~

## Implementation quality for fixes and new features

Review the production change independently of how the tests happen to be written.

- [ ] Follow each promised behavior from the public entry point through validation, transformation and persistence. Run one concrete input at every place where behavior branches.
- [ ] Search for other callers and parallel implementations of the changed pattern. Repeat the reproducer at sibling sites, including wrappers and older compatibility paths.
- [ ] Inspect delegated helpers for their actual limits, return types and error behavior. Confirm each caller supplies the required context and handles every documented outcome.
- [ ] Check that equivalent rules share one definition where practical. Compare duplicated identifiers, defaults, mappings and configuration rules for drift.
- [ ] Review new public interfaces for stable names, useful types, documented exceptions and examples matching the project's conventions.
- [ ] Run the repository formatter, linter and type checks on all touched code, including scripts and test support. Compare existing diagnostics against the exact baseline.
- [ ] Review the diff for speculative branches, unreachable fallback logic, accidental public exports and repeated parsing. Keep changes tied to a requirement or a measured problem.

Evidence to keep
Per-requirement reproductions, file and line references, sibling audit results and before-and-after tool diagnostics.

If the check fails
Fix the shared cause and rerun affected callers. Explain remaining design tradeoffs separately from verified defects.

~~~bash
ruff check .
ruff format --check .
mypy src
python scripts/check_quality_truth_baseline.py
~~~

## Code review by failure mode

Review changes from the perspective of callers, data consumers, lifecycle transitions and operational cost.

- [ ] Begin at a caller outside the diff. Trace the new value through registration, validation, dispatch and return. Check that each layer recognizes the same option and preserves its meaning.
- [ ] Write with the changed implementation and read the result using the project's normal consumer. Compare the reconstructed values, including unknown fields, explicit empty values and stored defaults.
- [ ] Inspect cache keys and visited sets for the full identity of the object. Try two records with the same name in different versions or scopes and verify that each receives the correct result.
- [ ] Review accumulated state across multiple operations on one instance. Vary the kind of edit between calls and check that a later no-op cannot erase an earlier change or preserve a stale cached answer.
- [ ] Walk the cleanup path with a failure in the main operation followed by a second failure during cleanup. Check which exception reaches the caller, which diagnostics survive and which resources remain open.
- [ ] Compare a small and a much larger representative input. Count repeated reads, allocations and external calls per item. Use the measurements to locate avoidable work inside loops and repeated validation.
- [ ] Write each blocking finding with a source location, triggering input, expected result, observed result, user impact and a reproducer. Separate behavior defects from design suggestions and verify the fix from the original caller.

Evidence to keep
An annotated call path, consumer round-trip, lifecycle traces, scale measurements and reproducible findings with severity and resolution.

If the check fails
Fix the responsible layer, inspect every other caller of the same pattern and rerun the original reproducer before resolving the review.

~~~bash
ruff check .
mypy src
~~~

## Compatibility and defaults

Protect existing users and previously stored data when new behavior is introduced.

- [ ] Run old and new code with no options, an existing options object, an omitted new option and explicit false. Compare status, return value, side effects and stored state.
- [ ] Enable the new option and exercise both a matching target and an unrelated target. Only the intended target should acquire the new behavior.
- [ ] Read data produced by the previous release, including records created before a new field existed. Verify that unrelated data survives a read, update and write cycle.
- [ ] Exercise deprecated aliases and canonical names through the public interface. Confirm equivalent inputs produce equivalent outcomes and deprecation signals remain useful.
- [ ] Test the public API directly and through the CLI or service layer. Compare defaults, argument conversion, errors and final results across those paths.
- [ ] Compare supported dependency versions with identical inputs. Separate differences inherited from the dependency from new behavior introduced by this change.
- [ ] Measure external calls with the feature disabled. Investigate extra lookups, writes or retries even when the visible return value matches.

Evidence to keep
A matrix of versions, option states, public entry points, returned values, stored data and external call differences.

If the check fails
Restrict the new logic to the intended scope, restore the previous default and add a compatibility fixture for each confirmed difference.

~~~bash
python -m sdetkit verify change --base origin/main --head HEAD --base-run full
~~~

## Data boundaries and invariants

Expose cases where routine examples pass but input shape, scale or representation changes the result.

- [ ] Exercise missing, null, empty, zero, false and singleton inputs. Pair each invalid example with the closest valid case and check both outputs and side effects.
- [ ] Check values immediately below, at and above each documented threshold. Include negative values, time-zone offsets and precision boundaries where applicable.
- [ ] Try mixed case, non-ASCII characters, embedded delimiters, different line endings and a final line without a newline. Compare exact bytes only where required.
- [ ] Test repeated keys, duplicate records and reordered elements. Distinguish set membership, multiplicity and sequence order using examples that change only one property.
- [ ] Round-trip supported representations through the real serialization boundary. Distinguish empty objects from empty arrays and preserve type information across reloads.
- [ ] Test deep nesting, wide collections, cycles and shared descendants within documented limits. Require a bounded outcome and a useful error above any declared limit.
- [ ] Use seeded inputs to check invariants such as idempotence, round-trip equality or monotonicity. Reduce a violation to the smallest reproducible example and replay it on the baseline.

Evidence to keep
Boundary inputs, expected and observed results, seeds, minimized failures and the baseline outcome for each counterexample.

If the check fails
Correct the conversion, traversal or boundary condition. Retain the smallest counterexample and a neighboring valid control.

## Routing and downstream behavior

Show that the selected configuration reaches the intended consumer and changes its behavior.

- [ ] List the public routes, adapters, worker entry points and registered handlers that can reach the change. Exercise at least one realistic request through each supported family.
- [ ] Give two selectable providers distinct outputs. Confirm which provider ran by observing both its input and the final user-visible result.
- [ ] Exercise direct selection, aliases, inherited configuration and fallback. Verify precedence with a conflicting value at each layer.
- [ ] Run the real downstream script or executable with its normal inputs. Compare its actual reads and output with a minimal input set, including conditional reads.
- [ ] Turn on an optional branch with the dependent value empty. Prove the branch ran, remove only that value and check the specified fallback or error. Repeat with the option off.
- [ ] Test multiple attempts in both orders, first failure then success and first success then failure. Preserve earlier warnings when the contract requires them.
- [ ] Change a relevant input halfway through a stream or batch. Observe a later record and the final state to rule out an unnoticed early return.

Evidence to keep
A route table with selected providers, actual inputs consumed, branch observations and final outputs from the public operation.

If the check fails
Repair configuration propagation or branch selection. Add an end-to-end case for every missed consumer.

## State, concurrency and recovery

Protect shared resources when operations fail, repeat or overlap.

- [ ] Call the same public operation twice on one object and again on a fresh object. Compare initialization, cleanup, returned state and persisted effects.
- [ ] Introduce a controlled failure before the first write, during an intermediate step and during cleanup. Verify the documented rollback boundary and preservation of the original cause.
- [ ] Check rejected requests for secondary effects such as queued work, temporary files, cache entries or partially updated indexes. A refusal should leave the promised state intact.
- [ ] Use a synchronization barrier to overlap two valid operations. Check the final value and ownership against the permitted serial outcomes and detect lost updates.
- [ ] Confirm that two real owners share a resource before removing one. Verify the surviving association and verify final cleanup after the last owner leaves.
- [ ] Remove an object, reuse its identifier and attach a new owner. A delayed operation on the old lifetime must leave the replacement intact.
- [ ] Interrupt work, restart from persisted state and retry the same request. Verify idempotence, bounded retries and release of locks, handles and child processes.

Evidence to keep
A timeline of operations, preconditions, fault locations, expected and observed state, emitted events and cleanup results.

If the check fails
Fix the transition at its actual ownership boundary and repeat the failure and retry sequence with independent workers.

## Test doubles and fixture fidelity

Prevent inaccurate fixtures from hiding genuine defects or rejecting valid changes.

- [ ] Capture a minimal documented example from the real interface with private values removed. Compare field presence, names, types and nullability with the fixture.
- [ ] Exercise the fixture with different projections, aliases, casing and parameter binding. Results should reflect the request instead of returning a fixed row for all queries.
- [ ] Check whether the real client supports the same iterator behavior, return types, context management and exceptions as the replacement.
- [ ] Run the valid control through the same schema lookup or routing step as the invalid input. Verify that a rejection happens for the intended reason.
- [ ] Introduce a fault at the shared external boundary. An alternative valid implementation should still encounter the same observable condition.
- [ ] Observe the recorded call arguments only where the collaborator protocol requires them. Otherwise verify delivered output, durable state or user-visible effects.
- [ ] Change one fixture assumption at a time when investigating a mismatch. Replay every affected control and preserve evidence from before the fixture correction.

Evidence to keep
A sanitized protocol example, fixture comparison, paired controls and a list of cases whose results change when corrected.

If the check fails
Bring the fake into line with the actual protocol. Add a parity test and rerun both known-good and known-bad implementations.

## Regression coverage and change proof

Show that the fix addresses its target while retaining unrelated behavior.

- [ ] Run the original tests for every affected module, including integration tests for indirect callers. Keep this selection separate from newly added examples.
- [ ] Run the reproducer on the baseline and candidate under the same conditions. Record the intended failure on the baseline and the expected success on the candidate.
- [ ] Separate tests that demonstrate the fix from compatibility controls that should pass on both revisions. A setup or import error alone does not demonstrate the behavior.
- [ ] Compare exact case IDs and outcomes. Record regressions, new failures, persistent failures, recoveries, new skips, disappeared cases and additions separately.
- [ ] Where expectations changed, run the original test against the candidate. Explain any failure with the approved behavior change and retain equivalent coverage for unchanged requirements.
- [ ] Compare the full baseline run with a targeted rerun when diagnosing a regression. Clearly distinguish tests only collected from those actually executed.
- [ ] After each correction, rerun the original failing IDs and the surrounding suite. Confirm the final assertion succeeds even when the initial helper error disappeared.

Evidence to keep
Original and candidate revision hashes, the full test selection, a case-level transition table and a reproduction of each new failure.

If the check fails
Repair the regression or clarify the changed contract. Keep known failures visible and demand a result for every previously executed case.

~~~bash
python -m sdetkit verify change --base origin/main --head HEAD --base-run full --format json
python -m pytest -q tests/test_change_verifier.py tests/test_verify_change_original_tests.py
~~~

## Test design and observable outcomes

Check that passing tests establish the whole requirement while allowing compatible implementations.

- [ ] Identify the precise assertion that would reject each plausible wrong result. Calling a function or checking that it returns a value is insufficient evidence for a specific behavior.
- [ ] Verify both sides of a filter or deletion. Confirm the target is absent and all required neighboring items remain with their original content.
- [ ] Check every expected error for its type or documented category, the relevant cause and final state. A broad exception handler should never satisfy the assertion by itself.
- [ ] Exercise the branch under test with a positive control. Remove the observation from a temporary test copy and confirm the harness exposes the missing evidence.
- [ ] Assert a later output in loops, streams and asynchronous operations. Fail explicitly when an expected record, callback or event never arrives.
- [ ] Test a second conforming implementation or equivalent input. Eliminate assumptions about private helper names, call order and exact wording that the contract leaves open.
- [ ] Where approximations are allowed, justify the tolerance from precision or domain rules. Check one value just outside it and one just inside.

Evidence to keep
A table linking each behavioral claim to its assertion, a rejected counterexample and an accepted alternative.

If the check fails
Replace incidental assertions with checks on results and effects. Add paired examples that expose both over-rejection and under-rejection.

~~~bash
python -m pytest -q tests/test_verify_change_loosened_assertion.py tests/test_front_door_test_integrity.py
~~~

## Test quality and coverage gaps

Show which assertions would detect a violation of each requirement on each supported route.

- [ ] Build a matrix with one row per requirement and columns for entry point, mode, data shape and exit condition. For each applicable cell, record the test ID and the specific assertion that would catch a wrong answer.
- [ ] Classify each cell as untested, executed only, asserted or demonstrated by a failing counterexample. Document why a combination cannot occur before excluding it from the matrix.
- [ ] Exercise interactions that single-option tests miss. Pair each override with an inherited value, each fallback with success and failure, and each supported data type with an empty or unusual value.
- [ ] Temporarily restore the old behavior at one changed call site in a disposable checkout. Identify the test that fails there. Repeat for each sibling site to find routes covered only through a common helper.
- [ ] For an operation that updates several values, capture the complete before-and-after state. Compare every changed item with the assertions and identify any additional write the test would silently accept.
- [ ] Check the test itself with a deliberately wrong result and a second valid implementation. Classify each unexpected outcome as a missing assertion, ambiguous requirement, fixture problem or product defect.
- [ ] After closing a gap, run the new example on the correct implementation, the incorrect variant and the nearest valid alternative. Update the matrix with all three results and the exact revision.

Evidence to keep
A coverage matrix with test IDs, observable assertions, applicable combinations, rejected variants and the reason for each excluded or unresolved cell.

If the check fails
Add the smallest example that distinguishes the behaviors. Recheck the corresponding row across related routes and keep unresolved requirements visible.

~~~bash
python -m pytest -q tests/test_changed_coverage.py tests/test_changed_mutation.py tests/test_original_tests.py
~~~

## Changed-line coverage and mutation testing

Distinguish code execution from tests that detect incorrect behavior.

- [ ] Measure changed executable lines using the correct runner and source paths. List files that could not be measured separately from measured lines that no test reached.
- [ ] Select representative comparison, boolean, arithmetic and return-value changes. For each applied mutation, record the changed location and which tests actually ran.
- [ ] Construct one behavioral mutation per critical rule, such as ignoring an option, dropping a cleanup step, replacing accumulated state or selecting the wrong fallback.
- [ ] Check that a failing case passes on the unmodified candidate before counting it as detecting the mutation. An existing failure cannot earn a second credit.
- [ ] Record build errors, skipped suites, timeouts and work left unstarted separately. Compare the number scheduled, executed and scored before interpreting percentages.
- [ ] For each survivor, execute a distinguishing input. If no supported input distinguishes it, document why it is equivalent and have another reviewer check the argument.
- [ ] After a refactor, confirm the mutation still applies to the intended statement. Rerun surviving and previously detected examples against the updated code.

Evidence to keep
Changed-line coverage, operator and location for each mutation, outcome, detecting test ID and explanations for unmeasured lines and surviving mutations.

If the check fails
Add a behavioral assertion for genuine gaps. Restore measurement where missing and rerun the affected operators within a documented budget.

~~~bash
python -m sdetkit verify change --base origin/main --head HEAD --mutate --max-mutants 20 --format json
python -m pytest -q tests/test_changed_coverage.py tests/test_changed_mutation.py
~~~

## Flakiness and resource limits

Separate repeatable failures from order dependence, timing variation and environmental limits.

- [ ] Run the same selection in its normal order, reversed and shuffled with recorded seeds. Compare both case IDs and outcomes after every run.
- [ ] Replay a failing order with the original seed and full selection. Narrow the preceding cases to identify leaked state, a missing setup step or a resource left open.
- [ ] Give workers separate temporary directories, file names and test databases. Recheck affected cases serially and in parallel with the same inputs.
- [ ] Use a controlled clock for deadlines, expiry and calendar transitions. Check both sides of the boundary without depending on scheduling precision.
- [ ] Measure runtime and peak memory on representative and larger inputs. Compare against the baseline with the same CPU allocation and identify any change in scaling.
- [ ] Apply explicit time limits to test runs and subprocesses. Verify that a timeout releases resources and leaves a diagnostic for unfinished work.
- [ ] Check for all-skipped runs, tests missing only in a shuffled order and runners that exit without results. Preserve every original failure alongside later successes.

Evidence to keep
Run order, seed, worker count, resource limits, timings, individual results and a replay command for the shortest confirmed failure.

If the check fails
Isolate shared state, synchronize on the actual event or remove unbounded work. Repeat the original order before testing new seeds.

~~~bash
python -m sdetkit flake-hunter --runs 5
python -m pytest -q tests/test_flake_hunter.py tests/test_front_door_flakiness.py
~~~

## JUnit reports, shards and retries

Keep the evidence behind a CI decision complete, comparable and traceable.

- [ ] Preserve each original XML file and its digest. Record which revision, job, shard and attempt produced it before comparing reports.
- [ ] Check that the report is readable, contains named test cases and agrees with declared totals, including nested suites, failures, errors and skips.
- [ ] Check duplicate identities within one report and across parallel shards. Identify parameterized tests precisely and preserve legitimate multi-phase failure information.
- [ ] Compare baseline and candidate shards as separate runs. Match by stable identity and check whether changed totals arise from missing cases, new cases or changed status.
- [ ] Distinguish assertion failures from execution errors. A transition from an error to an assertion failure is still unresolved, even when the first error disappeared.
- [ ] Keep each retry separate. Identify inconsistent results and recurring failures, and inspect changed inputs before attributing the difference to flakiness.
- [ ] Compare runner exit status with the case report and the overall job outcome. An incomplete report, empty suite or unexplained nonzero exit cannot establish success.

Evidence to keep
Input hashes, shard inventory, run metadata, machine-readable comparison and original diagnostics for every inconsistent result.

If the check fails
Repair report generation, unique IDs or shard assignment. Repeat the affected job and retain the incomplete attempt for diagnosis.

~~~bash
python -m sdetkit experimental report junit --base base.xml --head head.xml --format json
python -m sdetkit experimental report junit --base base.xml --head head.xml --head retry.xml --format md
python -m pytest -q tests/test_junit_evidence.py
~~~

## Dependency and data handling review

Verify the declared supply chain and keep machine-specific or sensitive material out of published results.

- [ ] Inventory direct dependencies, lockfiles and optional features across all affected packages. Reconcile the resolved versions with release constraints.
- [ ] Review new dependencies for purpose, maintenance, license compatibility and installation cost. Document why an existing dependency or standard-library feature cannot meet the requirement.
- [ ] Compare offline and approved online coverage separately. Record the age and source of advisory data, unrecognized package versions and checks the environment could not run.
- [ ] Run the configured repository policy checks. Separate confirmed findings from unsupported file types or unavailable tools, and preserve the reason behind each disposition.
- [ ] Review logs and example reports for personal data, private URLs, local paths and unnecessary environment details. Use synthetic values in fixtures and public examples.
- [ ] Inspect installed files and distribution contents for development-only data, local configuration and unrelated build artifacts. Check that required licenses and package resources remain present.
- [ ] Confirm the audit leaves tracked files unchanged and reports only to its documented output location. Verify that missing input produces an actionable incomplete result.

Evidence to keep
Dependency changes, lockfile digests, policy reports, coverage limits and a reviewed inventory of distributable files.

If the check fails
Resolve incompatible pins, remove private material and qualify unsupported checks explicitly. Rebuild and inspect the resulting package.

~~~bash
python -m sdetkit attack --lane code_security --lane dependencies --format json
python -m pytest -q tests/test_front_door_code_security.py tests/test_front_door_dependencies.py
~~~

## CI integration and failure diagnostics

Ensure the same check means the same thing locally, in a job and in a pull request summary.

- [ ] Compare the required jobs, branch filters, matrix entries and test selections with the baseline. Explain changes to skipped jobs, failure tolerance, timeouts or thresholds.
- [ ] Run the documented command in a clean checkout with the CI working directory and runtime. Confirm the project executable and plugin versions match the job.
- [ ] Check a representative failing log for the earliest actionable cause. Include the affected project, step, file or test ID, expected result and command to reproduce it.
- [ ] Exercise successful, failing, skipped and interrupted jobs. Verify that the summary, machine-readable report, exit status and merge policy handle each outcome consistently.
- [ ] Verify that an unavailable optional tool is identified separately from a failing required tool. An inapplicable lane must explain why it did not run.
- [ ] Run a change touching multiple packages. Confirm each applicable project is represented and one failing project remains visible in the combined result.
- [ ] Inspect report locations, timestamps and revision IDs across parallel workers. A partial upload or stale download must leave the affected job incomplete.

Evidence to keep
Job matrix, exact commands, exit codes, original logs, artifact references and a local-to-CI comparison of each decision.

If the check fails
Restore missing job coverage and propagate the original status. Fix the earliest reproducible failure and verify the same path in CI.

~~~bash
python -m pytest -q tests/test_ci_failure_summary.py tests/test_gate_action.py tests/test_verify_change_action.py
python -m pytest -q tests/test_front_door_workflow.py tests/test_lanes_contract.py
~~~

## Test calibration with valid and defective examples

Calibrate the release decision against independently understood examples.

- [ ] Select a known-good revision and an intentionally incorrect sibling with one observable difference. Record the expected verdict and reason before running the tool.
- [ ] For every passing example, probe the opposite input. A rule that always allows, always rejects or flags every item should fail one side of the pair.
- [ ] Check the depth of examples against the claimed scope. Add one more nesting level, a second entry point or a second owner where a shallow fixture could pass accidentally.
- [ ] For every failure, identify the exact violated behavior and reproduce it through the supported public interface. Classify environment faults and inaccurate tests separately.
- [ ] Replay a valid implementation with a different internal structure. Verify that the same external behavior receives the same decision.
- [ ] Compare real-project results with independent human assessments. Record false passes, false alarms, correctly identified failures and untested cases by category and runtime.
- [ ] Check empty, unsupported and partially executed selections. Require clear reasons for missing evidence and ensure a clean result cannot arise solely from an empty workload.

Evidence to keep
A quality plan with requirement IDs, mapped tests and digest-checked candidate, valid and defective reports. Include any review findings and independent observations.

If the check fails
Fix the decision rule or fixture at the source of the discrepancy. Recheck every affected control and keep unresolved cases under review.

~~~bash
python -m pytest -q tests/test_review_quality.py
python -m pytest -q tests/test_no_ship_on_the_planted_slice.py tests/test_field_corpus.py
python -m pytest -q tests/test_front_door_attack.py tests/test_front_door_release_profile.py
~~~

## False positives and incorrect rejections

Investigate a check that flags a valid change. Here a positive result means the check reported a defect.

- [ ] Start with a rejected change believed to be valid. Name the rule, affected input, expected public behavior and precise observation that triggered the finding. Keep an initial hypothesis separate from the confirmed cause.
- [ ] Reproduce the result in a clean environment with the same runtime and dependency pins. Compare the complete invocation with a known-good control to isolate setup failures, missing tools and unsupported versions.
- [ ] Have a second reader derive the expected result from the interface contract before seeing the failing assertion. If two valid readings lead to opposite verdicts, record the ambiguity and defer the decision.
- [ ] Try a second valid representation, such as reordered set members, a different supported client method or an equivalent wrapped error. Check whether the test rejects an implementation detail the caller cannot observe.
- [ ] Replace a questionable test double with the actual local adapter or a documented protocol example. Compare defaults, projected fields, return types and exception categories to determine whether the fixture introduced the difference.
- [ ] Check whether the reported problem predates the change. Run the same test ID on both revisions and compare the underlying cause. A persistent failure may deserve a separate issue even when this change did not introduce it.
- [ ] Replay the corrected rule on previously rejected good cases and known-bad neighbors. The valid cases should pass and each real defect should still produce a specific finding.

Evidence to keep
One finding record per rejected example with the rule, environment, expected behavior, actual result, alternate implementation, cause and paired replay outcomes.

If the check fails
Correct the fixture, detection scope or assertion at its source. Preserve the original outcome and require a matching defect control before closing the false alarm.

~~~bash
python -m pytest -q tests/test_verify_change_loosened_assertion.py tests/test_verify_change_original_tests.py
~~~

## False negatives and incorrect passes

Find defects that escape a passing check by testing the assumptions behind its verdict.

- [ ] Select a passing candidate and derive an independent expected result from the documented behavior. Run the same public operation on a known-good control and candidate. Verify disagreements against the contract before assigning blame.
- [ ] Take a universal claim beyond the deepest existing fixture. Add a second hop, a shared descendant or another owner and observe the final resource from each public access path.
- [ ] Reverse asymmetric examples. Try both directions of a conversion, both sides of a rename and each order of two conflicting settings. Verify that the chosen result and side effects follow the documented precedence.
- [ ] Load data written by an earlier version and perform the current operation without recreating the object. Check whether an upgrade path silently omits the new rule or loses previously stored state.
- [ ] Place a controlled clock well inside, exactly at and well beyond the relevant interval. Repeat for each operation that sets the date to detect wrong units, stale timestamps and default durations.
- [ ] Verify that the assertion actually ran. Record the expected event count, confirm the fault or branch was reached and check that an empty iterator, conditional return or missing callback cannot produce a pass.
- [ ] Keep the smallest reproduced escape as a known-bad fixture. Run it through both the individual check and the combined release decision, then verify that the repaired sibling clears both.

Evidence to keep
The passing report, violated requirement, minimal reproducer, control and candidate outputs, affected check IDs and the corrected decision at both levels.

If the check fails
Repair the missing observation or decision aggregation. Recheck every earlier pass that depended on the same assumption.

~~~bash
python -m pytest -q tests/test_no_ship_on_the_planted_slice.py tests/test_front_door_attack.py tests/test_front_door_release_profile.py
~~~

## AI-assisted code and test review

Use AI suggestions to discover testable hypotheses while keeping conclusions grounded in reproducible evidence.

- [ ] Define the review scope, allowed files, expected behavior and supported runtimes. Share only approved source excerpts and sanitized examples. Exclude private logs, local configuration and unrelated customer data.
- [ ] Ask for separate assessments of requirements, implementation and tests. Start the requirements review from the user-visible behavior and the test review from the public contract to reduce dependence on the chosen design.
- [ ] Request one concrete counterexample for each suspected gap, including the shortest input, entry point, expected result and observable failure. Keep suggestions without a reproducer in a separate list of questions.
- [ ] Read each proposed command and inspect its effects before running it in a disposable environment. Verify that referenced files, symbols, options and dependency versions actually exist in the selected revision.
- [ ] Reproduce each proposed defect on the baseline and candidate. Have a different reviewer try to disprove it with a valid alternative, a documented exception or an unaffected neighboring case.
- [ ] Inspect generated changes to tests and CI alongside the production diff. Compare test selection, skips, thresholds, assertion strength and fixture behavior with the original run before accepting an apparent improvement.
- [ ] Record which suggestions were confirmed, rejected or left open and why. Link accepted fixes to regression tests and actual command outputs. Require a maintainer to resolve conflicting evidence and decide release readiness.

Evidence to keep
A sanitized review scope, candidate findings, reproducer commands, observed baseline and candidate results, independent counterexamples and maintainer dispositions.

If the check fails
Discard unsupported claims, correct invented interface assumptions and rerun accepted examples against the final revision. Escalate unresolved behavior questions for human review.

~~~bash
python -m sdetkit verify change --base origin/main --head HEAD --base-run full --format json
python -m pytest -q tests/test_ci_weakening.py tests/test_verify_change_ci_weakening.py
~~~

## CLI, API and documentation consistency

Keep user-facing instructions, output contracts and integration behavior aligned.

- [ ] Follow the quick start in an empty environment. Confirm the documented installation target, first command and example output correspond to the same version.
- [ ] Check help output, required arguments, defaults and invalid combinations. A user should be able to identify the rejected input and the next corrective action.
- [ ] Run the same example through supported entry points. Compare the decision, reason, next action and list of checks that could not run.
- [ ] Parse JSON with an independent reader. Confirm the schema version, required fields, data types and stable identities, and keep incidental diagnostics out of standard output.
- [ ] Compare text and Markdown with the JSON result. Include long names, Unicode and markup characters, and ensure a truncated list tells readers how to find the full record.
- [ ] Check the installed executable from a different working directory. Verify paths containing spaces, read-only source trees and user-selected output directories.
- [ ] Review source-only, experimental and published features separately. Verify every public support claim against an executable fixture on the stated version.

Evidence to keep
Captured help, sample invocations, exit codes, parsed reports, documented version pins and an interface comparison.

If the check fails
Correct the shared output contract, repair outdated examples and rerun them against the intended distribution.

~~~bash
python -m sdetkit --help
python -m sdetkit verify change --help
python -m pytest -q tests/test_main_help_list.py tests/test_one_pitch.py tests/test_mcp_server.py
~~~

## Release candidate qualification

Verify the exact distribution that a user would install, including its provenance and rollback path.

- [ ] Confirm the intended source revision, clean tree, version metadata and changelog agree. Review changes since the last release and call out migration requirements.
- [ ] Build the wheel and source distribution once in a clean environment. Record filenames, byte counts and full digests in a manifest before moving the artifacts.
- [ ] Verify downloaded distributions against that manifest. Treat any unexpected file, renamed artifact, changed byte count or digest mismatch as a different candidate.
- [ ] Install the exact wheel in disposable environments for each supported runtime. Run outside the checkout and verify package data, console entry points and version reporting.
- [ ] Run the required release checks and representative real-project examples using the installed package. Compare the verdicts with source results and investigate every discrepancy.
- [ ] Check the source distribution rebuild, documentation build and generated artifacts on a clean tree. Confirm all required files are included without relying on local caches.
- [ ] Document the previous working version and rehearse a rollback on a disposable installation. Keep the publication decision separate from candidate qualification.

Evidence to keep
A distribution manifest, clean checkout ID, per-runtime installation reports, release checks, real-project comparisons and tested rollback instructions.

If the check fails
Rebuild from the corrected revision and qualify the replacement artifacts from the start. Retain the failed candidate record.

~~~bash
python -m pytest -q tests/test_release_candidate_qualification_contract.py tests/test_release_candidate_qualification_evidence.py
python scripts/check_generated_artifacts_freshness.py
python -m sdetkit attack --profile release --format json
~~~

## Independent release candidate validation

Have a reviewer verify the candidate and its evidence without relying on the implementation team's conclusion.

- [ ] Give the reviewer the release requirements, revision, artifact manifest and setup instructions. Have them record expected outcomes and select examples before reading the previous review or result summaries.
- [ ] Choose one routine workflow, one important failure, one upgrade from the supported prior release and one previously missed defect. Include the expected recovery step for the failed operation.
- [ ] Install the identified artifact in a clean environment. Check the actual import path and installed version, then perform the selected workflows outside the source tree using the documented entry point.
- [ ] Compare the independent observations with original job logs and case-level reports. Match each result to its artifact digest and runtime. Investigate any missing shard or check that ran against a different build.
- [ ] Reproduce disputed results independently. For each apparent pass that violates a requirement or failure that rejects valid behavior, retain both records and identify the smallest input that separates the two outcomes.
- [ ] Review the release decision with one required report missing and again with a stale report from a prior build, using disposable evidence copies. Both reviews must identify the affected prerequisite and withhold clearance.
- [ ] Record the disposition of every discrepancy, residual risk and outstanding check. Ask the release owner to review open items and keep any approval tied to the exact candidate that was independently exercised.

Evidence to keep
Independent expected outcomes, artifact identifiers, installed-package commands, raw observations, evidence mismatch controls and the disposition of every discrepancy.

If the check fails
Reopen the affected check, correct the underlying issue, qualify any replacement artifact and repeat the independent scenarios that depended on it.

~~~bash
python -m pytest -q tests/test_release_candidate_qualification_contract.py tests/test_release_candidate_qualification_evidence.py
~~~

## Evidence freshness and continuous improvement

Preserve what was learned so the next release detects the same class of failure earlier.

- [ ] Associate every check with the candidate revision, configuration, toolchain, test selection and artifact digests on which it depends. Verify them before accepting prior evidence.
- [ ] After an edit, identify which assumptions changed. Repeat affected checks for code, test, dependency, runtime and configuration changes and record the reuse rationale for unaffected checks.
- [ ] Preserve failed attempts, successful retries and manual interventions as separate observations. Distinguish improvements in product behavior from changes in measurement.
- [ ] Give every finding a disposition, evidence reference and next action. Assign unresolved work to an owner and record when a temporary exception must be revisited.
- [ ] Turn each confirmed miss into a minimized regression fixture. Pair it with a healthy control and verify that the old rule misses the defect while the corrected rule catches it.
- [ ] Compare failures by category over successive revisions. If repeated retries show the same cause, pause the retries and test the underlying assumption with a smaller experiment.
- [ ] After release, replay confirmed field reports on the released package and the proposed fix. Update the compatibility matrix and release checklist when the new behavior is demonstrated.

Evidence to keep
A revision-bound review, evidence digests, open-item dispositions, a record of retries and a regression case for every confirmed miss.

If the check fails
Invalidate outdated records, reopen unsupported decisions and add the missing control to the earliest relevant automated check.

~~~bash
python -m sdetkit experimental report checks --format json
python -m pytest -q tests/test_release_checks.py
~~~
