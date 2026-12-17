"""Cockpit, radar and scan: 360-degree quality intelligence, real-time radar, and watch mode."""

from __future__ import annotations

import argparse
import contextlib
import html
import io
import json
import os
import shutil
import subprocess
import sys
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from sdetkit import auto_fix, doctor, mcp_server
from sdetkit.gates.project_env import resolve_project_python
from sdetkit.state_dir import project_state_dir
from sdetkit.verdict import (
    NO_SHIP,
    NOT_RUN,
    REVIEW,
    SHIP,
    build_verdict,
    combine_verdicts,
    normalize_decision,
    verdict_from_output,
)

SCHEMA_VERSION = "sdetkit.cockpit.v1"
TREND_SCHEMA_VERSION = "sdetkit.trend.v1"
# Within the project's state folder in the user's cache (sdetkit.state_dir), not the project.
DEFAULT_TRENDS_STORE = Path("trends.jsonl")
JsonObject = dict[str, Any]

AGENT_TEMPLATE_CLAUDE = """# SDETKit Agent Instructions for Claude Code

## Verification Protocol
Before committing code or opening a pull request, run the native SDETKit verification:

1. **Verify Change (Zero Test Regression):**
   ```bash
   python -m sdetkit verify change --working-tree
   ```
   Or invoke the MCP tool `verify_change`. Ensure status is `VERIFIED`.

2. **Fast Quality Gate:**
   ```bash
   python -m sdetkit gate fast
   ```
   Or invoke the MCP tool `gate_fast`. Ensure verdict is `SHIP`.

3. **Assertion Mutation Coverage:**
   ```bash
   python -m sdetkit verify change --working-tree --mutate
   ```
   Or invoke the MCP tool `verify_change` with `mutate` set. A mutant that survives is a changed line no test checks: write the test that checks it.

4. **After Every Fix:**
   ```bash
   python -m sdetkit gate fast
   ```
   Run the gate again after you fix what it reports (formatting, lint, types, tests). Only `SHIP` is a pass: `NOT_RUN` means a check did not run.
"""

AGENT_TEMPLATE_GENERIC = """# AGENTS.md - Quality and Verification Rules for AI Coding Agents

All AI coding assistants (Gemini, Claude, Cursor, Codex) working in this repository MUST follow these invariants:

1. **Gate Fast First:**
   Before finalizing any turn, execute:
   ```bash
   python -m sdetkit gate fast
   ```
   All checks (lint, format, types, tests) must be green (`SHIP`).

2. **Verify Change Invariant:**
   Never remove, empty, or skip existing tests. Verify your working tree:
   ```bash
   python -m sdetkit verify change --working-tree
   ```

3. **No Drift After A Fix:**
   Do not introduce whitespace, formatting or lint drift. After every fix, run the gate again:
   ```bash
   python -m sdetkit gate fast
   ```

4. **MCP Super-Bridge:**
   When connected via Model Context Protocol, utilize `verify_change`, `gate_fast`, `doctor`, `diagnose_failure`, and `hunt_flakes`.
"""

AGENT_MCP_JSON = """{
  "mcpServers": {
    "sdetkit": {
      "command": "python",
      "args": ["-m", "sdetkit", "mcp"]
    }
  }
}
"""


def _safe_git(args: list[str], *, cwd: Path, timeout: int = 5) -> str:
    if shutil.which("git") is None:
        return ""
    try:
        proc = subprocess.run(
            ["git", *args],
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        if proc.returncode == 0:
            return proc.stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        # Best-effort helper: failure to query git status returns empty string.
        return ""
    return ""


def gather_workspace_intel(root: Path) -> JsonObject:
    branch = _safe_git(["branch", "--show-current"], cwd=root) or "detached"
    commit = _safe_git(["rev-parse", "--short", "HEAD"], cwd=root) or "unknown"
    status_raw = _safe_git(["status", "--porcelain"], cwd=root)
    status_lines = status_raw.splitlines() if status_raw else []

    modified = [line[3:].strip() for line in status_lines if line.startswith((" M", "M "))]
    untracked = [line[3:].strip() for line in status_lines if line.startswith("??")]
    staged = [line[3:].strip() for line in status_lines if line[:1] in ("A", "M", "D", "R")]

    env = resolve_project_python(root)
    surfaces: list[str] = []
    if (root / "pyproject.toml").is_file() or (root / "setup.py").is_file():
        surfaces.append("Python")
    if (root / "package.json").is_file():
        surfaces.append("JavaScript/TypeScript")
    if (root / "go.mod").is_file():
        surfaces.append("Go")
    if (root / "pom.xml").is_file() or (root / "build.gradle").is_file():
        surfaces.append("Java")
    if (root / "Cargo.toml").is_file():
        surfaces.append("Rust")
    if (root / "CMakeLists.txt").is_file() or (root / "Makefile").is_file():
        surfaces.append("C/C++")

    return {
        "repo_name": root.name,
        "branch": branch,
        "commit": commit,
        "dirty": bool(status_lines),
        "modified_count": len(modified),
        "untracked_count": len(untracked),
        "staged_count": len(staged),
        "python_executable": env.executable,
        "python_version": f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}",
        "surfaces": surfaces or ["Generic"],
    }


def _doctor_not_run(reason: str) -> JsonObject:
    return {"ok": False, "ran": False, "error": reason}


def _run_doctor_payload(root: Path) -> JsonObject:
    """Doctor's JSON report, or a `ran: False` record when doctor produced no report.

    A doctor that cannot run never reads as healthy: the caller reports it as not run.
    """
    buf = io.StringIO()
    err_buf = io.StringIO()
    orig_cwd = os.getcwd()
    try:
        os.chdir(root)
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(err_buf):
            doctor.main(["--checkup", "--format", "json", "--ascii"])
        raw = buf.getvalue()
        if not raw:
            return _doctor_not_run("doctor printed no report")
        data: object = json.loads(raw)
        if isinstance(data, dict):
            return dict(data)
        return _doctor_not_run("doctor report is not a JSON object")
    except Exception as exc:
        # Doctor crashed or printed something other than JSON: record why it did not run.
        return _doctor_not_run(f"{type(exc).__name__}: {exc}")
    finally:
        os.chdir(orig_cwd)


def _doctor_summary(doc_payload: JsonObject) -> tuple[str, float | None]:
    """(status, score) from a doctor payload; status is pass, needs_attention or not_run."""
    if doc_payload.get("ran") is False:
        return "not_run", None
    findings = (doc_payload.get("judgment") or {}).get("findings", [])
    raw_score = doc_payload.get("score")
    score = (
        float(raw_score)
        if isinstance(raw_score, (int, float)) and not isinstance(raw_score, bool)
        else None
    )
    status = "pass" if doc_payload.get("ok") is True and not findings else "needs_attention"
    return status, score


def _run_security_check(root: Path) -> tuple[bool | None, int | None]:
    """(clean, new findings) from `security check`, or (None, None) when it cannot run."""
    buf = io.StringIO()
    err_buf = io.StringIO()
    try:
        from sdetkit.gates import security_gate

        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(err_buf):
            rc = security_gate.main(["check", "--format", "json", "--root", str(root)])
        raw = buf.getvalue()
        data: object = json.loads(raw) if raw else None
        if isinstance(data, dict):
            new_findings: list[Any] = data.get("new_findings", [])
            return (rc == 0 and len(new_findings) == 0, len(new_findings))
        return (None, None)
    except Exception:
        # The scan crashed or printed something other than JSON: it did not run, so it
        # proves nothing about the repository either way.
        return (None, None)


MUTATION_NOT_RUN_REASON = (
    "mutation runs inside verify change --mutate; run it against a base to fill this panel"
)


def _run_gate_fast(root: Path) -> JsonObject:
    """The shared verdict of `gate fast` on root: the project's own lint, format, types and tests.

    A gate that cannot run, or prints no verdict, reads NOT_RUN: it proves nothing.
    """
    rerun = f"sdetkit gate fast --root {root}"
    buf = io.StringIO()
    err_buf = io.StringIO()
    try:
        from sdetkit.gates import gate

        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(err_buf):
            gate.main(["fast", "--root", str(root), "--format", "json"])
    except (Exception, SystemExit) as exc:
        # The gate crashed or exited before writing its report: record why it did not run.
        return build_verdict(
            source="gate fast",
            decision=NOT_RUN,
            reasons=[f"gate fast did not run: {type(exc).__name__}: {exc}"],
            next_action=rerun,
        )
    verdict = verdict_from_output(buf.getvalue())
    if verdict is None:
        return build_verdict(
            source="gate fast",
            decision=NOT_RUN,
            reasons=["gate fast printed no verdict"],
            next_action=rerun,
        )
    return verdict


