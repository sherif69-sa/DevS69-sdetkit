"""The `flakiness` lane: do the tests pass every time, in any order? (plan 2.2, 3.8)

It adds no checks of its own: it runs `sdetkit flake-hunter`, which runs the pytest suite
several times, the first as collected, the second reversed and the rest shuffled, each with
another hash seed. A test that fails in some runs and passes in others is one major finding
(`flakiness.flaky_test`), with the order of each run it failed in, so the lane reads `review`.
A suite that fails in every run, as collected too, is a blocker. Runs that do not finish in
their order while the first one did (stopped at the time limit; with a runner's own shuffle
also a non-zero exit with no failing test, or tests the first run ran left out) are one major
finding (`flakiness.does_not_finish`), with the command that replays the first of them. When
the first run, as collected, does not finish (with a runner's own shuffle also when every test
it reported skipped itself), or all shuffles skip every test or return no results without
timing out, the lane is `not_run`. It passes only when every
planned run finished and passed. A test suite
flake-hunter cannot run yet (not pytest) is `not_run` with the reason, never a pass. Go, CTest 4.1+, Rust on nightly, Maven,
Vitest, Jest and node --test (Node 26.1 and later) suites are reordered by their own runner
instead (shuffled.py), each run one tool run of the lane.
"""

from __future__ import annotations

import sys
import tempfile
from collections.abc import Callable, Mapping
from dataclasses import replace
from pathlib import Path
from typing import Any

from .. import lanes
from ..repo_model import RepoModel
from . import common

LANE_ID = "flakiness"
RUNS = 5
# Per run, and for the whole hunt.
RUN_TIMEOUT = 600
MAX_SECONDS = 1800
VERIFY = f"python -m sdetkit flake-hunter --runs {RUNS}"
_FIX = (
    "Make the test set up what it needs itself, with a fixture, instead of relying on a test "
    "that ran before it or on state another test left behind."
)
_UNFINISHED_FIX = (
    "Run the location command to replay that order and see where it stops: a test waits for "
    "something only another test sets up, or one leaves something behind (a thread, a lock, a "
    "server, a goroutine) that stops a later test or the run. Make each test set up and release "
    "what it needs itself."
)


def _hunt_command(runs: int) -> str:
    """flake-hunter as the lane runs it, from the project root: its first `runs` runs are the
    lane's first `runs`, in the same orders (the order seeds come from one fixed generator)."""

    return f"python -m sdetkit flake-hunter --repo-root . --runs {runs} --timeout {RUN_TIMEOUT}"


def _does_not_finish(
    unfinished: list[tuple[int, str, str]],
    total: int,
    first_seconds: float,
    command: str,
    verify: str,
) -> dict[str, Any]:
    """One major finding for the runs after the first that did not finish in their order, given
    as (run number, order, why); `command` replays the first of them."""

    named = ", ".join(f"run {number} ({order})" for number, order, _ in unfinished)
    baseline = (
        "some tests ran only in shuffled orders"
        if unfinished[0][0] == 1
        else f"as collected they finished in {first_seconds:.1f} s"
    )
    return lanes.build_finding(
        severity="major",
        location={"command": command},
        message=f"The tests did not finish in {len(unfinished)} of {total} runs: {named}; {baseline}",
        evidence="; ".join(f"run {number} ({order}): {why}" for number, order, why in unfinished),
        fix=_UNFINISHED_FIX,
        verify=verify,
        rule_id=f"{LANE_ID}.does_not_finish",
    )


def applies(model: RepoModel) -> bool:
    """The project has a test suite."""

    return bool(model.test_suites)


def _python_suite(model: RepoModel) -> bool:
    return any(suite.ecosystem == "python" for suite in model.test_suites)


def _location(root: Path, test: str) -> dict[str, Any]:
    """The test's file and `def` line, from its pytest id (`path::[Class::]name[params]`)."""

    path, _, rest = test.partition("::")
    name = rest.split("::")[-1].split("[")[0]
    try:
        lines = (root / path).read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError, ValueError):
        return {"command": f"{VERIFY} {test}"}
    for number, line in enumerate(lines, start=1):
        if line.lstrip().startswith((f"def {name}(", f"async def {name}(")):
            return {"file": path, "line": number}
    return {"file": path, "line": 1}


