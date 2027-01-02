"""Known vulnerabilities in a project's pinned dependencies, from OSV (https://osv.dev).

`security scan --online` (and `sdetkit attack --online`) use this; the default scan stays
offline, as SECURITY.md promises. Every dependency sdetkit reads with an exact version is asked
about in one batch request: Python pins (lockfiles and `==` requirements), package-lock.json,
go.mod and go.sum, Cargo.lock and pom.xml. For each known vulnerability, its advisory gives the
aliases (the CVE), a summary, the severity and the version that fixed it. A project with no
pinned dependency makes no request.
"""

from __future__ import annotations

import hashlib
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


class InvalidCoordinate(ValueError):
    """A dependency identifier cannot safely be reported or queried."""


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


def exact_version(ecosystem: str, version: str) -> bool:
    """Only versions we can query exactly, including a Python release epoch."""
    release = re.sub(r"^[0-9]+!", "", version) if ecosystem == "python" else version
    return bool(_EXACT.fullmatch(release)) and not version.endswith("-SNAPSHOT")


def gather(root: Path) -> list[Package]:
    """Every dependency with an exact version, once per (ecosystem, name, version)."""

    found: dict[tuple[str, str, str], Package] = {}

    def add(ecosystem: str, name: str, version: str, file: str, line: int | None = None) -> None:
        version = version.strip()
        if not name or not exact_version(ecosystem, version):
            return  # a range, a property left unresolved, or a version that moves
        if not lockfiles.registry_name_is_safe(ecosystem, name):
            raise InvalidCoordinate(f"unsafe package coordinates in {file}")
        key = (ecosystem, name, version)
        if key not in found:
            found[key] = Package(ecosystem, name, version, file,
                                 line if line is not None else _line(root, file, name))  # fmt: skip

    for pin in lockfiles.pinned_python_packages(root):
        add("python", pin.name, pin.version, pin.path, pin.line)
    for item in lockfiles._from_package_lock_json(root / "package-lock.json", registry_names=True):
        add("javascript", item["name"], item["version"], item["file"])
    for item in [
        *lockfiles._from_go_mod(root / "go.mod", registry_names=True),
        *lockfiles._from_go_sum(root / "go.sum"),
    ]:
        add("go", item["name"], item["version"], item["file"])
    for item in lockfiles._from_cargo_lock(root / "Cargo.lock", registry_names=True):
        add("rust", item["name"], item["version"], item["file"])
    for item in lockfiles._from_pom(root / "pom.xml"):
        add("java", item["name"], item["version"], item["file"])
    return sorted(found.values(), key=lambda p: (p.file, p.line, p.name))


def _objects(data: Mapping[str, Any], field: str) -> list[Mapping[str, Any]]:
    values = data.get(field, [])
    if not isinstance(values, list) or not all(isinstance(v, Mapping) for v in values):
        raise OsvError(f"OSV returned an invalid {field} list")
    return values


def _batch_ids(result: Any) -> list[str]:
    # OSV omits empty repeated fields, so {} and {"vulns": []} both mean no matches.
    tokens = ("next_page_token", "nextPageToken")
    if not isinstance(result, Mapping) or set(result) - {"vulns", *tokens}:
        raise OsvError("OSV returned an invalid batch result")
    if any(result.get(key, "") != "" for key in tokens):
        raise OsvError("OSV returned an incomplete batch result with another page")
    found = []
    for vuln in _objects(result, "vulns"):
        identifier = vuln.get("id")
        if not isinstance(identifier, str) or not re.fullmatch(
            r"[a-zA-Z0-9][a-zA-Z0-9._:~+-]*", identifier
        ):
            raise OsvError("OSV returned a vulnerability without a valid advisory ID")
        found.append(identifier)
    return found


def _advisory(data: Mapping[str, Any], package: Package) -> Advisory:
    metadata = data.get("database_specific", {})
    aliases = data.get("aliases", [])
    if not isinstance(metadata, Mapping) or not isinstance(metadata.get("severity", ""), str):
        raise OsvError("OSV returned invalid advisory severity data")
    if not isinstance(aliases, list) or not all(isinstance(a, str) for a in aliases):
        raise OsvError("OSV returned invalid advisory aliases")
    if not all(isinstance(data.get(key, ""), str) for key in ("summary", "details")):
        raise OsvError("OSV returned invalid advisory text")
    fixed: set[str] = set()
    for affected in _objects(data, "affected"):
        pkg = affected.get("package", {})
        if not isinstance(pkg, Mapping) or not isinstance(pkg.get("name", ""), str):
            raise OsvError("OSV returned an invalid affected package")
        if str(pkg.get("name", "")).lower() not in (
            package.name.lower(),
            package.name.replace("-", "_"),
        ):
            continue
        for rng in _objects(affected, "ranges"):
            for event in _objects(rng, "events"):
                version = event.get("fixed", "")
                if not isinstance(version, str):
                    raise OsvError("OSV returned an invalid fixed version")
                if version:
                    fixed.add(version)
    return Advisory(
        id=data["id"],
        aliases=sorted(aliases),
        summary=str(data.get("summary") or data.get("details") or "").strip().split("\n")[0][:200],
        severity=metadata.get("severity", "").upper(),
        fixed=sorted(fixed),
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
        results = (
            answer.get("results")
            if isinstance(answer, Mapping) and set(answer) == {"results"}
            else None
        )
        if not isinstance(results, list) or len(results) != len(chunk):
            raise OsvError("OSV answered the batch query in an unexpected shape")
        for package, result in zip(chunk, results, strict=True):
            hits.extend((package, identifier) for identifier in _batch_ids(result))
    details: dict[str, Mapping[str, Any]] = {}
    for vuln_id in sorted({vuln_id for _, vuln_id in hits})[:MAX_DETAILS]:
        data = fetch(VULN_URL.format(id=vuln_id), None)
        if not isinstance(data, Mapping) or data.get("id") != vuln_id or "error" in data:
            raise OsvError("OSV returned missing or mismatched advisory details")
        details[vuln_id] = data
    return [(package, _advisory(details.get(vuln_id, {"id": vuln_id}), package))
            for package, vuln_id in hits]  # fmt: skip


INVENTORY_PROPERTY = "sdetkit:osv:inventory-sha256"


def inventory_digest(packages: Sequence[Package]) -> str:
    """Bind a completed OSV lookup to the queried coordinates, independent of file order."""
    coordinates = sorted((p.ecosystem, p.name, p.version) for p in packages)
    return hashlib.sha256(json.dumps(coordinates, separators=(",", ":")).encode()).hexdigest()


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