def _gate_fast_recommendation(gate_verdict: JsonObject) -> str:
    decision = normalize_decision(gate_verdict.get("decision"))
    reasons = "; ".join(str(r) for r in gate_verdict.get("reasons") or []) or "no reason given"
    action = str(gate_verdict.get("next_action") or "").strip() or "sdetkit gate fast"
    return f"gate fast read {decision} ({reasons}). Next: {action}"


def capture_telemetry_snapshot(
    root: Path,
    *,
    store_path: Path | None = None,
    custom_metrics: JsonObject | None = None,
) -> JsonObject:
    """Capture a point-in-time quality and reliability snapshot of the workspace."""
    from sdetkit.flake_hunter import list_quarantine

    resolved_root = root.resolve()
    doc_payload = _run_doctor_payload(resolved_root)
    doc_findings = (doc_payload.get("judgment") or {}).get("findings", [])
    # Doctor's own score; None when doctor did not run or reported no score.
    _doc_status, doc_score = _doctor_summary(doc_payload)

    fix_evidence = auto_fix.diagnose_evidence(root=resolved_root, timeout=15)
    clean_tree = bool(fix_evidence.get("clean", True))

    quarantine_count = int(list_quarantine(resolved_root).get("active_count", 0))

    # None unless a mutation report records a score: an unmeasured score is not a number.
    mutation_score: float | None = None
    mut_file = resolved_root / ".sdetkit" / "mutation_report.json"
    if mut_file.is_file():
        try:
            m_data = json.loads(mut_file.read_text(encoding="utf-8"))
            raw_mutation = m_data.get("score_pct") if isinstance(m_data, dict) else None
            if isinstance(raw_mutation, (int, float)) and not isinstance(raw_mutation, bool):
                mutation_score = float(raw_mutation)
        except (json.JSONDecodeError, OSError):
            mutation_score = None

    commit_sha = _safe_git(["rev-parse", "--short", "HEAD"], cwd=resolved_root) or "HEAD"
    branch_name = _safe_git(["rev-parse", "--abbrev-ref", "HEAD"], cwd=resolved_root) or "main"
    now_ts = time.time()
    iso_str = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now_ts))

    snapshot: JsonObject = {
        "timestamp": round(now_ts, 3),
        "iso_timestamp": iso_str,
        "commit": commit_sha,
        "branch": branch_name,
        "doctor_score_pct": doc_score,
        "doctor_findings_count": len(doc_findings),
        "quarantine_count": quarantine_count,
        "mutation_score_pct": mutation_score,
        "mcp_tools_count": len(mcp_server.TOOLS),
        "clean_tree": clean_tree,
    }
    if custom_metrics:
        snapshot.update(custom_metrics)

    target_store = (
        store_path if store_path else (project_state_dir(resolved_root) / DEFAULT_TRENDS_STORE)
    )
    target_store.parent.mkdir(parents=True, exist_ok=True)
    with target_store.open("a", encoding="utf-8") as f:
        f.write(json.dumps(snapshot, separators=(",", ":")) + "\n")

    return snapshot


FINOPS_SCHEMA_VERSION = "sdetkit.finops.v1"
DEFAULT_CI_RUNNER_COST_PER_MIN_USD = 0.008
DEFAULT_ENGINEER_HOURLY_RATE_USD = 75.0
DEFAULT_FINOPS_LEDGER = ".sdetkit/finops_ledger.jsonl"


def load_finops_rates_from_policy(
    root: Path,
    default_ci_rate: float = DEFAULT_CI_RUNNER_COST_PER_MIN_USD,
    default_dev_rate: float = DEFAULT_ENGINEER_HOURLY_RATE_USD,
) -> tuple[float, float]:
    policy_path = root / ".sdetkit-policy.toml"
    if policy_path.is_file():
        try:
            from . import _toml

            data = _toml.loads(policy_path.read_text(encoding="utf-8"))
            finops_cfg = data.get("finops", {})
            ci_rate = float(finops_cfg.get("ci_runner_cost_per_minute_usd", default_ci_rate))
            dev_rate = float(finops_cfg.get("engineer_hourly_rate_usd", default_dev_rate))
            return (ci_rate, dev_rate)
        except (OSError, ValueError, KeyError):
            # Policy file missing, invalid TOML syntax, or unreadable; fall back to defaults.
            pass
    return (default_ci_rate, default_dev_rate)


def compute_finops_report(
    root: Path,
    *,
    days: int = 30,
    ci_runner_cost_per_minute: float | None = None,
    engineer_hourly_rate: float | None = None,
    ledger_path: Path | None = None,
) -> JsonObject:
    resolved_root = root.resolve()
    pol_ci_rate, pol_dev_rate = load_finops_rates_from_policy(resolved_root)
    ci_rate = ci_runner_cost_per_minute if ci_runner_cost_per_minute is not None else pol_ci_rate
    dev_rate = engineer_hourly_rate if engineer_hourly_rate is not None else pol_dev_rate

    target_ledger = ledger_path if ledger_path else (resolved_root / DEFAULT_FINOPS_LEDGER)
    ledger_entries: list[JsonObject] = []
    if target_ledger.is_file():
        try:
            for line in target_ledger.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if line:
                    ledger_entries.append(json.loads(line))
        except (json.JSONDecodeError, OSError):
            ledger_entries = []

    now_ts = time.time()
    cutoff_ts = now_ts - (days * 86400) if days > 0 else 0.0
    filtered_entries = [e for e in ledger_entries if float(e.get("timestamp", 0.0)) >= cutoff_ts]
    if not filtered_entries and ledger_entries:
        filtered_entries = ledger_entries

    avoided_seconds = sum(float(e.get("avoided_compute_seconds", 0.0)) for e in filtered_entries)
    cached_tests = sum(int(e.get("cached_tests_count", 0)) for e in filtered_entries)
    executed_tests = sum(int(e.get("active_tests_count", 0)) for e in filtered_entries)
    executed_known = any("active_tests_count" in e for e in filtered_entries)
    total_evaluated_runs = len(filtered_entries)

    cache_file = resolved_root / ".sdetkit" / "test_cache.json"
    if not filtered_entries and cache_file.is_file():
        # Without a ledger, only the cache manifest's measured savings from its last run
        # count. Its closure hashes list known tests, not cache hits, so they are not used.
        try:
            cdata = json.loads(cache_file.read_text(encoding="utf-8"))
            sec_in_cache = float(cdata.get("avoided_duration_sec", 0.0))
            if sec_in_cache > 0.0:
                avoided_seconds = sec_in_cache
                total_evaluated_runs = 1
        except (json.JSONDecodeError, OSError, ValueError, TypeError, AttributeError):
            # Cache file corrupted or unreadable: it records no savings.
            pass

    avoided_minutes = round(avoided_seconds / 60.0, 2)
    ci_saved_usd = round(avoided_minutes * ci_rate, 2)
    dev_hours_saved = round(avoided_seconds / 3600.0, 3)
    dev_saved_usd = round(dev_hours_saved * dev_rate, 2)
    total_roi_usd = round(ci_saved_usd + dev_saved_usd, 2)
    # Hits over all tests the ledger saw; unknown (None) when it never recorded executed tests.
    hit_rate: float | None = None
    if executed_known and cached_tests + executed_tests > 0:
        hit_rate = round(cached_tests / (cached_tests + executed_tests) * 100.0, 1)

    return {
        "schema_version": FINOPS_SCHEMA_VERSION,
        "window_days": days,
        "ci_runner_cost_per_minute_usd": round(ci_rate, 4),
        "engineer_hourly_rate_usd": round(dev_rate, 2),
        "avoided_compute_seconds": round(avoided_seconds, 2),
        "avoided_compute_minutes": avoided_minutes,
        "ci_spend_saved_usd": ci_saved_usd,
        "developer_hours_saved": dev_hours_saved,
        "developer_productivity_saved_usd": dev_saved_usd,
        "total_finops_roi_usd": total_roi_usd,
        "cache_hit_rate_pct": hit_rate,
        "total_cached_tests": cached_tests,
        "total_runs_evaluated": total_evaluated_runs,
    }


