"""Fuzz the lockfile parsers with Atheris: whatever text a repository's lockfile holds.

`sdetkit provenance` and the doctor read the audited repository's requirement files,
uv.lock or poetry.lock, Pipfile.lock and package-lock.json. Anyone can write those, so the
parsers must return what they can read and never raise.

    python tests/fuzz/fuzz_lockfiles.py -max_total_time=60 -timeout=10 tests/fuzz/corpus/lockfiles

`check` is the contract; tests/test_fuzz_contracts.py runs it on the corpus and on every
input the fuzzer has found.
"""

from __future__ import annotations

import sys

from sdetkit import lockfiles


def check(text: str) -> None:
    for parse in (
        lockfiles._from_requirements,
        lockfiles._from_package_tables,
        lockfiles._from_pipfile_lock,
    ):
        for pin in parse("fuzz.lock", text):
            assert isinstance(pin.version, str), pin
            assert pin.name == lockfiles.normalize_name(pin.name), pin

    for package in lockfiles._from_package_lock_text(text):
        assert isinstance(package["name"], str), package
        assert isinstance(package["version"], str), package


def main() -> None:
    import atheris

    atheris.instrument_all()

    def test_one_input(data: bytes) -> None:
        check(atheris.FuzzedDataProvider(data).ConsumeUnicodeNoSurrogates(len(data)))

    atheris.Setup(sys.argv, test_one_input)
    atheris.Fuzz()


if __name__ == "__main__":
    main()
