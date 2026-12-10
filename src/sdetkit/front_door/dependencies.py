"""The `dependencies` lane: the project's dependencies, as the lockfile audit reads them.

It adds no checks of its own (plan 2.2, row 6): it runs `sdetkit experimental provenance` and
reads its violations. A look-alike package name or a disallowed license is a blocker, an
unpinned requirement major, each at the line of the file that names the package. Known
vulnerabilities in pinned versions are read by the security scan, so `code_security` reports
them. By plan 3.3 a blocker fails the lane and a major finding makes it `review`.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from typing import Any

from .. import lanes
from ..lockfiles import PYTHON_LOCKFILES
from ..repo_model import RepoModel
from . import common

LANE_ID = "dependencies"
AUDIT = ["experimental", "provenance"]
VERIFY = "python -m sdetkit experimental provenance"
# The files the audit reads.
DEPENDENCY_FILES = (
    *PYTHON_LOCKFILES,
    "requirements.lock",
    "requirements.txt.lock",
    "requirements.txt",
    "requirements.in",
    "package-lock.json",
    "package.json",
    "go.sum",
    "go.mod",
    "Cargo.lock",
    "Cargo.toml",
    "pom.xml",
)
_SEVERITY = {"HIGH": "blocker", "CRITICAL": "blocker", "MEDIUM": "major", "LOW": "minor"}
_FIX = {
    "SUSPICIOUS_NAME": "Check the name: it looks like a misspelling of a popular package. "
    "Remove it unless it is the package you meant.",
    "LICENSE_RISK": "Replace the package, or accept its license and rerun with "
    "`--policy allow-copyleft`.",
    "UNPINNED": "Pin it to an exact version (`==` in a requirements file, a fixed `<version>` "
    "in pom.xml, a `rev` or `tag` on a Cargo git dependency, an exact version or a lockfile for "
    "npm) so every build gets the same code.",
}


def applies(model: RepoModel) -> bool:
    """The project has a lockfile or requirements file the audit reads."""

    return any((model.root / name).is_file() for name in DEPENDENCY_FILES)


def _line(root: Any, file: str, package: str) -> int:
    """The first line of ``file`` that names ``package`` (1 when none does)."""

    try:
        text = (root / file).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return 1
    # A Maven dependency (group:artifact) is on the line of its artifactId.
    package = package.rsplit(":", 1)[-1]
    pattern = re.compile(rf"(?<![\w.-]){re.escape(package)}(?![\w.-])", re.IGNORECASE)
    for number, line in enumerate(text.splitlines(), start=1):
        if pattern.search(line.replace("_", "-")) or pattern.search(line):
            return number
    return 1


def _finding(root: Any, item: Mapping[str, Any]) -> dict[str, Any]:
    category = str(item.get("category") or "VIOLATION")
    file = str(item.get("file") or ".")
    package = str(item.get("package") or "")
    line = _line(root, file, package) if package else 1
    return lanes.build_finding(
        severity=_SEVERITY.get(str(item.get("severity")).upper(), "major"),
        location={"file": file, "line": line},
        message=str(item.get("message") or category),
        evidence=f"{file}:{line}: {package} ({category})",
        fix=_FIX.get(category, "Fix what the audit reports, then run the verify command."),
        verify=VERIFY,
        rule_id=f"provenance.{category}",
    )


def run(model: RepoModel, ctx: lanes.LaneContext) -> dict[str, Any]:
    engine = common.engine("sdetkit provenance")
    # `sdetkit attack --online`: the licenses the lockfiles leave unknown come from deps.dev.
    online = os.environ.get("SDETKIT_ONLINE") == "1"
    tool_run, _command, report = common.run_report(
        ctx, [*AUDIT, "--online"] if online else AUDIT, name="provenance"
    )
    if tool_run is None:
        return common.not_run(LANE_ID, ctx, engine, "No Python interpreter to run the audit with.")
    if report is None:
        return common.not_run(
            LANE_ID,
            ctx,
            engine,
            f"sdetkit provenance wrote no report (exit code {tool_run['rc']}); see its output.",
            runs=[tool_run],
        )
    raw = report.get("violations")
    items = [item for item in raw if isinstance(item, Mapping)] if isinstance(raw, list) else []
    findings = [_finding(ctx.root, item) for item in items]
    severities = {finding["severity"] for finding in findings}
    if "blocker" in severities:
        status = lanes.FAILED
    elif "major" in severities:
        status = lanes.LANE_REVIEW
    else:
        status = lanes.PASSED
    return lanes.build_lane(
        lane=LANE_ID,
        status=status,
        engine=engine,
        evidence_dir=ctx.evidence_dir,
        tool_runs=[tool_run],
        findings=findings,
    )


LANE = lanes.Lane(id=LANE_ID, applies=applies, run=run)