def render_finops_markdown(report: JsonObject) -> str:
    roi = float(report.get("total_finops_roi_usd", 0.0))
    ci_saved = float(report.get("ci_spend_saved_usd", 0.0))
    dev_saved = float(report.get("developer_productivity_saved_usd", 0.0))
    avoided_min = float(report.get("avoided_compute_minutes", 0.0))
    dev_hrs = float(report.get("developer_hours_saved", 0.0))
    ci_rate = float(report.get("ci_runner_cost_per_minute_usd", DEFAULT_CI_RUNNER_COST_PER_MIN_USD))
    dev_rate = float(report.get("engineer_hourly_rate_usd", DEFAULT_ENGINEER_HOURLY_RATE_USD))
    raw_hit_rate = report.get("cache_hit_rate_pct")
    hit_rate = "not measured" if raw_hit_rate is None else f"{float(raw_hit_rate)}%"
    cached_tests = int(report.get("total_cached_tests", 0))

    lines = [
        f"### [FINOPS: ${roi:.2f} SAVED] SDETKit CI Compute & FinOps Savings Ledger",
        "",
        f"- **Total FinOps ROI**: `${roi:.2f}` net savings",
        f"- **Avoided CI Compute**: `{avoided_min:.1f} minutes` (`${ci_saved:.2f}` at `${ci_rate:.3f}`/min)",
        f"- **Developer Wait Time Saved**: `{dev_hrs:.3f} hours` (`${dev_saved:.2f}` at `${dev_rate:.2f}`/hr)",
        f"- **Cache Hit Rate**: `{hit_rate}` ({cached_tests} cached test runs avoided)",
        "",
        "#### FinOps Ledger Breakdown",
        "| Cost Dimension | Avoided Metric | Unit Rate | Dollars Saved |",
        "| :--- | :--- | :--- | :--- |",
        f"| **CI Runner Compute** | `{avoided_min:.1f} min` | `${ci_rate:.3f}/min` | `${ci_saved:.2f}` |",
        f"| **Developer Productivity** | `{dev_hrs:.3f} hrs` | `${dev_rate:.2f}/hr` | `${dev_saved:.2f}` |",
        f"| **Total Net FinOps ROI** | - | - | **`${roi:.2f}`** |",
    ]
    return "\n".join(lines).strip() + "\n"


def render_finops_text(report: JsonObject) -> str:
    roi = float(report.get("total_finops_roi_usd", 0.0))
    ci_saved = float(report.get("ci_spend_saved_usd", 0.0))
    dev_saved = float(report.get("developer_productivity_saved_usd", 0.0))
    avoided_min = float(report.get("avoided_compute_minutes", 0.0))
    dev_hrs = float(report.get("developer_hours_saved", 0.0))
    return (
        f"SDETKit FinOps Ledger: total_roi=${roi:.2f} "
        f"ci_saved=${ci_saved:.2f} ({avoided_min:.1f}m) "
        f"dev_saved=${dev_saved:.2f} ({dev_hrs:.3f}h)\n"
    )


def _snapshot_metric(snapshot: JsonObject, key: str) -> float | None:
    value = snapshot.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _snapshot_delta(first: JsonObject, latest: JsonObject, key: str) -> float | None:
    start = _snapshot_metric(first, key)
    end = _snapshot_metric(latest, key)
    if start is None or end is None:
        return None
    return round(end - start, 2)


def _pct_text(value: object) -> str:
    return "not measured" if value is None else f"{value}%"


def _delta_text(value: object, suffix: str = "") -> str:
    if value is None or isinstance(value, bool) or not isinstance(value, (int, float)):
        return "n/a"
    return f"{value:+}{suffix}"


def compute_trend_report(
    root: Path,
    *,
    days: int = 30,
    store_path: Path | None = None,
) -> JsonObject:
    """Compute reliability velocity indices, drift trajectories, and telemetry trends."""
    resolved_root = root.resolve()
    target_store = (
        store_path if store_path else (project_state_dir(resolved_root) / DEFAULT_TRENDS_STORE)
    )

    snapshots: list[JsonObject] = []
    if target_store.is_file():
        try:
            for line in target_store.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if line:
                    snapshots.append(json.loads(line))
        except (json.JSONDecodeError, OSError):
            snapshots = []

    if not snapshots:
        initial = capture_telemetry_snapshot(resolved_root, store_path=target_store)
        snapshots = [initial]

    now_ts = time.time()
    cutoff_ts = now_ts - (days * 86400) if days > 0 else 0.0
    filtered = [s for s in snapshots if float(s.get("timestamp", 0.0)) >= cutoff_ts]
    if not filtered:
        filtered = snapshots[-10:] if len(snapshots) >= 10 else snapshots

    first = filtered[0]
    latest = filtered[-1]

    # A delta needs both ends measured; an unmeasured end gives None, never a guess.
    health_delta = _snapshot_delta(first, latest, "doctor_score_pct")
    quarantine_delta = int(latest.get("quarantine_count", 0)) - int(
        first.get("quarantine_count", 0)
    )
    mutation_delta = _snapshot_delta(first, latest, "mutation_score_pct")
    mcp_delta = int(latest.get("mcp_tools_count", len(mcp_server.TOOLS))) - int(
        first.get("mcp_tools_count", len(mcp_server.TOOLS))
    )

    if (
        (health_delta is not None and health_delta < -5.0)
        or quarantine_delta > 2
        or (mutation_delta is not None and mutation_delta < -5.0)
    ):
        direction = "DEGRADING"
    elif (
        (health_delta or 0.0) > 0.0
        or quarantine_delta < 0
        or (mutation_delta or 0.0) > 0.0
        or mcp_delta > 0
    ):
        direction = "IMPROVING"
    else:
        direction = "STABLE"

    # RVI weights: doctor 40, mutation 35, quarantine 15, clean tree 10. A component the
    # latest snapshot did not measure is left out and the rest are re-weighted, so a
    # missing score neither props up nor drags down the index.
    components: list[tuple[str, float, float]] = []
    doctor_now = _snapshot_metric(latest, "doctor_score_pct")
    if doctor_now is not None:
        components.append(("doctor", 0.40, doctor_now))
    mutation_now = _snapshot_metric(latest, "mutation_score_pct")
    if mutation_now is not None:
        components.append(("mutation", 0.35, mutation_now))
    components.append(
        ("quarantine", 0.15, max(0.0, 100.0 - (10.0 * float(latest.get("quarantine_count", 0)))))
    )
    components.append(("clean_tree", 0.10, 100.0 if latest.get("clean_tree", True) else 0.0))
    base_rvi = sum(weight * value for _, weight, value in components) / sum(
        weight for _, weight, _ in components
    )
    if direction == "IMPROVING":
        base_rvi = min(100.0, base_rvi + 3.0)
    elif direction == "DEGRADING":
        base_rvi = max(0.0, base_rvi - 10.0)
    rvi_score = round(max(0.0, min(100.0, base_rvi)), 1)

    insights: list[str] = []
    if quarantine_delta < 0:
        insights.append(f"Flake reduction: {abs(quarantine_delta)} quarantined tests graduated")
    elif quarantine_delta > 0:
        insights.append(f"Quarantine growth: {quarantine_delta} new flaky tests isolated")
    else:
        insights.append(
            f"Quarantine stable: {latest.get('quarantine_count', 0)} active tests isolated"
        )

    if mutation_delta is None:
        insights.append("Mutation score not measured: no mutation report recorded")
    elif mutation_delta > 0:
        insights.append(f"Mutation score improved by +{mutation_delta}%")
    elif mutation_delta < 0:
        insights.append(f"Mutation score degraded by {mutation_delta}%")

    if mcp_delta > 0:
        insights.append(f"Agent super-bridge capabilities expanded by +{mcp_delta} tools")

    finops_data = compute_finops_report(resolved_root, days=days)

    return {
        "schema_version": TREND_SCHEMA_VERSION,
        "window_days": days,
        "snapshots_evaluated": len(filtered),
        "total_snapshots_stored": len(snapshots),
        "reliability_velocity_index": rvi_score,
        "rvi_components": [name for name, _, _ in components],
        "velocity_direction": direction,
        "latest_snapshot": latest,
        "initial_snapshot": first,
        "deltas": {
            "doctor_health_delta": health_delta,
            "quarantine_delta": quarantine_delta,
            "mutation_score_delta": mutation_delta,
            "mcp_tools_delta": mcp_delta,
        },
        "insights": insights,
        "finops": finops_data,
    }


