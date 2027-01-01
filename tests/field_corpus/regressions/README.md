# Replaying upstream regressions

These controls test whether SDETKit can recognize a repair and detect its reversal.
The weekly projects run through [field_corpus.py](../../../scripts/field_corpus.py).
A control here exercises only the named tests. It never authorizes publication.

## Run the offline checks

From the repository root, use the bootstrapped environment or an isolated installation
of the candidate wheel.

```sh
python -I scripts/check_field_regressions.py
```

The command reads the `[[regression_pair]]` tables in [corpus.toml](../corpus.toml).
It checks both reports against the reviewed test inventories, then uses SDETKit's
JUnit comparator in both directions. A healthy replay requires exactly the expected
fixed IDs going forward and the same regression IDs in reverse. Stable controls must
stay green. Missing projects, incomplete runs, skipped tests, execution errors and
unrelated failures invalidate the comparison.

| Exit | Result | Interpretation |
| --- | --- | --- |
| 0 | VERIFIED | All selected archived comparisons matched their expected outcomes. |
| 1 | FAILED | The comparator contradicted the checked evidence. Inspect the reported direction. |
| 2 | INCOMPLETE | Check the named inputs, pinned sources or tool setup. Restore the reviewed files before retrying. |

The JSON scope is `archived_reports`. No upstream tests or GitHub requests run here.
Use the upstream job links in each capture to review historical observations. Job logs
can expire. An archive digest establishes file identity. It cannot establish the origin
of a run or the reason a test failed.

## Check the source history

Supply a directory containing a trusted Git checkout for each control, named
`click`, `execa`, `go-yaml`, `thiserror`, `commons-lang` and `fmt`. Each checkout must contain both
pinned commits. Fetching the child with depth two is sufficient for these pairs.
Git must support `--no-lazy-fetch`. The source checks ran with Git 2.47.3 and 2.56.1.

```sh
python -I scripts/check_field_regressions.py --checkouts "$CHECKOUTS"
```

This also checks both tree IDs and verifies the child has the exact single parent
recorded in the catalog. The current branch in each checkout is immaterial.
`checkouts_verified` refers only to those Git objects. It does not attest the
working directory, the remote, the CI environment or the installed dependencies.

## What the controls establish

| Capture | Selected behavior | Independent review |
| --- | --- | --- |
| [Click](click/capture.toml) | The uppercase option and command suggestions failed while both lowercase controls passed. | The repair changed production code. The selected test file was unchanged. |
| [Execa](execa/capture.toml) | Two tests sharing a readable stream failed with ECONNRESET for input descriptors 0 and 3. | A test fixture now drains both inputs. The child changed test files only. |
| [Go YAML](go-yaml/capture.toml) | The inline custom unmarshaler received a malformed mapping on 33 of 100 parent attempts. All 100 child attempts passed. | The production repair changed the decoder. The group and subtest IDs describe the same invocations. The selected upstream job ran on 386. The recorded local comparison ran on amd64. Other jobs in the child matrix had unrelated failures. |
| [thiserror](thiserror/capture.toml) | One Cargo harness failed when 9 of 38 diagnostic fixtures differed. All 38 matched after the update. | The repair updated expected diagnostics only. The local nightly was newer than the upstream nightly. An ignored test on stable Rust does not reproduce this control. |
| [Apache Commons Lang](commons-lang/capture.toml) | Two parameterized cases incorrectly accepted an incompatible map value type. The static nested class control passed in both runs. | Only TypeUtils.java changed. The JDK 8 CI jobs reported two then zero failures among 565 TypeUtilsTest cases, with one skip each. The separate JDK 21 runs selected three cases with no skips. |
| [fmt](fmt/capture.toml) | Four precision and long double cases threw an exception. The ordinary float and double controls passed. | The direct child changed only `include/fmt/format.h`. The GoogleTest cases and build settings stayed the same. |

The Java archive keeps the original Surefire class names, method names, parameter
indices and assertion messages. It omits system properties, paths, times and stack
traces. The failing cases both expected false and observed true at
`TypeUtilsTest.java:2514`. Check the unchanged test source before interpreting the
indices. The XML does not contain the parameter values.

Click, Go and Commons Lang CI ran on temporary merge commits with the same source trees as the
pinned revisions. The XML files are from separate Linux runs. For Click and Execa,
machine-specific paths, times, hostnames and the Node stack dump were removed.
The archived and original reports have the same test identities and outcomes.
Go and Rust reports add one final newline to the original adapter output. The XML
alone cannot explain the native failure. Inspect the original runner diagnostics before accepting a new
pair or changing a classification.

