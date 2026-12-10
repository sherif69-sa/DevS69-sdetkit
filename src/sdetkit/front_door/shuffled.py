"""Shuffled runs for the `flakiness` lane, with the test runner's own shuffle (PRODUCT_PLAN.md 3.8).

flake-hunter reorders pytest runs; Go, Maven and the JavaScript runners can reorder their own:

- Go: `go test -count=1 -shuffle=<seed>` (tests within each package, a fresh run each time);
- Maven: Surefire's `-Dsurefire.runOrder=random -Dsurefire.runOrder.random.seed=<seed>`
  (the test classes, in the same JVM: a class that needs another to run first fails);
- Vitest: `--sequence.shuffle --sequence.seed=<seed>` (files and the tests in each file);
- Jest: `--randomize --seed=<seed>` (the tests in each file; Jest 29.2 and later);
- node --test: `--test-random-seed=<seed>` (files and the tests in each file; Node 26.1 and later).

The first run keeps the runner's order and the others use fixed seeds, so every finding can be
run again exactly. A test that fails in some runs and passes in others is flaky; one that fails
in every run, the first included, is a failing test; a run that timed out or ran no test says
nothing either way.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

JsonObject = dict[str, Any]
# Fixed, so a finding is reproducible; six shuffles make an order that breaks a pair likely.
SEEDS = (2026, 31, 4242, 777, 90001, 13)
RUN_TIMEOUT = 600
Runner = Callable[..., JsonObject]


@dataclass
class ShuffledRuns:
    runner: str
    runs: list[JsonObject] = field(default_factory=list)

    @property
    def finished(self) -> list[JsonObject]:
        return [r for r in self.runs if not r.get("timed_out") and r.get("outcomes")]


def shuffle_args(runner: str, seed: int | None) -> list[str]:
    """The arguments that run `runner`'s tests in the order `seed` draws (None: as collected)."""

    if runner == "go":
        return ["-count=1", *([f"-shuffle={seed}"] if seed is not None else []), "./..."]
    if seed is None:
        return []
    if runner == "vitest":
        return ["--sequence.shuffle", f"--sequence.seed={seed}"]
    if runner == "jest":
        return ["--randomize", f"--seed={seed}"]
    if runner == "node":
        return [f"--test-random-seed={seed}"]
    return ["-Dsurefire.runOrder=random", f"-Dsurefire.runOrder.random.seed={seed}"]


# The JavaScript runners: their own names and how the whole suite runs, as `reproduce` gives it.
JS_COMMANDS = {"vitest": "npx vitest run", "jest": "npx jest", "node": "node --test"}
NODE_SHUFFLE = (26, 1)


def node_cannot_shuffle() -> str:
    """Why this machine's node cannot shuffle `node --test`; empty when it can."""

    node = shutil.which("node")
    if not node:
        return "node is not installed, so the node --test suite cannot be shuffled"
    try:
        version = subprocess.run([node, "--version"], capture_output=True, text=True, timeout=30,
                                 check=False, shell=False).stdout.strip()  # fmt: skip
    except (OSError, subprocess.SubprocessError):
        version = ""
    found = re.match(r"v(\d+)\.(\d+)", version)
    if found and (int(found.group(1)), int(found.group(2))) >= NODE_SHUFFLE:
        return ""
    return (f"node --test shuffles from Node 26.1 (--test-random-seed); this machine has "
            f"{version or 'an unknown version'}")  # fmt: skip


def reproduce(runner: str, seed: int | None, test: str) -> str:
    """The command that runs `test` again in the order of the run it failed in."""

    if runner in JS_COMMANDS:
        # The whole suite: the seed draws the order of every file and test, so only the same
        # run gives the same order.
        return " ".join([JS_COMMANDS[runner], *shuffle_args(runner, seed)])
    if runner == "go":
        directory, _, name = test.partition("::")
        package = "./..." if directory in ("", ".") else f"./{directory}"
        shuffle = f" -shuffle={seed}" if seed is not None else ""
        return f"go test -count=1{shuffle} -run '^{name}$' {package}"
    order = f" -Dsurefire.runOrder=random -Dsurefire.runOrder.random.seed={seed}" if seed else ""
    return f"mvn -B{order} test"


def run_shuffled(
    runner: str,
    root: Path,
    evidence_dir: Path,
    *,
    run_tests: Runner | None = None,
    seeds: Sequence[int] = SEEDS,
) -> ShuffledRuns:
    """Run the suite as collected, then once per seed, in place."""

    if run_tests is None:
        if runner == "go":
            from ..go_tests import run_go_tests

            def run_tests(**kwargs: Any) -> JsonObject:
                kwargs.pop("runner_name")
                return run_go_tests(**kwargs)
        elif runner in JS_COMMANDS:
            from ..js_tests import run_js_tests

            def run_tests(**kwargs: Any) -> JsonObject:
                return run_js_tests(kwargs.pop("runner_name"), **kwargs)
        else:
            from ..java_tests import run_java_tests

            def run_tests(**kwargs: Any) -> JsonObject:
                return run_java_tests(kwargs.pop("runner_name"), **kwargs)

    evidence_dir.mkdir(parents=True, exist_ok=True)
    result = ShuffledRuns(runner)
    for index, seed in enumerate([None, *seeds], start=1):
        run = run_tests(
            runner_name=runner,
            workspace=root,
            junit_path=evidence_dir / f"run-{index}.xml",
            test_args=shuffle_args(runner, seed),
            timeout_seconds=RUN_TIMEOUT,
            environment=dict(os.environ),
            output_tail_chars=4000,
        )
        run["run"], run["seed"] = index, seed
        result.runs.append(run)
    return result


def classify(result: ShuffledRuns) -> tuple[dict[str, list[JsonObject]], list[str]]:
    """({flaky test: the runs it failed in}, [tests that failed in every finished run])."""

    finished = result.finished
    tests = {test for run in finished for test in run["outcomes"]}
    flaky: dict[str, list[JsonObject]] = {}
    always: list[str] = []
    for test in sorted(tests):
        seen = [run for run in finished if test in run["outcomes"]]
        failed = [run for run in seen if run["outcomes"][test] == "failed"]
        passed = [run for run in seen if run["outcomes"][test] == "passed"]
        if failed and passed:
            flaky[test] = failed
        elif failed and len(failed) == len(seen) == len(finished):
            always.append(test)
    return flaky, always


def order(run: Mapping[str, Any]) -> str:
    seed = run.get("seed")
    return "as collected" if seed is None else f"shuffled, seed {seed}"