def render_trend_markdown(report: JsonObject) -> str:
    rvi = report.get("reliability_velocity_index", "n/a")
    direction = report.get("velocity_direction", "STABLE")
    days = report.get("window_days", 30)
    evaluated = report.get("snapshots_evaluated", 1)
    latest = report.get("latest_snapshot", {})
    first = report.get("initial_snapshot", {})
    deltas = report.get("deltas", {})
    insights = report.get("insights", [])
    mutation_delta = deltas.get("mutation_score_delta")
    if mutation_delta is None:
        mutation_status = "NOT_MEASURED"
    else:
        mutation_status = "IMPROVING" if mutation_delta >= 0 else "DEGRADING"

    lines = [
        f"### [RVI: {rvi}/100 ({direction})] SDETKit Release Reliability & Drift Trend Radar",
        "",
        f"- **Reliability Velocity Index (RVI)**: `{rvi}/100` (`{direction}` over {days}-day window)",
        f"- **Telemetry Sample**: `{evaluated} snapshots` evaluated",
        f"- **Doctor Health Trajectory**: `{_pct_text(latest.get('doctor_score_pct'))}` (Delta: `{_delta_text(deltas.get('doctor_health_delta'), '%')}`)",
        f"- **Active Quarantine**: `{latest.get('quarantine_count', 0)} tests` (Delta: `{deltas.get('quarantine_delta', 0):+}`)",
        f"- **Mutation Coverage**: `{_pct_text(latest.get('mutation_score_pct'))}` (Delta: `{_delta_text(mutation_delta, '%')}`)",
        f"- **Native Agent Tools**: `{latest.get('mcp_tools_count', 'n/a')} tools` (Delta: `{deltas.get('mcp_tools_delta', 0):+}`)",
        "",
        "#### Reliability Metric Velocity Matrix",
        "| Metric Dimension | Baseline | Current Value | Trajectory Delta | Velocity Status |",
        "| :--- | :--- | :--- | :--- | :--- |",
        f"| **Doctor Health Score** | `{_pct_text(first.get('doctor_score_pct'))}` | `{_pct_text(latest.get('doctor_score_pct'))}` | `{_delta_text(deltas.get('doctor_health_delta'), '%')}` | `{direction}` |",
        f"| **Quarantine Count** | `{first.get('quarantine_count', 0)}` | `{latest.get('quarantine_count', 0)}` | `{deltas.get('quarantine_delta', 0):+}` | `{'IMPROVING' if deltas.get('quarantine_delta', 0) <= 0 else 'DEGRADING'}` |",
        f"| **Mutation Score** | `{_pct_text(first.get('mutation_score_pct'))}` | `{_pct_text(latest.get('mutation_score_pct'))}` | `{_delta_text(mutation_delta, '%')}` | `{mutation_status}` |",
        f"| **Agent MCP Tools** | `{first.get('mcp_tools_count', 'n/a')}` | `{latest.get('mcp_tools_count', 'n/a')}` | `{deltas.get('mcp_tools_delta', 0):+}` | `EXPANDING` |",
        "",
        "#### Key Trajectory Insights",
    ]
    for insight in insights:
        lines.append(f"- {insight}")

    if "finops" in report and isinstance(report["finops"], dict):
        lines.append("")
        lines.append(render_finops_markdown(report["finops"]))

    return "\n".join(lines).strip() + "\n"


def trend_main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="sdetkit trend",
        description="Release reliability telemetry, drift trend radar, and velocity index.",
    )
    parser.add_argument(
        "--repo-root",
        "--root",
        "-r",
        dest="repo_root",
        default=".",
        help="Root directory of the repository (default: current dir)",
    )
    parser.add_argument(
        "--days",
        type=int,
        default=30,
        help="Lookback window in days (default: 30)",
    )
    parser.add_argument(
        "--capture",
        action="store_true",
        help="Capture a new telemetry snapshot before generating report",
    )
    parser.add_argument(
        "--store",
        default=None,
        help="Path to trends telemetry JSONL file (default: .sdetkit/trends.jsonl)",
    )
    parser.add_argument(
        "--finops",
        action="store_true",
        help="Generate FinOps CI compute and cost savings ledger",
    )
    parser.add_argument(
        "--ci-rate",
        type=float,
        default=None,
        help="CI runner cost per minute in USD (default: 0.008 or from .sdetkit-policy.toml)",
    )
    parser.add_argument(
        "--dev-rate",
        type=float,
        default=None,
        help="Developer hourly rate in USD (default: 75.0 or from .sdetkit-policy.toml)",
    )
    parser.add_argument(
        "--format",
        choices=["md", "markdown", "json", "text"],
        default="md",
        help="Report output format (default: md)",
    )
    parser.add_argument(
        "--out",
        default=None,
        help="Path to write trend report output",
    )
    parser.add_argument(
        "--summary-out",
        default=None,
        help="Path to write Markdown summary output",
    )

    args = parser.parse_args(argv if argv is not None else sys.argv[1:])
    root = Path(args.repo_root).resolve()
    store_p = Path(args.store).resolve() if args.store else None

    if args.capture:
        capture_telemetry_snapshot(root, store_path=store_p)

    if args.finops:
        finops_rep = compute_finops_report(
            root,
            days=args.days,
            ci_runner_cost_per_minute=args.ci_rate,
            engineer_hourly_rate=args.dev_rate,
        )
        if args.format == "json":
            output = json.dumps(finops_rep, indent=2) + "\n"
        elif args.format == "text":
            output = render_finops_text(finops_rep)
        else:
            output = render_finops_markdown(finops_rep)

        if args.out:
            out_p = Path(args.out).resolve()
            out_p.parent.mkdir(parents=True, exist_ok=True)
            out_p.write_text(output, encoding="utf-8")

        if args.summary_out:
            sm_p = Path(args.summary_out).resolve()
            sm_p.parent.mkdir(parents=True, exist_ok=True)
            sm_p.write_text(render_finops_markdown(finops_rep), encoding="utf-8")

        sys.stdout.write(output)
        return 0

    report = compute_trend_report(root, days=args.days, store_path=store_p)

    if args.format == "json":
        output = json.dumps(report, indent=2) + "\n"
    elif args.format in ("md", "markdown"):
        output = render_trend_markdown(report)
    else:
        output = render_trend_markdown(report)

    if args.out:
        out_p = Path(args.out).resolve()
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(output, encoding="utf-8")

    if args.summary_out:
        sm_p = Path(args.summary_out).resolve()
        sm_p.parent.mkdir(parents=True, exist_ok=True)
        sm_p.write_text(render_trend_markdown(report), encoding="utf-8")

    sys.stdout.write(output)
    return 0 if report.get("velocity_direction") != "DEGRADING" else 1


