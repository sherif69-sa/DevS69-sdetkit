"""What the front door's lanes share: run an sdetkit command, keep its JSON report, say why not."""

from __future__ import annotations

import json
import sys
import tempfile
from collections.abc import Mapping, Sequence
from importlib import metadata
from pathlib import Path
from typing import Any

from .. import lanes

INSTALL = "python -m pip install sdetkit"


def engine(name: str) -> dict[str, Any]:
    """The engine record of a lane that wraps an sdetkit command."""

    try:
        version: str | None = metadata.version("sdetkit")
    except metadata.PackageNotFoundError:
        version = None
    return {"name": name, "version": version, "installed": True, "install_command": INSTALL}


def not_run(
    lane_id: str,
    ctx: lanes.LaneContext,
    engine_record: Mapping[str, Any],
    reason: str,
    *,
    setup: str = INSTALL,
    runs: Sequence[Mapping[str, Any]] = (),
) -> dict[str, Any]:
    return lanes.build_lane(
        lane=lane_id,
        status=lanes.LANE_NOT_RUN,
        engine=engine_record,
        evidence_dir=ctx.evidence_dir,
        tool_runs=runs,
        not_run_reason=reason,
        setup_command=setup,
    )


def run_report(
    ctx: lanes.LaneContext, args: Sequence[str], *, name: str
) -> tuple[dict[str, Any] | None, list[str], Mapping[str, Any] | None]:
    """Run a command with its own JSON output, then publish it at <evidence>/<name>.json.

    Returns the tool run (None when no interpreter is found), the command, and the report it
    wrote (None when it wrote none, or nothing readable).
    """

    python = lanes.find_tool(sys.executable)
    if python is None:
        return None, [], None
    return run_json_command(ctx, [python, "-m", "sdetkit", *args], name=name)


def run_json_command(
    ctx: lanes.LaneContext, argv: Sequence[str], *, name: str
) -> tuple[dict[str, Any], list[str], Mapping[str, Any] | None]:
    """Run an sdetkit command with --format json and a private --out path."""

    # A previous or concurrent invocation can write to the same evidence directory.
    # Only this invocation can supply the report that decides its lane.
    with tempfile.TemporaryDirectory(dir=ctx.evidence_dir, prefix=f"{name}-") as directory:
        out = Path(directory) / f"{name}.json"
        command = [*argv, "--format", "json", "--out", str(out)]
        tool_run = lanes.run_tool(
            command, cwd=ctx.root, evidence_dir=ctx.evidence_dir, name=name, interpreter=argv[0]
        )
        try:
            loaded = json.loads(out.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return tool_run, command, None
        if not isinstance(loaded, Mapping):
            return tool_run, command, None
        out.replace(ctx.evidence_dir / out.name)
        return tool_run, command, loaded


def install_result(
    ctx: lanes.LaneContext,
    engine: Mapping[str, Any],
    runs: Sequence[Mapping[str, Any]],
    findings: Sequence[Mapping[str, Any]],
    *,
    incomplete: Sequence[str] = (),
    setup: str = "python -m sdetkit attack --lane install",
) -> dict[str, Any]:
    """Preserve incomplete install checks even when another check found a blocker."""
    status = lanes.LANE_NOT_RUN if incomplete else lanes.PASSED
    return lanes.build_lane(
        lane="install",
        status=lanes.FAILED if findings else status,
        engine=engine,
        evidence_dir=ctx.evidence_dir,
        tool_runs=runs,
        findings=findings,
        not_run_reason=" ".join(incomplete) or None,
        setup_command=setup if incomplete else None,
    )
