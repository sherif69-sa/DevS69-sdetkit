"""Hunt flaky tests: rerun a test, classify its failures, and write replay capsules."""

from __future__ import annotations

import json
import locale
import math
import os
import random
import re
import shlex
import shutil
import subprocess
import tempfile
import time
import uuid
from collections.abc import Mapping, Sequence
from importlib import resources
from pathlib import Path
from typing import Any

from sdetkit.gates.gate_config import (
    ProjectPytest,
    StepPlan,
    load_gate_config,
    plan_pytest,
    project_pytest,
)
from sdetkit.gates.project_env import resolve_project_python
from sdetkit.repo_model import build_repo_model
from sdetkit.state_dir import project_state_dir

JsonObject = dict[str, Any]


DEFAULT_FLAKE_RUNS = 5


DEFAULT_PER_RUN_TIMEOUT = 60
TIMED_OUT = "test execution timed out"

# The pytest plugin in every run (order_plugin.py, loaded by this name from a temporary folder,
# so it loads in the project's own interpreter too). Varying the hash seed alone never reorders
# the tests, so it never finds a test that needs another to run first: the plugin runs the
# collected tests in the order SDETKIT_FLAKE_ORDER names. The first run keeps the collected
# order; the second reverses it, which puts every such pair the wrong way round; the others
# shuffle it. It also leaves out the options that would hide a flaky test, counts a failure a
# rerun plugin hid as a failure, and writes what each run selected and ran to
# SDETKIT_FLAKE_RECORD. The two names are order_plugin.py's.
ORDER_PLUGIN = "_sdetkit_flake_order"
ORDER_ENV = "SDETKIT_FLAKE_ORDER"
RECORD_ENV = "SDETKIT_FLAKE_RECORD"
# Added to the project's own pytest command in every run. `-p no:randomly` keeps
# pytest-randomly, installed or named in addopts, from shuffling the tests first; with it, a
# project whose `required_plugins` lists pytest-randomly would stop every run ("Missing required
# plugins"), so that check is off. `-rfE` and `--color=no` replace the project's report options
# (`-rxXs`, `--color=yes`), which would leave the `FAILED <id>` lines that name a failing test
# out of the output or colour them.
_RUN_ARGS = ("-p", "no:randomly", "-o", "required_plugins=", "-p", ORDER_PLUGIN, "--tb=short",
             "-rfE", "--color=no")  # fmt: skip
# Set by whoever runs sdetkit, not by the project: sdetkit's own CI sets PYTEST_ADDOPTS="-n auto".
_CALLERS_OWN = ("PYTEST_ADDOPTS", "PYTEST_XDIST_WORKER")
# Plugins a run never loads through PYTEST_PLUGINS: they rerun a failing test until it passes,
# or reorder or distribute the tests.
_HIDING_PLUGINS = frozenset(
    {
        "pytest_rerunfailures",
        "flaky",
        "pytest_retry",
        "pytest_randomly",
        "random_order",
        "pytest_random_order",
        "xdist",
    }
)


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


def run_environment(
    script_env: Mapping[str, str],
    *,
    plugin_dir: Path,
    seed: int,
    order: str | None,
    record: Path,
) -> dict[str, str]:
    """The environment of one flake-hunter run: the caller's, the variables the project's test
    script exports, then flake-hunter's own, which neither replaces.

    The caller's PYTEST_ADDOPTS is left out: it is not the project's. The script's stays, and the
    order plugin leaves out what in it would hide a flaky test. PYTEST_PLUGINS never loads a
    plugin that reruns, reorders or distributes the tests. The script's PYTHONPATH follows the
    order plugin's folder, and each run keeps its own PYTHONHASHSEED.
    """

    env = {name: value for name, value in os.environ.items() if name not in _CALLERS_OWN}
    env.update(script_env)
    plugins = [name.strip() for name in env.pop("PYTEST_PLUGINS", "").split(",")]
    kept = [name for name in plugins if name and name.split(".")[0] not in _HIDING_PLUGINS]
    if kept:
        env["PYTEST_PLUGINS"] = ",".join(kept)
    path = script_env.get("PYTHONPATH", os.environ.get("PYTHONPATH", ""))
    env["PYTHONPATH"] = os.pathsep.join([str(plugin_dir), *filter(None, [path])])
    env["PYTHONHASHSEED"] = str(seed)
    env[ORDER_ENV] = order or ""
    env[RECORD_ENV] = str(record)
    return env