def run_radar_checks(
    root: Path, *, scan: bool = False, live: bool = False, timeout: int = 30
) -> JsonObject:
    intel = gather_workspace_intel(root)

    # 1. Doctor inspection
    doc_payload = _run_doctor_payload(root)
    doc_status, doc_score_value = _doctor_summary(doc_payload)
    doc_score = None if doc_score_value is None else f"{round(doc_score_value)}%"

    # 1b. The project's own checks: gate fast runs its lint, format, types and tests. The
    # verdict can never be looser than this one.
    gate_verdict = _run_gate_fast(root)
    gate_decision = normalize_decision(gate_verdict.get("decision"))

    # 2. Auto-fix working tree diagnostics
    fix_evidence = auto_fix.diagnose_evidence(root=root, timeout=timeout)
    safe_to_fix = bool(fix_evidence.get("safe_to_auto_fix", False))
    drift_classification = str(fix_evidence.get("classification", "CLEAN"))
    clean_tree = bool(fix_evidence.get("clean", True))

    # 3. Native MCP Server readiness
    mcp_tools = [t["name"] for t in mcp_server.TOOLS]

    # 4. Mutation testing does not run here: say so rather than show an engine as active.
    mutation_info: JsonObject = {"status": "not_run", "not_run_reason": MUTATION_NOT_RUN_REASON}

    # 5. Security & secrets scan: only with --scan. Without it, security is reported as
    # not scanned (clean=None), never as clean.
    security_clean: bool | None = None
    security_findings_count: int | None = None
    if scan:
        security_clean, security_findings_count = _run_security_check(root)

    # 6. Overall verdict synthesis: blocking findings first, then checks that could not
    # run, then what needs a person's review.
    not_run: list[str] = []
    if doc_status == "not_run":
        not_run.append(f"doctor ({doc_payload.get('error', 'no report')})")
    if scan and security_clean is None:
        not_run.append("security scan")

    if security_clean is False:
        overall_verdict = "NO_SHIP"
        recommendation = (
            f"Security gate flagged {security_findings_count} findings. Run: sdetkit security"
        )
    elif not_run:
        overall_verdict = "NOT_RUN"
        recommendation = f"Could not run: {', '.join(not_run)}. Run each directly to see why."
    elif not clean_tree and not safe_to_fix:
        overall_verdict = "REVIEW"
        recommendation = f"Working tree requires developer review: {drift_classification}"
    elif not clean_tree and safe_to_fix:
        # auto-fix also marks a clean tree safe_to_auto_fix; only real drift needs a fix.
        overall_verdict = "REVIEW"
        recommendation = f"Safe mechanical drift detected ({drift_classification}). Run: sdetkit auto-fix --apply"
    elif doc_status != "pass":
        overall_verdict = "REVIEW"
        recommendation = "Doctor detected health issues. Run: sdetkit doctor"
    else:
        overall_verdict = "SHIP"
        recommendation = "Every check that ran passed."
        if not scan:
            recommendation += " Security was not scanned: run with --scan."

    # The verdict is the most severe of gate fast's and the checks above.
    own_verdict = overall_verdict
    own_recommendation = recommendation
    combined = combine_verdicts(
        "cockpit",
        [gate_verdict, build_verdict(source="cockpit", decision=own_verdict)],
    )
    overall_verdict = str(combined["decision"])
    if overall_verdict != own_verdict:
        recommendation = _gate_fast_recommendation(gate_verdict)
    elif gate_decision == own_verdict and gate_decision != SHIP:
        recommendation = f"{own_recommendation} Also: {_gate_fast_recommendation(gate_verdict)}"
    reasons = [f"gate fast: {reason}" for reason in gate_verdict.get("reasons") or []]
    if not reasons:
        reasons.append(f"gate fast: {gate_decision}")
    if own_verdict != SHIP:
        reasons.append(f"cockpit: {own_recommendation}")
    verdict_record = build_verdict(
        source="cockpit",
        decision=overall_verdict,
        reasons=reasons,
        next_action=recommendation,
        evidence={"gate_fast": gate_decision},
    )

    # Health score calculation (out of 100). A check that could not run costs the same
    # as one that failed, so the score never reads 100 next to a verdict other than SHIP.
    score_val = 100
    if gate_decision in (NO_SHIP, NOT_RUN):
        score_val -= 50
    elif gate_decision == REVIEW:
        score_val -= 15
    if not clean_tree:
        score_val -= 10
    if doc_status != "pass":
        score_val -= 15
    if scan and security_clean is not True:
        score_val -= 30
    score_val = max(0, min(100, score_val))

    # 6. Trend telemetry & Reliability Velocity Index
    trend_data = compute_trend_report(root, days=30)
    raw_rvi = trend_data.get("reliability_velocity_index")

    doctor_info: JsonObject = {"score": doc_score, "status": doc_status}
    if doc_status == "not_run":
        doctor_info["error"] = doc_payload.get("error", "no report")

    return {
        "schema_version": SCHEMA_VERSION,
        "scan_mode": scan,
        "score": f"{score_val}/100",
        "score_value": score_val,
        "workspace": intel,
        "doctor": doctor_info,
        "gate_fast": {
            "decision": gate_decision,
            "reasons": [str(reason) for reason in gate_verdict.get("reasons") or []],
            "next_action": str(gate_verdict.get("next_action") or ""),
        },
        "remediation": {
            "clean_tree": clean_tree,
            "safe_to_auto_fix": safe_to_fix,
            "classification": drift_classification,
        },
        "security": {
            "scanned": scan,
            "clean": security_clean,
            "findings_count": security_findings_count,
        },
        "mutation": mutation_info,
        "mcp": {
            "active_tools": mcp_tools,
            "tool_count": len(mcp_tools),
            "status": "ready",
        },
        "trend": {
            "rvi_score": float(raw_rvi) if isinstance(raw_rvi, (int, float)) else None,
            "direction": str(trend_data.get("velocity_direction", "STABLE")),
            "snapshots_count": int(trend_data.get("snapshots_evaluated", 1)),
        },
        "verdict": overall_verdict,
        "verdict_record": verdict_record,
        "recommendation": recommendation,
    }


def _gate_fast_line(data: JsonObject) -> tuple[bool, str]:
    """(passed, text) for the project-checks row of every view."""
    gate = data.get("gate_fast") or {}
    decision = str(gate.get("decision") or NOT_RUN)
    reasons = [str(reason) for reason in gate.get("reasons") or []]
    text = decision if not reasons else f"{decision} ({reasons[0]})"
    return decision == SHIP, text


def _mutation_text(mut: JsonObject) -> str:
    if mut.get("status") == "not_run":
        return "Not run (mutation runs inside `sdetkit verify change --mutate`)"
    return str(mut.get("status") or "not run")


def _security_state(sec: JsonObject) -> str:
    """clean, flagged, not_scanned (no --scan) or not_run (the scan itself failed)."""
    scanned = sec.get("scanned")
    if scanned is None:  # a payload from before the `scanned` flag
        scanned = sec.get("clean") is not None
    if not scanned:
        return "not_scanned"
    if sec.get("clean") is None:
        return "not_run"
    return "clean" if sec.get("clean") else "flagged"


def render_cockpit_view(data: JsonObject, *, use_ascii: bool = True) -> str:
    ws = data.get("workspace", {})
    doc = data.get("doctor", {})
    rem = data.get("remediation", {})
    sec = data.get("security", {})
    mcp = data.get("mcp", {})
    mut = data.get("mutation", {})
    verdict = data.get("verdict", "NOT_RUN")
    score = data.get("score", "N/A")
    rec = data.get("recommendation", "")
    scan_mode = data.get("scan_mode", False)

    repo = ws.get("repo_name", "workspace")
    branch = ws.get("branch", "main")
    commit = ws.get("commit", "HEAD")
    py_ver = ws.get("python_version", sys.version.split()[0])
    surfaces = ", ".join(ws.get("surfaces", ["Python"]))

    star = "*" if use_ascii else "\u2726"
    check = "[OK]" if use_ascii else "\u2705"
    warn = "[!]" if use_ascii else "\u26a0\ufe0f"
    skip = "[-]" if use_ascii else "\u23f8\ufe0f"
    doc_mark = check if doc.get("status") == "pass" else warn
    doc_text = doc.get("score") or "not run"
    gate_passed, gate_text = _gate_fast_line(data)
    gate_mark = check if gate_passed else warn
    mut_mark = check if mut.get("status") == "passed" else skip
    sec_state = _security_state(sec)
    rvi_value = data.get("trend", {}).get("rvi_score")
    rvi_text = "n/a" if rvi_value is None else rvi_value

    mode_title = "ZERO-TO-VALUE QUALITY SCAN" if scan_mode else "QUALITY COCKPIT & TEST RADAR"

    lines = [
        "=" * 78,
        f" {star} DEVS69 SDETKIT 2.0 {star} {mode_title}",
        "=" * 78,
        f" WORKSPACE : {repo} (git: {branch} @ {commit})",
        f" RUNTIME   : Python {py_ver} | Surfaces: {surfaces}",
        f" HEALTH    : {score} [ {verdict} ]",
        "=" * 78,
        " [ RADAR DIMENSIONS & QUALITY HEALTH ]",
        f"   {gate_mark} Project Checks (gate)  : {gate_text}",
        f"   {doc_mark} Doctor Health Score    : {doc_text} ({doc.get('status', 'not_run')})",
        f"   {check} Reliability Velocity   : RVI {rvi_text}/100 ({data.get('trend', {}).get('direction', 'STABLE')})",
        f"   {check} Native MCP Server      : {mcp.get('tool_count', 6)} tools registered on stdio",
        f"   {mut_mark} Assertion Mutation     : {_mutation_text(mut)}",
    ]

    if sec_state == "not_scanned":
        lines.append(f"   {skip} Security & Secrets     : Not scanned (run with --scan)")
    elif sec_state == "not_run":
        lines.append(f"   {warn} Security & Secrets     : Scan could not run")
    elif sec_state == "clean":
        lines.append(f"   {check} Security & Secrets     : Clean (zero unapproved secret leaks)")
    else:
        lines.append(
            f"   {warn} Security & Secrets     : {sec.get('findings_count')} findings detected"
        )

    if rem.get("clean_tree"):
        lines.append(f"   {check} Working Tree Drift     : Clean (no unasserted format drift)")
    elif rem.get("safe_to_auto_fix"):
        lines.append(
            f"   {warn} Auto-Fixable Drift     : {rem.get('classification')} (Safe to apply)"
        )
    else:
        lines.append(f"   {warn} Review Required Drift   : {rem.get('classification')}")

    lines.extend(
        [
            "-" * 78,
            " [ MCP AGENT SUPER-BRIDGE ]",
            f"   Tools: {', '.join(mcp.get('active_tools', []))}",
            "   Agent Connect Command: claude mcp add sdetkit -- python -m sdetkit mcp",
            "-" * 78,
            " [ VERDICT & ACTION ]",
            f"   VERDICT    : [ {verdict} ]",
            f"   NEXT STEP  : {rec}",
            "=" * 78,
        ]
    )

    return "\n".join(lines)


