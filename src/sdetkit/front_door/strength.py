"""The `test_strength` lane: would the tests notice a bug in the change? (plan 2.2, 3.8)

It adds no checks of its own: it runs `sdetkit verify change --mutate` on the change and reads
the mutation report. The change is the uncommitted one when the tree has one, otherwise the
commits since HEAD left the default branch (a pull request's checkout). Each changed line that
the tests still pass with altered is one major finding (`test_strength.surviving_mutant`), so
the lane reads `review`, and `sdetkit attack` lists them under "bugs your tests would not
catch". When a time limit cuts the run short or the mutants cannot run,
the lane is `not_run` with the reason. With no change there is nothing to mutate: the lane does
not apply.
"""

from __future__ import annotations

import json
import subprocess
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from .. import lanes
from ..repo_model import RepoModel
from . import common

LANE_ID = "test_strength"
RULE = f"{LANE_ID}.surviving_mutant"
TIME_LIMIT = f"{LANE_ID}.time_limit"
# A mutant runs the tests once; past this many seconds no further mutant starts.
MAX_MUTATION_SECONDS = 900
_DEFAULT_BRANCHES = ("origin/HEAD", "origin/main", "origin/master")


def _git(root: Path, *args: str) -> str | None:
    try:
        done = subprocess.run(
            ["git", *args], cwd=root, capture_output=True, text=True, timeout=60, check=False
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout.strip() if done.returncode == 0 else None


def change_source(root: Path) -> list[str] | None:
    """`verify change` arguments naming the change at ``root``, or None when there is none.

    The uncommitted change when the tree has one; otherwise HEAD against where it left the
    default branch, when HEAD is not on it (a pull request's merge commit, or a branch)."""

    status = _git(root, "status", "--porcelain")
    if status is None:
        return None
    if status:
        return ["--working-tree"]
    head = _git(root, "rev-parse", "HEAD")
    for ref in _DEFAULT_BRANCHES:
        base = _git(root, "merge-base", "HEAD", ref)
        if base:
            return None if base == head else ["--head", "HEAD", "--base", base]
    return None


def verify_command(source: Sequence[str]) -> str:
    return " ".join(["python -m sdetkit verify change", *source, "--mutate"])


def applies(model: RepoModel) -> bool:
    """The project is a git checkout with a change to mutate."""

    return change_source(model.root) is not None


def surviving_mutants(records: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """The surviving mutants the lane records found, as `sdetkit attack` lists them."""

    mutants: list[dict[str, Any]] = []
    for record in records:
        for finding in record.get("findings") or []:
            if finding.get("rule_id") != RULE:
                continue
            location = finding.get("location") or {}
            mutants.append(
                {
                    "file": location.get("file"),
                    "line": location.get("line"),
                    "description": finding.get("message"),
                }
            )
    return mutants


def _findings(mutation: Mapping[str, Any], verify: str) -> list[dict[str, Any]]:
    survivors: dict[tuple[str, int], list[Mapping[str, Any]]] = {}
    for item in mutation.get("mutants") or []:
        if isinstance(item, Mapping) and item.get("outcome") == "survived":
            survivors.setdefault((str(item.get("path")), int(item.get("line") or 1)), []).append(
                item
            )
    findings = []
    for (path, line), items in sorted(survivors.items()):
        edits = " or ".join(f"`{item.get('after')}`" for item in items)
        hints = "; ".join(dict.fromkeys(str(i["hint"]) for i in items if i.get("hint")))
        findings.append(
            lanes.build_finding(
                severity="major",
                location={"file": path, "line": line},
                message=f"Every test still passes with this line changed to {edits}",
                evidence="; ".join(
                    f"{path}:{line}: `{item.get('before')}` -> `{item.get('after')}`"
                    for item in items
                ),
                fix="Add a test that fails on that change" + (f": {hints}." if hints else "."),
                verify=verify,
                rule_id=RULE,
            )
        )
    left = sum(int(mutation.get(key) or 0) for key in ("unfinished", "not_started"))
    if left:
        findings.append(
            lanes.build_finding(
                severity="minor",
                location={"command": verify},
                message=f"{left} mutant(s) did not finish within the {MAX_MUTATION_SECONDS} s limit",
                evidence=f"selected {mutation.get('selected')}, run {mutation.get('killed')} "
                f"killed and {mutation.get('survived')} survived",
                fix="Run the verify command with a longer --max-mutation-seconds.",
                verify=verify,
                rule_id=TIME_LIMIT,
            )
        )
    return findings


def run(model: RepoModel, ctx: lanes.LaneContext) -> dict[str, Any]:
    engine = common.engine("sdetkit verify change --mutate")
    source = change_source(ctx.root)
    if source is None:
        return common.not_run(LANE_ID, ctx, engine, "The project has no change to mutate.")
    verify = verify_command(source)
    python = lanes.find_tool(sys.executable)
    if python is None:
        return common.not_run(LANE_ID, ctx, engine, "No Python interpreter to run verify change.")
    command = [python, "-m", "sdetkit", "verify", "change", *source, "--mutate",
               "--max-mutation-seconds", str(MAX_MUTATION_SECONDS), "--format", "json",
               "--out-dir", str(ctx.evidence_dir / "verify-change")]  # fmt: skip
    tool_run = lanes.run_tool(
        command, cwd=ctx.root, evidence_dir=ctx.evidence_dir, name="verify-change-mutate",
        interpreter=python,
    )  # fmt: skip
    try:
        report = json.loads(Path(tool_run["stdout"]).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        report = None
    if not isinstance(report, Mapping):
        return common.not_run(
            LANE_ID,
            ctx,
            engine,
            f"sdetkit verify change printed no report (exit code {tool_run['rc']}); "
            "see its output.",
            runs=[tool_run],
        )
    mutation = report.get("mutation")
    if not isinstance(mutation, Mapping) or not mutation.get("ran"):
        reason = (
            str(mutation.get("reason"))
            if isinstance(mutation, Mapping) and mutation.get("reason")
            else "; ".join(str(r) for r in report.get("reasons") or [])
            or f"verify change read {report.get('status') or 'no status'}"
        )
        return common.not_run(
            LANE_ID,
            ctx,
            engine,
            f"The mutants could not run: {reason}.",
            setup=str(report.get("next_action") or "") or common.INSTALL,
            runs=[tool_run],
        )
    findings = _findings(mutation, verify)
    status = lanes.LANE_REVIEW if any(f["rule_id"] == RULE for f in findings) else lanes.PASSED
    # Keep confirmed survivors visible even when the remaining mutants could not finish.
    limit = next((f["message"] for f in findings if f["rule_id"] == TIME_LIMIT), None)
    return lanes.build_lane(
        lane=LANE_ID,
        status=lanes.LANE_NOT_RUN if limit else status,
        not_run_reason=limit,
        setup_command=verify if limit else None,
        engine=engine,
        evidence_dir=ctx.evidence_dir,
        tool_runs=[tool_run],
        findings=findings,
    )


LANE = lanes.Lane(id=LANE_ID, applies=applies, run=run)
