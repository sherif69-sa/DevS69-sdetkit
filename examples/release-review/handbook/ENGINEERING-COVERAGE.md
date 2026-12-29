# Engineering checks for a release review

Use these **201 manual checks** to investigate a specific change. They expand the [release checklist](CHECKLIST.md) across its 28 areas. Two areas combine checks from other sections. The row numbers below are references for notes, independent of the checklist form's procedure indexes.

Start with the user's operation and the smallest example that shows the change. Pick the relevant rows, save the revision and artifact identity, and record what happened. Link each observation to the test ID, report or trace that supports it. Explain any skipped combination. When evidence conflicts, preserve both results and identify the next experiment.

## What SDETKit can verify

Run `python -m sdetkit experimental report --help` to find the reporting commands. The [worked examples](../README.md) use synthetic inputs. Replace them with evidence from the actual jobs before evaluating a candidate.

| Report | Automated check | Reviewer responsibility |
| --- | --- | --- |
| `checks` | Validates checklist records and attachment digests. | Perform the relevant procedures and inspect the evidence. |
| `junit` | Compares individual results across supplied XML reports. | Establish which build and selection produced each report. |
| `quality` | Compares mapped cases for labeled implementations and checks recorded review decisions. | Verify labels, test intent and the independence of controls. |
| `audit` | Evaluates local evidence in the eight sections below. | Collect observations and assess whether the chosen inputs represent the change. |
| `integrity` | Checks process exits, wrapper exits, job conclusions, case identities and runner inputs. | Verify the job records and independently reproduce the controls. |
| `release` | Combines submitted review evidence and checks its consistency. | Decide whether the remaining risks are acceptable. |

The [audit plan](../audit/draft.json) shows the inputs for each section. The audit reads files locally. It does not execute project tests or inspect running workers.

| Audit section | What it checks | What remains uncertain |
| --- | --- | --- |
| `assertions` | Flags suspicious Python syntax involving missing assertions, potentially empty loops, callbacks, broad exceptions, threaded patches and SQL alias handling. | Warnings require inspection. Other languages, dynamic checks and unrecognized patterns need separate review. |
| `branches` | Compares changed lines and branch exits with supplied coverage.py data. | Coverage may omit subprocesses or unsupported source formats. |
| `snapshot` | Compares selected source and copied trees using file content. | The required path list may omit relevant files. |
| `replay` | Compares JUnit results, exit information and recorded patch, test, environment and selection fingerprints. | Jobs may have unrecorded differences. |
| `scenarios` | Checks the declared combination grid, typed expected results, recorded outputs and linked test cases. | Missing dimensions and incorrect expectations require judgment. |
| `history` | Checks retained finding IDs and supporting evidence for dispositions, including linked passing cases. | A reviewer must judge whether the evidence resolves the issue. |
| `runtime` | Checks reported overlap, isolation, cleanup and resource limits. | Measurements may omit workers or later activity. |
| `mutations` | Reconciles planned defects and target tests with reported XML outcomes and process status. | A failing test may have failed for an unrelated reason. |

**Example.** A test loops over returned invoices and checks every total. An empty result passes. Use row 14.07 to assert the expected count, then deliberately return an empty collection. Keep the failing case and its corrected result. A clean static scan alone cannot establish that the test detects missing invoices.

## 01 · Change scope and ownership (`scope`)

Use the Git diff and the issue history. A matching audit snapshot only establishes equality of the selected files.

| ID | What to try | Evidence to keep or action to take |
| --- | --- | --- |
| 01.01 | Search closed issues for a request to restore the old behavior. | Cite the earlier decision and the new reason for revisiting it, or keep that behavior out of scope. |
| 01.02 | Attach each edited test ID to the finding it addresses. | Show the failing example before the edit and explain any unrelated test changes separately. |
| 01.03 | Describe the change as a sequence of actions a caller can take. | Record the first visible difference and its owner. Flag work with no corresponding action or maintenance need. |
| 01.04 | List paths and modes in both the previous and regenerated patches. | Account for every addition, disappearance, rename and generated file before accepting the replacement. |
| 01.05 | Compare the ordinary diff with a diff ignoring carriage returns at line ends. | Check a raw file sample. Restore accidental whole-file conversions while retaining the intended edits. |
| 01.06 | Trigger the change from each supported entry point, then exercise a neighboring operation. | Keep paired results showing the intended effect and the absence of spillover. |
| 01.07 | Run the smallest example on the original revision. | Cite the broken promise for a fix. For a new feature, list the newly accepted inputs and preserved defaults. |

## 02 · Requirements and acceptance criteria (`contract`)

Use the review record to retain decisions. No report can determine which interpretation of the requirements is authoritative.