def _findings(root: Path, report: Mapping[str, Any]) -> list[dict[str, Any]]:
    runs = [run for run in report.get("runs") or [] if isinstance(run, Mapping)]
    completed = int(report.get("runs_completed") or len(runs))
    findings = []
    for test in report.get("flaky_tests") or []:
        failed = [run for run in runs if test in (run.get("failed_tests") or [])] or [
            run for run in runs if not run.get("passed")
        ]
        orders = ", ".join(
            f"run {run.get('run')} ({run.get('order') or 'as collected'})" for run in failed
        )
        causes = sorted({str(run.get("cause")) for run in failed if run.get("cause")})
        findings.append(
            lanes.build_finding(
                severity="major",
                location=_location(root, str(test)),
                message=f"{test} failed in {len(failed)} of {completed} runs and passed in the rest",
                evidence=f"failed in {orders}"
                + (f"; cause: {', '.join(causes)}" if causes else ""),
                fix=_FIX,
                verify=VERIFY,
                rule_id=f"{LANE_ID}.flaky_test",
            )
        )
    return findings


def _gradle(root: Path) -> bool:
    return (root / "build.gradle").is_file() or (root / "build.gradle.kts").is_file()


_ENGINES = {
    "cargo": "cargo test --shuffle-seed",
    "ctest": "ctest --schedule-random-seed",
    "go": "go test -shuffle",
    "maven": "Maven Surefire runOrder=random",
    "vitest": "vitest --sequence.shuffle",
    "jest": "jest --randomize",
    "node": "node --test-random-seed",
}


def _js_shuffle(root: Path) -> tuple[str, str]:
    """(the JavaScript runner to shuffle, "") or ("", why the suite cannot be shuffled)."""

    from ..js_tests import detect_runner
    from .shuffled import node_cannot_shuffle

    runner = detect_runner(root)
    if runner in ("vitest", "jest"):
        binary = root / "node_modules" / ".bin" / runner
        if binary.exists() or binary.with_suffix(".cmd").exists():
            return runner, ""
        return "", f"{runner} is not installed: install the project's packages (npm ci) first"
    if runner == "node":
        why = node_cannot_shuffle()
        return ("", why) if why else ("node", "")
    return "", "package.json names no test runner sdetkit knows (vitest, jest or node --test)"