class _NotJudged(Exception):
    """A run the hunt cannot count, for the reason given: the hunt reads not_run."""


def _order_plugin_source() -> str:
    return resources.files("sdetkit.flake_hunter").joinpath("order_plugin.py").read_text("utf-8")


def _tests(count: int) -> str:
    return f"{count} test" if count == 1 else f"{count} tests"


def _in_collected_order(selected: Sequence[str], collected: Sequence[str]) -> bool:
    """Every selected test in the order pytest collected it: no plugin reordered them."""

    remaining = iter(collected)
    return all(nodeid in remaining for nodeid in selected)


class _ProjectRuns:
    """flake-hunter's runs of the project's tests: gate fast's pytest command (the project's
    interpreter, arguments and test-script environment) with the order plugin, run again past a
    collection error as gate fast does, its input from /dev/null.

    Each finished run is checked against the record the order plugin wrote: it ran at least one
    test, selected the tests in their collected order or in run 1's, and ran them in the order
    flake-hunter set. Otherwise ``run`` raises `_NotJudged`.
    """

    def __init__(
        self,
        project: ProjectPytest,
        target_args: Sequence[str],
        *,
        root: Path,
        plugin_dir: Path,
        timeout: int,
    ) -> None:
        self.project = project
        self.target_args = list(target_args)
        self.root = root
        self.plugin_dir = plugin_dir
        self.timeout = timeout
        self.first_selected: list[str] | None = None
        self.records: list[JsonObject] = []

    def command(self) -> list[str]:
        return self.project.command(*_RUN_ARGS, *self.target_args)

    def describe(self) -> JsonObject:
        """How the runs ran pytest: the command, the test script's variables (names only), and
        how many tests each run selected and deselected."""

        return {
            "command": self.command(),
            "env_from": self.project.env_from,
            "env": sorted(self.project.env),
            "runs": [
                {key: record[key] for key in ("run", "order", "selected", "deselected")}
                for record in self.records
                if "selected" in record
            ],
        }

    def run(
        self, iteration: int, order: str | None, seed: int
    ) -> tuple[bool, float, str, str, JsonObject]:
        record = self.plugin_dir / f"run-{iteration}.json"
        passed, duration, out, err, rc = self._once(order, seed, record)
        again = None if err == TIMED_OUT else self.project.past_collection_errors(f"{out}\n{err}")
        if again is not None:
            # A loading error stopped every test: run the rest, as gate fast does.
            self.project = again
            passed, duration, out, err, rc = self._once(order, seed, record)
        entry: JsonObject = {"run": iteration, "order": order, "seed": seed, "rc": rc}
        self.records.append(entry)
        if err == TIMED_OUT:
            entry["timed_out"] = True
            return passed, duration, out, err, {}
        written = _read_record(record)
        facts = self._judge(entry, rc, written)
        entry.update(facts)
        if written is not None and (written["failed"] or written["hidden"]):
            # Tests failed, whatever exit code a plugin or hook gave pytest (exit 0 with
            # pytest-custom_exit_code's --suppress-tests-failed-exit-code): no pass.
            passed = False
        return passed, duration, out, err, facts

    def _once(
        self, order: str | None, seed: int, record: Path
    ) -> tuple[bool, float, str, str, int | None]:
        env = run_environment(
            self.project.env, plugin_dir=self.plugin_dir, seed=seed, order=order, record=record
        )
        record.unlink(missing_ok=True)
        t0 = time.monotonic()
        try:
            proc = subprocess.run(
                self.command(),
                cwd=self.root,
                env=env,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=self.timeout,
                check=False,
            )
        except subprocess.TimeoutExpired:
            return False, time.monotonic() - t0, "", TIMED_OUT, None
        except OSError as err:
            return False, time.monotonic() - t0, "", f"execution error: {err}", None
        return (
            proc.returncode == 0,
            time.monotonic() - t0,
            _decoded(proc.stdout),
            _decoded(proc.stderr),
            proc.returncode,
        )

    def _judge(self, entry: JsonObject, rc: int | None, record: JsonObject | None) -> JsonObject:
        run = f"run {entry['run']} ({entry['order'] or 'as collected'})"
        order_unknown = "the test order could not be controlled"
        if record is None:
            if rc == 5:
                raise _NotJudged("no test ran: pytest collected no test")
            if rc == 0:
                raise _NotJudged(f"{order_unknown}: {run} passed without the order plugin")
            # pytest stopped before it ran any test (exit 2, 3 or 4): a failed run, as before.
            return {}
        selected, planned = list(record["selected"]), list(record["planned"])
        executed, deselected = list(record["executed"]), int(record["deselected"])
        facts: JsonObject = {
            "selected": len(selected),
            "deselected": deselected,
            "removed_options": list(record["removed"]),
        }
        if record["hidden"]:
            # Failed, then passed when a rerun plugin ran them again: failures of this run.
            facts["hidden_by_rerun"] = list(record["hidden"])
        ran = record["passed"] or record["failed"] or record["hidden"]
        if not ran and rc in (0, 5):
            # A run that tested nothing is never a pass.
            raise _NotJudged(
                "no test ran: "
                + (
                    f"pytest selected {_tests(len(selected))} and none passed or failed"
                    if selected
                    else f"the pytest options deselected {_tests(deselected)} and selected none"
                    if deselected
                    else "pytest collected no test"
                )
            )
        if self.first_selected is None:
            self.first_selected = selected
        elif selected != self.first_selected and not _in_collected_order(
            selected, record["collected"]
        ):
            raise _NotJudged(
                f"{order_unknown}: {run} selected the tests in another order than in run 1, "
                "so a plugin reorders them"
            )
        expected = {None: selected, "reversed": selected[::-1]}.get(entry["order"], planned)
        stopped = rc != 0 and executed == planned[: len(executed)]
        if planned != expected or (executed != planned and not stopped):
            raise _NotJudged(
                f"{order_unknown}: {run} ran the tests in another order than flake-hunter set"
            )
        return facts


