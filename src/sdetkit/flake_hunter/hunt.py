"""Hunt flaky tests: rerun a test, classify its failures, and write replay capsules."""

from __future__ import annotations

import json
import math
import os
import random
import re
import shutil
import subprocess
import tempfile
import time
import uuid
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from sdetkit.gates.project_env import resolve_project_python

JsonObject = dict[str, Any]


DEFAULT_FLAKE_RUNS = 5


DEFAULT_PER_RUN_TIMEOUT = 60
TIMED_OUT = "test execution timed out"

# A pytest plugin that imports nothing of sdetkit, so it loads in the project's own interpreter
# too: it runs the collected tests in the order SDETKIT_FLAKE_ORDER names, `reversed` or
# `shuffled:<seed>`. Varying the hash seed alone never reorders the tests, so it never finds a
# test that needs another to run first. The first run keeps the collected order; the second
# reverses it, which puts every such pair the wrong way round; the others shuffle it. A string seed is hashed, so the order does
# not follow from the run seeds drawn from one generator.
ORDER_PLUGIN = "_sdetkit_flake_order"
ORDER_ENV = "SDETKIT_FLAKE_ORDER"
_ORDER_PLUGIN_SOURCE = f'''"""Written by sdetkit flake-hunter: run the tests in another order."""

import os
import random

import pytest


@pytest.hookimpl(trylast=True)
def pytest_collection_modifyitems(session, config, items):
    order = os.environ.get("{ORDER_ENV}", "")
    if order == "reversed":
        items.reverse()
    elif order.startswith("shuffled:"):
        random.Random("sdetkit-order-" + order.split(":", 1)[1]).shuffle(items)
'''


# Regex patterns to detect failure causes and test ids from pytest output
_FAILED_TEST_RE = re.compile(r"FAILED\s+([^\s:]+(?:::[^\s:]+)+)")


_ERROR_TEST_RE = re.compile(r"ERROR\s+([^\s:]+(?:::[^\s:]+)+)")


_RACE_KEYWORDS = (
    "timeout",
    "timed out",
    "deadline",
    "asyncio.exceptions.timeouterror",
    "timeouterror",
    "wait",
    "event not set",
)


_STATE_KEYWORDS = (
    "already exists",
    "duplicate",
    "address in use",
    "fileexistserror",
    "mock not called",
    "singleton",
    "fixture",
)


def _classify_cause(output: str) -> str:
    lower = output.lower()
    if any(k in lower for k in _RACE_KEYWORDS):
        return "TIMING_RACE"
    if any(k in lower for k in _STATE_KEYWORDS):
        return "STATE_POLLUTION"
    return "UNKNOWN"


def _extract_failures(stdout: str, stderr: str) -> list[str]:
    combined = f"{stdout}\n{stderr}"
    found: list[str] = []
    for match in _FAILED_TEST_RE.finditer(combined):
        test_id = match.group(1).strip()
        if test_id not in found:
            found.append(test_id)
    for match in _ERROR_TEST_RE.finditer(combined):
        test_id = match.group(1).strip()
        if test_id not in found:
            found.append(test_id)
    return found


def _compute_stats(durations: list[float]) -> dict[str, float]:
    if not durations:
        return {"min": 0.0, "max": 0.0, "mean": 0.0, "stddev": 0.0}
    n = len(durations)
    mean_val = sum(durations) / n
    variance = sum((x - mean_val) ** 2 for x in durations) / n if n > 1 else 0.0
    return {
        "min": round(min(durations), 4),
        "max": round(max(durations), 4),
        "mean": round(mean_val, 4),
        "stddev": round(math.sqrt(variance), 4),
    }


def _run_single_test_iteration(
    executable: str,
    args: list[str],
    *,
    cwd: Path,
    timeout: int,
    env_overrides: Mapping[str, str] | None = None,
) -> tuple[bool, float, str, str]:
    env = {
        k: v for k, v in os.environ.items() if k not in ("PYTEST_ADDOPTS", "PYTEST_XDIST_WORKER")
    }
    if env_overrides:
        env.update(env_overrides)

    cmd = [executable, "-m", "pytest", "-o", "addopts=", "-q", "--tb=short", *args]
    t0 = time.monotonic()
    try:
        proc = subprocess.run(
            cmd,
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
            env=env,
        )
        duration = time.monotonic() - t0
        return proc.returncode == 0, duration, proc.stdout, proc.stderr
    except subprocess.TimeoutExpired:
        duration = time.monotonic() - t0
        return False, duration, "", TIMED_OUT
    except OSError as err:
        duration = time.monotonic() - t0
        return False, duration, "", f"execution error: {err}"


