"""Shuffled runs for the `flakiness` lane, with the test runner's own shuffle (PRODUCT_PLAN.md 3.8).

flake-hunter reorders pytest runs. Go, Rust, Maven and the JavaScript runners can reorder their own:

- CTest 4.1+: `ctest -j1 --schedule-random --schedule-random-seed <seed>` per CI selection;
- Go: `go test -count=1 -shuffle=<seed>` (tests within each package, a fresh run each time);
- Rust: nightly libtest with `--test-threads=1 --shuffle-seed <seed>` within each test binary;
- Maven: Surefire's `-Dsurefire.runOrder=random -Dsurefire.runOrder.random.seed=<seed>`
  (the test classes, in the same JVM: a class that needs another to run first fails);
- Vitest: `--sequence.shuffle --sequence.seed=<seed>` (files and the tests in each file);
- Jest: `--randomize --seed=<seed>` (the tests in each file; Jest 29.2 and later);
- node --test: `--test-random-seed=<seed>` (files and the tests in each file; Node 26.1 and later).

The first run keeps the runner's order and the others use fixed seeds, so every finding can be
run again exactly. A test that fails in some runs and not in the others is flaky; one that fails
in every run, the first included, is a failing test. The first run is what every other order is
compared with: when it does not finish with a test that ran (every test skipped is none), the
runs stop there. A later run that did not get through the suite the first one got through (it
timed out, exited non-zero with no failing test, or left out tests the first one ran) failed in
its order: it is never a clean run. If every shuffle reports only skips or no results and none
times out, there is no comparison. Each run is timed, and its command and the tail
of its output are kept under the evidence directory.
"""

from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .. import go_tests
from ..repo_model import TestSuite

if TYPE_CHECKING:
    from ..rust_tests import WorkspaceTargets

JsonObject = dict[str, Any]
# Fixed, so a finding is reproducible; six shuffles make an order that breaks a pair likely.
SEEDS = (go_tests.FIRST_SHUFFLE_SEED, 31, 4242, 777, 90001, 13)
RUN_TIMEOUT = 600
Runner = Callable[..., JsonObject]


@dataclass
class ShuffledRuns:
    runner: str
    runs: list[JsonObject] = field(default_factory=list)
    # The runs planned: as collected, then one per seed.
    planned: int = 0

    @property
    def finished(self) -> list[JsonObject]:
        """The runs that ended in time with test results."""

        # A Maven reactor can report passes for one module before another needs a newer JDK.
        return [
            r
            for r in self.runs
            if not r.get("timed_out")
            and not r.get("environment_problem")
            and not r.get("build_failure")
            and r.get("outcomes")
        ]

    @property
    def tool_runs(self) -> list[JsonObject]:
        """One `sdetkit.lane.v1` tool run per run made, as it ran."""

        return [dict(run["tool_run"]) for run in self.runs if "tool_run" in run]


def _failed(run: Mapping[str, Any]) -> bool:
    return "failed" in (run.get("outcomes") or {}).values()


def first_run_problem(run: Mapping[str, Any]) -> str:
    """Why the first run, as collected, cannot be what other orders are compared with; empty
    when it can."""

    if run.get("timed_out"):
        return f"did not finish within {RUN_TIMEOUT} s"
    if run.get("environment_problem") or run.get("build_failure"):
        return str(run.get("environment_problem") or run["build_failure"])
    outcomes = run.get("outcomes") or {}
    if not outcomes:
        return "reported no test result"
    code = run.get("exit_code", 0)
    if code and not _failed(run):
        return f"exited with code {code} and no failing test"
    if "passed" not in outcomes.values() and not _failed(run):
        # Every test skipped itself (it needs a database, say): no order of them was run.
        return "ran no test: every test it reported was skipped"
    return ""


def no_other_order_ran(result: ShuffledRuns) -> bool:
    """No shuffled test passed or failed and no order timed out.

    A runner can reject its shuffle options or skip the whole suite. One such run among
    orders with results is `unfinished`.
    """

    later = result.runs[1:]
    return bool(later) and not any(
        run.get("timed_out") or _failed(run) or "passed" in (run.get("outcomes") or {}).values()
        for run in later
    )


