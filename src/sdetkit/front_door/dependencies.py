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
    # A lockfile without license data cannot reproduce a deps.dev finding.
    # Other findings from the very same audit may be verifiable locally.
    lookup = category == "LICENSE_RISK" and item.get("license_source") == "deps.dev"
    return lanes.build_finding(
        severity=_SEVERITY.get(str(item.get("severity")).upper(), "major"),
        location={"file": file, "line": line},
        message=str(item.get("message") or category),
        evidence=f"{file}:{line}: {package} ({category})",
        fix=_FIX.get(category, "Fix what the audit reports, then run the verify command."),
        verify=f"{VERIFY} --online" if lookup else VERIFY,
        rule_id=f"provenance.{category}",
    )


def _unique_fields(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("duplicate field in dependency manifest")
    return fields


def _npm_resolved(manifest: dict[str, Any], packages: dict[str, Any]) -> bool:
    """An empty or stale lock cannot cover an application's direct dependencies."""
    for key in ("dependencies", "devDependencies", "optionalDependencies"):
        deps = manifest.get(key, {})
        if not isinstance(deps, dict):
            return False
        for name, spec in deps.items():
            if not isinstance(spec, str):
                return False
            row = packages.get(f"node_modules/{name}")
            if not isinstance(row, dict):
                return False
            if row.get("link") is True:
                if not spec.startswith(("file:", "workspace:")):
                    return False
            elif lockfiles._NPM_EXACT.fullmatch(spec) and row.get("version") != spec.removeprefix(
                "="
            ).removeprefix("v"):
                return False
    return True


def _cargo_resolved(root: Path, text: str) -> bool:
    """A local-only lock is no evidence for a manifest's registry requirements."""
    locked: dict[str, set[str]] = {}
    for row in lockfiles._from_cargo_lock(root / "Cargo.lock", registry_names=True):
        locked.setdefault(row["name"], set()).add(row["version"])
    for table in lockfiles._cargo_dependency_tables(tomllib.loads(text)):
        if table is None:
            continue
        if not isinstance(table, dict):
            return False
        for alias, spec in table.items():
            if isinstance(spec, dict) and spec.get("path"):
                continue
            name = spec.get("package", alias) if isinstance(spec, dict) else alias
            version = spec.get("version", "") if isinstance(spec, dict) else spec
            if not isinstance(name, str) or not isinstance(version, str) or name not in locked:
                return False
            if version.startswith("=") and version[1:].strip() not in locked[name]:
                return False
    return True


def _complete_lock(name: str, text: str) -> bool:
    tables = tomllib.loads(text).get("package")
    if not isinstance(tables, list):
        return False
    cargo = name == "Cargo.lock"
    # Compare the source locations from the line reader against the TOML structure.
    parsed = (
        set()
        if cargo
        else {(p.name, p.version) for p in lockfiles._from_package_tables(name, text)}
    )
    for row in tables:
        if not isinstance(row, dict):
            return False
        source = row.get("source")
        if cargo and "source" not in row:
            continue
        if not cargo and isinstance(source, dict) and ("editable" in source or "virtual" in source):
            continue
        package, version = row.get("name"), row.get("version")
        if not isinstance(package, str) or not package or not isinstance(version, str):
            return False
        if not osv.exact_version("rust" if cargo else "python", version):
            return False
        if cargo:
            if not isinstance(source, str) or not source:
                return False
        elif (lockfiles.normalize_name(package), version) not in parsed:
            return False
    return True


def _unread_inventory(root: Path) -> str | None:
    """Legacy readers return no rows for some unsupported files as well as empty ones."""
    packages: dict[str, Any] = {}
    for name in DEPENDENCY_FILES:
        path = root / name
        if not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8")
            if name == "go.mod":
                if any(
                    not osv.exact_version("go", p["version"])
                    for p in lockfiles._from_go_mod(path, strict=True)
                ):
                    return name
            elif name == "Cargo.toml":
                if not _cargo_resolved(root, text):
                    return name
            elif name == "go.sum":
                if any(len(line.split()) != 3 for line in text.splitlines() if line.strip()) or any(
                    not osv.exact_version("go", p["version"]) for p in lockfiles._from_go_sum(path)
                ):
                    return name
            elif name == "pom.xml":
                project = ET.fromstring(text)
                if project.tag.rsplit("}", 1)[-1] != "project":
                    return name
                # A project that only refers to parent-managed versions is not dependency-free.
                declared = project.findall(".//{*}dependency")
                coords = lockfiles._pom_dependencies(path)
                if len(coords) != len(declared) or (
                    declared
                    and not any(osv.exact_version("java", version) for _, version in coords)
                ):
                    return name
            elif name == "requirements.in":
                if any(line.partition("#")[0].strip() for line in text.splitlines()):
                    return name
            elif name.startswith("requirements."):
                for raw in text.splitlines():
                    spec = raw.partition("#")[0].strip()
                    if spec.startswith(("-r", "-c", "--requirement", "--constraint")):
                        return name
                    if "==" in spec.partition(";")[0]:
                        match = lockfiles._REQUIREMENT.match(spec)
                        if not match or not osv.exact_version("python", match[2]):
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
                            or not row["version"].startswith("==")
                            or not osv.exact_version("python", row["version"][2:])
                            for row in rows.values()
                        ):
                            return name
                if name == "package-lock.json":
                    if (
                        not isinstance(data.get("packages"), dict)
                        or data.get("lockfileVersion") == 1
                    ):
                        return name
                    packages = data["packages"]
                    for location, row in packages.items():
                        if not isinstance(row, dict):
                            return name
                        if "node_modules/" in location and row.get("link") is not True:
                            if not isinstance(row.get("version"), str) or not osv.exact_version(
                                "javascript", row["version"]
                            ):
                                return name
                    if not _npm_resolved(packages.get("", {}), packages):
                        return name
                if name == "package.json" and not _npm_resolved(data, packages):
                    return name
            else:
                if not _complete_lock(name, text):
                    return name
        except (OSError, ValueError, RecursionError, ET.ParseError):
            return name
    return None


