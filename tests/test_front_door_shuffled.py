"""The flakiness lane for Go and Maven: their own shuffle, as collected first, then fixed seeds.

A fake runner stands in for `go test` and `mvn test`, so the classification and the reproduce
commands are tested without either; the planted-defect matrices run the real ones in CI, and one
case here runs a real Go module where `go` is installed.
"""

from __future__ import annotations

import json
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from sdetkit import go_tests
from sdetkit import lanes as lane
from sdetkit.front_door import flakiness, shuffled
from tests.planted_matrix import build
from tests.planted_matrix_langs import GO


def _fake(
    outcomes_by_seed: dict[int | None, dict[str, str]], *, timed_out: set[int | None] = frozenset()
):
    calls: list[list[str]] = []

    def run_tests(**kwargs: Any) -> dict[str, Any]:
        args = kwargs["test_args"]
        calls.append(list(args))
        seed = next((int(a.split("=")[-1]) for a in args if "shuffle=" in a or "seed=" in a), None)
        return {"outcomes": {} if seed in timed_out else outcomes_by_seed.get(seed, outcomes_by_seed[None]),
                "timed_out": seed in timed_out}  # fmt: skip

    return run_tests, calls


def test_go_runs_as_collected_then_with_each_seed(tmp_path: Path) -> None:
    run_tests, calls = _fake({None: {".::TestA": "passed"}})

    shuffled.run_shuffled("go", tmp_path, tmp_path / "ev", run_tests=run_tests, seeds=(5, 9))

    assert calls == [
        ["-count=1", "./..."],
        ["-count=1", "-shuffle=5", "./..."],
        ["-count=1", "-shuffle=9", "./..."],
    ]


def test_maven_runs_surefire_random_with_each_seed(tmp_path: Path) -> None:
    run_tests, calls = _fake({None: {"p.ATest::a": "passed"}})

    shuffled.run_shuffled("maven", tmp_path, tmp_path / "ev", run_tests=run_tests, seeds=(5,))

    assert calls == [[], ["-Dsurefire.runOrder=random", "-Dsurefire.runOrder.random.seed=5"]]


_JDK_PROBLEM = "Maven cannot compile release 21. Select a compatible JDK."


@pytest.mark.parametrize("blocked_run", [1, 3])
@pytest.mark.parametrize("partial", [False, True])
def test_maven_toolchain_gap_is_not_a_pass_or_an_order_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, blocked_run: int, partial: bool
) -> None:
    ctx = lane.LaneContext(tmp_path / "project", tmp_path / "evidence")
    ctx.root.mkdir()
    calls = 0

    def maven(runner: str, **kwargs: Any) -> dict[str, Any]:
        nonlocal calls
        calls += 1
        assert runner == "maven"
        passing = {"p.ATest::a": "passed"}
        if calls == blocked_run:
            return {
                "environment_problem": _JDK_PROBLEM,
                "outcomes": passing if partial else {},
                "exit_code": 0 if partial else 1,
            }
        return {"outcomes": passing, "exit_code": 0}

    monkeypatch.setattr("sdetkit.java_tests.run_java_tests", maven)
    record = flakiness._shuffled_lane("maven", ctx)

    assert (record["status"], record["findings"]) == ("not_run", [])
    assert _JDK_PROBLEM in record["not_run_reason"]
    seed = None if blocked_run == 1 else shuffled.SEEDS[blocked_run - 2]
    assert record["setup_command"] == shuffled.reproduce("maven", seed, "")
    assert len(record["tool_runs"]) == calls == (1 if blocked_run == 1 else 1 + len(shuffled.SEEDS))
    assert record["tool_runs"][blocked_run - 1]["rc"] == (0 if partial else 1)
    assert lane.validate_lane(record, project_root=ctx.root) == []


@pytest.mark.parametrize("intermittent", [False, True])
def test_maven_partial_module_results_cannot_clear_or_confirm_a_failure(
    tmp_path: Path, intermittent: bool
) -> None:
    ctx = lane.LaneContext(tmp_path / "project", tmp_path / "evidence")
    ctx.root.mkdir()

    def run_tests(**kwargs: Any) -> dict[str, Any]:
        args = kwargs["test_args"]
        if args == shuffled.shuffle_args("maven", shuffled.SEEDS[0]):
            return {"environment_problem": _JDK_PROBLEM, "outcomes": {"p.ATest::a": "passed"}}
        state = "passed" if intermittent and args else "failed"
        return {"outcomes": {"p.ATest::a": "passed", "p.BTest::b": state}}

    record = flakiness._shuffled_lane("maven", ctx, run_tests)
    assert record["status"] == ("review" if intermittent else "failed")
    [finding] = record["findings"]
    assert finding["rule_id"] == (
        "flakiness.flaky_test" if intermittent else "flakiness.always_fails"
    )
    assert f"{len(shuffled.SEEDS)} runs" in finding["message"]
    assert _JDK_PROBLEM in record["not_run_reason"]
    assert lane.validate_lane(record, project_root=ctx.root) == []