def render_cockpit_markdown(data: JsonObject) -> str:
    ws = data.get("workspace", {})
    doc = data.get("doctor", {})
    rem = data.get("remediation", {})
    sec = data.get("security", {})
    mcp = data.get("mcp", {})
    mut = data.get("mutation", {})
    verdict = data.get("verdict", "NOT_RUN")
    score = data.get("score", "N/A")
    rec = data.get("recommendation", "")

    repo = ws.get("repo_name", "workspace")
    branch = ws.get("branch", "main")
    commit = ws.get("commit", "HEAD")
    py_ver = ws.get("python_version", sys.version.split()[0])
    surfaces = ", ".join(ws.get("surfaces", ["Python"]))

    verdict_badge = {
        "SHIP": "[SHIP] PASS",
        "REVIEW": "[REVIEW] ATTENTION",
        "NO_SHIP": "[NO_SHIP] BLOCKED",
    }.get(verdict, verdict)
    gate_passed, gate_text = _gate_fast_line(data)

    lines = [
        "# SDETKit 2.0 Quality Radar & Release Confidence",
        "",
        f"### Release Verdict: **{verdict_badge}** &nbsp; | &nbsp; Health Score: **{score}**",
        "",
        f"> **Recommendation:** {rec}",
        "",
        "| Workspace | Branch | Commit | Runtime | Surfaces |",
        "| :--- | :--- | :--- | :--- | :--- |",
        f"| **{repo}** | `{branch}` | `{commit}` | Python {py_ver} | {surfaces} |",
        "",
        "### Radar Dimensions",
        "",
        "| Dimension | Status | Value | Details |",
        "| :--- | :---: | :--- | :--- |",
        f"| **Project Checks** | {'[OK]' if gate_passed else '[!]'} | `{gate_text}` | `sdetkit gate fast`: the project's own lint, format, types and tests |",
        f"| **Doctor Readiness** | {'[OK]' if doc.get('status') == 'pass' else '[!]'} | `{doc.get('score') or 'not run'}` | `sdetkit doctor`: {doc.get('status', 'not_run')} |",
        f"| **Native MCP Server** | [OK] | `{mcp.get('tool_count', 6)} tools` | `verify_change`, `gate_fast`, `doctor`, `diagnose_failure`, `run_mutation`, `auto_fix` |",
        f"| **Assertion Mutation** | {'[OK]' if mut.get('status') == 'passed' else '[-]'} | `{mut.get('status', 'not_run')}` | {_mutation_text(mut)} |",
    ]

    sec_state = _security_state(sec)
    if sec_state == "not_scanned":
        lines.append(
            "| **Security & Secrets** | [-] | `Not scanned` | Run with `--scan` to scan for secrets |"
        )
    elif sec_state == "not_run":
        lines.append(
            "| **Security & Secrets** | [!] | `Not run` | The security scan could not run |"
        )
    elif sec_state == "clean":
        lines.append(
            "| **Security & Secrets** | [OK] | `Clean` | Zero unapproved secret leaks detected |"
        )
    else:
        lines.append(
            f"| **Security & Secrets** | [!] | `{sec.get('findings_count')} findings` | Security scan flagged potential secrets |"
        )

    if rem.get("clean_tree"):
        lines.append(
            "| **Working Tree Drift** | [OK] | `Clean` | Zero unasserted formatting or linter drift |"
        )
    elif rem.get("safe_to_auto_fix"):
        lines.append(
            f"| **Safe Auto-Fix** | [!] | `{rem.get('classification')}` | Safe mechanical drift (apply via auto-fix) |"
        )
    else:
        lines.append(
            f"| **Working Tree Drift** | [!] | `{rem.get('classification')}` | Human developer review required |"
        )

    lines.extend(
        [
            "",
            "### MCP Agent Super-Bridge",
            "",
            "Connect Claude Code, Cursor, Codex, or Gemini CLI:",
            "```bash",
            "claude mcp add sdetkit -- python -m sdetkit mcp",
            "```",
            "",
            "### Recommended Actions",
            "",
            "- **Fast Quality Gate:** `python -m sdetkit gate fast`",
            "- **Safe Auto-Fix:** `python -m sdetkit auto-fix --apply`",
            "- **Run Doctor:** `python -m sdetkit doctor`",
            "- **Zero-to-Value Scan:** `python -m sdetkit scan`",
        ]
    )

    return "\n".join(lines)


