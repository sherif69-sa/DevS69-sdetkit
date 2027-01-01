"""Command-line entry point for `sdetkit flake-hunter` and the commands that share it."""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Sequence
from pathlib import Path

from .chaos import chaos_main
from .flaky_bisect import bisect_main
from .genome import genome_main
from .hunt import DEFAULT_FLAKE_RUNS, DEFAULT_PER_RUN_TIMEOUT, hunt_flakes, render_markdown
from .mock_purity import verify_mocks_main
from .quarantine import quarantine_main
from .replay import replay_main


def main(argv: Sequence[str] | None = None) -> int:
    args_list = list(argv) if argv is not None else list(sys.argv[1:])
    if os.environ.get("SDETKIT_SUBCOMMAND") in ("verify-mocks", "verify_mocks", "mocks"):
        return verify_mocks_main(args_list)
    if args_list and args_list[0] in ("verify-mocks", "verify_mocks", "mocks"):
        return verify_mocks_main(args_list[1:])
    if "verify-mocks" in sys.argv or "verify_mocks" in sys.argv:
        return verify_mocks_main(args_list)
    if os.environ.get("SDETKIT_SUBCOMMAND") == "replay":
        return replay_main(args_list)
    if args_list and args_list[0] == "replay":
        return replay_main(args_list[1:])
    if "replay" in sys.argv:
        return replay_main(args_list)
    if os.environ.get("SDETKIT_SUBCOMMAND") == "bisect":
        return bisect_main(args_list)
    if args_list and args_list[0] == "bisect":
        return bisect_main(args_list[1:])
    if "bisect" in sys.argv:
        return bisect_main(args_list)
    if os.environ.get("SDETKIT_SUBCOMMAND") in ("genome", "flake-genome"):
        return genome_main(args_list)
    if args_list and args_list[0] in ("genome", "flake-genome"):
        return genome_main(args_list[1:])
    if "genome" in sys.argv:
        return genome_main(args_list)
    if os.environ.get("SDETKIT_SUBCOMMAND") == "chaos":
        return chaos_main(args_list)
    if args_list and args_list[0] == "chaos":
        return chaos_main(args_list[1:])
    if args_list and args_list[0] == "quarantine":
        args_list = args_list[1:]
        return quarantine_main(args_list)
    if "quarantine" in sys.argv:
        return quarantine_main(args_list)
    if args_list and args_list[0] in {
        "add",
        "list",
        "audit",
        "check",
        "filter",
        "shadow-run",
        "shadow_run",
        "graduate",
    }:
        return quarantine_main(args_list)

    parser = argparse.ArgumentParser(
        prog="sdetkit flake-hunter",
        description="Hunt flaky tests, prove test non-determinism, and measure duration variance.",
    )
    parser.add_argument(
        "target",
        nargs="?",
        default=None,
        help="Target test path or test id (e.g. tests/test_api.py::test_case)",
    )
    parser.add_argument(
        "--repo-root",
        default=".",
        help="Repository root directory (default: current directory)",
    )
    parser.add_argument(
        "--runs",
        type=int,
        default=DEFAULT_FLAKE_RUNS,
        help=f"Number of test iterations to execute (default: {DEFAULT_FLAKE_RUNS})",
    )
    parser.add_argument(
        "--workspace-only",
        action="store_true",
        help="For separate workspace runs, exclude nested Python suites from default collection. Explicit selections take precedence.",
    )
    parser.add_argument(
        "--no-shuffle",
        action="store_true",
        help="Disable execution order / hash seed randomization",
    )
    parser.add_argument(
        "--seed",
        type=int,
        default=None,
        help="Fixed seed for reproducible test shuffling",
    )
    parser.add_argument(
        "--timeout",
        type=int,
        default=DEFAULT_PER_RUN_TIMEOUT,
        help=f"Per-run timeout in seconds (default: {DEFAULT_PER_RUN_TIMEOUT})",
    )
    parser.add_argument(
        "--max-seconds",
        type=float,
        default=None,
        help="Maximum total runtime budget in seconds",
    )
    parser.add_argument(
        "--fail-fast",
        action="store_true",
        help="Stop on first non-deterministic pass/fail split",
    )
    parser.add_argument(
        "--format",
        choices=["md", "json", "text"],
        default="md",
        help="Output format (default: md)",
    )
    parser.add_argument(
        "--out",
        type=str,
        default=None,
        help="Write JSON payload to a file",
    )
    parser.add_argument(
        "--capsule-dir",
        default=None,
        help="Where a failing run's replay capsule goes (default: the project's folder in the "
        "sdetkit cache, never the project)",
    )
    parser.add_argument(
        "extra_args",
        nargs="*",
        help="Extra arguments passed to test runner",
    )

    args = parser.parse_args(args_list)
    root = Path(args.repo_root).resolve()

    payload = hunt_flakes(
        root=root,
        target=args.target,
        runs=args.runs,
        shuffle=not args.no_shuffle,
        workspace_only=args.workspace_only,
        seed=args.seed,
        timeout=args.timeout,
        max_seconds=args.max_seconds,
        fail_fast=args.fail_fast,
        extra_args=args.extra_args,
        capsule_dir=Path(args.capsule_dir).resolve() if args.capsule_dir else None,
    )

    if args.out:
        Path(args.out).write_text(json.dumps(payload, indent=2), encoding="utf-8")

    if args.format == "json":
        print(json.dumps(payload, indent=2))
    elif args.format == "text":
        verdict = payload.get("verdict", "unknown")
        rate = payload.get("flake_rate", 0.0)
        print(f"verdict={verdict} flake_rate={rate}% runs={payload.get('runs_completed')}")
    else:
        print(render_markdown(payload))

    return 0 if payload.get("ok", True) else 1