def test_a_test_that_fails_only_in_some_orders_is_flaky(tmp_path: Path) -> None:
    passing = {".::TestSetup": "passed", ".::TestUsesSetup": "passed"}
    reordered = {".::TestSetup": "passed", ".::TestUsesSetup": "failed"}
    run_tests, _ = _fake({None: passing, 5: passing, 9: reordered})

    result = shuffled.run_shuffled(
        "go", tmp_path, tmp_path / "ev", run_tests=run_tests, seeds=(5, 9)
    )
    flaky, always = shuffled.classify(result)

    assert list(flaky) == [".::TestUsesSetup"] and always == []
    [failed] = flaky[".::TestUsesSetup"]
    assert shuffled.order(failed) == "shuffled, seed 9"
    assert shuffled.reproduce("go", failed["seed"], ".::TestUsesSetup") == (
        "go test -count=1 -shuffle=9 -run '^TestUsesSetup$' ./..."
    )


def test_a_test_that_fails_in_every_run_is_a_failing_test(tmp_path: Path) -> None:
    broken = {"svc::TestX": "failed"}
    run_tests, _ = _fake({None: broken})

    flaky, always = shuffled.classify(
        shuffled.run_shuffled("go", tmp_path, tmp_path / "ev", run_tests=run_tests, seeds=(5,))
    )

    assert (flaky, always) == ({}, ["svc::TestX"])
    assert shuffled.reproduce("go", None, "svc::TestX") == "go test -count=1 -run '^TestX$' ./svc"


def test_a_run_that_timed_out_has_no_test_outcome_and_did_not_finish(tmp_path: Path) -> None:
    run_tests, _ = _fake({None: {".::TestA": "passed"}}, timed_out={9})

    result = shuffled.run_shuffled(
        "go", tmp_path, tmp_path / "ev", run_tests=run_tests, seeds=(5, 9)
    )

    assert [r["seed"] for r in result.finished] == [None, 5]
    assert shuffled.classify(result) == ({}, [])
    # It is no test's outcome, and no pass either: the suite did not finish in that order.
    assert [(run["seed"], why) for run, why in shuffled.unfinished(result)] == [
        (9, f"stopped at the {shuffled.RUN_TIMEOUT}-s limit")
    ]


def test_a_run_1_that_does_not_finish_ends_the_runs(tmp_path: Path) -> None:
    run_tests, calls = _fake({None: {".::TestA": "passed"}}, timed_out={None})

    result = shuffled.run_shuffled(
        "go", tmp_path, tmp_path / "ev", run_tests=run_tests, seeds=(5, 9)
    )

    # Nothing to compare another order with, so no other order runs.
    assert calls == [["-count=1", "./..."]]
    assert [run["run"] for run in result.runs] == [1]


def test_a_test_missing_from_some_runs_that_fails_in_others_is_flaky(tmp_path: Path) -> None:
    # A package failure (`::.`) appears only in the runs it happened in: absent is not passed.
    clean = {".::TestA": "passed"}
    leaked = {".::TestA": "passed", "::.": "failed"}
    run_tests, _ = _fake({None: clean, 5: clean, 9: leaked})

    flaky, always = shuffled.classify(
        shuffled.run_shuffled("go", tmp_path, tmp_path / "ev", run_tests=run_tests, seeds=(5, 9))
    )

    assert (list(flaky), always) == (["::."], [])
    # The package again, in that order: a package failure has no test to narrow it to.
    assert shuffled.reproduce("go", 9, "::.") == "go test -count=1 -shuffle=9 ./..."
    assert shuffled.reproduce("go", 9, "::svc") == "go test -count=1 -shuffle=9 ./svc"