def _decoded(output: bytes) -> str:
    """A run's output as text: UTF-8, or else the locale's encoding, in which the project's
    interpreter writes to a pipe on Windows (cp1252), so a test named with a non-ASCII letter
    keeps its name. Bytes neither reads are replaced, never an error."""

    try:
        return output.decode("utf-8")
    except UnicodeDecodeError:
        return output.decode(locale.getpreferredencoding(False), errors="replace")


def _read_record(path: Path) -> JsonObject | None:
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return record if isinstance(record, dict) else None


def _not_judged(reason: str, total_runs: int, runs: _ProjectRuns) -> JsonObject:
    return {
        "ok": True,
        "verdict": "not_run",
        "reason": reason,
        "runs_planned": total_runs,
        "runs_completed": 0,
        "timed_out_runs": sum(1 for record in runs.records if record.get("timed_out")),
        "passed_runs": 0,
        "failed_runs": 0,
        "flake_rate": 0.0,
        "duration_stats": _compute_stats([]),
        "flaky_tests": [],
        "failures": [],
        "runs": runs.records,
        "reasons": [reason],
    }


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
    capsule_dir: Path | None = None,
    workspace_only: bool = False,
) -> JsonObject:
    """Stress-test test targets over multiple iterations to detect and prove non-determinism.

    Each run is the project's own pytest run, as gate fast runs it: the project's interpreter,
    the gate's pytest arguments (``[tool.sdetkit.gate] pytest_args``, else ``-q``), the project's
    addopts and the variables its test script exports. ``target`` and ``extra_args`` replace the
    gate's arguments (after ``-q``). A failing run's replay capsule goes to ``capsule_dir``, by
    default the project's folder in the user's cache, never into the project.
    When comparing workspaces independently, workspace_only excludes their
    sibling runs from automatic collection. Explicit selections take precedence.
    """

    target_args: list[str] = []
    if target:
        target_str = str(target)
        target_args.append(target_str)
    if extra_args:
        target_args.extend(extra_args)

    env = resolve_project_python(root)
    # A target, or pytest arguments of the caller's own, name the tests in place of the gate's
    # selection, as gate fast's --pytest-args does.
    plan = (
        StepPlan(("-q",))
        if target_args
        else plan_pytest(
            root,
            load_gate_config(root),
            None,
            False,
            force=True,
            model=build_repo_model(root) if workspace_only else None,
        )
    )
    total_runs = max(2, min(runs, 100))
    rng = random.Random(seed if seed is not None else 42)
    plugin_dir = Path(tempfile.mkdtemp(prefix="sdetkit-flake-order-"))
    try:
        (plugin_dir / f"{ORDER_PLUGIN}.py").write_text(_order_plugin_source(), encoding="utf-8")
        project_runs = _ProjectRuns(project_pytest(root, env.executable, plan), target_args,
                                    root=root, plugin_dir=plugin_dir, timeout=timeout)  # fmt: skip
        try:
            payload = _hunt(root, target, project_runs, total_runs, rng, shuffle,
                            seed, timeout, max_seconds, fail_fast, capsule_dir)  # fmt: skip
        except _NotJudged as stop:
            payload = _not_judged(str(stop), total_runs, project_runs)
        payload["pytest"] = project_runs.describe()
        if workspace_only and not target_args:
            payload["target"] = "workspace"
        return payload
    finally:
        shutil.rmtree(plugin_dir, ignore_errors=True)