def shuffle_args(runner: str, seed: int | None) -> list[str]:
    """The arguments that run `runner`'s tests in the order `seed` draws (None: as collected)."""

    if runner == "go":
        return go_tests.shuffle_args(seed)
    if runner == "cargo":
        return [
            "--offline",
            "--locked",
            "--",
            "-Z",
            "unstable-options",
            "--test-threads=1",
            *(["--shuffle-seed", str(seed)] if seed is not None else []),
        ]
    if seed is None:
        return []
    if runner == "ctest":
        return ["--schedule-random", "--schedule-random-seed", str(seed)]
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


def cargo_replay(
    argv: Sequence[str],
    directory: str,
    env: Mapping[str, str],
    unset: Sequence[str],
    *,
    windows: bool,
) -> str:
    """Run the same full suite from the project root with the same Cargo environment."""

    assignments = [f"{key}={value}" for key, value in env.items()]
    if windows:
        # Windows has no env -u. The paths and flags are arguments, never Python code.
        start = 2 + len(unset)
        stop = start + len(assignments)
        launch = (
            "import os, subprocess, sys; a=sys.argv; "
            f"env={{k:v for k,v in os.environ.items() if k not in a[2:{start}]}}; "
            f"env.update(x.split('=',1) for x in a[{start}:{stop}]); "
            f"sys.exit(subprocess.call(a[{stop}:], cwd=a[1], env=env))"
        )
        return subprocess.list2cmdline(
            [sys.executable, "-c", launch, directory, *unset, *assignments, *argv]
        )
    unset_args = [arg for name in unset for arg in ("-u", name)]
    command = shlex.join(["env", *unset_args, *assignments, *argv])
    return command if directory == "." else f"cd {shlex.quote(directory)} && {command}"


def cargo_toolchain() -> tuple[str, str]:
    """Dated nightly requested by the caller and any validation problem."""

    option = "SDETKIT_RUST_SHUFFLE_TOOLCHAIN"
    toolchain = os.environ.get(option, "")
    if toolchain:
        try:
            if not re.fullmatch(r"nightly-\d{4}-\d\d-\d\d", toolchain):
                raise ValueError
            date.fromisoformat(toolchain[8:])
        except ValueError:
            return "", f"{option} must be an installed nightly-YYYY-MM-DD"
    return toolchain, ""


def cargo_runner(
    root: Path,
    suite: TestSuite,
    evidence: Path,
    *,
    inventory: WorkspaceTargets | None = None,
    all_members: bool = False,
) -> tuple[Runner | None, str]:
    """Use the active nightly or an explicitly selected, already installed dated nightly."""

    from ..rust_tests import run_cargo_tests

    toolchain, why = cargo_toolchain()
    if why:
        return None, why
    cwd = root / suite.working_directory
    prefix = ["rustup", "run", toolchain] if toolchain else []
    env = {
        **suite.environment,
        "RUSTUP_AUTO_INSTALL": "0",
        "CARGO_TARGET_DIR": str(evidence.resolve() / "target"),
        "CARGO_TERM_COLOR": "never",
    }
    # Do not let a caller shuffle the baseline or override the project's CI flags.
    unset = ["RUST_TEST_SHUFFLE", "RUST_TEST_SHUFFLE_SEED"]
    if "RUSTFLAGS" in env and "CARGO_ENCODED_RUSTFLAGS" not in env:
        unset.append("CARGO_ENCODED_RUSTFLAGS")
    try:
        version = subprocess.run(
            [*prefix, "rustc", "--version"],
            cwd=cwd,
            env={**os.environ, **env},
            check=False,
            text=True,
            capture_output=True,
            timeout=30,
        )
        nightly = version.returncode == 0 and "-nightly" in version.stdout
    except (OSError, subprocess.SubprocessError):
        nightly = False
    if not nightly:
        if toolchain:
            return None, f"{toolchain} is not available via rustup run"
        return (
            None,
            "cargo test shuffles only on a nightly toolchain (-Z unstable-options --shuffle)",
        )

    def run_tests(**kwargs: Any) -> JsonObject:
        kwargs.pop("runner_name")
        kwargs["workspace"] = cwd
        environment = kwargs["environment"]
        for key in unset:
            environment.pop(key, None)
        environment.update(env)
        if inventory:
            kwargs["inventory"] = inventory
            kwargs["test_args"] = [
                *(["--workspace"] if all_members else []),
                "--message-format=json",
                *kwargs["test_args"],
            ]
        run = run_cargo_tests(**kwargs, toolchain=toolchain, check_order=True)
        command = cargo_replay(
            run["argv"], suite.working_directory, env, unset, windows=os.name == "nt"
        )
        run.update(command=command, cwd=str(cwd))
        return run

    return run_tests, ""