def _shuffled_lane(
    runner: str, ctx: lanes.LaneContext, run_tests: Callable[..., dict[str, Any]] | None = None
) -> dict[str, Any]:
    """Go, Rust, Maven and the JavaScript runners reorder their own tests: the first run as
    collected, then fixed seeds."""

    from . import shuffled

    engine = common.engine(_ENGINES[runner])
    if run_tests is None:
        result = shuffled.run_shuffled(runner, ctx.root, ctx.evidence_dir / "runs")
    else:
        result = shuffled.run_shuffled(
            runner, ctx.root, ctx.evidence_dir / "runs", run_tests=run_tests
        )
    runs = result.tool_runs

    def replay(run: Mapping[str, Any], test: str = "") -> str:
        if runner in {"cargo", "ctest"} and run.get("command"):
            return str(run["command"])
        return shuffled.reproduce(runner, run.get("seed"), test)

    first = result.runs[0] if result.runs else {}
    as_collected = replay(first)
    blocked = [run for run in result.runs if run.get("environment_problem")]
    failures = [(run, run["build_failure"]) for run in result.runs if run.get("build_failure")]
    failures.extend(
        (run, test)
        for run in blocked
        for test, outcome in run.get("outcomes", {}).items()
        if outcome == "failed"
    )
    if failures:
        # Keep the failing build's replay command, but do not lose named failures
        # from sibling packages or other orders. They cannot establish flakiness.
        command = replay(failures[0][0])
        failures.extend(
            (run, test)
            for run in result.runs
            if not run.get("environment_problem")
            for test, outcome in run.get("outcomes", {}).items()
            if outcome == "failed" and not (runner == "go" and test.startswith("::"))
        )
        evidence = [f"Run {run['run']} {test}" for run, test in failures[:10]]
        if len(failures) > len(evidence):
            evidence.append(f"{len(failures) - len(evidence)} more failures in the run reports")
        finding = lanes.build_finding(
            severity="blocker",
            location={"command": command},
            message="The test run failed before it completed. Order dependence is unknown.",
            evidence=", ".join(evidence),
            fix="Fix the reported failures and complete the build before comparing orders.",
            verify=command,
            rule_id=f"{LANE_ID}.incomplete_run_failure",
        )
        return lanes.build_lane(
            lane=LANE_ID,
            status=lanes.FAILED,
            engine=engine,
            evidence_dir=ctx.evidence_dir,
            tool_runs=runs,
            findings=[finding],
            not_run_reason=shuffled.first_run_problem(failures[0][0]),
            setup_command=command,
        )
    problem = shuffled.first_run_problem(first) if first else "did not run"
    if problem:
        tail = str(first.get("output_tail") or "").strip()[-400:]
        if first.get("timed_out"):
            why = (f"The tests did not finish as collected within {shuffled.RUN_TIMEOUT} s: "
                   f"{as_collected} was stopped at that limit, so no other order could be "
                   "compared with them.")  # fmt: skip
        elif first.get("environment_problem"):
            why = f"Run 1 ({as_collected}, as collected) could not complete. {problem}"
        elif first.get("outcomes"):
            why = (f"Run 1 ({as_collected}, as collected) {problem}, so no other order could be "
                   f"compared with it; see the output: {tail}")  # fmt: skip
        else:
            why = f"No run finished with test results ({runner}); see the output: {tail}"
        return common.not_run(LANE_ID, ctx, engine, why, setup=as_collected, runs=runs)
    if not blocked and shuffled.no_other_order_ran(result):
        second = result.runs[1]
        command = replay(second)
        others = len(result.runs) - 2
        tail = str(second.get("output_tail") or "").strip()[-400:]
        if any(run.get("outcomes") for run in result.runs[1:]):
            why = (
                "Every shuffled run skipped all tests or reported no results. "
                "No order could be compared with run 1."
            )
        else:
            why = (f"No run in another order reported a test result ({command} exited with code "
                   f"{second.get('exit_code')}"
                   + (f", and the other {others} orders reported none either" if others else "")
                   + f"), so no order could be compared with run 1; see the output: {tail}")  # fmt: skip
        failed_first = sorted(
            test for test, state in first["outcomes"].items() if state == "failed"
        )
        if failed_first:
            why += " Failures in run 1: " + ", ".join(failed_first[:5])
        return common.not_run(LANE_ID, ctx, engine, why, setup=command, runs=runs)
    finished = result.finished
    flaky, always = shuffled.classify(result)
    findings: list[dict[str, Any]] = []
    for test, failed in flaky.items():
        # Filtering to the failing test removes the tests that may have triggered the failure.
        command = replay(failed[0])
        failed_in = {run["run"] for run in failed}
        passed_in_rest = all(run["outcomes"].get(test) == "passed"
                             for run in finished if run["run"] not in failed_in)  # fmt: skip
        findings.append(lanes.build_finding(
            severity="major",
            location={"command": command},
            message=f"{test} failed in {len(failed)} of {len(finished)} runs"
            + (" and passed in the rest" if passed_in_rest else ""),
            evidence="failed in " + ", ".join(f"run {r['run']} ({shuffled.order(r)})" for r in failed),
            fix=_FIX,
            verify=command,
            rule_id=f"{LANE_ID}.flaky_test",
        ))  # fmt: skip
    if always:
        findings.append(lanes.build_finding(
            severity="blocker",
            location={"command": replay(first, always[0])},
            message=f"{len(always)} test(s) failed in all {len(finished)} runs, as collected too",
            evidence=", ".join(always[:10]),
            fix="Fix the failing tests; project checks names them.",
            verify=replay(first, always[0]),
            rule_id=f"{LANE_ID}.always_fails",
        ))  # fmt: skip
    unfinished = shuffled.unfinished(result)
    if unfinished:
        command = replay(unfinished[0][0])
        named = [(int(run["run"]), shuffled.order(run), why) for run, why in unfinished]
        findings.append(_does_not_finish(named, len(result.runs),
                                         float(first.get("duration") or 0), command, command))  # fmt: skip
    if not findings and len(result.runs) < result.planned:
        return common.not_run(LANE_ID, ctx, engine,
                              f"Only {len(result.runs)} of the {result.planned} planned runs ran.",
                              setup=as_collected, runs=runs)  # fmt: skip
    gap = shuffled.cargo_order_problem(result) if runner == "cargo" else ""
    if runner == "ctest":
        from . import ctest

        gap = ctest.order_problem(result)
    setup = as_collected
    if blocked:
        gap = " ".join(
            f"Run {run['run']} ({shuffled.order(run)}) could not complete. {run['environment_problem']}"
            for run in blocked
        )
        setup = replay(blocked[0])
    if gap and not findings:
        return common.not_run(
            LANE_ID,
            ctx,
            engine,
            gap,
            setup=setup,
            runs=runs,
        )
    status = lanes.FAILED if always else lanes.LANE_REVIEW if findings else lanes.PASSED
    return lanes.build_lane(lane=LANE_ID, status=status, engine=engine,
                            evidence_dir=ctx.evidence_dir, tool_runs=runs, findings=findings,
                            not_run_reason=gap or None, setup_command=setup if gap else None)  # fmt: skip


