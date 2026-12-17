"""`sdetkit replay`: rerun a test from a replay capsule with its recorded seed and chaos settings."""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from collections.abc import Sequence
from pathlib import Path

from sdetkit.gates.project_env import resolve_project_python

from .chaos import _CHAOS_SITECUSTOMIZE_TEMPLATE
from .hunt import (
    CAPSULE_SCHEMA_VERSION,
    LEGACY_CAPSULES_DIR,
    JsonObject,
    _run_single_test_iteration,
    project_capsules_dir,
)


def find_capsule(capsule_path: Path | str, root: Path) -> Path:
    """The capsule ``capsule_path`` names: an absolute path, a path in the project, or a
    capsule's name (``cap_1a2b3c4d`` or ``cap_1a2b3c4d.json``) in the project's capsule folder in
    the user's cache, or in ``.sdetkit/capsules``, where capsules were written before."""

    given = Path(capsule_path)
    if given.is_absolute():
        return given
    name = given.name if given.suffix == ".json" else f"{given.name}.json"
    for candidate in (
        root / given,
        project_capsules_dir(root) / name,
        root / LEGACY_CAPSULES_DIR / name,
    ):
        if candidate.is_file():
            return candidate
    return root / given


def replay_capsule(
    capsule_path: Path | str,
    *,
    root: Path | None = None,
    timeout: int = 60,
) -> JsonObject:
    """Rerun a test failure from a replay capsule with its recorded seed and chaos settings."""
    resolved_root = (root or Path.cwd()).resolve()
    c_path = find_capsule(capsule_path, resolved_root)
    if not c_path.is_file():
        raise OSError(f"replay capsule not found: {capsule_path}")

    try:
        data = json.loads(c_path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as exc:
        raise ValueError(f"malformed replay capsule: {exc}") from None

    if data.get("schema_version") != CAPSULE_SCHEMA_VERSION:
        raise ValueError(f"unsupported replay capsule schema version: {data.get('schema_version')}")

    node_id = data.get("node_id", "")
    seed = int(data.get("prng_seed", 42))
    chaos_prof = data.get("chaos_profile", {})
    env_ov = dict(data.get("env_overrides", {}))

    env_ov.setdefault("PYTHONHASHSEED", str(seed))
    env_ov.setdefault("TZ", "UTC")

    if chaos_prof:
        if "socket_latency_us" in chaos_prof:
            env_ov["SDETKIT_CHAOS_LATENCY_MS"] = str(
                round(chaos_prof["socket_latency_us"] / 1000.0)
            )
        if "thread_preempt_interval_ms" in chaos_prof:
            env_ov["SDETKIT_CHAOS_SWITCH_INTERVAL_US"] = str(
                int(chaos_prof["thread_preempt_interval_ms"] * 1000)
            )
        if "fault_reset_seq" in chaos_prof:
            env_ov["SDETKIT_CHAOS_FAULT_RATE"] = "0.5"

    env = resolve_project_python(resolved_root)
    with tempfile.TemporaryDirectory(prefix="sdetkit_replay_") as tmp_dir:
        if chaos_prof:
            hook_path = Path(tmp_dir) / "sitecustomize.py"
            hook_path.write_text(_CHAOS_SITECUSTOMIZE_TEMPLATE, encoding="utf-8")
            existing_pp = os.environ.get("PYTHONPATH", "")
            env_ov["PYTHONPATH"] = f"{tmp_dir}{os.pathsep}{existing_pp}" if existing_pp else tmp_dir

        target_args = [node_id] if node_id and node_id != "all" else []
        passed, duration, out, err = _run_single_test_iteration(
            env.executable,
            target_args,
            cwd=resolved_root,
            timeout=timeout,
            env_overrides=env_ov,
        )

    verdict = "PASSED" if passed else "REPRODUCED"
    return {
        "schema_version": CAPSULE_SCHEMA_VERSION,
        "verdict": verdict,
        "capsule": str(c_path.name),
        "node_id": node_id,
        "prng_seed": seed,
        "duration_ms": round(duration * 1000.0, 2),
        "reproduced": not passed,
        "output": (f"{out}\n{err}".strip())[-1500:],
    }


def render_replay_markdown(report: JsonObject) -> str:
    """Render structured Markdown report for sdetkit replay."""
    verdict = report.get("verdict", "UNKNOWN")
    repro = report.get("reproduced", False)
    node_id = report.get("node_id", "all")
    seed = report.get("prng_seed", 42)
    dur = report.get("duration_ms", 0.0)
    out = report.get("output", "")

    badge = "[REPRODUCED]" if repro else "[PASSED]"
    lines = [
        f"# {badge} SDETKit Deterministic Replay Capsule",
        "",
        f"- **Verdict**: `{verdict}`",
        f"- **Reproduced**: `{repro}`",
        f"- **Node ID**: `{node_id}`",
        f"- **PRNG Seed**: `{seed}`",
        f"- **Duration**: `{dur} ms`",
        "",
    ]
    if out:
        lines.extend(["### Execution Diagnostics", "```text", out, "```", ""])
    return "\n".join(lines).strip() + "\n"


def render_replay_text(report: JsonObject) -> str:
    """Render concise plain-text summary for sdetkit replay."""
    verdict = report.get("verdict", "UNKNOWN")
    repro = report.get("reproduced", False)
    node_id = report.get("node_id", "all")
    return f"SDETKit Replay: verdict={verdict} reproduced={repro} node={node_id}\n"


def replay_main(argv: Sequence[str] | None = None) -> int:
    """CLI entrypoint for sdetkit replay."""
    parser = argparse.ArgumentParser(
        prog="sdetkit replay",
        description="Rerun a test failure from a replay capsule with its recorded seed and settings.",
    )
    parser.add_argument(
        "capsule",
        help="The replay capsule: its path, or its name (cap_1a2b3c4d) in the project's "
        "capsule folder in the sdetkit cache or in .sdetkit/capsules",
    )
    parser.add_argument("--repo-root", default=".", help="Repository root directory")
    parser.add_argument("--timeout", type=int, default=60, help="Execution timeout in seconds")
    parser.add_argument("--format", choices=["json", "text", "md", "markdown"], default="md")
    parser.add_argument("--out", default=None, help="Output file path")
    parser.add_argument("--summary-out", default=None, help="Summary output file path")

    args = parser.parse_args(argv if argv is not None else sys.argv[1:])
    root = Path(args.repo_root).resolve()

    try:
        report = replay_capsule(args.capsule, root=root, timeout=args.timeout)
    except Exception as exc:
        print(f"error={exc}", file=sys.stderr)
        return 2

    if args.format == "json":
        output = json.dumps(report, indent=2, sort_keys=True) + "\n"
    elif args.format == "text":
        output = render_replay_text(report)
    else:
        output = render_replay_markdown(report)

    if args.out:
        out_p = Path(args.out).resolve()
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(output, encoding="utf-8")

    if args.summary_out:
        sm_p = Path(args.summary_out).resolve()
        sm_p.parent.mkdir(parents=True, exist_ok=True)
        with sm_p.open("a", encoding="utf-8") as sf:
            sf.write(render_replay_markdown(report))

    sys.stdout.write(output)
    return 0 if report.get("verdict") in ("PASSED", "REPRODUCED") else 1