## Reproduce or extend a pair

Run each selected operation in a disposable checkout at each revision using the
runtime recorded in the capture. Provision project tools separately. These examples
identify the test selections used in the recorded runs. For Click, confirm that
`click.__file__` resolves inside the checkout. Using a different installed version
can make the failing revision appear to pass.

```sh
PYTHONPATH="$PWD/src" python -s -B -c 'import click, pathlib; assert pathlib.Path(click.__file__).resolve().is_relative_to(pathlib.Path("src").resolve())'
PYTHONPATH="$PWD/src" PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python -s -B -m pytest -p no:cacheprovider -q --tb=short tests/test_normalization.py::test_suggestion_with_normalize_func --junitxml=click.xml
node --test --test-reporter=junit --test-name-pattern='can share a ReadableStream' test/stdio/web-stream.js > execa.xml
go test -json -p 1 -count=100 -run '^TestDecoder_CustomUnmarshaler$/^inline_struct_receives_source_document$' .
RUSTFLAGS='-Dwarnings -Zrandomize-layout --cfg=thiserror_nightly_testing' cargo test --offline --locked -p thiserror --test compiletest -- ui --exact
mvn -o --batch-mode --no-transfer-progress '-Dtest=TypeUtilsTest#testTypesSatisfyVariablesBoundWithExternalTypeVariable+testTypesSatisfyVariablesBoundWithStaticNestedClass' test
```

Run Maven in fresh working directories with the required plugins and dependencies
already cached. Collect `target/surefire-reports/TEST-org.apache.commons.lang3.reflect.TypeUtilsTest.xml`
after each run. The parent must exit 1 on the two expected assertions and the child
must exit 0. A missing artifact or a compiler error invalidates the capture.

Use the Go and Rust adapters to retain their JUnit reports. Preserve Rust's separate
output streams so nested fixtures cannot be counted as separate harness tests. The
Rust run also needs a prepared lock, nightly tools, rust-src and cached crates.
Go failure counts may vary. Require the same named decoder failure and all 100 attempts.

1. Record the upstream job URLs and verify the failing test and direct repair in the logs.
2. Review the actual code change. Separate production fixes from test fixture repairs.
3. Capture the runner exits and native failure details before sanitizing any XML.
   Reject setup failures, crashes, timeouts and unrelated errors.
4. Keep the original evidence separately. Record the original and archived SHA-256
   values in `capture.toml`, then pin that file's digest in the catalog.
5. Check the selection, both comparison directions, source history and weekly job list.
   Re-review the evidence whenever a source, test, runner or expected result changes.

## Reproduce the C++ precision cases

The [parent CI job](https://github.com/fmtlib/fmt/actions/runs/49838992994/job/153567119976)
used Clang 11 with C++17 and the upstream fuzzing configuration. Two of 27 CTest
targets failed. The [child job](https://github.com/fmtlib/fmt/actions/runs/49843851515/job/153584376465)
passed all 27. In the parent, formatting a wide value allocated more scratch space
than the configured limit permitted. The fix separates the temporary digits from the output buffer.

Use a clean checkout of each revision in [the capture](fmt/capture.toml), a distinct
empty build directory for each and GCC 14.2 on Linux. Run the following from that checkout.

```bash
cmake -S . -B build -DCMAKE_BUILD_TYPE=Debug -DCMAKE_CXX_STANDARD=17 \
  -DCMAKE_CXX_VISIBILITY_PRESET=hidden -DCMAKE_VISIBILITY_INLINES_HIDDEN=ON \
  -DFMT_DOC=OFF -DFMT_PEDANTIC=ON -DFMT_WERROR=ON -DFMT_FUZZ=ON -DFMT_FUZZ_LINKMAIN=ON
cmake --build build --target format-test printf-test
ctest --test-dir build --output-on-failure -R '^(printf-test|format-test)$' --no-tests=error
```

Both targets fail on the parent (CTest exit 8) and pass on the child (exit 0).
Run the selected cases separately, including after the expected CTest failure.

```bash
build/bin/format-test --gtest_output=xml:result.xml \
  --gtest_filter=format_test.precision:format_test.high_precision_long_double:format_test.runtime_precision:format_test.format_long_double:format_test.format_double:format_test.format_float
```

The archived evidence covers six GoogleTest cases from `format-test` only. The parent
exits 1 with four `fuzzing limit reached` exceptions. The child exits 0 with six passes.
The XML keeps names, totals and exception messages. Collection times and timestamps
are omitted. The raw digest identifies that specific run, so a new capture can differ.