| ID | What to try | Evidence to keep or action to take |
| --- | --- | --- |
| 02.01 | Turn a vague requirement into an input, operation and expected observation. | Have a reviewer check the result using only the published interface. |
| 02.02 | Apply conflicting review recommendations to one input where they disagree. | Keep both predictions with the actual outcome. Resolve the wording before choosing the expected value. |
| 02.03 | Trace each new blocking assertion back to a specific public promise. | Retain a test-to-requirement map with no unexplained rejection conditions. |
| 02.04 | When a test fails, try to explain the result using another reasonable reading. | Record any reading that permits the result before assigning the defect to code or tests. |
| 02.05 | Select an unlisted member of a family illustrated by examples. | Demonstrate that the general rule holds away from the examples, or document the narrower support boundary. |
| 02.06 | Evaluate a proposed test before adopting it. | Write down what a failing user would observe. Keep implementation suggestions separate from acceptance criteria. |
| 02.07 | List reachable clauses of the applicable version of an external standard. | For each clause, retain a passing example and a counterexample, or identify the untested case. |
| 02.08 | Check assertions justified by historical behavior against a supported earlier release. | Save the reproduction, public usage and compatibility decision supporting each expectation. |
| 02.09 | Replace a sample implementation with another design that returns the promised result. | Explain which parts of the example callers can depend on and which are illustrative. |
| 02.10 | Compare every rejection condition with the explicit exclusions in the change request. | Remove out-of-scope conditions from the release decision and track any proposed extension separately. |
| 02.11 | Enumerate documented error codes and the smallest trigger for each. | Record the exact code returned for each trigger. Explain any code that remains unreachable. |
| 02.12 | Permute input order and repeat the operation with equivalent data. | Require exact sequence equality only when the interface guarantees ordering. Preserve duplicates where required. |
| 02.13 | Build a minimal caller using the documented names, options and return fields. | Keep the call and the values the caller can actually read without relying on private attributes. |
| 02.14 | Call with the documented argument type and a nearby unsupported type. | Capture conversion behavior, rejection category and whether invalid input changed any state. |
| 02.15 | Give a fresh reader an unseen example before showing the expected answer. | Save their prediction and rationale. Investigate differences from the test author's reading. |
| 02.16 | Replace claims about all interfaces with an inventory of supported operations. | Identify version limits, documented exceptions and routes that still need evidence. |
| 02.17 | Reproduce a discrepancy between current documentation and shipped behavior. | Attach the versioned text and observed result to a decision by the interface owner. |
| 02.18 | After relaxing one requirement, replay its examples on sibling routes. | Show that only the disputed constraint changed and that each remaining promise still has coverage. |
| 02.19 | For a disputed assertion, request two independent readings of the same text. | Keep both predictions before discussion. Obtain clarification when either reading admits a rejected input. |
| 02.20 | Check whether competing findings both depend on an unstated assumption. | Identify the missing rule explicitly and leave the disputed decision open until it is settled. |
| 02.21 | Expand each mandatory condition into a normal case and any permitted exception. | Record the required output for each case and the exact condition that activates the exception. |

## 03 · Revision identity and reproducibility (`baseline`)

The snapshot and replay sections compare supplied artifacts. The reviewer establishes where the jobs obtained their source and binaries.

| ID | What to try | Evidence to keep or action to take |
| --- | --- | --- |
| 03.01 | Apply the patch to a clean checkout with the intended line-ending settings. | Compare raw bytes of untouched fixtures, scripts and mixed-ending samples with the original tree. |
| 03.02 | Log the imported module location from inside the actual test worker. | Confirm it points to the revision under test. Investigate imports from a previously installed package. |
| 03.03 | Collect and run the original suite before replacing helpers or fixtures. | Save the selected IDs, collection errors, skips and process status alongside the baseline report. |
| 03.04 | Match each reference report to its build log and artifact digest. | Rebuild and rerun if the tested binary cannot be tied to the claimed source revision. |
| 03.05 | Follow repository moves and renames back to the recorded base commit. | Verify the commit exists in the intended project history and contains the expected files. |

## 04 · Build, installation and runtime isolation (`environment`)

Replay compares the provided environment records. Verify permissions, installed packages, build inputs and network isolation in the worker itself.

| ID | What to try | Evidence to keep or action to take |
| --- | --- | --- |
| 04.01 | Run child startup, process replacement and teardown under the ordinary worker account. | Check executable access, exit propagation and cleanup without elevated permissions. |
| 04.02 | Cross the supported runtime versions, adapters and worker counts. | Save one job result per supported combination and explain any excluded combination. |
| 04.03 | Install the minimum supported dependencies in a fresh environment. | Run the public examples and the changed path there and under the intended release versions. |
| 04.04 | Export a linked worktree into the actual build context. | Inspect for host-only Git pointers and newline conversion. Verify startup from a clean extracted copy. |
| 04.05 | Compare the source inventory with the files inside the built artifact. | Load required schemas and fixtures from that artifact with the checkout unavailable. |
| 04.06 | Probe the container engine before scheduling a container-dependent job. | Keep the diagnostic and mark the job unexecuted if the engine cannot start a disposable worker. |
| 04.07 | Install dependencies first, then run the tests offline with an empty local project cache. | Record package origins and flag any attempted fetch or accidental host import. |
| 04.08 | Compare both jobs' network access, mounts and writable directories. | Retain effective settings from each worker. Repeat the comparison if their access differed. |
| 04.09 | Build using the recorded context and build file from an empty directory. | Verify each copied source, build argument and working directory against the actual build log. |
| 04.10 | Compare ignored paths in version control, container builds and package exports. | Explain missing inputs and verify excluded development files are unnecessary for runtime. |
| 04.11 | Run the JavaScript test command after the documented install step. | Check that development dependencies include the local runner and plugins. Diagnose production-only installs separately. |
| 04.12 | Compile test helpers and fixtures with the project's real type settings. | Verify that each helper appears in the checked file list even if the runner transpiles without checking. |
| 04.13 | Install the distribution into a fresh environment and change directories outside the repository. | Record the loaded package path and exercise a public command as an ordinary user. |