# What `go test -json` (Go 1.25) printed for a package whose TestMain exits 1 after every test
# passed (a leak check), and for a test that go test's own -timeout stopped: neither has a
# failing test event, only the package's.
_PASS_ADD = [
    {"Action": "run", "Package": "example.com/planted", "Test": "TestAdd"},
    {"Action": "output", "Package": "example.com/planted", "Test": "TestAdd",
     "Output": "--- PASS: TestAdd (0.00s)\n"},
    {"Action": "pass", "Package": "example.com/planted", "Test": "TestAdd", "Elapsed": 0},
]  # fmt: skip
_TESTMAIN_EXIT = [
    {"Action": "start", "Package": "example.com/planted"},
    *_PASS_ADD,
    {"Action": "output", "Package": "example.com/planted", "Output": "PASS\n"},
    {"Action": "output", "Package": "example.com/planted",
     "Output": "leak: 1 goroutine still running after the tests\n"},
    {"Action": "output", "Package": "example.com/planted",
     "Output": "FAIL\texample.com/planted\t0.006s\n"},
    {"Action": "fail", "Package": "example.com/planted", "Elapsed": 0.007},
]  # fmt: skip
_TIMEOUT_PANIC = [
    {"Action": "start", "Package": "example.com/planted"},
    *_PASS_ADD,
    {"Action": "run", "Package": "example.com/planted", "Test": "TestHangs"},
    {"Action": "output", "Package": "example.com/planted", "Test": "TestHangs",
     "Output": "panic: test timed out after 2s\n"},
    {"Action": "output", "Package": "example.com/planted",
     "Output": "FAIL\texample.com/planted\t2.021s\n"},
    {"Action": "fail", "Package": "example.com/planted", "Elapsed": 2.022},
]  # fmt: skip
_CLEAN = [
    {"Action": "start", "Package": "example.com/planted"},
    *_PASS_ADD,
    {"Action": "pass", "Package": "example.com/planted", "Elapsed": 0.005},
]


def _go_json(events: list[dict[str, Any]]) -> str:
    return "\n".join(json.dumps(event) for event in events)


@pytest.mark.parametrize("events", [_TESTMAIN_EXIT, _TIMEOUT_PANIC], ids=["testmain", "timeout"])
def test_a_go_package_failure_after_its_tests_ran_reads_failed(
    events: list[dict[str, Any]],
) -> None:
    outcomes = go_tests.read_go_json(_go_json(events), "example.com/planted")

    assert outcomes == {".::TestAdd": "passed", "::.": "failed"}


def test_a_go_package_failure_a_failing_test_explains_adds_no_package_id() -> None:
    failing = [
        {"Action": "run", "Package": "example.com/planted", "Test": "TestAdd"},
        {"Action": "fail", "Package": "example.com/planted", "Test": "TestAdd"},
        {"Action": "fail", "Package": "example.com/planted"},
    ]

    assert go_tests.read_go_json(_go_json(failing), "example.com/planted") == {
        ".::TestAdd": "failed"
    }
    assert go_tests.read_go_json(_go_json(_CLEAN), "example.com/planted") == {
        ".::TestAdd": "passed"
    }


# --- the lane, through lanes.run_lanes -------------------------------------------------------

Run = dict[str, Any]