def _hunt(
    root: Path,
    target: str | Path | None,
    project_runs: _ProjectRuns,
    total_runs: int,
    rng: random.Random,
    shuffle: bool,
    seed: int | None,
    timeout: int,
    max_seconds: float | None,
    fail_fast: bool,
    capsule_dir: Path | None,
) -> JsonObject:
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
        order: str | None = None
        if shuffle:
            # Run 1 as collected (the baseline), run 2 reversed, the rest shuffled.
            if iteration == 2:
                order = "reversed"
            elif iteration > 2:
                order = f"shuffled:{current_seed}"

        passed, duration, out, err, facts = project_runs.run(iteration, order, current_seed)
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
            # How many tests it selected and deselected, and the options left out of it.
            **facts,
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

    replay_cap: str | None = None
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
            # Outside the project: a capsule in the checkout made the next attack see a change.
            cap_p = create_replay_capsule(
                root.resolve(),
                node_id=failing_node,
                prng_seed=failing_seed,
                capsule_dir=capsule_dir,
            )
            replay_cap = str(cap_p)
            replay_cmd = replay_command(cap_p)
        except Exception as exc:
            # Fallback if capsule generation fails; record none and continue reporting flake metrics
            replay_cap = None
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
        "replay_capsule": replay_cap,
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


# Where capsules were written before, inside the project: `sdetkit experimental replay` still
# reads them.
LEGACY_CAPSULES_DIR = ".sdetkit/capsules"


def project_capsules_dir(root: Path) -> Path:
    """Where a project's replay capsules go by default: its folder in the user's cache
    (`sdetkit.state_dir`), never the project, so the next check does not see a changed tree."""

    return project_state_dir(root) / "capsules"


def replay_command(capsule: Path) -> str:
    """The command that replays ``capsule``, by its absolute path."""

    return f"sdetkit experimental replay {shlex.quote(str(capsule))}"


def create_replay_capsule(
    root: Path,
    *,
    node_id: str,
    prng_seed: int = 42,
    chaos_profile: Mapping[str, Any] | None = None,
    env_overrides: Mapping[str, str] | None = None,
    capsule_id: str | None = None,
    capsule_dir: Path | None = None,
) -> Path:
    """Write a portable pure-ASCII JSON capsule for deterministic test failure reproduction,
    to ``capsule_dir``, by default `project_capsules_dir(root)`."""
    capsules_dir = Path(capsule_dir) if capsule_dir is not None else project_capsules_dir(root)
    capsules_dir.mkdir(parents=True, exist_ok=True)

    cid = capsule_id or f"cap_{uuid.uuid4().hex[:8]}"
    if not cid.endswith(".json"):
        capsule_file = capsules_dir / f"{cid}.json"
    else:
        capsule_file = capsules_dir / cid
    capsule_file = capsule_file.resolve()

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
        "replay_cmd": replay_command(capsule_file),
    }
    capsule_file.write_text(
        json.dumps(capsule_data, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    return capsule_file