def _ctest_lane(model: RepoModel, ctx: lanes.LaneContext) -> dict[str, Any]:
    from . import ctest

    engine = common.engine(_ENGINES["ctest"])
    selections, gap = ctest.selections(model)
    if gap:
        return common.not_run(
            LANE_ID, ctx, engine, gap, setup="Check the CTest selection and run ctest --version."
        )
    # Each CI invocation has its own arguments, identities, replay and evidence.
    # Never accept another invocation's XML, even when the evidence root is reused.
    ctx.evidence_dir.mkdir(parents=True, exist_ok=True)
    attempt = Path(tempfile.mkdtemp(prefix="ctest-", dir=ctx.evidence_dir))
    # CMake can leave both stale test inventories and compiled tests behind after
    # reconfiguration. Keep relative build names, but use a new, empty build root.
    with tempfile.TemporaryDirectory(dir=attempt, prefix="build-") as directory:
        workspace = Path(directory)
        build_runs, gap = ctest.prepare(model, workspace, attempt)
        if gap:
            return common.not_run(
                LANE_ID,
                ctx,
                engine,
                gap,
                runs=build_runs,
                setup="Check the CMake configure and build steps for each CTest directory.",
            )
        records = [
            _shuffled_lane(
                "ctest",
                replace(ctx, root=workspace, evidence_dir=attempt / f"selection-{i}"),
                ctest.runner(model.test_suites[0], command),
            )
            for i, command in enumerate(selections, 1)
        ]
    for record in records:
        for finding in record["findings"]:
            finding["fix"] += (
                " Rebuild in a clean directory before replaying this order, "
                "or run python -m sdetkit attack --lane flakiness."
            )
    return _combine_lanes(records, ctx, engine, build_runs)


def _combine_lanes(
    records: list[dict[str, Any]],
    ctx: lanes.LaneContext,
    engine: Mapping[str, Any],
    preparation: list[dict[str, Any]],
) -> dict[str, Any]:
    """One failed selection blocks. Every applicable selection must have run to pass."""

    priority = [lanes.FAILED, lanes.LANE_NOT_RUN, lanes.LANE_REVIEW, lanes.PASSED]
    return lanes.build_lane(
        lane=LANE_ID,
        status=min((r["status"] for r in records), key=priority.index),
        engine=engine,
        evidence_dir=ctx.evidence_dir,
        tool_runs=preparation + [run for r in records for run in r["tool_runs"]],
        findings=[f for r in records for f in r["findings"]],
        not_run_reason=" ".join(r["not_run_reason"] for r in records if r["not_run_reason"])
        or None,
        setup_command=" ".join(r["setup_command"] for r in records if r["setup_command"]) or None,
    )