## 05 · Test runner integrity (`harness`)

Use snapshot to compare test trees and replay to compare case membership. Neither reconstructs an omitted test directory from an incomplete selection.

| ID | What to try | Evidence to keep or action to take |
| --- | --- | --- |
| 05.01 | Introduce a deterministic failing assertion in a disposable copy and run the normal wrapper. | Confirm a nonzero process status and a failure attributed to the intended case in the report. |
| 05.02 | Compare each edited test body with the last reviewed version. | Link behavior changes to explicit review decisions even when the test name is unchanged. |
| 05.03 | Simulate a collection error with an older report present in the output directory. | Show that stale results cannot pass the job and that the collection error reaches the caller. |
| 05.04 | Run the largest supported selection through the actual process launcher. | Compare argument size and collected IDs. If batching is necessary, verify the union and check for duplication. |
| 05.05 | Remove one assertion in a disposable copy without renaming the test. | Confirm the weakened test is visible in review and identify the behavior that lost protection. |
| 05.06 | Restore the entire original suite, including renamed helpers, before a regression run. | Verify file contents and fixture discovery for each runner before accepting the comparison. |
| 05.07 | Expand each selected test directory recursively and resolve the collection list to files. | Explain every collected file absent from the saved tree and every unintended exclusion. |
| 05.08 | Compare module resolution, overlays and fixture paths between the failing job and its replay. | Keep a path inventory showing which physical copy supplied each relevant file. |
| 05.09 | Run collection and execution separately with the exact same filters. | Reconcile collected IDs with executed, skipped and missing cases. Treat an empty run as unverified. |
| 05.10 | Apply the complete implementation and test changes together in a clean tree. | Inspect conflicts, duplicate helpers and rejected hunks before running the combined suite. |

## 06 · Implementation quality for fixes and new features (`implementation`)

Use the project's own formatting, lint and type tools. Record the exact file set so a successful partial run is visible.

| ID | What to try | Evidence to keep or action to take |
| --- | --- | --- |
| 06.01 | Run the repository formatter in check mode on all affected file types. | Record versions and config paths. Separate formatting drift from changes that alter behavior. |
| 06.02 | Feed a shared example through the primary implementation, wrapper and older entry point. | Compare public results and persistent side effects, including defaults for omitted options. |
| 06.03 | Repeat the corrected operation before and after a related operation. | Save the ordered events and verify that the correction survives both call sequences. |
| 06.04 | Find copied logic in sibling modules and run each path with the feature disabled. | Verify the original behavior is intact, then enable the feature and check every relevant copy. |
| 06.05 | Include scripts, fixtures and test utilities in lint and static analysis. | Compare tool input lists with the change inventory and explain every unchecked file. |

## 07 · Code review by failure mode (`code-review`)

Trace the actual calls and inspect implementation choices. A matching scenario output cannot establish how many lookups or writes occurred.

| ID | What to try | Evidence to keep or action to take |
| --- | --- | --- |
| 07.01 | Cause two failures together, then reverse their order. | Check which error reaches the caller, whether the first cause survives and whether cleanup completes. |
| 07.02 | Reuse a local identifier in two scopes across different adapters. | Capture the full lookup key and returned record at each consumer to expose missing scope fields. |
| 07.03 | Count external calls for one item, many items and repeated requests. | Compare calls per item with the expected scaling and investigate redundant reads in a hot path. |
| 07.04 | Create two owners with the same local key in both insertion orders. | Confirm each owner reads its own object regardless of which record was created last. |

## 08 · Compatibility and defaults (`compatibility`)

Use scenarios to compare typed results for the declared combinations. Select supported versions and legitimate alternatives before collecting observations.

