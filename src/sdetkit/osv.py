"""Known vulnerabilities in a project's pinned dependencies, from OSV (https://osv.dev).

`security scan --online` (and `sdetkit attack --online`) use this; the default scan stays
offline, as SECURITY.md promises. Every dependency sdetkit reads with an exact version is asked
about in one batch request: Python pins (lockfiles and `==` requirements), package-lock.json,
go.mod and go.sum, Cargo.lock and pom.xml. For each known vulnerability, its advisory gives the
aliases (the CVE), a summary, the severity and the version that fixed it. A project with no
pinned dependency makes no request.
"""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import lockfiles

QUERY_URL = "https://api.osv.dev/v1/querybatch"
VULN_URL = "https://api.osv.dev/v1/vulns/{id}"
TIMEOUT = 30
BATCH = 1000
# Details are fetched for at most this many distinct advisories.
MAX_DETAILS = 300
# sdetkit's ecosystems, in OSV's names.
ECOSYSTEMS = {"python": "PyPI", "javascript": "npm", "go": "Go", "rust": "crates.io",
              "java": "Maven"}  # fmt: skip
_EXACT = re.compile(r"^[0-9A-Za-z][0-9A-Za-z.+_~-]*$")


class OsvError(RuntimeError):
    """OSV could not be reached or answered something else than its API."""


@dataclass(frozen=True)
class Package:
    ecosystem: str
    name: str
    version: str
    file: str
    line: int


@dataclass
class Advisory:
    id: str
    aliases: list[str] = field(default_factory=list)
    summary: str = ""
    severity: str = ""
    fixed: list[str] = field(default_factory=list)


Fetch = Callable[[str, bytes | None], Any]


def _fetch(url: str, body: bytes | None) -> Any:
    request = urllib.request.Request(  # noqa: S310 - a fixed https URL
        url,
        data=body,
        method="POST" if body is not None else "GET",
        headers={"Content-Type": "application/json", "User-Agent": "sdetkit-security-scan"},
    )
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as response:  # noqa: S310  # nosec B310
            return json.loads(response.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        raise OsvError(f"could not reach OSV ({url.split('/v1/')[0]}): {exc}") from exc


def _line(root: Path, file: str, name: str) -> int:
    try:
        lines = (root / file).read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return 1
    needle = name.rsplit(":", 1)[-1].lower()
    return next((n for n, line in enumerate(lines, start=1) if needle in line.lower()), 1)


def gather(root: Path) -> list[Package]:
    """Every dependency with an exact version, once per (ecosystem, name, version)."""

    found: dict[tuple[str, str, str], Package] = {}

    def add(ecosystem: str, name: str, version: str, file: str, line: int | None = None) -> None:
        version = version.strip()
        if not name or not version or not _EXACT.match(version) or version.endswith("-SNAPSHOT"):
            return  # a range, a property left unresolved, or a version that moves
        key = (ecosystem, name, version)
        if key not in found:
            found[key] = Package(ecosystem, name, version, file,
                                 line if line is not None else _line(root, file, name))  # fmt: skip

    for pin in lockfiles.pinned_python_packages(root):
        add("python", pin.name, pin.version, pin.path, pin.line)
    for item in lockfiles._from_package_lock_json(root / "package-lock.json"):
        add("javascript", item["name"], item["version"], item["file"])
    for item in [
        *lockfiles._from_go_mod(root / "go.mod"),
        *lockfiles._from_go_sum(root / "go.sum"),
    ]:
        add("go", item["name"], item["version"], item["file"])
    for item in lockfiles._from_cargo_lock(root / "Cargo.lock"):
        add("rust", item["name"], item["version"], item["file"])
    for item in lockfiles._from_pom(root / "pom.xml"):
        add("java", item["name"], item["version"], item["file"])
    return sorted(found.values(), key=lambda p: (p.file, p.line, p.name))


def _advisory(data: Mapping[str, Any], package: Package) -> Advisory:
    severity = str((data.get("database_specific") or {}).get("severity") or "")
    fixed: list[str] = []
    for affected in data.get("affected") or []:
        pkg = affected.get("package") or {}
        if str(pkg.get("name", "")).lower() not in (
            package.name.lower(),
            package.name.replace("-", "_"),
        ):
            continue
        for rng in affected.get("ranges") or []:
            fixed += [e["fixed"] for e in rng.get("events") or [] if e.get("fixed")]
    return Advisory(
        id=str(data.get("id", "")),
        aliases=sorted(str(a) for a in data.get("aliases") or []),
        summary=str(data.get("summary") or data.get("details") or "").strip().split("\n")[0][:200],
        severity=severity.upper(),
        fixed=sorted(set(fixed)),
    )


def lookup(
    packages: Sequence[Package], *, fetch: Fetch | None = None
) -> list[tuple[Package, Advisory]]:
    """The known vulnerabilities of ``packages``, one (package, advisory) pair per hit."""

    fetch = fetch or _fetch  # looked up at call time, so a test can replace it

    hits: list[tuple[Package, str]] = []
    for start in range(0, len(packages), BATCH):
        chunk = packages[start : start + BATCH]
        body = json.dumps({"queries": [
            {"package": {"name": p.name, "ecosystem": ECOSYSTEMS[p.ecosystem]}, "version": p.version}
            for p in chunk
        ]}).encode("utf-8")  # fmt: skip
        answer = fetch(QUERY_URL, body)
        results = answer.get("results") if isinstance(answer, Mapping) else None
        if not isinstance(results, list) or len(results) != len(chunk):
            raise OsvError("OSV answered the batch query in an unexpected shape")
        for package, result in zip(chunk, results, strict=True):
            for vuln in (result or {}).get("vulns") or []:
                if vuln.get("id"):
                    hits.append((package, str(vuln["id"])))
    details: dict[str, Mapping[str, Any]] = {}
    for vuln_id in sorted({vuln_id for _, vuln_id in hits})[:MAX_DETAILS]:
        data = fetch(VULN_URL.format(id=vuln_id), None)
        if isinstance(data, Mapping):
            details[vuln_id] = data
    return [(package, _advisory(details.get(vuln_id, {"id": vuln_id}), package))
            for package, vuln_id in hits]  # fmt: skip


def known_vulnerabilities(
    root: Path, *, fetch: Fetch | None = None
) -> list[tuple[Package, Advisory]]:
    """`lookup(gather(root))`, with no request when nothing is pinned."""

    packages = gather(root)
    return lookup(packages, fetch=fetch) if packages else []


def describe(package: Package, advisory: Advisory) -> str:
    names = ", ".join([advisory.id, *[a for a in advisory.aliases if a != advisory.id]])
    fixed = f"; fixed in {', '.join(advisory.fixed)}" if advisory.fixed else ""
    summary = f": {advisory.summary}" if advisory.summary else ""
    return f"{package.name}=={package.version} has a known vulnerability ({names}){summary}{fixed}"


def severity(advisory: Advisory) -> str:
    """The security gate's severity: error for critical and high (and unrated), warn for
    moderate, info for low."""

    if advisory.severity in ("MODERATE", "MEDIUM"):
        return "warn"
    if advisory.severity == "LOW":
        return "info"
    return "error"


def ids(pairs: Iterable[tuple[Package, Advisory]]) -> list[str]:
    return sorted({advisory.id for _, advisory in pairs})
