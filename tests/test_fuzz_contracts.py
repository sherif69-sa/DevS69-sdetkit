"""The fuzz harnesses' contracts hold on their corpus, without Atheris.

.github/workflows/fuzz.yml runs tests/fuzz/fuzz_<target>.py with Atheris; each harness's `check`
is its contract. Every input in tests/fuzz/corpus/<target>/ (the seeds, and each input the fuzzer
found, kept with its fix) runs through it here on every test run.
"""

from __future__ import annotations

import importlib.util
import re
import time
from pathlib import Path
from types import ModuleType

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
FUZZ = Path(__file__).resolve().parent / "fuzz"


def _harness(target: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(f"fuzz_{target}", FUZZ / f"fuzz_{target}.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _targets() -> list[str]:
    return sorted(p.stem.removeprefix("fuzz_") for p in FUZZ.glob("fuzz_*.py"))


def _corpus() -> list[tuple[str, Path]]:
    return [
        (target, path)
        for target in _targets()
        for path in sorted((FUZZ / "corpus" / target).iterdir())
        if path.is_file()
    ]


@pytest.mark.parametrize(("target", "path"), _corpus(), ids=[f"{t}/{p.name}" for t, p in _corpus()])
def test_the_contract_holds_on_the_corpus(target: str, path: Path) -> None:
    _harness(target).check(path.read_text(encoding="utf-8"))


def test_every_target_has_a_corpus_and_runs_in_the_workflow() -> None:
    workflow = yaml.safe_load((ROOT / ".github/workflows/fuzz.yml").read_text(encoding="utf-8"))
    matrix = workflow["jobs"]["fuzz"]["strategy"]["matrix"]["target"]

    assert _targets() == ["ci_logs", "lockfiles"]
    assert sorted(matrix) == _targets()
    for target in _targets():
        assert any((FUZZ / "corpus" / target).iterdir()), target
        # OpenSSF Scorecard's Fuzzing check finds Python fuzzing by this import.
        assert "import atheris" in (FUZZ / f"fuzz_{target}.py").read_text(encoding="utf-8")


def test_the_lockfile_parsers_survive_hostile_json() -> None:
    """A deeply nested Pipfile.lock raised RecursionError; `"packages": []` and a non-string
    name in package-lock.json raised AttributeError and TypeError."""
    from sdetkit import lockfiles

    check = _harness("lockfiles").check
    for text in (
        "[" * 100_000,
        '{"packages": []}',
        '{"packages": {"node_modules/a": {"name": 3}}}',
    ):
        check(text)
    assert lockfiles._from_pipfile_lock("Pipfile.lock", "{" * 100_000) == []


def test_a_long_dot_leader_parses_in_linear_time() -> None:
    """`^(.+?)\\.+Failed$` backtracked quadratically: 40,000 dots took two seconds and
    100,000 about twelve. Any CI log can hold such a line; now it takes milliseconds."""
    from sdetkit.ci_failure_triage import HOOK_FAILURE_RE
    from sdetkit.failure_vector import PRECOMMIT_HOOK_RE

    line = "tests/" + "." * 100_000 + ".py::t FAILED"
    started = time.perf_counter()
    assert PRECOMMIT_HOOK_RE.match(line) is None
    assert HOOK_FAILURE_RE.search(line + "\n" + line) is None
    _harness("ci_logs").check(line)
    assert time.perf_counter() - started < 2

    # The same hook name as before for the lines pre-commit prints.
    for regex in (PRECOMMIT_HOOK_RE, HOOK_FAILURE_RE):
        assert regex.match("ruff.....Failed").group(1) == "ruff"
        assert regex.match("check yaml........Failed").group(1) == "check yaml"
        assert regex.match("...Failed").group(1) == "."
        assert regex.match("ruff.....Passed") is None
        assert regex.match("Failed") is None
    assert (
        re.compile(HOOK_FAILURE_RE.pattern, re.MULTILINE).search("a\nb...Failed\n").group(1) == "b"
    )