| ID | What to try | Evidence to keep or action to take |
| --- | --- | --- |
| 08.01 | List inherited methods and obligations for each new adapter. | Run the shared contract suite through every adapter and record any permitted exception. |
| 08.02 | Force missing data and unsupported operations in each implementation. | Compare each fallback with its own documented set of allowed results before comparing implementations. |
| 08.03 | Invoke the underlying library and wrapper with identical options and input. | Retain native output, status and the expected public translation for each difference. |
| 08.04 | Change options before first use, after success and after failure. | Show which value reaches the next operation and when a reset takes effect. |
| 08.05 | Force a transient failure and retry with both default and custom settings. | Compare each result and persisted value with a direct successful call under identical settings. |
| 08.06 | Run a feature disabled and enabled on its intended target and a nearby unrelated target. | Compare outputs and writes. Only the documented target should change. |
| 08.07 | Replay the same input on both revisions under each supported dependency version. | Isolate changes caused by the dependency from changes introduced by the patch. |
| 08.08 | Pair independent implementations on identical typed inputs. | Check accepted values, return shapes and exceptions for each type, retaining any legitimate differences. |
| 08.09 | Pass an existing configuration object and fresh defaults through both old and new routes. | Verify that old options still influence the actual operation on each route. |
| 08.10 | Supply equivalent options as aliases, inherited settings and explicit defaults. | Check resolved options and externally visible results through each supported interface. |
| 08.11 | Omit the new flag, use an older option object, then set the flag explicitly false. | Compare returned values and saved state against the documented default behavior. |

## 09 · Data boundaries and invariants (`boundaries`)

The scenarios section checks exact typed outputs. For randomized values or numerical tolerances, preserve raw inputs and evaluate the relevant invariant separately.

| ID | What to try | Evidence to keep or action to take |
| --- | --- | --- |
| 09.01 | Use positive, negative and zero inputs around a unit conversion boundary. | Calculate the expected value independently. Try reversed sign and reciprocal scale as deliberate errors. |
| 09.02 | Combine different index types with missing markers in merges and conversions. | Inspect key types, matched rows and retained missing values after each step. |
| 09.03 | Round-trip equivalent records with optional metadata present and absent. | Compare required fields and confirm the missing metadata follows the specified default. |
| 09.04 | Join records on composite keys with a missing first or second component. | Repeat with swapped input order and check both matched and unmatched rows. |
| 09.05 | Convert labeled objects through each supported adapter and back. | Verify identity labels and their association with values, including duplicate values with different labels. |
| 09.06 | Send a valid value and its nearest invalid neighbor through equivalent public routes. | Compare accepted results, error categories and absence of unintended writes on rejection. |
| 09.07 | Use an unsorted sample with ties and repeat with another insertion order. | Demonstrate that an implementation sorting by the wrong key fails the intended ordering check. |
| 09.08 | Generate seeded inputs, compare against a reference and perturb the smallest mismatch. | Record the seed, numerical tolerance and whether the discrepancy survives a small change. |
| 09.09 | Persist empty objects and arrays, close storage and reopen it. | Read both values through the consumer and verify empty collection types remain distinct. |
| 09.10 | Change item order and duplicate counts in separate experiments. | Determine whether the promise concerns a set, a multiset or a sequence and check exactly that property. |

## 10 · Routing and downstream behavior (`integration`)

Use scenarios for explicitly recorded route and configuration combinations. Confirm the real consumer ran using its output or a trace at the public boundary.

| ID | What to try | Evidence to keep or action to take |
| --- | --- | --- |
| 10.01 | Reproduce the issue through the supported public client. | Capture what the caller receives and any durable change visible to a second reader. |
| 10.02 | Enumerate registered handlers and resolve each through normal dispatch. | Check the selected implementation and run one supported example per registered route. |
| 10.03 | Pass equivalent records to each consumer with and without optional metadata. | Retain per-consumer results, including any documented fallback when a field is absent. |
| 10.04 | Invoke the actual command with a valid option and a malformed one. | Check conversion, process status, diagnostic category and state after rejection. |
| 10.05 | Trigger a documented service limit while a fallback operation remains available. | Show that the fallback completes the intended work. Disable it too and verify the final error. |
| 10.06 | List public methods on each registered component, including inherited methods. | Exercise each method on a resolved instance and account for any intentionally unsupported operation. |
| 10.07 | Save one setting, refresh the consumer and read it from a new instance. | Check the effective value and confirm unrelated settings survived the write. |
| 10.08 | Route a request through the dispatcher with a recognizable input value. | Show the same value or its specified transformation at the downstream consumer. |
| 10.09 | Change configuration halfway through an active sequence and send a later event. | Retain both event results and verify when the new value becomes effective. |
| 10.10 | Start a downstream program with only the documented minimum inputs. | Compare the values it actually reads with the arguments and environment supplied by the caller. |
| 10.11 | Inventory scripts invoked by the modified workflow and run each on a representative fixture. | Keep individual statuses and outputs. Identify every script the main integration test skipped. |
| 10.12 | Replay initialization, first use, refresh, shutdown and a second initialization in production order. | Inspect intermediate artifacts at each boundary and check for stale state on restart. |
| 10.13 | Activate a conditional read, then clear only the dependent value. | Observe the required empty-value behavior and compare with the same data when the branch is disabled. |

