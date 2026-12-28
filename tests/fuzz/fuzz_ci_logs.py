"""Fuzz the CI log parsers with Atheris: whatever text a failing job prints.

A pull request's author controls what its CI jobs print, and sdetkit reads those logs to
extract a failure vector and to triage the failure. Whatever a log holds, both return a
result that serialises to JSON, and neither raises.

    python tests/fuzz/fuzz_ci_logs.py -max_total_time=60 -timeout=10 tests/fuzz/corpus/ci_logs

`check` is the contract; tests/test_fuzz_contracts.py runs it on the corpus and on every
input the fuzzer has found.
"""

from __future__ import annotations

import dataclasses
import json
import sys

from sdetkit.ci_failure_triage import build_triage_report
from sdetkit.failure_vector import extract_failure_vector


def check(text: str) -> None:
    json.dumps(extract_failure_vector(text).to_dict())
    json.dumps(dataclasses.asdict(build_triage_report(text)))


def main() -> None:
    import atheris

    atheris.instrument_all()

    def test_one_input(data: bytes) -> None:
        check(atheris.FuzzedDataProvider(data).ConsumeUnicodeNoSurrogates(len(data)))

    atheris.Setup(sys.argv, test_one_input)
    atheris.Fuzz()


if __name__ == "__main__":
    main()