def hunt_flakes(
    root: Path,
    target: str | Path | None = None,
    *,
    runs: int = DEFAULT_FLAKE_RUNS,
    shuffle: bool = True,
    seed: int | None = None,
    timeout: int = DEFAULT_PER_RUN_TIMEOUT,
    max_seconds: float | None = None,
    fail_fast: bool = False,
    extra_args: Sequence[str] = (),
) -> JsonObject:
    """Stress-test test targets over multiple iterations to detect and prove non-determinism."""

    target_args: list[str] = []
    if target:
        target_str = str(target)
        target_args.append(target_str)
    if extra_args:
        target_args.extend(extra_args)

    env = resolve_project_python(root)
    total_runs = max(2, min(runs, 100))
    rng = random.Random(seed if seed is not None else 42)
    plugin_dir = Path(tempfile.mkdtemp(prefix="sdetkit-flake-order-")) if shuffle else None
    try:
        return _hunt(root, target, target_args, env.executable, total_runs, rng, shuffle,
                     seed, timeout, max_seconds, fail_fast, plugin_dir)  # fmt: skip
    finally:
        if plugin_dir is not None:
            shutil.rmtree(plugin_dir, ignore_errors=True)


def _hunt(
    root: Path,
    target: str | Path | None,
    target_args: list[str],
    executable: str,
    total_runs: int,
    rng: random.Random,
    shuffle: bool,
    seed: int | None,
    timeout: int,
    max_seconds: float | None,
    fail_fast: bool,
    plugin_dir: Path | None,
) -> JsonObject:
    if plugin_dir is not None:
        (plugin_dir / f"{ORDER_PLUGIN}.py").write_text(_ORDER_PLUGIN_SOURCE, encoding="utf-8")
        target_args = ["-p", ORDER_PLUGIN, *target_args]

    durations: list[float] = []
    run_records: list[JsonObject] = []
    all_failing_tests: set[str] = set()
    start_time = time.monotonic()

    passed_count = 0
    failed_count = 0
    timed_out_count = 0

    for iteration in range(1, total_runs + 1):
        if max_seconds is not None and (time.monotonic() - start_time) > max_seconds:
            break

        current_seed = rng.randint(1, 1_000_000) if shuffle else (seed or 0)
        iter_env = {"PYTHONHASHSEED": str(current_seed)}
        order: str | None = None
        if plugin_dir is not None:
            # Run 1 as collected (the baseline), run 2 reversed, the rest shuffled.
            if iteration == 2:
                order = "reversed"
            elif iteration > 2:
                order = f"shuffled:{current_seed}"
            if order is not None:
                iter_env[ORDER_ENV] = order
            iter_env["PYTHONPATH"] = os.pathsep.join(
                [str(plugin_dir), *filter(None, [os.environ.get("PYTHONPATH")])]
            )

        passed, duration, out, err = _run_single_test_iteration(
            executable,
            target_args,
            cwd=root,
            timeout=timeout,
            env_overrides=iter_env,
        )
        durations.append(duration)

        failed_tests = _extract_failures(out, err)
        record: JsonObject = {
            "run": iteration,
            "passed": passed,
            "duration": round(duration, 4),
            "seed": current_seed,
            # The test order of this run (`reversed`, `shuffled:<seed>`, or None: as collected).
            "order": order,
            "failed_tests": failed_tests,
        }

        if not passed and err == TIMED_OUT:
            # A run that did not finish is neither a pass nor a failure, or a slow suite would
            # read as flaky or broken. Run 1, as collected, is what every other order is
            # compared with: when it does not finish, nothing can be, and the hunt stops. A
            # later run that does not finish while run 1 did hangs in its order: that is
            # non-determinism too, never "not counted".
            record["timed_out"] = True
            timed_out_count += 1
        elif passed:
            passed_count += 1
        else:
            failed_count += 1
            cause = _classify_cause(f"{out}\n{err}")
            record["cause"] = cause
            record["error_snippet"] = (err.strip() or out.strip())[-500:]
            all_failing_tests.update(failed_tests)

        run_records.append(record)

        if iteration == 1 and record.get("timed_out"):
            break
        if fail_fast and failed_count > 0 and passed_count > 0:
            break

    completed = passed_count + failed_count
    if completed == 0 or run_records[0].get("timed_out"):
        reason = (
            f"run 1 (as collected) did not finish within {timeout} s, so no other order was run"
            if run_records
            else "no runs completed within time limit"
        )
        return {
            "ok": True,
            "verdict": "not_run",
            "reason": reason,
            "runs_planned": total_runs,
            "runs_completed": 0,
            "timed_out_runs": timed_out_count,
            "passed_runs": 0,
            "failed_runs": 0,
            "flake_rate": 0.0,
            "duration_stats": _compute_stats([]),
            "flaky_tests": [],
            "failures": [],
            "runs": run_records,
            "reasons": [reason],
        }

    hung = [r for r in run_records if r.get("timed_out")]
    # If it failed some runs and passed other runs: PROVEN FLAKY!
    if passed_count > 0 and failed_count > 0:
        verdict = "flaky"
        ok = False
        flaky_tests = sorted(all_failing_tests) or [str(target or "test suite")]
        flake_rate = round((failed_count / completed) * 100.0, 1)
        reasons = [
            f"test non-determinism proven: {failed_count}/{completed} runs failed ({flake_rate}% flake rate)"
        ]
    elif failed_count == completed:
        verdict = "broken"
        ok = False
        flaky_tests = []
        flake_rate = 100.0
        reasons = [f"test consistently broken: failed all {completed} runs"]
    elif hung:
        # Every run that finished passed, and some did not finish: no failing test to name.
        verdict = "flaky"
        ok = False
        flaky_tests = []
        flake_rate = round(len(hung) / len(run_records) * 100.0, 1)
        reasons = [
            f"test non-determinism proven: {len(hung)}/{len(run_records)} runs did not finish "
            f"({flake_rate}% flake rate)"
        ]
    elif len(run_records) < total_runs:
        # The budget ended the hunt: "deterministic" means every planned run passed.
        verdict = "not_run"
        ok = True
        flaky_tests = []
        flake_rate = 0.0
        reasons = [
            f"the {float(max_seconds or 0):g}-s budget ran out after {len(run_records)} of "
            f"{total_runs} runs: every run that ran passed, the other orders were not run"
        ]
    else:
        verdict = "deterministic"
        ok = True
        flaky_tests = []
        flake_rate = 0.0
        reasons = [f"deterministic: passed all {completed} runs"]
    for run in hung:
        reasons.append(
            f"run {run['run']} ({run['order'] or 'as collected'}) did not finish within "
            f"{timeout} s, while run 1 (as collected) finished in {run_records[0]['duration']} s"
        )

    replay_cap_rel: str | None = None
    replay_cmd: str | None = None
    if failed_count > 0:
        try:
            failed_run = next(
                (r for r in run_records if not r.get("passed", True) and not r.get("timed_out")),
                None,
            )
            failing_node = (
                (failed_run.get("failed_tests") or [str(target or "all")])[0]
                if failed_run
                else str(target or "all")
            )
            failing_seed = int(failed_run.get("seed", 42)) if failed_run else 42
            resolved_root = root.resolve()
            cap_p = create_replay_capsule(
                resolved_root,
                node_id=failing_node,
                prng_seed=failing_seed,
            )
            replay_cap_rel = str(cap_p.relative_to(resolved_root)).replace("\\", "/")
            replay_cmd = f"sdetkit experimental replay {replay_cap_rel}"
        except Exception as exc:
            # Fallback if capsule generation fails; record none and continue reporting flake metrics
            replay_cap_rel = None
            replay_cmd = f"sdetkit hunt (capsule unavailable: {exc})"

    return {
        "ok": ok,
        "verdict": verdict,
        **({"reason": reasons[0]} if verdict == "not_run" else {}),
        "target": str(target) if target else "all",
        "runs_planned": total_runs,
        "runs_completed": completed,
        "timed_out_runs": timed_out_count,
        "passed_runs": passed_count,
        "failed_runs": failed_count,
        "flake_rate": flake_rate,
        "duration_stats": _compute_stats(durations),
        "flaky_tests": flaky_tests,
        "failures": [
            r for r in run_records if not r.get("passed", True) and not r.get("timed_out")
        ],
        "runs": run_records,
        "reasons": reasons,
        "replay_capsule": replay_cap_rel,
        "replay_cmd": replay_cmd,
    }


