"""The flakiness lane for Go and Maven: their own shuffle, as collected first, then fixed seeds.

A fake runner stands in for `go test` and `mvn test`, so the classification and the reproduce
commands are tested without either; the planted-defect matrices run the real ones in CI.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from sdetkit.front_door import shuffled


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


def test_a_run_that_timed_out_tells_nothing(tmp_path: Path) -> None:
    run_tests, _ = _fake({None: {".::TestA": "passed"}}, timed_out={9})

    result = shuffled.run_shuffled(
        "go", tmp_path, tmp_path / "ev", run_tests=run_tests, seeds=(5, 9)
    )

    assert [r["seed"] for r in result.finished] == [None, 5]
    assert shuffled.classify(result) == ({}, [])


@pytest.mark.parametrize(
    ("runner", "seed", "command"),
    [
        ("maven", 7, "mvn -B -Dsurefire.runOrder=random -Dsurefire.runOrder.random.seed=7 test"),
        ("maven", None, "mvn -B test"),
    ],
)
def test_maven_reproduce_commands(runner: str, seed: int | None, command: str) -> None:
    assert shuffled.reproduce(runner, seed, "p.BTest::uses") == command