def cargo_order_problem(result: ShuffledRuns) -> str:
    """Name each test binary whose tests never ran in another order."""

    def ordered(run: JsonObject) -> dict[str, list[str]]:
        by_target: dict[str, list[str]] = {}
        for name, state in run["outcomes"].items():
            if state != "skipped":
                by_target.setdefault(name.partition("::")[0], []).append(name)
        return by_target

    baseline = result.runs[0]
    original = ordered(baseline)
    unchanged = {target for target, names in original.items() if len(names) >= 2}
    if not unchanged:
        return "No Rust test target ran two tests that could change order."
    for run in result.finished[1:]:
        # Tests that never run, including completely empty targets, are still part
        # of the suite. A change in that inventory is not a verified permutation.
        if set(run.get("cargo_targets", ())) != set(baseline.get("cargo_targets", ())):
            return "Cargo did not report the same targets in every order."
        if run["outcomes"].keys() != baseline["outcomes"].keys():
            return "Cargo did not report the same test list in every order."
        for target, names in ordered(run).items():
            collected = original.get(target, [])
            if names != collected and set(names) == set(collected):
                unchanged.discard(target)
    if unchanged:
        return "No different order observed for: " + ", ".join(sorted(unchanged))
    return ""


def reproduce(runner: str, seed: int | None, test: str) -> str:
    """The command that runs `test` again in the order of the run it failed in ("": the whole
    suite in that order)."""

    if runner == "cargo":
        return shlex.join(["cargo", "test", "--no-fail-fast", *shuffle_args(runner, seed)])
    if runner in JS_COMMANDS:
        # The whole suite: the seed draws the order of every file and test, so only the same
        # run gives the same order.
        return " ".join([JS_COMMANDS[runner], *shuffle_args(runner, seed)])
    if runner == "go":
        directory, _, name = test.partition("::")
        if not directory:
            # `::<package dir>`: the package failed with no failing test, so the whole package
            # runs again; and "" is the whole suite.
            directory, name = name, ""
        package = "./..." if directory in ("", ".") else f"./{directory}"
        shuffle = f" -shuffle={seed}" if seed is not None else ""
        only = f" -run '^{name}$'" if name else ""
        return f"go test -count=1{shuffle}{only} {package}"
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
    """Run the suite as collected, then once per seed, in place.

    Each run is timed, and its command and output go to `run-<n>.log` under ``evidence_dir``
    (the runners return stdout and stderr together, so the log is both). When the first run
    cannot be compared with (see `first_run_problem`), no other order runs.
    """

    if run_tests is None:
        if runner == "ctest":
            raise ValueError("CTest shuffle needs the project selection")
        if runner == "cargo":
            raise ValueError("cargo shuffle needs a detected suite and an installed nightly")
        if runner == "go":

            def run_tests(**kwargs: Any) -> JsonObject:
                kwargs.pop("runner_name")
                return go_tests.run_go_tests(check_order=True, **kwargs)
        elif runner in JS_COMMANDS:
            from ..js_tests import run_js_tests

            def run_tests(**kwargs: Any) -> JsonObject:
                return run_js_tests(kwargs.pop("runner_name"), **kwargs)
        else:
            from ..java_tests import run_java_tests

            def run_tests(**kwargs: Any) -> JsonObject:
                return run_java_tests(kwargs.pop("runner_name"), **kwargs)

    evidence_dir.mkdir(parents=True, exist_ok=True)
    result = ShuffledRuns(runner, planned=1 + len(seeds))
    for index, seed in enumerate([None, *seeds], start=1):
        started = time.monotonic()
        run = run_tests(
            runner_name=runner,
            workspace=root,
            junit_path=evidence_dir / f"run-{index}.xml",
            test_args=shuffle_args(runner, seed),
            timeout_seconds=RUN_TIMEOUT,
            environment=dict(os.environ),
            output_tail_chars=4000,
        )
        duration = round(time.monotonic() - started, 3)
        run["run"], run["seed"], run["duration"] = index, seed, duration
        command = str(run.get("command") or reproduce(runner, seed, ""))
        log = evidence_dir / f"run-{index}.log"
        output = str(run.pop("order_log", "") or run.get("output_tail") or "").strip()
        log.write_text(f"$ {command}\n\n{output}\n", encoding="utf-8")
        run["tool_run"] = {
            "command": run.get("argv", command.split()),
            "cwd": run.get("cwd", str(root)),
            "rc": None if run.get("timed_out") else run.get("exit_code", 0),
            "duration": duration,
            "stdout": str(log),
            "stderr": str(log),
            "interpreter": None,
        }
        result.runs.append(run)
        if index == 1 and first_run_problem(run):
            break
    return result