def render_markdown(payload: Mapping[str, Any]) -> str:
    verdict = payload.get("verdict", "unknown")
    completed = payload.get("runs_completed", 0)
    passed = payload.get("passed_runs", 0)
    failed = payload.get("failed_runs", 0)
    rate = payload.get("flake_rate", 0.0)
    stats = payload.get("duration_stats", {})
    target = payload.get("target", "all")

    if verdict == "deterministic":
        badge = "DETERMINISTIC PASS"
        symbol = "[OK]"
    elif verdict == "flaky":
        badge = "FLAKY (PROVEN NON-DETERMINISTIC)"
        symbol = "[FLAKE]"
    elif verdict == "broken":
        badge = "BROKEN (100% FAILURE)"
        symbol = "[FAIL]"
    else:
        badge = "NOT RUN"
        symbol = "[SKIP]"

    lines: list[str] = [
        f"### {symbol} Flake Hunter: {badge}",
        "",
        f"- **Target:** `{target}`",
        f"- **Completed Runs:** {completed} ({passed} passed, {failed} failed)",
        f"- **Flake Rate:** {rate}%",
        f"- **Duration:** min={stats.get('min', 0)}s, max={stats.get('max', 0)}s, mean={stats.get('mean', 0)}s, stddev={stats.get('stddev', 0)}s",
        "",
    ]

    flaky_tests = payload.get("flaky_tests", [])
    if flaky_tests:
        lines.append("#### Flaky Tests Detected")
        for test in flaky_tests:
            lines.append(f"- ` {test} `")
        lines.append("")

    stopped = [run for run in payload.get("runs") or [] if run.get("timed_out")]
    if stopped:
        lines.append("#### Runs That Did Not Finish")
        for run in stopped:
            order = run.get("order") or "as collected"
            lines.append(
                f"- **Run #{run.get('run')}** ({order}): stopped after {run.get('duration')}s"
            )
        lines.append("")

    failures = payload.get("failures", [])
    if failures:
        lines.append("#### Failure Log Details")
        for failure in failures[:5]:
            run_no = failure.get("run")
            cause = failure.get("cause", "UNKNOWN")
            snippet = failure.get("error_snippet", "").strip()
            lines.append(f"- **Run #{run_no}** (cause: `{cause}`):")
            if snippet:
                lines.append(f"  ```text\n  {snippet[:200]}\n  ```")
        lines.append("")

    return "\n".join(lines).strip() + "\n"