def render_cockpit_html(data: JsonObject) -> str:
    ws = data.get("workspace", {})
    doc = data.get("doctor", {})
    rem = data.get("remediation", {})
    sec = data.get("security", {})
    mcp = data.get("mcp", {})
    mut = data.get("mutation", {})
    verdict = data.get("verdict", "NOT_RUN")
    score_val = int(data.get("score_value", 0))
    rec = data.get("recommendation", "")
    gate_passed, _gate_text = _gate_fast_line(data)
    gate_info = data.get("gate_fast") or {}
    gate_decision = str(gate_info.get("decision") or NOT_RUN)
    gate_note = "; ".join(str(r) for r in gate_info.get("reasons") or []) or "all checks passed"

    repo = html.escape(str(ws.get("repo_name", "workspace")))
    branch = html.escape(str(ws.get("branch", "main")))
    commit = html.escape(str(ws.get("commit", "HEAD")))
    py_ver = html.escape(str(ws.get("python_version", sys.version.split()[0])))
    surfaces = html.escape(", ".join(ws.get("surfaces", ["Python"])))
    tools_str = html.escape(", ".join(mcp.get("active_tools", [])))

    badge_class = {
        "SHIP": "badge-ship",
        "REVIEW": "badge-review",
        "NO_SHIP": "badge-noship",
    }.get(verdict, "badge-review")

    sec_state = _security_state(sec)
    sec_metric, sec_note = {
        "not_scanned": ("Not scanned", "Run with --scan to scan for secrets"),
        "not_run": ("Not run", "The security scan could not run"),
        "clean": ("Clean", "Vetted against repository baseline &amp; secret patterns"),
    }.get(
        sec_state,
        (
            f"{sec.get('findings_count')} Findings",
            "Vetted against repository baseline &amp; secret patterns",
        ),
    )

    # Circumference for radius 45 is 282.74
    dashoffset = int(282.74 * (1.0 - (score_val / 100.0)))

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>SDETKit 2.0 - 360-Degree Quality Cockpit</title>
<style>
:root {{
  --bg: #0d1117;
  --surface: #161b22;
  --surface-hover: #1f242c;
  --border: #30363d;
  --text: #c9d1d9;
  --heading: #f0f6fc;
  --accent: #58a6ff;
  --green: #238636;
  --green-text: #3fb950;
  --yellow: #d29922;
  --yellow-text: #e3b341;
  --red: #da3633;
  --red-text: #f85149;
  --font: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
}}
@media (prefers-color-scheme: light) {{
  :root {{
    --bg: #f6f8fa;
    --surface: #ffffff;
    --surface-hover: #f3f4f6;
    --border: #d0d7de;
    --text: #24292f;
    --heading: #1f2328;
    --accent: #0969da;
    --green: #1a7f37;
    --green-text: #1a7f37;
    --yellow: #9a6700;
    --yellow-text: #9a6700;
    --red: #cf222e;
    --red-text: #cf222e;
  }}
}}
body {{
  margin: 0;
  padding: 32px 16px;
  background: var(--bg);
  color: var(--text);
  font-family: var(--font);
  line-height: 1.5;
}}
.container {{
  max-width: 960px;
  margin: 0 auto;
}}
.header {{
  display: flex;
  justify-content: space-between;
  align-items: center;
  border-bottom: 1px solid var(--border);
  padding-bottom: 20px;
  margin-bottom: 24px;
}}
.brand {{
  font-size: 24px;
  font-weight: 700;
  color: var(--heading);
  letter-spacing: -0.5px;
}}
.brand span {{
  color: var(--accent);
}}
.badge {{
  padding: 6px 14px;
  border-radius: 20px;
  font-weight: 600;
  font-size: 14px;
  letter-spacing: 0.5px;
}}
.badge-ship {{
  background: rgba(35, 134, 54, 0.15);
  color: var(--green-text);
  border: 1px solid var(--green);
}}
.badge-review {{
  background: rgba(210, 153, 34, 0.15);
  color: var(--yellow-text);
  border: 1px solid var(--yellow);
}}
.badge-noship {{
  background: rgba(218, 54, 51, 0.15);
  color: var(--red-text);
  border: 1px solid var(--red);
}}
.hero-card {{
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: 12px;
  padding: 24px;
  margin-bottom: 24px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 24px;
}}
.hero-left {{
  flex: 1;
}}
.hero-title {{
  font-size: 14px;
  text-transform: uppercase;
  color: var(--accent);
  font-weight: 600;
  margin-bottom: 8px;
}}
.hero-desc {{
  font-size: 18px;
  color: var(--heading);
  font-weight: 500;
  margin-bottom: 16px;
}}
.meta-pills {{
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}}
.pill {{
  background: var(--bg);
  border: 1px solid var(--border);
  padding: 4px 10px;
  border-radius: 6px;
  font-size: 12px;
}}
.gauge-container {{
  position: relative;
  width: 110px;
  height: 110px;
}}
.gauge-circle {{
  transform: rotate(-90deg);
  transform-origin: 50% 50%;
}}
.gauge-bg {{
  stroke: var(--border);
  stroke-width: 8;
  fill: none;
}}
.gauge-val {{
  stroke: var(--green-text);
  stroke-width: 8;
  stroke-linecap: round;
  fill: none;
  stroke-dasharray: 283;
  stroke-dashoffset: {dashoffset};
  transition: stroke-dashoffset 0.8s ease;
}}
.gauge-text {{
  position: absolute;
  top: 50%;
  left: 50%;
  transform: translate(-50%, -50%);
  font-size: 22px;
  font-weight: 700;
  color: var(--heading);
  text-align: center;
}}
.gauge-sub {{
  font-size: 11px;
  color: var(--text);
  font-weight: 400;
}}
.grid {{
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(280px, 1fr));
  gap: 16px;
  margin-bottom: 24px;
}}
.stat-card {{
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: 8px;
  padding: 16px;
  transition: background 0.2s ease;
}}
.stat-card:hover {{
  background: var(--surface-hover);
}}
.stat-header {{
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 8px;
}}
.stat-title {{
  font-size: 13px;
  font-weight: 600;
  color: var(--heading);
}}
.stat-icon {{
  font-size: 14px;
}}
.stat-metric {{
  font-size: 18px;
  font-weight: 700;
  color: var(--accent);
  margin-bottom: 6px;
}}
.stat-note {{
  font-size: 12px;
  color: var(--text);
  opacity: 0.85;
}}
.card {{
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: 8px;
  padding: 20px;
  margin-bottom: 20px;
}}
.card-title {{
  font-size: 16px;
  font-weight: 600;
  color: var(--heading);
  margin-top: 0;
  margin-bottom: 12px;
}}
.code-box {{
  position: relative;
  background: var(--bg);
  border: 1px solid var(--border);
  border-radius: 6px;
  padding: 12px 16px;
  font-family: ui-monospace, SFMono-Regular, Consolas, monospace;
  font-size: 13px;
  color: var(--heading);
  overflow-x: auto;
  margin-bottom: 12px;
}}
.copy-btn {{
  position: absolute;
  top: 8px;
  right: 8px;
  background: var(--surface);
  border: 1px solid var(--border);
  color: var(--text);
  padding: 4px 10px;
  border-radius: 4px;
  font-size: 11px;
  cursor: pointer;
}}
.copy-btn:hover {{
  background: var(--border);
}}
.footer {{
  text-align: center;
  font-size: 12px;
  color: var(--text);
  opacity: 0.7;
  border-top: 1px solid var(--border);
  padding-top: 16px;
}}
</style>
</head>
<body>
<div class="container">
  <div class="header">
    <div class="brand">SDET<span>Kit</span> 2.0</div>
    <div class="badge {badge_class}">{verdict}</div>
  </div>

  <div class="hero-card">
    <div class="hero-left">
      <div class="hero-title">Release Confidence Radar</div>
      <div class="hero-desc">{rec}</div>
      <div class="meta-pills">
        <div class="pill">Workspace: <strong>{repo}</strong></div>
        <div class="pill">Branch: <strong>{branch}</strong></div>
        <div class="pill">Commit: <strong>{commit}</strong></div>
        <div class="pill">Runtime: <strong>Python {py_ver}</strong></div>
        <div class="pill">Surfaces: <strong>{surfaces}</strong></div>
      </div>
    </div>
    <div class="gauge-container">
      <svg class="gauge-circle" width="110" height="110">
        <circle class="gauge-bg" cx="55" cy="55" r="45" />
        <circle class="gauge-val" cx="55" cy="55" r="45" />
      </svg>
      <div class="gauge-text">
        {score_val}
        <div class="gauge-sub">HEALTH</div>
      </div>
    </div>
  </div>

  <div class="grid">
    <div class="stat-card">
      <div class="stat-header">
        <span class="stat-title">Project Checks</span>
        <span class="stat-icon">{"&#10003;" if gate_passed else "!"}</span>
      </div>
      <div class="stat-metric">{html.escape(gate_decision)}</div>
      <div class="stat-note">sdetkit gate fast: {html.escape(gate_note)}</div>
    </div>

    <div class="stat-card">
      <div class="stat-header">
        <span class="stat-title">Doctor Readiness</span>
        <span class="stat-icon">&#10003;</span>
      </div>
      <div class="stat-metric">{html.escape(str(doc.get("score") or "Not run"))}</div>
      <div class="stat-note">sdetkit doctor: {html.escape(str(doc.get("status", "not_run")))}</div>
    </div>

    <div class="stat-card">
      <div class="stat-header">
        <span class="stat-title">Native MCP Server</span>
        <span class="stat-icon">&#10003;</span>
      </div>
      <div class="stat-metric">{mcp.get("tool_count", 6)} Active Tools</div>
      <div class="stat-note">Zero-dependency stdio server for Claude, Cursor, Codex</div>
    </div>

    <div class="stat-card">
      <div class="stat-header">
        <span class="stat-title">Assertion Mutation</span>
        <span class="stat-icon">{"&#10003;" if mut.get("status") == "passed" else "-"}</span>
      </div>
      <div class="stat-metric">{html.escape(str(mut.get("status", "not_run")))}</div>
      <div class="stat-note">{html.escape(_mutation_text(mut))}</div>
    </div>

    <div class="stat-card">
      <div class="stat-header">
        <span class="stat-title">Security &amp; Secrets</span>
        <span class="stat-icon">&#10003;</span>
      </div>
      <div class="stat-metric">{sec_metric}</div>
      <div class="stat-note">{sec_note}</div>
    </div>

    <div class="stat-card">
      <div class="stat-header">
        <span class="stat-title">Safe Remediation</span>
        <span class="stat-icon">&#10003;</span>
      </div>
      <div class="stat-metric">{"Clean Tree" if rem.get("clean_tree") else rem.get("classification")}</div>
      <div class="stat-note">Deterministic mechanical drift auto-fixer</div>
    </div>

    <div class="stat-card">
      <div class="stat-header">
        <span class="stat-title">Release Status</span>
        <span class="stat-icon">&#9733;</span>
      </div>
      <div class="stat-metric">{verdict}</div>
      <div class="stat-note">Overall release confidence decision</div>
    </div>
  </div>

  <div class="card">
    <div class="card-title">MCP Agent Super-Bridge</div>
    <p style="margin-top: 0; font-size: 13px; opacity: 0.85;">
      Registered Tools: <code>{tools_str}</code>
    </p>
    <div class="code-box">
      <span>claude mcp add sdetkit -- python -m sdetkit mcp</span>
      <button class="copy-btn" onclick="navigator.clipboard.writeText('claude mcp add sdetkit -- python -m sdetkit mcp')">Copy</button>
    </div>
  </div>

  <div class="card">
    <div class="card-title">Quick Action Commands</div>
    <div class="code-box">
      <span>python -m sdetkit gate fast</span>
      <button class="copy-btn" onclick="navigator.clipboard.writeText('python -m sdetkit gate fast')">Copy</button>
    </div>
    <div class="code-box">
      <span>python -m sdetkit auto-fix --apply</span>
      <button class="copy-btn" onclick="navigator.clipboard.writeText('python -m sdetkit auto-fix --apply')">Copy</button>
    </div>
  </div>

  <div class="footer">
    Generated by SDETKit 2.0 &bull; 360-Degree Quality Intelligence Engine
  </div>