def _cargo_lane(model: RepoModel, ctx: lanes.LaneContext) -> dict[str, Any]:
    from ..repo_model import cargo_manifest
    from . import cargo, shuffled

    engine = common.engine(_ENGINES["cargo"])
    suite = model.test_suites[0]
    setup = "Check the selected Cargo packages and run cargo metadata --offline --locked."
    try:
        manifest = cargo_manifest(ctx.root, suite)
    except (OSError, ValueError, RuntimeError) as exc:
        return common.not_run(LANE_ID, ctx, engine, f"Cannot read Cargo.toml: {exc}", setup=setup)
    if "workspace" not in manifest:
        if suite.rust_test_selection:
            why = (
                f"The CI uses {suite.rust_test_selection}. Shuffling plain cargo test "
                "cannot verify that selection."
            )
        elif len(model.test_suites) != 1 or suite.commands != (cargo.DEFAULT,):
            why = "Rust order checks need a single cargo test suite or a Cargo workspace."
        else:
            run_tests, why = shuffled.cargo_runner(ctx.root, suite, ctx.evidence_dir)
            if run_tests:
                return _shuffled_lane("cargo", ctx, run_tests)
        return common.not_run(LANE_ID, ctx, engine, why, setup=setup)

    if reason := cargo.selection_problem(model):
        return common.not_run(LANE_ID, ctx, engine, reason, setup=setup)
    toolchain, why = shuffled.cargo_toolchain()
    if why:
        return common.not_run(LANE_ID, ctx, engine, why, setup=setup)
    ctx.evidence_dir.mkdir(parents=True, exist_ok=True)
    attempt = Path(tempfile.mkdtemp(prefix="cargo-", dir=ctx.evidence_dir))
    runs, plans, reason = cargo.prepare(model, attempt, toolchain)
    if reason:
        return common.not_run(LANE_ID, ctx, engine, reason, setup=setup, runs=runs)
    records = []
    # Keep the logs and XML, but release the compiled dependency tree after the last seed.
    with tempfile.TemporaryDirectory(dir=attempt, prefix="build-") as build:
        for index, (command, inventory) in enumerate(plans.items(), 1):
            target = replace(ctx, evidence_dir=attempt / f"selection-{index}")
            run_tests, why = shuffled.cargo_runner(
                ctx.root, suite, Path(build), inventory=inventory, all_members=command == cargo.ALL
            )
            if run_tests:
                records.append(_shuffled_lane("cargo", target, run_tests))
            else:
                records.append(common.not_run(LANE_ID, target, engine, why, setup=setup))
    return _combine_lanes(records, ctx, engine, runs)