def classify(result: ShuffledRuns) -> tuple[dict[str, list[JsonObject]], list[str]]:
    """({flaky test: the runs it failed in}, [tests that failed in every finished run]).

    A test that failed in some finished runs and not in the others is flaky, whether it passed
    in them or is missing from them: a package that failed outside its tests (`::<package>`)
    appears only in the runs it failed in.
    """

    finished = result.finished
    tests = {test for run in finished for test in run["outcomes"]}
    flaky: dict[str, list[JsonObject]] = {}
    always: list[str] = []
    for test in sorted(tests):
        failed = [run for run in finished if run["outcomes"].get(test) == "failed"]
        if failed and len(failed) == len(finished):
            always.append(test)
        elif failed:
            flaky[test] = failed
    return flaky, always


def _listed(tests: set[str]) -> str:
    return ", ".join(sorted(tests)[:5]) + (", ..." if len(tests) > 5 else "")


def unfinished(result: ShuffledRuns) -> list[tuple[JsonObject, str]]:
    """The incomplete runs (including a Rust baseline missing tests that passed later),
    each with why: it timed out, exited non-zero with no failing test, or left out tests the
    first run ran. Each failed in its order and is never a clean run; a run with a failing test
    is `classify`'s to read."""

    if not result.runs:
        return []
    first, *later = result.runs
    # A package or file that failed with no failing test (`::<name>`) is no test: a run it did
    # not fail in leaves it out because that run got through, so it is `classify`'s to read.
    expected = {
        test
        for test, outcome in (first.get("outcomes") or {}).items()
        if outcome == "passed" or (outcome == "failed" and not test.startswith("::"))
    }
    found: list[tuple[JsonObject, str]] = []
    if result.runner == "cargo":
        # A test may first appear in a shuffled order. Missing it in the baseline is
        # just as important as missing it in any of the later runs.
        absent = {
            test
            for run in result.finished[1:]
            for test, state in run["outcomes"].items()
            if state == "passed" and test not in expected
        }
        if absent:
            found.append(
                (first, f"did not run tests that passed in a later order ({_listed(absent)})")
            )
    for run in later:
        if run.get("timed_out"):
            found.append((run, f"stopped at the {RUN_TIMEOUT}-s limit"))
            continue
        # A toolchain problem is missing evidence, independent of test order.
        if run.get("environment_problem") or run.get("build_failure") or _failed(run):
            continue
        why = []
        if run.get("exit_code", 0):
            why.append(f"exit code {run.get('exit_code')} and no failing test")
        outcomes = run.get("outcomes") or {}
        missing = expected - outcomes.keys()
        skipped = {test for test in expected if outcomes.get(test) == "skipped"}
        if missing:
            tests = "test" if len(missing) == 1 else "tests"
            why.append(f"{len(missing)} {tests} run 1 ran did not run ({_listed(missing)})")
        if skipped:
            tests = "test" if len(skipped) == 1 else "tests"
            why.append(f"skipped {len(skipped)} {tests} from run 1 ({_listed(skipped)})")
        if why:
            found.append((run, ", and ".join(why)))
    return found


def order(run: Mapping[str, Any]) -> str:
    seed = run.get("seed")
    return "as collected" if seed is None else f"shuffled, seed {seed}"