## 11 · State, concurrency and recovery (`state`)

Runtime checks recorded worker intervals and cleanup state. Use controlled scheduling and fresh reads to establish ordering, durability and ownership.

| ID | What to try | Evidence to keep or action to take |
| --- | --- | --- |
| 11.01 | Exercise competing events in both orders during success, failure and cancellation. | Record a sequence per exit path showing final state and exactly which cleanup actions ran. |
| 11.02 | Change authorization between validation and a concurrent backend update. | Capture event order and verify that protected reads and writes respect the applicable permission decision. |
| 11.03 | Pause two writers immediately before commit and release them together. | Read back through a fresh connection. Check that both updates survive or one receives the documented conflict. |
| 11.04 | Start independent worker processes using different supported write paths. | After both complete, read from a third process and compare persisted state with the expected result. |
| 11.05 | Set an option, initialize the library, then remove the option after settings become immutable. | Verify effective behavior on the next operation and after recreating the instance. |
| 11.06 | Defer evaluation until a local binding goes out of scope and a same-named binding exists. | Check which value is resolved, including a deliberately empty result. |
| 11.07 | Interrupt a write partway through, restart and retry the operation. | Compare saved records, indexes and side effects with one uninterrupted successful write. |
| 11.08 | Resume a paused job after changing an input that must be revalidated. | Confirm the resumed path performs the required validation before committing new work. |
| 11.09 | Verify that two owners reference one object, then detach them separately. | Observe survival after the first removal and final cleanup only after the last owner leaves. |
| 11.10 | Delete an object, reuse its identifier and deliver a delayed event from its previous lifetime. | Show that the replacement keeps its own data and ownership. |

## 12 · Test doubles and fixture fidelity (`fixtures`)

The assertions scan can flag case conversion before SQL capture and some threaded patches. Check actual query results, library behavior and scheduling independently.

| ID | What to try | Evidence to keep or action to take |
| --- | --- | --- |
| 12.01 | Invoke a test double repeatedly with changing projections, types and bound values. | Compare each response with the real interface and look for stale results from the prior call. |
| 12.02 | Overlap two workers using different mock values on both revisions. | Show that each worker sees only its own values. Reproduce serially to isolate shared patch interference. |
| 12.03 | Inject a failure at a boundary shared by two valid implementations. | Prove the fault reached both designs and compare the public error and cleanup behavior. |
| 12.04 | Use the installed library to produce representative success and error responses. | Compare missing attributes, value types and exception classes with the fixture. |
| 12.05 | Capture a representative request at a local service boundary. | Compare required fields, nesting and parameter types with the documented wire format. |
| 12.06 | Run a mock-dependent failure case against another valid call sequence. | Verify that the failure follows the requested operation even if internal calls are reordered. |
| 12.07 | Replace a helper with an equivalent implementation that achieves the same effect. | Confirm the test still observes the result. Justify any exact invocation count from the contract. |
| 12.08 | Execute one parameterized query twice, changing only the bound value. | Check that returned rows follow the binding and that the fixture distinguishes placeholders from literals. |
| 12.09 | Return a result containing mixed-case aliases and unaliased column names. | Compare names and order against a real cursor on the same database engine. |
| 12.10 | Compare alias extraction from lowercased, uppercased and original SQL text. | Preserve spelling from the original string. Match keywords case-insensitively and check a mixed-case alias. |
| 12.11 | When a fixture rejects a response, repeat against the real interface. | Save both response shapes and verify the discrepancy before changing the implementation. |
| 12.12 | Reorder projected columns, rename one and vary the filter parameter. | Compare returned keys, values and column count with the exact projection requested. |
| 12.13 | Make a valid request that follows the same lookup path as a rejected one. | Change only the invalid field and verify the error comes from the intended validation step. |

## 13 · Regression coverage and change proof (`regression`)

Compare original and current XML with the JUnit report. Use replay for equivalent attempts and verify the restored test content separately.

| ID | What to try | Evidence to keep or action to take |
| --- | --- | --- |
| 13.01 | Run each new assertion on earlier implementations still considered valid. | Explain newly rejected examples against a versioned requirement before accepting the stricter test. |
| 13.02 | Repair the first failing test helper and rerun the entire affected case. | Demonstrate that later assertions actually execute and inspect newly exposed failures. |
| 13.03 | Locate an existing regression test that depends on a particular internal layer. | Compare its historical purpose with the current public result and preserve the original reproduction for review. |
| 13.04 | Match moved test files and fixtures to the baseline by content. | Record old and new locations and explain differences that make a direct replay unreliable. |
| 13.05 | Run the unchanged original tests against the proposed implementation in a separate tree. | Keep both reports. Investigate any regression hidden by a simultaneous edit to expectations. |
| 13.06 | Collect original and added tests in separate jobs using explicit selections. | Compare both ID sets with the baseline inventory and explain any unexpected overlap. |

## 14 · Test design and observable outcomes (`assertions`)