</div>
</body>
</html>
"""


def _scan_mtimes(root: Path) -> dict[str, float]:
    skip_dirs = {
        ".git",
        "build",
        "dist",
        "site",
        "__pycache__",
        ".venv",
        "venv",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
    }
    mtimes: dict[str, float] = {}
    try:
        for entry in root.rglob("*"):
            if any(part in skip_dirs for part in entry.parts):
                continue
            if entry.is_file():
                try:
                    mtimes[str(entry)] = entry.stat().st_mtime
                except (OSError, FileNotFoundError):
                    # Files may be deleted or become unreadable during scan; skip and continue.
                    continue
    except (OSError, FileNotFoundError):
        # Best-effort watch scan: ignore transient traversal errors and return partial mtimes.
        pass
    return mtimes


def _clear_terminal() -> None:
    if sys.stdout.isatty():
        sys.stdout.write("\033[2J\033[H")
        sys.stdout.flush()
    else:
        sys.stdout.write("\n" + "=" * 78 + "\n")


def run_watch_loop(
    root: Path,
    *,
    scan: bool = False,
    poll_interval: float = 1.0,
    max_iterations: int | None = None,
    use_ascii: bool = True,
) -> int:
    iteration = 0
    last_mtimes = _scan_mtimes(root)

    # Initial render
    intel = run_radar_checks(root, scan=scan)
    _clear_terminal()
    print(render_cockpit_view(intel, use_ascii=use_ascii))
    print("\n[WATCH MODE ACTIVE - Monitoring workspace for file changes (Ctrl+C to exit)]")

    try:
        while True:
            iteration += 1
            if max_iterations is not None and iteration >= max_iterations:
                break
            time.sleep(poll_interval)
            current_mtimes = _scan_mtimes(root)
            if current_mtimes != last_mtimes:
                last_mtimes = current_mtimes
                intel = run_radar_checks(root, scan=scan)
                _clear_terminal()
                print(render_cockpit_view(intel, use_ascii=use_ascii))
                print(
                    "\n[WATCH MODE ACTIVE - Updated at "
                    + time.strftime("%H:%M:%S")
                    + " (Ctrl+C to exit)]"
                )
    except KeyboardInterrupt:
        print("\n[Watch mode stopped]")
        return 0
    return 0


def render_agent_templates() -> dict[str, str]:
    return {
        "CLAUDE.md": AGENT_TEMPLATE_CLAUDE.strip() + "\n",
        "AGENTS.md": AGENT_TEMPLATE_GENERIC.strip() + "\n",
        ".cursorrules": AGENT_TEMPLATE_GENERIC.strip() + "\n",
        ".mcp.json": AGENT_MCP_JSON.strip() + "\n",
    }


def init_agent_bridge(root: Path, *, force: bool = False) -> list[str]:
    created: list[str] = []
    templates = render_agent_templates()

    for name, content in templates.items():
        target = root / name
        if not target.exists() or force:
            target.write_text(content, encoding="utf-8")
            created.append(name)

    return created


def main(argv: list[str] | None = None) -> int:
    args_list = list(argv) if argv is not None else list(sys.argv[1:])
    is_trend = (
        ("trend" in sys.argv)
        or (os.environ.get("SDETKIT_SUBCOMMAND") == "trend")
        or (bool(args_list) and args_list[0] == "trend")
    )
    if is_trend:
        if args_list and args_list[0] == "trend":
            args_list = args_list[1:]
        return trend_main(args_list)

    parser = argparse.ArgumentParser(
        prog="sdetkit cockpit",
        description="360-degree quality cockpit and real-time test radar for AI agents and developers.",
    )
    parser.add_argument(
        "--repo-root", default=".", help="Root directory of the repository (default: .)"
    )
    parser.add_argument(
        "--format",
        choices=["text", "json", "md", "html"],
        default="text",
        help="Output format (default: text)",
    )
    parser.add_argument(
        "--out", default=None, help="Write radar report (text/json/md/html) to this file"
    )
    parser.add_argument(
        "--html",
        dest="html_out",
        default=None,
        help="Write standalone interactive HTML quality dashboard to this file",
    )
    parser.add_argument(
        "--step-summary",
        action="store_true",
        help="Append Markdown summary to $GITHUB_STEP_SUMMARY",
    )
    parser.add_argument(
        "--watch",
        action="store_true",
        help="Run live terminal watch mode (re-evaluates on file changes)",
    )
    parser.add_argument(
        "--scan", action="store_true", help="Run deep Zero-to-Value 360-degree scan"
    )
    parser.add_argument(
        "--agent-config",
        action="store_true",
        help="Print ready-to-use AI agent configuration templates",
    )
    parser.add_argument(
        "--init-agent",
        action="store_true",
        help="Scaffold AI agent instruction files (AGENTS.md, CLAUDE.md, .mcp.json)",
    )
    parser.add_argument(
        "--force", action="store_true", help="Overwrite existing files during --init-agent"
    )
    parser.add_argument(
        "--ascii", action="store_true", default=True, help="Force pure ASCII terminal formatting"
    )

    args = parser.parse_args(argv)
    root = Path(args.repo_root).resolve()

    if args.agent_config:
        templates = render_agent_templates()
        print(f"=== .mcp.json ===\n{templates['.mcp.json']}\n")
        print(f"=== CLAUDE.md ===\n{templates['CLAUDE.md']}\n")
        print(f"=== AGENTS.md ===\n{templates['AGENTS.md']}\n")
        return 0

    if args.init_agent:
        created = init_agent_bridge(root, force=args.force)
        if created:
            print(f"Scaffolded AI agent bridge files: {', '.join(created)}")
        else:
            print("AI agent bridge files already exist. Use --force to overwrite if desired.")
        return 0

    if args.watch:
        return run_watch_loop(root, scan=args.scan, use_ascii=args.ascii)

    intel = run_radar_checks(root, scan=args.scan)

    # Determine formatted output
    if args.format == "json":
        output_body = json.dumps(intel, indent=2) + "\n"
    elif args.format == "md":
        output_body = render_cockpit_markdown(intel) + "\n"
    elif args.format == "html":
        output_body = render_cockpit_html(intel)
    else:
        output_body = render_cockpit_view(intel, use_ascii=args.ascii) + "\n"

    # Write to --out if requested
    if args.out:
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(output_body, encoding="utf-8")

    # Write standalone HTML if --html is requested
    if args.html_out:
        html_path = Path(args.html_out)
        html_path.parent.mkdir(parents=True, exist_ok=True)
        html_path.write_text(render_cockpit_html(intel), encoding="utf-8")

    # Handle --step-summary
    if args.step_summary:
        summary_env = os.environ.get("GITHUB_STEP_SUMMARY")
        if summary_env:
            try:
                with open(summary_env, "a", encoding="utf-8") as f:
                    f.write(render_cockpit_markdown(intel) + "\n")
            except OSError:
                # Best-effort helper: inability to write to GITHUB_STEP_SUMMARY should not fail CLI.
                pass

    sys.stdout.write(output_body)

    return 0 if intel.get("verdict") == "SHIP" else 1


if __name__ == "__main__":
    raise SystemExit(main())