def _managed_versions(root: Path) -> list[dict[str, Any]]:
    """An inherited version can be legitimate, but a scan of other pins cannot clear it."""
    path = root / "pom.xml"
    try:
        coords = lockfiles._pom_dependencies(path)
    except (ValueError, RecursionError):
        # The release inventory check handles an unreadable POM.
        return []
    fixed = {pkg for pkg, version in coords if osv.exact_version("java", version)}
    findings = []
    for package, version in coords:
        if version and "$" not in version:
            continue
        if not version and package in fixed:
            # A dependency management block in this POM already supplied an exact pin.
            continue
        line = _line(root, "pom.xml", package)
        findings.append(
            lanes.build_finding(
                severity="major",
                location={"file": "pom.xml", "line": line},
                message=f"Review the resolved version of {package}. A declared version was not available for the advisory check.",
                evidence=f"pom.xml:{line}: {package} ({version or 'managed version'})",
                fix="Inspect the effective POM and check the resolved version against advisories.",
                verify="mvn help:effective-pom",
                rule_id="provenance.MANAGED_VERSION",
            )
        )
    return findings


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
    if audit.get("not_run_reason"):
        reason = f"{audit['not_run_reason']} {reason}"
        setup = audit["setup_command"]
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
    runs = [tool_run]
    missing_licenses = False
    if online and ctx.profile == "release" and report is None:
        local_run, _, report = common.run_report(ctx, AUDIT, name="provenance-offline")
        if local_run is not None:
            runs.append(local_run)
        missing_licenses = True
    if report is None:
        return common.not_run(
            LANE_ID,
            ctx,
            engine,
            f"sdetkit provenance wrote no report (exit code {tool_run['rc']}); see its output.",
            runs=runs,
        )
    raw = report.get("violations")
    items = [item for item in raw if isinstance(item, Mapping)] if isinstance(raw, list) else []
    findings = [_finding(ctx.root, item) for item in items]
    if ctx.profile == "release":
        findings.extend(_managed_versions(ctx.root))
    severities = {finding["severity"] for finding in findings}
    gap = None
    if missing_licenses:
        gap = "Online license check did not complete. Only offline findings are available."
    elif online and (report.get("unverified_licenses") or report.get("verdict") == "NOT_RUN"):
        pins = report.get("unverified_licenses")
        names = (
            [
                f"{p['name']}@{p['version']}"
                for p in pins
                if isinstance(p, Mapping) and p.get("name") and p.get("version")
            ]
            if isinstance(pins, list)
            else []
        )
        gap = (
            "No verified license from deps.dev for "
            + (", ".join(names) or "the requested versions")
            + "."
        )
    if "blocker" in severities:
        status = lanes.FAILED
    elif (
        gap
        or not isinstance(raw, list)
        or len(items) != len(raw)
        or (not items and tool_run.get("rc") != 0)
    ):
        status = lanes.LANE_NOT_RUN
    elif "major" in severities:
        status = lanes.LANE_REVIEW
    else:
        status = lanes.PASSED
    if missing_licenses:
        retry = "python -m sdetkit attack --profile release --online"
    elif gap:
        retry = f"{VERIFY} --online"
    elif status == lanes.LANE_NOT_RUN:
        gap = "The dependency audit did not return complete evidence."
        retry = VERIFY
    else:
        retry = None
    return lanes.build_lane(
        lane=LANE_ID,
        status=status,
        engine=engine,
        evidence_dir=ctx.evidence_dir,
        tool_runs=runs,
        findings=findings,
        not_run_reason=gap,
        setup_command=retry,
    )


LANE = lanes.Lane(id=LANE_ID, applies=applies, run=run)