The assertions scan reads Python syntax without executing tests. A warning requests review. It cannot prove reachability, fixture behavior or semantic correctness.

| ID | What to try | Evidence to keep or action to take |
| --- | --- | --- |
| 14.01 | Compare each assertion with the result a caller is entitled to observe. | Keep checks of private calls, exact wording or order only where callers depend on that guarantee. |
| 14.02 | Reject an invalid request after capturing the initial state. | Check the public error, underlying cause where exposed and unchanged state after rejection. |
| 14.03 | Trigger the expected exception and a nearby unrelated exception separately. | Require the documented category so setup errors and broad exception handlers cannot satisfy the test. |
| 14.04 | Run a randomized operation repeatedly with recorded seeds. | Check validity, bounds and relationships between outputs. Require identical bytes only for deterministic contracts. |
| 14.05 | Vary equivalent return representations, ordering and incidental diagnostic text independently. | Identify each unnecessary constraint by showing an allowed result it rejects. |
| 14.06 | Implement a second route that fulfills the same public promise through different internals. | Verify that every applicable behavioral assertion accepts both designs. |
| 14.07 | Supply a fixture known to produce a nonempty result, then remove all items. | Assert the expected count before checking individual values so an empty loop cannot pass silently. |
| 14.08 | Disable callback dispatch or skip a conditional branch in a disposable copy. | Require a positive invocation count and check both the first and final promised outputs. |

## 15 · Test quality and coverage gaps (`traceability`)

Quality checks mapped examples and the scenarios section compares declared combinations. Reviewers decide whether the dimensions capture all affected behavior.

| ID | What to try | Evidence to keep or action to take |
| --- | --- | --- |
| 15.01 | Pair every requirement with a valid alternative and an implementation violating just that rule. | Show the mapped test accepts the first and rejects the second for the expected reason. |
| 15.02 | Exercise each supported configuration mode through the integration path. | Record the effective configuration at the consumer alongside the resulting behavior. |
| 15.03 | Ask a second engineer to derive controls from the contract before reading the proposed solution. | Keep their examples and flag assumptions introduced by the implementation. |
| 15.04 | Compare equivalent input pairs across supported types, layouts, operations and versions. | Retain per-combination differences and explain any conversion that changes the expected result. |
| 15.05 | Send equivalent options through direct and nested calls. | Trace the effective setting at the innermost boundary and confirm the same visible effect. |
| 15.06 | Reproduce one detected gap in neighboring handlers or adapters. | Keep a result for each location, including those that already handle the example correctly. |
| 15.07 | Inventory supported input forms and combine unusual values with nondefault options. | Mark unsupported pairs explicitly and identify every supported pair lacking evidence. |
| 15.08 | Snapshot all related fields before a temporary override and after restoration. | Compare the full object so restoration of one field cannot conceal a stale dependent field. |
| 15.09 | List the independent promises checked by a test before correcting one expectation. | Map every unchanged promise to a surviving assertion and its triggering input. |
| 15.10 | Restore the previous behavior at one call site at a time in disposable copies. | Identify a test that fails for each isolated reversal and passes after restoration. |
| 15.11 | Group failures by requirement across implementations even when individual test names differ. | Investigate any universally failing requirement for shared assumptions or incorrect fixtures. |
| 15.12 | Extend a test with a different route, state transition or interaction. | Demonstrate a plausible faulty change detected only by the extra dimension. |
| 15.13 | After narrowing a requirement, list the operations still in scope. | Verify a detecting assertion remains for each operation, including routes using modified fixtures. |

## 16 · Changed-line coverage and mutation testing (`mutation`)

The branches section inspects changed lines against coverage.py data. The mutations section checks supplied runs against a plan. Reviewers still design meaningful defects and investigate survivors.

| ID | What to try | Evidence to keep or action to take |
| --- | --- | --- |
| 16.01 | List changed decisions and deliberately alter their behavior one at a time. | Record changed location, targeted tests, outcome and any mutations omitted because of the execution budget. |
| 16.02 | Inspect each changed condition's outgoing paths, including work performed by child processes. | Reconcile combined coverage with job logs and identify each missing exit even on executed lines. |
| 16.03 | Ask an independent reviewer to find an input distinguishing a survivor from the intended result. | Keep the counterexample or a reasoned equivalence argument with explicit assumptions. |
| 16.04 | Before declaring a mutation unobservable, run an example through the nearest public consumer. | Show intermediate differences and the final output, including persistent effects on a later call. |
| 16.05 | Run surviving changes in a new adapter against the shared suite used by established adapters. | List detections by suite and identify any remaining gap common to every adapter. |
| 16.06 | Create one variant that accepts too much and one that rejects too much. | Use neighboring inputs to show which test catches each direction of error. |
| 16.07 | For a Go change, collect a coverage profile and exercise mutations in affected packages. | Map each location to a package test. Keep Go evidence separate from coverage.py branch data. |
| 16.08 | Run an identical mutation before and after removing an assertion. | If detection disappears, identify a replacement test or document why the original expectation was invalid. |

