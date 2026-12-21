"""The `flakiness` lane: do the tests pass every time, in any order? (plan 2.2, 3.8)

It adds no checks of its own: it runs `sdetkit flake-hunter`, which runs the pytest suite
several times, the first as collected, the second reversed and the rest shuffled, each with
another hash seed. A test that fails in some runs and passes in others is one major finding
(`flakiness.flaky_test`), with the order of each run it failed in, so the lane reads `review`.
A suite that fails in every run, as collected too, is a blocker. A test suite flake-hunter
cannot run yet (not pytest) is `not_run` with the reason, never a pass. Go, Maven, Vitest, Jest
and node --test (Node 26.1 and later) suites are reordered by their own runner instead (shuffled.py).
"""

from __future__ import annotations

import json
import sys
from collections.abc import Mapping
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


# Why a suite cannot be reordered yet, by ecosystem.
_NO_SHUFFLE = {
    "rust": "cargo test shuffles only on a nightly toolchain (-Z unstable-options --shuffle)",
}


def _gradle(root: Path) -> bool:
    return (root / "build.gradle").is_file() or (root / "build.gradle.kts").is_file()


_ENGINES = {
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


def _shuffled_lane(runner: str, ctx: lanes.LaneContext) -> dict[str, Any]:
    """Go, Maven and the JavaScript runners reorder their own tests: the first run as
    collected, then fixed seeds."""

    from . import shuffled

    engine = common.engine(_ENGINES[runner])
    result = shuffled.run_shuffled(runner, ctx.root, ctx.evidence_dir / "runs")
    finished = result.finished
    if not finished:
        tail = (result.runs[0].get("output_tail") or "").strip()[-400:] if result.runs else ""
        return common.not_run(LANE_ID, ctx, engine,
                              f"No run finished with test results ({runner}); see the output: {tail}")  # fmt: skip
    flaky, always = shuffled.classify(result)
    findings: list[dict[str, Any]] = []
    for test, failed in flaky.items():
        first = failed[0]
        findings.append(lanes.build_finding(
            severity="major",
            location={"command": shuffled.reproduce(runner, first.get("seed"), test)},
            message=f"{test} failed in {len(failed)} of {len(finished)} runs and passed in the rest",
            evidence="failed in " + ", ".join(f"run {r['run']} ({shuffled.order(r)})" for r in failed),
            fix=_FIX,
            verify=shuffled.reproduce(runner, first.get("seed"), test),
            rule_id=f"{LANE_ID}.flaky_test",
        ))  # fmt: skip
    if always:
        findings.append(lanes.build_finding(
            severity="blocker",
            location={"command": shuffled.reproduce(runner, None, always[0])},
            message=f"{len(always)} test(s) failed in all {len(finished)} runs, as collected too",
            evidence=", ".join(always[:10]),
            fix="Fix the failing tests; project checks names them.",
            verify=shuffled.reproduce(runner, None, always[0]),
            rule_id=f"{LANE_ID}.always_fails",
        ))  # fmt: skip
    status = lanes.FAILED if always else lanes.LANE_REVIEW if flaky else lanes.PASSED
    return lanes.build_lane(lane=LANE_ID, status=status, engine=engine,
                            evidence_dir=ctx.evidence_dir, tool_runs=[], findings=findings)  # fmt: skip


def run(model: RepoModel, ctx: lanes.LaneContext) -> dict[str, Any]:
    engine = common.engine("sdetkit flake-hunter")
    if not _python_suite(model):
        kinds = sorted({suite.ecosystem for suite in model.test_suites})
        js_runner, js_why = _js_shuffle(ctx.root) if "javascript_typescript" in kinds else ("", "")
        if js_runner:
            return _shuffled_lane(js_runner, ctx)
        if "go" in kinds and lanes.find_tool("go"):
            return _shuffled_lane("go", ctx)
        if "java" in kinds:
            from ..java_tests import detect_java_runner

            if detect_java_runner(ctx.root) == "maven" and lanes.find_tool("mvn"):
                return _shuffled_lane("maven", ctx)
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
            else:
                reasons.append(_NO_SHUFFLE.get(kind, f"{kind} suites are not reordered yet"))
        return common.not_run(LANE_ID, ctx, engine, "; ".join(reasons) + ".")
    python = lanes.find_tool(sys.executable)
    if python is None:
        return common.not_run(LANE_ID, ctx, engine, "No Python interpreter to run flake-hunter.")
    out = ctx.evidence_dir / "flake-hunter.json"
    # A failing run's replay capsule stays with the lane's evidence, out of the project.
    command = [python, "-m", "sdetkit", "flake-hunter", "--repo-root", str(ctx.root),
               "--runs", str(RUNS), "--timeout", str(RUN_TIMEOUT),
               "--max-seconds", str(MAX_SECONDS), "--format", "json",
               "--out", str(out), "--capsule-dir", str(ctx.evidence_dir / "capsules")]  # fmt: skip
    tool_run = lanes.run_tool(
        command, cwd=ctx.root, evidence_dir=ctx.evidence_dir, name="flake-hunter",
        interpreter=python,
    )  # fmt: skip
    try:
        report = json.loads(Path(out).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        report = None
    if not isinstance(report, Mapping):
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
    if verdict == "flaky":
        status, findings = lanes.LANE_REVIEW, _findings(ctx.root, report)
    elif verdict == "broken":
        status = lanes.FAILED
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
    elif verdict == "deterministic":
        status, findings = lanes.PASSED, []
    else:
        reason = "; ".join(str(r) for r in report.get("reasons") or []) or verdict
        return common.not_run(
            LANE_ID, ctx, engine, f"flake-hunter did not finish a run: {reason}", runs=[tool_run]
        )
    timed_out = int(report.get("timed_out_runs") or 0)
    if timed_out:
        findings.append(
            lanes.build_finding(
                severity="minor",
                location={"command": VERIFY},
                message=f"{timed_out} of {RUNS} runs did not finish within {RUN_TIMEOUT} s and "
                "were not counted",
                evidence="; ".join(str(r) for r in report.get("reasons") or []),
                fix="Run the verify command with a longer --timeout.",
                verify=VERIFY,
                rule_id=f"{LANE_ID}.time_limit",
            )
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
