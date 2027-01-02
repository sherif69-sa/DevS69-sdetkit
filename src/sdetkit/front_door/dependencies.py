"""The `dependencies` lane: the project's dependencies, as the lockfile audit reads them.

It adds no checks of its own (plan 2.2, row 6): it runs `sdetkit experimental provenance` and
reads its violations. A look-alike package name or a disallowed license is a blocker, an
unpinned requirement major, each at the line of the file that names the package. Known
vulnerabilities in pinned versions are read by the security scan, so `code_security` reports
them. By plan 3.3 a blocker fails the lane and a major finding makes it `review`.
"""

from __future__ import annotations

import json
import os
import re
import tomllib
import xml.etree.ElementTree as ET
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from .. import lanes, lockfiles, osv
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


def _unique_fields(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("duplicate field in dependency manifest")
    return fields


def _unread_inventory(root: Path) -> str | None:
    """Legacy readers return no rows for some unsupported files as well as empty ones."""
    for name in (
        "package-lock.json",
        "package.json",
        "Cargo.lock",
        "uv.lock",
        "poetry.lock",
        "pdm.lock",
        "Pipfile.lock",
        "requirements.in",
        "requirements.txt",
        "requirements.txt.lock",
        "requirements.lock",
        "go.sum",
        "pom.xml",
    ):
        path = root / name
        if not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8")
            if name == "go.sum":
                if any(len(line.split()) != 3 for line in text.splitlines() if line.strip()):
                    return name
            elif name == "pom.xml":
                if ET.fromstring(text).tag.rsplit("}", 1)[-1] != "project":
                    return name
            elif name == "requirements.in":
                if any(line.partition("#")[0].strip() for line in text.splitlines()):
                    return name
            elif name.startswith("requirements."):
                for raw in text.splitlines():
                    spec = raw.partition("#")[0].strip()
                    if "===" in spec or re.search(r"==\s*[^\s;#]*\*", spec):
                        return name
            elif name.endswith(".json") or name == "Pipfile.lock":
                data = json.loads(text, object_pairs_hook=_unique_fields)
                if not isinstance(data, dict):
                    return name
                if name == "Pipfile.lock":
                    for section in ("default", "develop"):
                        rows = data.get(section, {})
                        if not isinstance(rows, dict) or any(
                            not isinstance(row, dict)
                            or not isinstance(row.get("version"), str)
                            or not re.fullmatch(r"==[\w.+!-]+", row["version"])
                            for row in rows.values()
                        ):
                            return name
                if name == "package-lock.json":
                    packages = data.get("packages")
                    if not isinstance(packages, dict) or data.get("lockfileVersion") == 1:
                        return name
                    for location, row in packages.items():
                        if not isinstance(row, dict):
                            return name
                        if "node_modules/" in location and row.get("link") is not True:
                            if not isinstance(row.get("version"), str) or not re.fullmatch(
                                r"[0-9A-Za-z][0-9A-Za-z.+_~-]*", row["version"]
                            ):
                                return name
                if name == "package.json" and not (root / "package-lock.json").is_file():
                    if any(
                        data.get(key)
                        for key in ("dependencies", "devDependencies", "optionalDependencies")
                    ):
                        return name
            else:
                tables = tomllib.loads(text).get("package")
                if not isinstance(tables, list) or not all(isinstance(r, dict) for r in tables):
                    return name
                if name != "Cargo.lock":
                    # The line reader preserves source locations but cannot read every TOML form.
                    parsed = {
                        (p.name, p.version) for p in lockfiles._from_package_tables(name, text)
                    }
                    for item in tables:
                        source = item.get("source")
                        if isinstance(source, dict) and (
                            "editable" in source or "virtual" in source
                        ):
                            continue
                        if (
                            not isinstance(item.get("name"), str)
                            or not isinstance(item.get("version"), str)
                            or (lockfiles.normalize_name(item["name"]), item["version"])
                            not in parsed
                        ):
                            return name
                for row in tables:
                    if name == "Cargo.lock" and "source" not in row:
                        continue
                    if not all(isinstance(row.get(k), str) and row[k] for k in ("name", "version")):
                        return name
        except (OSError, ValueError, RecursionError, ET.ParseError):
            return name
    return None


def require_advisory_evidence(root: Path, records: list[dict[str, Any]]) -> None:
    """A license audit cannot prove that the security scan covered the same exact pins."""
    audit = next((r for r in records if r["lane"] == LANE_ID), None)
    if audit is None or audit["status"] == lanes.LANE_NOT_RUN:
        return
    unread = _unread_inventory(root)
    try:
        pins = osv.gather(root)
    except (OSError, ValueError, RecursionError):
        reason = "Could not safely read the dependency inventory for the vulnerability check."
        setup = "Check the lockfile names and versions, then run python -m sdetkit attack --profile release."
    else:
        if unread:
            reason = f"Could not establish the complete dependency inventory from {unread}."
            setup = "Provide a supported, complete lockfile and rerun python -m sdetkit attack --profile release."
        elif not pins:
            return
        else:
            expected = osv.inventory_digest(pins)
            if any(
                run.get("rc") == 0 and run.get("osv_inventory_sha256") == expected
                for record in records
                if record["lane"] == "code_security"
                for run in record["tool_runs"]
            ):
                return
            names = ", ".join(f"{p.name}@{p.version} ({p.file}:{p.line})" for p in pins)
            reason = (
                f"No complete vulnerability lookup for {names}. "
                "The offline rules cover only specific advisories. "
                "Use --online-advisories to send pin names and versions to OSV."
            )
            setup = "python -m sdetkit attack --profile release --online-advisories"
    if audit["status"] != lanes.FAILED:
        audit["status"] = lanes.LANE_NOT_RUN
    audit["not_run_reason"] = reason
    audit["setup_command"] = setup


def run(model: RepoModel, ctx: lanes.LaneContext) -> dict[str, Any]:
    engine = common.engine("sdetkit provenance")
    # `sdetkit attack --online`: the licenses the lockfiles leave unknown come from deps.dev.
    online = ctx.online_licenses or (
        not ctx.online_advisories and os.environ.get("SDETKIT_ONLINE") == "1"
    )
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