## 17 · Flakiness and resource limits (`stability`)

Runtime evaluates supplied observations against declared limits. Collect measurements and inspect worker resources externally, including after a timeout.

| ID | What to try | Evidence to keep or action to take |
| --- | --- | --- |
| 17.01 | Bound waits for startup, work and shutdown independently. | Exercise a timeout at each stage and verify child exits, closed handles and released locks. |
| 17.02 | Hold the simulated operation open with a synchronization barrier until cancellation. | Record start, cancellation and completion in order. Reject a run where the operation already finished. |
| 17.03 | Tag each disposable worker and container with its owning run. | Reconcile created identifiers with released resources, including jobs that failed before normal teardown. |
| 17.04 | Give each worker a separate writable directory and run concurrently. | Compare serial and parallel results and verify workers cannot overwrite one another's temporary artifacts. |
| 17.05 | Repeat the baseline and candidate workloads at increasing sizes with matched CPU allocation. | Keep repeated measurements and compare elapsed time and peak memory at each size. |
| 17.06 | Cancel a worker while it is producing output. | Check for surviving descendants and late writes after the parent reports completion. |
| 17.07 | Test immediately before, at and after a time boundary, then well beyond it. | Show the intended transition and expose an implementation using the wrong interval. |
| 17.08 | Interrupt a disposable container job while cleanup is pending. | Run the recovery procedure and verify that only resources owned by the interrupted job are removed. |
| 17.09 | Increase the input size while counting downstream calls. | Correlate calls, runtime and peak memory to distinguish repeated work from retained data. |
| 17.10 | Repeat a baseline failure under the original memory cap and a controlled higher cap. | Capture memory-limit events, exit status and peak usage before diagnosing a product regression. |

## 18 · JUnit reports, shards and retries (`reports`)

JUnit compares individual results across runs. Replay also checks membership and declared attempt inputs. Inspect job logs for undisclosed interventions.

| ID | What to try | Evidence to keep or action to take |
| --- | --- | --- |
| 18.01 | Compare the exact baseline case set with each regression attempt after combining disjoint shards. | List missing, added and duplicate IDs separately from changed outcomes. |
| 18.02 | Retain the first attempt, retries and manually repaired versions as distinct records. | Compare patch, test, selection and environment fingerprints. Explain each change before comparing pass rates. |

## 19 · Dependency and data handling review (`dependencies`)

Validate system package availability in the actual build environment. A saved dependency list alone cannot establish installability.

| ID | What to try | Evidence to keep or action to take |
| --- | --- | --- |
| 19.01 | Resolve pinned operating system packages on the supported distribution and architecture in a clean build. | Keep repository and version diagnostics. Investigate unavailable pins without silently substituting newer packages. |

## 20 · CI integration and failure diagnostics (`ci`)

Compare the actual job with a clean local reproduction. A matching report does not establish that both runners loaded the same plugins.

| ID | What to try | Evidence to keep or action to take |
| --- | --- | --- |
| 20.01 | Print runtime, runner and plugin versions from inside the CI job. | Repeat collection locally with those versions and investigate any differing selection or result. |

## 21 · Test calibration with valid and defective examples (`decision`)

Use checks, quality and release to validate submitted records. Make the release decision only after inspecting original evidence and unresolved risks.

| ID | What to try | Evidence to keep or action to take |
| --- | --- | --- |
| 21.01 | Reconcile the required evidence list against the artifacts for the current revision. | Keep review open for absent, stale or contradictory reports and name the missing owner or job. |
| 21.02 | Reproduce each failure in isolation before grouping it with others. | Record the cause, whether it involves product code, expectations, fixtures or environment, and the next experiment if uncertain. |
| 21.03 | Save the predicted outcome of a proposed check before running it. | Compare predictions with confirmed outcomes over time. Review recurring mistaken decisions and adjust the check. |
| 21.04 | Validate a new rule on one permitted implementation and one near miss. | Require acceptance of the permitted behavior and rejection of the defect at the intended assertion. |

## 22 · False positives and incorrect rejections (`false-positives`)

Quality flags rejection of a labeled valid alternative. Verify that label against the public contract before modifying the test.

| ID | What to try | Evidence to keep or action to take |
| --- | --- | --- |
| 22.01 | Challenge a disputed test with an independent design that meets the same requirements. | Identify the exact legal variation the test rejects and preserve coverage of the underlying promise. |
| 22.02 | Find tests that reject every otherwise independent implementation. | Reproduce with a minimal known-good example and check the shared setup before blaming all implementations. |

## 23 · False negatives and incorrect passes (`false-negatives`)

Quality compares labeled defects with mapped results. Defects outside the supplied examples still require independent investigation.