def run(model: RepoModel, ctx: lanes.LaneContext) -> dict[str, Any]:
    engine = common.engine("sdetkit flake-hunter")
    if not _python_suite(model):
        kinds = sorted({suite.ecosystem for suite in model.test_suites})
        if kinds == ["cpp"]:
            return _ctest_lane(model, ctx)
        js_runner, js_why = _js_shuffle(ctx.root) if "javascript_typescript" in kinds else ("", "")
        if js_runner:
            return _shuffled_lane(js_runner, ctx)
        if "go" in kinds and lanes.find_tool("go"):
            return _shuffled_lane("go", ctx)
        if "java" in kinds:
            from ..java_tests import detect_java_runner

            if detect_java_runner(ctx.root) == "maven" and lanes.find_tool("mvn"):
                return _shuffled_lane("maven", ctx)
        if kinds == ["rust"]:
            return _cargo_lane(model, ctx)
        reasons = []
        for kind in kinds:
            if kind == "go":
                reasons.append("go is not installed, so the Go tests cannot be shuffled")
            elif kind == "java" and _gradle(ctx.root):
                reasons.append("Gradle has no built-in test shuffle")
            elif kind == "java":
                reasons.append("mvn is not installed, so the Java tests cannot be shuffled")
            elif kind == "javascript_typescript":
                reasons.append(js_why)
            elif kind == "rust":
                reasons.append("Rust and other suites require separate order checks")
            else:
                reasons.append(f"{kind} suites are not reordered yet")
        return common.not_run(LANE_ID, ctx, engine, "; ".join(reasons) + ".")
    python = lanes.find_tool(sys.executable)
    if python is None:
        return common.not_run(LANE_ID, ctx, engine, "No Python interpreter to run flake-hunter.")
    # Replay capsules must outlive the private report directory.
    command = [
        python, "-m", "sdetkit", "flake-hunter", "--repo-root", str(ctx.root), "--runs", str(RUNS),
        "--timeout", str(RUN_TIMEOUT), "--max-seconds", str(MAX_SECONDS),
        "--capsule-dir", str(ctx.evidence_dir / "capsules"),
    ]  # fmt: skip
    tool_run, _, report = common.run_json_command(ctx, command, name="flake-hunter")
    if report is None:
        return common.not_run(
            LANE_ID,
            ctx,
            engine,
            f"flake-hunter wrote no report (exit code {tool_run['rc']}); see its output.",
            runs=[tool_run],
        )
    if isinstance(report.get("pytest"), Mapping):
        # How the runs ran the project's tests: the command, the test script's variables and
        # how many tests each run selected and deselected.
        tool_run["pytest"] = dict(report["pytest"])
    verdict = str(report.get("verdict"))
    runs = [run for run in report.get("runs") or [] if isinstance(run, Mapping)]
    check = _hunt_command(RUNS)
    if runs and runs[0].get("timed_out"):
        # The baseline: with no as-collected run, no other order can be judged.
        return common.not_run(
            LANE_ID,
            ctx,
            engine,
            f"The tests did not finish as collected within {RUN_TIMEOUT} s: run 1 was stopped "
            "at that limit, so no other order could be compared with them.",
            setup=check,
            runs=[tool_run],
        )
    findings: list[dict[str, Any]] = []
    if verdict == "flaky":
        findings = _findings(ctx.root, report)
    elif verdict == "broken":
        findings = [
            lanes.build_finding(
                severity="blocker",
                location={"command": VERIFY},
                message=f"The tests failed in all {report.get('runs_completed')} runs, "
                "as collected too",
                evidence="; ".join(str(r) for r in report.get("reasons") or []),
                fix="Fix the failing tests; project checks names them.",
                verify=VERIFY,
                rule_id=f"{LANE_ID}.always_fails",
            )
        ]
    elif verdict != "deterministic":
        reason = "; ".join(str(r) for r in report.get("reasons") or []) or verdict
        return common.not_run(
            LANE_ID,
            ctx,
            engine,
            f"flake-hunter did not finish its runs: {reason}",
            setup=check,
            runs=[tool_run],
        )
    # A run that did not finish after run 1 did hangs in its order: never "not counted".
    hung = [
        (int(run.get("run") or 0), str(run.get("order") or "as collected"),
         f"stopped at the {RUN_TIMEOUT}-s limit")
        for run in runs[1:]
        if run.get("timed_out")
    ]  # fmt: skip
    if hung:
        findings.append(
            _does_not_finish(
                hung,
                len(runs),
                float(runs[0].get("duration") or 0),
                _hunt_command(max(2, hung[0][0])),
                check,
            )
        )
    planned = int(report.get("runs_planned") or RUNS)
    if not findings and (verdict != "deterministic" or len(runs) < planned):
        reason = "; ".join(str(r) for r in report.get("reasons") or []) or verdict
        return common.not_run(
            LANE_ID,
            ctx,
            engine,
            f"flake-hunter ran {len(runs)} of its {planned} runs: {reason}",
            setup=check,
            runs=[tool_run],
        )
    # A deterministic label cannot turn an unsuccessful or incomplete run into a pass.
    if not findings and (
        tool_run["rc"] != 0
        or report.get("ok") is not True
        or report.get("runs_planned") != RUNS
        or report.get("runs_completed") != RUNS
        or len(runs) != RUNS
        or any(
            run.get("run") != number or run.get("passed") is not True or run.get("failed_tests")
            for number, run in enumerate(runs, start=1)
        )
    ):
        return common.not_run(
            LANE_ID,
            ctx,
            engine,
            f"flake-hunter did not confirm all {RUNS} runs passed (exit code {tool_run['rc']}).",
            setup=check,
            runs=[tool_run],
        )
    status = (
        lanes.FAILED if verdict == "broken" else lanes.LANE_REVIEW if findings else lanes.PASSED
    )
    return lanes.build_lane(
        lane=LANE_ID,
        status=status,
        engine=engine,
        evidence_dir=ctx.evidence_dir,
        tool_runs=[tool_run],
        findings=findings,
    )


LANE = lanes.Lane(id=LANE_ID, applies=applies, run=run)
