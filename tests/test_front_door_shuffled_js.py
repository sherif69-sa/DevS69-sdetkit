"""The flakiness lane for JavaScript: Vitest's, Jest's and node --test's own shuffle.

A fake runner stands in for vitest and jest, so the arguments, the classification and the
reproduce commands are tested without them; one case runs a real order-dependent `node --test`
suite where this machine's Node can shuffle it (26.1 and later).
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

from sdetkit import lanes as lane
from sdetkit.front_door import flakiness, shuffled


def _fake(outcomes_by_seed: dict[int | None, dict[str, str]]):
    calls: list[list[str]] = []

    def run_tests(**kwargs: Any) -> dict[str, Any]:
        args = list(kwargs["test_args"])
        calls.append(args)
        seed = next((int(a.split("=")[-1]) for a in args if "seed=" in a), None)
        return {"outcomes": outcomes_by_seed.get(seed, outcomes_by_seed[None]), "timed_out": False}

    return run_tests, calls


@pytest.mark.parametrize(
    ("runner", "args"),
    [
        ("vitest", ["--sequence.shuffle", "--sequence.seed=5"]),
        ("jest", ["--randomize", "--seed=5"]),
        ("node", ["--test-random-seed=5"]),
    ],
)
def test_each_runner_shuffles_with_its_own_flags(
    tmp_path: Path, runner: str, args: list[str]
) -> None:
    run_tests, calls = _fake({None: {"a.test.js::a": "passed"}})

    shuffled.run_shuffled(runner, tmp_path, tmp_path / "ev", run_tests=run_tests, seeds=(5,))

    assert calls == [[], args]


def test_an_order_dependent_vitest_test_is_flaky_with_the_command_that_repeats_it(
    tmp_path: Path,
) -> None:
    passing = {"src/a.test.ts::sets up": "passed", "src/a.test.ts::uses it": "passed"}
    reordered = {"src/a.test.ts::sets up": "passed", "src/a.test.ts::uses it": "failed"}
    run_tests, _ = _fake({None: passing, 9: reordered})

    result = shuffled.run_shuffled(
        "vitest", tmp_path, tmp_path / "ev", run_tests=run_tests, seeds=(5, 9)
    )
    flaky, always = shuffled.classify(result)

    assert list(flaky) == ["src/a.test.ts::uses it"] and always == []
    assert shuffled.reproduce("vitest", 9, "src/a.test.ts::uses it") == (
        "npx vitest run --sequence.shuffle --sequence.seed=9"
    )
    assert shuffled.reproduce("jest", 9, "x") == "npx jest --randomize --seed=9"
    assert shuffled.reproduce("node", None, "x") == "node --test"


@pytest.mark.parametrize(
    ("version", "can"),
    [("v26.1.0", True), ("v27.0.0", True), ("v26.0.3", False), ("v22.11.0", False)],
)
def test_node_shuffles_from_26_1(monkeypatch: pytest.MonkeyPatch, version: str, can: bool) -> None:
    monkeypatch.setattr(shuffled.shutil, "which", lambda name: "/usr/bin/node")
    monkeypatch.setattr(shuffled.subprocess, "run",
                        lambda *a, **k: subprocess.CompletedProcess(a, 0, stdout=version + "\n"))  # fmt: skip

    why = shuffled.node_cannot_shuffle()

    assert (why == "") is can
    if not can:
        assert f"Node 26.1 (--test-random-seed); this machine has {version}" in why


def _web(tmp_path: Path, test_script: str) -> Path:
    root = tmp_path / "web"
    root.mkdir()
    (root / "package.json").write_text(json.dumps({"name": "web", "scripts": {"test": test_script}}),
                                       encoding="utf-8")  # fmt: skip
    (root / "a.test.js").write_text("test('x', () => {});\n", encoding="utf-8")
    return root


def _record(root: Path) -> dict[str, Any]:
    [record] = lane.run_lanes(root).records
    return record


@pytest.fixture
def only_flakiness(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SDETKIT_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setattr(lane, "LANES", {flakiness.LANE_ID: flakiness.LANE})


@pytest.mark.usefixtures("only_flakiness")
def test_an_installed_vitest_suite_is_shuffled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _web(tmp_path, "vitest run")
    (root / "node_modules" / ".bin").mkdir(parents=True)
    (root / "node_modules" / ".bin" / "vitest").write_text("", encoding="utf-8")
    passing = {"a.test.js::sets up": "passed", "a.test.js::uses it": "passed"}
    reordered = {"a.test.js::sets up": "passed", "a.test.js::uses it": "failed"}
    run_tests, calls = _fake({None: passing, shuffled.SEEDS[1]: reordered})
    real = shuffled.run_shuffled
    monkeypatch.setattr(shuffled, "run_shuffled",
                        lambda runner, r, ev: real(runner, r, ev, run_tests=run_tests))  # fmt: skip

    record = _record(root)

    assert record["status"] == "review"
    [finding] = record["findings"]
    assert finding["rule_id"] == "flakiness.flaky_test"
    assert finding["location"] == {
        "command": f"npx vitest run --sequence.shuffle --sequence.seed={shuffled.SEEDS[1]}"
    }
    assert calls[1] == ["--sequence.shuffle", f"--sequence.seed={shuffled.SEEDS[0]}"]


@pytest.mark.usefixtures("only_flakiness")
def test_a_clean_vitest_suite_passes_with_one_tool_run_per_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Before, the shuffled runs were no tool runs, and the contract turned the pass into not_run.
    root = _web(tmp_path, "vitest run")
    (root / "node_modules" / ".bin").mkdir(parents=True)
    (root / "node_modules" / ".bin" / "vitest").write_text("", encoding="utf-8")
    run_tests, calls = _fake({None: {"a.test.js::x": "passed"}})
    real = shuffled.run_shuffled
    monkeypatch.setattr(shuffled, "run_shuffled",
                        lambda runner, r, ev: real(runner, r, ev, run_tests=run_tests))  # fmt: skip

    record = _record(root)

    assert (record["status"], record["findings"]) == ("passed", [])
    assert len(record["tool_runs"]) == len(calls) == 1 + len(shuffled.SEEDS)
    assert record["tool_runs"][1]["command"] == [
        "npx", "vitest", "run", "--sequence.shuffle", f"--sequence.seed={shuffled.SEEDS[0]}"
    ]  # fmt: skip
    assert lane.validate_lane(record, project_root=root) == []


@pytest.mark.usefixtures("only_flakiness")
def test_a_node_test_run_that_exits_non_zero_with_no_failing_test_reads_review(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # An error outside every test, in one order only: node --test exits 1, no test failed.
    monkeypatch.setattr(shuffled, "node_cannot_shuffle", lambda: "")
    root = _web(tmp_path, "node --test")
    bad = shuffled.SEEDS[4]

    def run_tests(**kwargs: Any) -> dict[str, Any]:
        seed = next((int(a.split("=")[-1]) for a in kwargs["test_args"] if "seed=" in a), None)
        return {"outcomes": {"a.test.js::x": "passed"}, "timed_out": False,
                "exit_code": 1 if seed == bad else 0}  # fmt: skip

    real = shuffled.run_shuffled
    monkeypatch.setattr(shuffled, "run_shuffled",
                        lambda runner, r, ev: real(runner, r, ev, run_tests=run_tests))  # fmt: skip

    record = _record(root)

    assert record["status"] == "review"
    [finding] = record["findings"]
    assert finding["rule_id"] == "flakiness.does_not_finish"
    assert finding["location"] == {"command": f"node --test --test-random-seed={bad}"}
    assert f"run 6 (shuffled, seed {bad}): exit code 1 and no failing test" in finding["evidence"]


@pytest.mark.usefixtures("only_flakiness")
def test_a_jest_that_cannot_shuffle_is_not_tested_never_a_finding(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Jest before 29.2 has no --randomize: every other order stops at the option, before any
    # test, so no order was compared. Nothing is known about the tests: not tested.
    root = _web(tmp_path, "jest")
    (root / "node_modules" / ".bin").mkdir(parents=True)
    (root / "node_modules" / ".bin" / "jest").write_text("", encoding="utf-8")
    refused = 'Unrecognized CLI Parameter:\n\n  Unrecognized option "randomize".'

    def run_tests(**kwargs: Any) -> dict[str, Any]:
        if not kwargs["test_args"]:
            return {"outcomes": {"a.test.js::x": "passed"}, "timed_out": False, "exit_code": 0}
        return {"outcomes": {}, "timed_out": False, "exit_code": 1, "output_tail": refused}

    real = shuffled.run_shuffled
    monkeypatch.setattr(shuffled, "run_shuffled",
                        lambda runner, r, ev: real(runner, r, ev, run_tests=run_tests))  # fmt: skip

    record = _record(root)

    assert (record["status"], record["findings"]) == ("not_run", [])
    assert record["setup_command"] == f"npx jest --randomize --seed={shuffled.SEEDS[0]}"
    assert record["not_run_reason"].endswith(f"see the output: {refused}")
    assert len(record["tool_runs"]) == 1 + len(shuffled.SEEDS)


@pytest.mark.usefixtures("only_flakiness")
def test_a_jest_suite_that_is_not_installed_is_not_tested(tmp_path: Path) -> None:
    record = _record(_web(tmp_path, "jest"))

    assert record["status"] == "not_run"
    assert (
        "jest is not installed: install the project's packages (npm ci) first"
        in record["not_run_reason"]
    )


@pytest.mark.usefixtures("only_flakiness")
def test_a_node_test_suite_on_an_old_node_is_not_tested(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        shuffled, "node_cannot_shuffle", lambda: "node --test shuffles from Node 26.1"
    )

    record = _record(_web(tmp_path, "node --test"))

    assert record["status"] == "not_run"
    assert "node --test shuffles from Node 26.1" in record["not_run_reason"]


@pytest.mark.skipif(not shutil.which("node") or bool(shuffled.node_cannot_shuffle()),
                    reason="needs Node 26.1 or later (node --test-random-seed)")  # fmt: skip
@pytest.mark.usefixtures("only_flakiness")
def test_a_real_order_dependent_node_test_is_flaky(tmp_path: Path) -> None:
    root = tmp_path / "web"
    (root / "test").mkdir(parents=True)
    (root / "package.json").write_text(json.dumps({"name": "web", "scripts": {"test": "node --test"}}),
                                       encoding="utf-8")  # fmt: skip
    (root / "test" / "state.test.js").write_text(
        "const test = require('node:test');\nconst assert = require('node:assert');\n"
        "let ready = false;\n"
        "test('sets up', () => { ready = true; });\n"
        + "".join(f"test('uses it {i}', () => {{ assert.ok(ready); }});\n" for i in range(6)),
        encoding="utf-8",
    )

    record = _record(root)

    assert record["status"] == "review", record.get("not_run_reason")
    assert {f["rule_id"] for f in record["findings"]} == {"flakiness.flaky_test"}
