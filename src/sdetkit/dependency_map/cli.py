"""Command-line entry point for `sdetkit test-impact` and the commands that share it."""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Sequence
from pathlib import Path

from .blast_radius import blast_radius_main
from .dependencies import JsonObject
from .impact import analyze_impact, render_markdown, run_impacted_tests
from .prune import prune_main
from .sharding import shard_main


def main(argv: Sequence[str] | None = None) -> int:
    args_list = list(argv) if argv is not None else list(sys.argv[1:])
    is_prune = (
        ("prune" in sys.argv)
        or (os.environ.get("SDETKIT_SUBCOMMAND") == "prune")
        or (bool(args_list) and args_list[0] == "prune")
    )
    if is_prune:
        if args_list and args_list[0] == "prune":
            args_list = args_list[1:]
        return prune_main(args_list)
    is_shard = (
        ("shard" in sys.argv)
        or (os.environ.get("SDETKIT_SUBCOMMAND") == "shard")
        or (bool(args_list) and args_list[0] == "shard")
    )
    if is_shard:
        if args_list and args_list[0] == "shard":
            args_list = args_list[1:]
        return shard_main(args_list)
    is_blast_radius = (
        ("blast-radius" in sys.argv)
        or ("blast_radius" in sys.argv)
        or (os.environ.get("SDETKIT_SUBCOMMAND") in {"blast-radius", "blast_radius"})
        or (bool(args_list) and args_list[0] in {"blast-radius", "blast_radius"})
    )
    if is_blast_radius:
        if args_list and args_list[0] in {"blast-radius", "blast_radius"}:
            args_list = args_list[1:]
        return blast_radius_main(args_list)
    parser = argparse.ArgumentParser(
        prog="sdetkit verify impact",
        description="Predict and select impacted tests via AST dependency graph traversal.",
    )
    parser.add_argument(
        "--repo-root",
        default=".",
        help="Root directory of the repository (default: current directory)",
    )
    parser.add_argument(
        "--files",
        nargs="*",
        help="Specific files to analyze instead of querying git status",
    )
    parser.add_argument(
        "--base",
        help="Git base reference to diff against (e.g. main, origin/main, HEAD~1)",
    )
    parser.add_argument(
        "--run",
        action="store_true",
        help="Execute the selected impacted tests immediately with pytest",
    )
    parser.add_argument(
        "--fail-fast",
        "-x",
        action="store_true",
        help="Stop test execution on first failure",
    )
    parser.add_argument(
        "--timeout",
        type=int,
        default=180,
        help="Maximum timeout in seconds for test execution (default: 180)",
    )
    parser.add_argument(
        "--format",
        choices=["text", "json", "markdown"],
        default="text",
        help="Output format (default: text)",
    )
    parser.add_argument(
        "--out",
        help="Path to write JSON impact report artifact",
    )

    args = parser.parse_args(argv)
    root = Path(args.repo_root).resolve()

    files_arg: list[str] | None = None
    if args.files:
        files_arg = []
        for item in args.files:
            for piece in item.split(","):
                clean = piece.strip()
                if clean:
                    files_arg.append(clean)

    report = analyze_impact(root, files=files_arg, base=args.base)

    exec_res: JsonObject | None = None
    if args.run and report.get("all_impacted_tests"):
        exec_res = run_impacted_tests(
            report,
            root=root,
            timeout=args.timeout,
            fail_fast=args.fail_fast,
        )

    if args.out:
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        combined = {**report, "execution": exec_res} if exec_res else report
        out_path.write_text(json.dumps(combined, indent=2), encoding="utf-8")

    if args.format == "json":
        combined = {**report, "execution": exec_res} if exec_res else report
        print(json.dumps(combined, indent=2))
    elif args.format == "markdown":
        print(render_markdown(report, exec_res))
    else:
        print(render_markdown(report, exec_res))

    if exec_res and not exec_res.get("ok"):
        return int(exec_res.get("returncode") or 1)
    return 0
