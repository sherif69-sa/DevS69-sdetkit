"""What the front door's lanes share: run an sdetkit command, keep its JSON report, say why not."""

from __future__ import annotations

import json
import sys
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
    """Run `python -m sdetkit <args> --format json --out <evidence>/<name>.json` in the project.

    Returns the tool run (None when no interpreter is found), the command, and the report it
    wrote (None when it wrote none, or nothing readable).
    """

    python = lanes.find_tool(sys.executable)
    if python is None:
        return None, [], None
    report_path = ctx.evidence_dir / f"{name}.json"
    command = [python, "-m", "sdetkit", *args, "--format", "json", "--out", str(report_path)]
    tool_run = lanes.run_tool(
        command, cwd=ctx.root, evidence_dir=ctx.evidence_dir, name=name, interpreter=python
    )
    try:
        loaded = json.loads(Path(report_path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return tool_run, command, None
    return tool_run, command, loaded if isinstance(loaded, Mapping) else None