# =============================================================================
# Frontier 21: Deterministic Replay Capsules (sdetkit replay)
# =============================================================================

CAPSULE_SCHEMA_VERSION = "1.0"


DEFAULT_CAPSULES_DIR = ".sdetkit/capsules"


def create_replay_capsule(
    root: Path,
    *,
    node_id: str,
    prng_seed: int = 42,
    chaos_profile: Mapping[str, Any] | None = None,
    env_overrides: Mapping[str, str] | None = None,
    capsule_id: str | None = None,
) -> Path:
    """Write a portable pure-ASCII JSON capsule for deterministic test failure reproduction."""
    resolved_root = root.resolve()
    capsules_dir = resolved_root / DEFAULT_CAPSULES_DIR
    capsules_dir.mkdir(parents=True, exist_ok=True)

    cid = capsule_id or f"cap_{uuid.uuid4().hex[:8]}"
    if not cid.endswith(".json"):
        capsule_file = capsules_dir / f"{cid}.json"
    else:
        capsule_file = capsules_dir / cid

    rel_path = f"{DEFAULT_CAPSULES_DIR}/{capsule_file.name}"

    default_env = {
        "TZ": "UTC",
        "PYTHONHASHSEED": str(prng_seed),
    }
    if env_overrides:
        default_env.update(env_overrides)

    capsule_data = {
        "schema_version": CAPSULE_SCHEMA_VERSION,
        "node_id": node_id,
        "prng_seed": prng_seed,
        "chaos_profile": dict(chaos_profile or {}),
        "env_overrides": default_env,
        "replay_cmd": f"sdetkit experimental replay {rel_path}",
    }
    capsule_file.write_text(
        json.dumps(capsule_data, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    return capsule_file