| ID | What to try | Evidence to keep or action to take |
| --- | --- | --- |
| 23.01 | Apply a new detecting assertion to previously accepted changes in a controlled environment. | Reopen earlier decisions where the new failure demonstrates a requirement violation. |
| 23.02 | Insert a known defect while preserving successful setup and collection. | Verify a mapped assertion fails on the wrong behavior and passes on the corrected version. |
| 23.03 | For a claim covering all descendants, exercise two hops and a child shared by two parents. | Confirm a shallow traversal fails and a complete traversal handles the shared child correctly. |
| 23.04 | Select an apparent success and challenge the underlying assumption with a nearby counterexample. | Verify the case executed, the output matches the promise and a plausible defect would be detected. |

## 24 · AI-assisted code and test review (`ai-review`)

Use quality for recorded decisions and history for retained findings. A digest binds files to a review without establishing reviewer identity or independence.

| ID | What to try | Evidence to keep or action to take |
| --- | --- | --- |
| 24.01 | Compare a new conflicting assessment with the original finding and supporting decision. | Link both to the same example and record who resolved the disagreement and why. |
| 24.02 | Reproduce each open finding using the current revision and a minimal example. | Keep the finding open until the evidence supports a specific resolution and conflicting judgments are addressed. |
| 24.03 | Ask an independent reviewer to inspect the final revision and supplied evidence afresh. | Check the reviewed files, completion record and independent observations before counting the review. |
| 24.04 | Bind a disputed assertion to the exact requirement text and test revision examined. | Retain independent readings and request another review whenever either input changes. |

## 25 · CLI, API and documentation consistency (`interfaces`)

Combine the contract, integration and compatibility checks for one real caller. The report cannot prove that documentation examples remain executable.

Run the minimal caller in **02.13** and the command in **10.04** using the values shown in the documentation. Compare both with the old and new routes in **08.09**. Save the exact command, public call, returned value and exit status. Correct the example or interface whenever they disagree.

## 26 · Release candidate qualification (`qualification`)

Combine baseline, reports, decision and independent review evidence for the same artifact. A successful audit cannot authorize promotion.

Start with the tested build in **03.04** and reconcile attempts using **18.02**. Attach the required evidence from **21.01**, the independent assessment in **27.04** and the freshness decision in **28.09**. If the distribution changes, identify every affected check and repeat it against the new artifact.

## 27 · Independent release candidate validation (`independent-qa`)

Keep independent observations alongside the author's evidence. Verify that the reviewer examined the intended build and the underlying reports.

| ID | What to try | Evidence to keep or action to take |
| --- | --- | --- |
| 27.01 | Have someone other than the author inspect changed tests for both missed defects and invalid rejections. | Keep one plausible faulty implementation and one legal alternative proposed by that reviewer. |
| 27.02 | After expanding the tests, review the implementation again against the newly exercised behavior. | Record any path that still lacks a complete fix and rerun the expanded examples. |
| 27.03 | Give a second reviewer a different example or failure mode to investigate. | Compare their fresh observations with earlier conclusions and document newly discovered omissions. |
| 27.04 | Independently verify fixture fidelity, actual routing and temporary resource isolation. | Repeat one representative operation through a real interface and inspect worker-specific state. |
| 27.05 | Recompute a disputed aggregate from original case reports and job logs. | Reconcile retries, skipped cases, collection errors and duplicates with the displayed totals. |
| 27.06 | Trace each disputed summary claim to the underlying report and repeat its smallest example independently. | Keep the original evidence and new observation together until the discrepancy is explained. |

## 28 · Evidence freshness and continuous improvement (`follow-up`)

History compares recorded findings and resolution evidence. The team identifies new findings, determines which results expired and reruns affected checks.

| ID | What to try | Evidence to keep or action to take |
| --- | --- | --- |
| 28.01 | Search for every use of a changed requirement across code, tests and examples. | Identify each dependent expectation and record whether it still applies under the revised wording. |
| 28.02 | Compare the visible review summary with the complete machine-readable findings list. | Account for omitted, filtered and duplicate entries by identifier before accepting the summary. |
| 28.03 | Replay the original failure after correction and inspect the revised code again. | Keep the new result and updated review, including any newly affected neighboring paths. |
| 28.04 | Convert an unresolved failure into a repeatable regression example or an assigned investigation. | Record the trigger, owner and evidence needed to close it before the next review. |
| 28.05 | Compare outstanding advisories across successive revisions. | Retain a disposition for every previous finding, including renamed, merged and reopened items. |
| 28.06 | Check new assertions against earlier accepted and rejected expectations. | Explain any reversal using the changed requirement or newly observed behavior. |
| 28.07 | Compare implementation advisories with the scope of the current tests. | Investigate whether an advisory indicates an untested route or an unnecessary constraint on valid designs. |
| 28.08 | Preserve the first failure and collect its environment and input before retrying. | State what the retry will isolate and compare both outcomes without discarding the original. |
| 28.09 | List the inputs on which each reused result depends. | Retain matching fingerprints and a reason the change cannot affect that result, or rerun it. |
| 28.10 | Run each new example against earlier valid versions and previously detected defects. | Show that legal behavior remains accepted and the previously caught errors still fail. |