@pytest.fixture
def go_project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The planted clean Go module, with the flakiness lane alone and `go` found."""

    monkeypatch.setenv("SDETKIT_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setattr(lane, "LANES", {flakiness.LANE_ID: flakiness.LANE})
    found = lane.find_tool
    monkeypatch.setattr(lane, "find_tool", lambda name: "go" if name == "go" else found(name))
    return build(tmp_path / "module", None, base=GO.base)


def _go_runs(run_for: Callable[[int | None], Run]) -> Callable[..., Run]:
    """A fake `go test` whose run for each seed (None: as collected) `run_for` gives."""

    def run_tests(**kwargs: Any) -> Run:
        args = kwargs["test_args"]
        seed = next((int(a.split("=")[-1]) for a in args if a.startswith("-shuffle=")), None)
        return {"command": " ".join(["go", "test", *args]), "exit_code": 0, "timed_out": False,
                "output_tail": f"ok  \texample.com/planted\t0.01s (seed {seed})",
                **run_for(seed)}  # fmt: skip

    return run_tests


def _passing(_seed: int | None) -> Run:
    return {"outcomes": {".::TestAdd": "passed"}}


def _lane(
    monkeypatch: pytest.MonkeyPatch, root: Path, run_tests: Callable[..., Run]
) -> dict[str, Any]:
    real = shuffled.run_shuffled
    monkeypatch.setattr(shuffled, "run_shuffled",
                        lambda runner, r, ev: real(runner, r, ev, run_tests=run_tests))  # fmt: skip
    [record] = lane.run_lanes(root).records
    return dict(record)


def test_a_clean_shuffled_suite_passes_with_one_tool_run_per_run(
    go_project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Before, the lane recorded no tool run, so the contract turned this pass into not_run.
    record = _lane(monkeypatch, go_project, _go_runs(_passing))

    assert (record["status"], record["findings"]) == ("passed", [])
    assert lane.validate_lane(record, project_root=go_project) == []
    runs = record["tool_runs"]
    assert [run["command"] for run in runs] == [
        ["go", "test", "-count=1", "./..."],
        *(["go", "test", "-count=1", f"-shuffle={seed}", "./..."] for seed in shuffled.SEEDS),
    ]
    assert {(run["rc"], run["cwd"], run["interpreter"]) for run in runs} == {
        (0, str(go_project), None)
    }
    assert all(isinstance(run["duration"], float) and run["duration"] >= 0 for run in runs)
    # Each run's command and output are kept under the lane's evidence directory.
    log = Path(runs[1]["stdout"])
    assert log.parent.parent == Path(record["evidence_dir"])
    assert runs[1]["stderr"] == runs[1]["stdout"]
    assert log.read_text(encoding="utf-8") == (
        f"$ go test -count=1 -shuffle={shuffled.SEEDS[0]} ./...\n\n"
        f"ok  \texample.com/planted\t0.01s (seed {shuffled.SEEDS[0]})\n"
    )


def test_shuffled_runs_that_do_not_finish_after_run_1_did_read_review(
    go_project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The planned control (every run times out) missed this: run 1 finishes and every other
    # order hangs. Only the "a passed lane ran no tool" rule kept it from reading passed.
    def hangs_shuffled(seed: int | None) -> Run:
        if seed is None:
            return _passing(seed)
        return {"outcomes": {}, "timed_out": True, "exit_code": -1}

    record = _lane(monkeypatch, go_project, _go_runs(hangs_shuffled))

    assert record["status"] == "review"
    [finding] = record["findings"]
    assert (finding["rule_id"], finding["severity"]) == ("flakiness.does_not_finish", "major")
    first = shuffled.SEEDS[0]
    assert finding["message"].startswith(
        f"The tests did not finish in 6 of 7 runs: run 2 (shuffled, seed {first}), "
    )
    assert finding["location"] == {"command": f"go test -count=1 -shuffle={first} ./..."}
    assert finding["verify"] == f"go test -count=1 -shuffle={first} ./..."
    assert f"run 2 (shuffled, seed {first}): stopped at the 600-s limit" in finding["evidence"]
    # The tool runs are the real runs: the six that timed out have no exit code.
    assert [run["rc"] for run in record["tool_runs"]] == [0, *[None] * 6]


def test_a_shuffled_run_that_exits_non_zero_with_no_failing_test_is_not_clean(
    go_project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A TestMain exit or a leak check after every test passed: go test exits 1, and today's
    # reader saw only the passing test events.
    bad = shuffled.SEEDS[2]

    def exits(seed: int | None) -> Run:
        return {**_passing(seed), "exit_code": 1} if seed == bad else _passing(seed)

    record = _lane(monkeypatch, go_project, _go_runs(exits))

    assert record["status"] == "review"
    [finding] = record["findings"]
    assert finding["rule_id"] == "flakiness.does_not_finish"
    assert f"run 4 (shuffled, seed {bad}): exit code 1 and no failing test" in finding["evidence"]
    assert finding["location"] == {"command": f"go test -count=1 -shuffle={bad} ./..."}


def test_a_shuffled_run_that_left_out_tests_run_1_ran_is_not_clean(
    go_project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bad = shuffled.SEEDS[1]

    def leaves_out(seed: int | None) -> Run:
        both = {".::TestAdd": "passed", ".::TestSub": "passed"}
        return {"outcomes": {".::TestAdd": "passed"} if seed == bad else both}

    record = _lane(monkeypatch, go_project, _go_runs(leaves_out))

    assert record["status"] == "review"
    [finding] = record["findings"]
    missing = f"run 3 (shuffled, seed {bad}): 1 test run 1 ran did not run (.::TestSub)"
    assert missing in finding["evidence"]


def test_a_go_package_that_fails_after_its_tests_in_some_orders_reads_review(
    go_project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bad = shuffled.SEEDS[3]

    def leaks(seed: int | None) -> Run:
        events = _TESTMAIN_EXIT if seed == bad else _CLEAN
        return {"outcomes": go_tests.read_go_json(_go_json(events), "example.com/planted"),
                "exit_code": 1 if seed == bad else 0}  # fmt: skip

    record = _lane(monkeypatch, go_project, _go_runs(leaks))

    assert record["status"] == "review"
    [finding] = record["findings"]
    assert finding["rule_id"] == "flakiness.flaky_test"
    assert finding["message"] == "::. failed in 1 of 7 runs"
    assert finding["location"] == {"command": f"go test -count=1 -shuffle={bad} ./..."}


def test_a_go_package_that_fails_after_its_tests_in_every_run_reads_failed(
    go_project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def leaks(_seed: int | None) -> Run:
        return {"outcomes": go_tests.read_go_json(_go_json(_TESTMAIN_EXIT), "example.com/planted"),
                "exit_code": 1}  # fmt: skip

    record = _lane(monkeypatch, go_project, _go_runs(leaks))

    assert record["status"] == "failed"
    assert [f["rule_id"] for f in record["findings"]] == ["flakiness.always_fails"]


def test_every_run_timing_out_reads_not_run_with_the_runs_recorded(
    go_project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def hangs(_seed: int | None) -> Run:
        return {"outcomes": {}, "timed_out": True, "exit_code": -1}

    record = _lane(monkeypatch, go_project, _go_runs(hangs))

    assert record["status"] == "not_run"
    assert record["not_run_reason"] == (
        "The tests did not finish as collected within 600 s: go test -count=1 ./... was stopped "
        "at that limit, so no other order could be compared with them."
    )
    assert record["setup_command"] == "go test -count=1 ./..."
    # The run that was made, recorded; it stopped there, with nothing to compare another order with.
    assert [(run["command"], run["rc"]) for run in record["tool_runs"]] == [
        (["go", "test", "-count=1", "./..."], None)
    ]


def test_a_run_1_that_exits_non_zero_with_no_failing_test_reads_not_run(
    go_project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def exits(seed: int | None) -> Run:
        return {**_passing(seed), "exit_code": 2}

    record = _lane(monkeypatch, go_project, _go_runs(exits))

    assert record["status"] == "not_run"
    assert record["not_run_reason"].startswith(
        "Run 1 (go test -count=1 ./..., as collected) exited with code 2 and no failing test"
    )
    assert len(record["tool_runs"]) == 1


def test_a_suite_whose_every_test_was_skipped_is_not_tested(
    go_project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Every test skips itself (it needs a database, say): no test ran in any order, so no order
    # was checked. Before the runs were tool runs, only the contract kept this from passing.
    def skips(_seed: int | None) -> Run:
        return {"outcomes": {".::TestAdd": "skipped"}}

    record = _lane(monkeypatch, go_project, _go_runs(skips))

    assert (record["status"], record["findings"]) == ("not_run", [])
    assert record["not_run_reason"].startswith(
        "Run 1 (go test -count=1 ./..., as collected) ran no test: every test it reported was "
        "skipped, so no other order could be compared with it; see the output: "
    )
    assert record["setup_command"] == "go test -count=1 ./..."
    assert len(record["tool_runs"]) == 1


def test_every_shuffled_order_skips_the_test_that_ran_as_collected(
    go_project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def skips(seed: int | None) -> Run:
        return _passing(seed) if seed is None else {"outcomes": {".::TestAdd": "skipped"}}

    record = _lane(monkeypatch, go_project, _go_runs(skips))

    assert (record["status"], record["findings"]) == ("not_run", [])
    assert "skipped" in record["not_run_reason"]
    assert record["setup_command"] == f"go test -count=1 -shuffle={shuffled.SEEDS[0]} ./..."
    assert len(record["tool_runs"]) == 1 + len(shuffled.SEEDS)


@pytest.mark.parametrize("also_passes", [False, True])
def test_one_shuffled_order_skips_a_test_that_ran_as_collected(
    go_project: Path, monkeypatch: pytest.MonkeyPatch, also_passes: bool
) -> None:
    bad = shuffled.SEEDS[1]

    def skips(seed: int | None) -> Run:
        outcomes = {".::TestAdd": "skipped" if seed == bad else "passed"}
        if also_passes:
            outcomes[".::TestSub"] = "passed"
        return {"outcomes": outcomes}

    record = _lane(monkeypatch, go_project, _go_runs(skips))

    assert record["status"] == "review"
    [finding] = record["findings"]
    assert finding["rule_id"] == "flakiness.does_not_finish"
    assert f"run 3 (shuffled, seed {bad})" in finding["evidence"]
    assert "skipped" in finding["evidence"]
    assert ".::TestAdd" in finding["evidence"]
    assert ".::TestSub" not in finding["evidence"]
    assert finding["verify"] == f"go test -count=1 -shuffle={bad} ./..."


def test_a_skipped_test_missing_in_later_orders_was_never_run(
    go_project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def skips(seed: int | None) -> Run:
        if seed is None:
            return {"outcomes": {".::TestAdd": "passed", ".::TestDB": "skipped"}}
        return _passing(seed)

    record = _lane(monkeypatch, go_project, _go_runs(skips))

    assert (record["status"], record["findings"]) == ("passed", [])


def test_skips_and_empty_results_cannot_establish_a_flake(
    go_project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_comparison(seed: int | None) -> Run:
        if seed is None:
            return {"outcomes": {".::TestAdd": "failed"}, "exit_code": 1}
        if seed == shuffled.SEEDS[0]:
            return {"outcomes": {}, "exit_code": 2}
        return {"outcomes": {".::TestAdd": "skipped"}}

    record = _lane(monkeypatch, go_project, _go_runs(no_comparison))

    assert (record["status"], record["findings"]) == ("not_run", [])
    assert "skipped" in record["not_run_reason"]
    assert ".::TestAdd" in record["not_run_reason"]
    assert len(record["tool_runs"]) == 1 + len(shuffled.SEEDS)


def test_a_suite_with_skipped_tests_and_one_that_ran_passes(
    go_project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def some_skip(_seed: int | None) -> Run:
        return {"outcomes": {".::TestAdd": "passed", ".::TestAgainstTheDatabase": "skipped"}}

    record = _lane(monkeypatch, go_project, _go_runs(some_skip))

    assert (record["status"], record["findings"]) == ("passed", [])
    assert len(record["tool_runs"]) == 1 + len(shuffled.SEEDS)


def test_a_package_failure_as_collected_is_no_test_the_other_orders_left_out(
    go_project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # As collected, TestMain's leak check fails after every test passed (`::.`); in the other
    # orders it does not. Those runs got through every test: the package failure is the finding,
    # never "a test run 1 ran did not run", whose command would pass.
    def leaks_as_collected(seed: int | None) -> Run:
        events = _TESTMAIN_EXIT if seed is None else _CLEAN
        return {"outcomes": go_tests.read_go_json(_go_json(events), "example.com/planted"),
                "exit_code": 1 if seed is None else 0}  # fmt: skip

    record = _lane(monkeypatch, go_project, _go_runs(leaks_as_collected))

    assert record["status"] == "review"
    assert [f["rule_id"] for f in record["findings"]] == ["flakiness.flaky_test"]
    assert record["findings"][0]["message"] == "::. failed in 1 of 7 runs"
    assert record["findings"][0]["location"] == {"command": "go test -count=1 ./..."}


def test_a_runner_that_ran_no_test_in_any_other_order_is_not_tested(
    go_project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The runner refused its shuffle options (jest before 29.2 has no --randomize, go before 1.17
    # no -shuffle): every other order ends before any test. No order was compared with run 1,
    # so nothing is known about the tests' order: not tested, and no finding about them.
    def refuses(seed: int | None) -> Run:
        if seed is None:
            return _passing(seed)
        return {"outcomes": {}, "exit_code": 2,
                "output_tail": "flag provided but not defined: -shuffle"}  # fmt: skip

    record = _lane(monkeypatch, go_project, _go_runs(refuses))

    assert (record["status"], record["findings"]) == ("not_run", [])
    first = shuffled.SEEDS[0]
    assert record["not_run_reason"] == (
        f"No run in another order reported a test result (go test -count=1 -shuffle={first} "
        "./... exited with code 2, and the other 5 orders reported none either), so no order "
        "could be compared with run 1; see the output: flag provided but not defined: -shuffle"
    )
    assert record["setup_command"] == f"go test -count=1 -shuffle={first} ./..."
    assert len(record["tool_runs"]) == 1 + len(shuffled.SEEDS)


@pytest.mark.parametrize(
    "later",
    [
        # One order ends before any test result, the others pass: that order is the finding.
        {shuffled.SEEDS[2]: {"outcomes": {}, "exit_code": 1}},
        # Every other order exits non-zero with only passing tests (a leak check, TestMain).
        {seed: {**_passing(seed), "exit_code": 1} for seed in shuffled.SEEDS},
        # Every other order ends before any test, one of them at the time limit.
        {seed: {"outcomes": {}, "exit_code": 1, "timed_out": seed == shuffled.SEEDS[0]}
         for seed in shuffled.SEEDS},
    ],
    ids=["one-order-reports-nothing", "every-order-exits-1", "one-of-them-times-out"],
)  # fmt: skip
def test_other_orders_that_did_not_get_through_the_suite_still_read_review(
    go_project: Path, monkeypatch: pytest.MonkeyPatch, later: dict[int, Run]
) -> None:
    def runs(seed: int | None) -> Run:
        return later.get(seed, _passing(seed)) if seed is not None else _passing(seed)

    record = _lane(monkeypatch, go_project, _go_runs(runs))

    assert record["status"] == "review"
    assert [f["rule_id"] for f in record["findings"]] == ["flakiness.does_not_finish"]


def test_the_order_dependent_pair_still_reads_review(
    go_project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bad = shuffled.SEEDS[1]

    def pair(seed: int | None) -> Run:
        failed = "failed" if seed == bad else "passed"
        return {"outcomes": {".::TestSetup": "passed", ".::TestUsesSetup": failed},
                "exit_code": 1 if seed == bad else 0}  # fmt: skip

    record = _lane(monkeypatch, go_project, _go_runs(pair))

    assert record["status"] == "review"
    assert [f["rule_id"] for f in record["findings"]] == ["flakiness.flaky_test"]
    assert record["findings"][0]["message"] == (
        ".::TestUsesSetup failed in 1 of 7 runs and passed in the rest"
    )
    command = f"go test -count=1 -shuffle={bad} ./..."
    assert record["findings"][0]["location"] == {"command": command}
    assert record["findings"][0]["verify"] == command


# A real Go module: TestStarts starts a worker that TestStops stops. As collected (file order)
# the worker is stopped; in an order that runs TestStops first, it is left running and TestMain
# exits 1 after every test passed, as goleak does.
_GO_LEAK_TEST = """package planted

import (
\t"fmt"
\t"os"
\t"testing"
)

var running bool

func TestStarts(t *testing.T) { running = true }

func TestStops(t *testing.T) { running = false }

func TestMain(m *testing.M) {
\tcode := m.Run()
\tif code == 0 && running {
\t\tfmt.Println("leak: the worker TestStarts started is still running")
\t\tos.Exit(1)
\t}
\tos.Exit(code)
}
"""


@pytest.mark.skipif(shutil.which("go") is None, reason="needs go (GitHub's Ubuntu runners have it)")
def test_a_real_go_package_that_leaks_in_some_orders_reads_review(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SDETKIT_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setattr(lane, "LANES", {flakiness.LANE_ID: flakiness.LANE})
    root = build(tmp_path / "module", None, base=GO.base)
    (root / "leak_test.go").write_text(_GO_LEAK_TEST, encoding="utf-8")

    [record] = lane.run_lanes(root).records

    assert record["status"] == "review", record.get("not_run_reason")
    assert [f["rule_id"] for f in record["findings"]] == ["flakiness.flaky_test"]
    assert record["findings"][0]["message"].startswith("::. failed in ")
    assert len(record["tool_runs"]) == 1 + len(shuffled.SEEDS)


@pytest.mark.parametrize(
    ("runner", "seed", "command"),
    [
        ("maven", 7, "mvn -B -Dsurefire.runOrder=random -Dsurefire.runOrder.random.seed=7 test"),
        ("maven", None, "mvn -B test"),
    ],
)
def test_maven_reproduce_commands(runner: str, seed: int | None, command: str) -> None:
    assert shuffled.reproduce(runner, seed, "p.BTest::uses") == command


@pytest.mark.parametrize("failed_run", [1, 3])
def test_maven_sibling_failure_survives_a_toolchain_gap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failed_run: int
) -> None:
    ctx = lane.LaneContext(tmp_path / "project", tmp_path / "evidence")
    ctx.root.mkdir()
    calls = 0

    def maven(runner: str, **kwargs: Any) -> dict[str, Any]:
        nonlocal calls
        calls += 1
        if calls == failed_run:
            return {
                "environment_problem": _JDK_PROBLEM,
                "outcomes": {"Other::bad": "failed"},
                "exit_code": 0,
            }
        return {"outcomes": {"Other::bad": "passed"}, "exit_code": 0}

    monkeypatch.setattr("sdetkit.java_tests.run_java_tests", maven)
    record = flakiness._shuffled_lane("maven", ctx)
    assert record["status"] == "failed"
    [finding] = record["findings"]
    assert "Other::bad" in finding["evidence"]
    assert _JDK_PROBLEM in record["not_run_reason"]
    assert lane.validate_lane(record, project_root=ctx.root) == []


@pytest.mark.parametrize("failure_run", [1, 2])
def test_go_build_failure_is_not_a_test_order_finding(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure_run: int
) -> None:
    import subprocess

    ctx = lane.LaneContext(tmp_path / "project", tmp_path / "evidence")
    ctx.root.mkdir()
    (ctx.root / "go.mod").write_text("module example.com/planted\n", encoding="utf-8")
    package = "example.com/planted/cmd/cli"
    calls = 0

    def run(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        nonlocal calls
        calls += 1
        events = list(_CLEAN)
        if calls == failure_run:
            events.extend(
                [
                    {
                        "Action": "build-output",
                        "ImportPath": package,
                        "Output": "main.go:2: error\n",
                    },
                    {"Action": "build-fail", "ImportPath": package},
                    {"Action": "fail", "Package": package, "FailedBuild": package},
                ]
            )
        return subprocess.CompletedProcess(args, int(calls == failure_run), _go_json(events), "")

    monkeypatch.setattr(shutil, "which", lambda *args, **kwargs: "go")
    monkeypatch.setattr(subprocess, "run", run)
    record = flakiness._shuffled_lane("go", ctx)
    assert record["status"] == "failed"
    [finding] = record["findings"]
    assert finding["rule_id"] == "flakiness.incomplete_run_failure"
    assert "cmd/cli" in finding["evidence"]
    assert calls == (1 if failure_run == 1 else 1 + len(shuffled.SEEDS))
    assert lane.validate_lane(record, project_root=ctx.root) == []


def test_unreported_maven_failure_cannot_prove_test_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx = lane.LaneContext(tmp_path / "project", tmp_path / "evidence")
    ctx.root.mkdir()
    reason = "Maven reported test failures missing from the XML reports"

    def maven(runner: str, **kwargs: Any) -> dict[str, Any]:
        return {
            "build_failure": reason,
            "outcomes": {"Other::ok": "passed"},
            "exit_code": 0,
        }

    monkeypatch.setattr("sdetkit.java_tests.run_java_tests", maven)
    record = flakiness._shuffled_lane("maven", ctx)
    assert record["status"] == "failed"
    [finding] = record["findings"]
    assert reason in finding["evidence"] and "Other::ok" not in finding["evidence"]
    assert lane.validate_lane(record, project_root=ctx.root) == []


@pytest.mark.parametrize(
    ("runner", "name", "reason"),
    [
        ("go", ".::TestAdd", "Go could not build: cmd/cli"),
        ("maven", "p.ATest::add", "Maven reported test failures missing from the XML reports"),
    ],
)
@pytest.mark.parametrize("failed_run", [1, 3])
def test_build_failure_keeps_named_failures_in_other_orders(
    tmp_path: Path, runner: str, name: str, reason: str, failed_run: int
) -> None:
    ctx = lane.LaneContext(tmp_path / "project", tmp_path / "evidence")
    ctx.root.mkdir()
    calls = 0

    def run_tests(**kwargs: Any) -> dict[str, Any]:
        nonlocal calls
        calls += 1
        if calls == 2:
            return {"build_failure": reason, "outcomes": {name: "passed"}, "exit_code": 1}
        if calls == failed_run:
            return {"outcomes": {name: "failed"}, "exit_code": 1}
        return {"outcomes": {name: "passed"}, "exit_code": 0}

    record = flakiness._shuffled_lane(runner, ctx, run_tests)
    assert record["status"] == "failed"
    [finding] = record["findings"]
    assert finding["rule_id"] == "flakiness.incomplete_run_failure"
    assert f"Run 2 {reason}" in finding["evidence"]
    assert f"Run {failed_run} {name}" in finding["evidence"]
    assert finding["verify"] == shuffled.reproduce(runner, shuffled.SEEDS[0], "")
    assert record["not_run_reason"] == reason
    assert lane.validate_lane(record, project_root=ctx.root) == []
