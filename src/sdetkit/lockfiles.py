"""Which Python lockfiles a repository has, and the exact versions they pin.

One answer for every command: `repo check`'s dependency hygiene, the release readiness
score, and the security gate's offline vulnerability scan and SBOM all read this module,
so a uv or Poetry project is recognised everywhere or nowhere.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import tomllib
import xml.etree.ElementTree as ET
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

# Lockfiles that pin the full Python dependency tree, in the order they are reported.
PYTHON_LOCKFILES = (
    "uv.lock",
    "poetry.lock",
    "pdm.lock",
    "Pipfile.lock",
    "requirements.lock",
    "requirements.txt.lock",
)
# Requirement files whose `name==version` lines also pin packages.
_REQUIREMENT_FILES = ("requirements.lock", "requirements.txt.lock", "requirements.txt")
# TOML lockfiles made of [[package]] tables with `name` and `version` keys.
_PACKAGE_TABLE_LOCKFILES = ("uv.lock", "poetry.lock", "pdm.lock")

# name[extras] == version, e.g. "pyyaml[libyaml]==5.3", "jinja2 == 2.10", "torch==2.1.0+cpu".
_REQUIREMENT = re.compile(
    r"([A-Za-z0-9_.\-]+)(?:\[[^\]]*\])?\s*==\s*([A-Za-z0-9_.+!\-]+)(?=\s|;|#|$)"
)
_TOML_STRING = re.compile(r'^(name|version)\s*=\s*"([^"]*)"')

PROVENANCE_SCHEMA_VERSION = "sdetkit.provenance_report.v1"

_PERMISSIVE_LICENSES: set[str] = {
    "mit",
    "apache-2.0",
    "apache 2.0",
    "bsd-2-clause",
    "bsd-3-clause",
    "bsd",
    "isc",
    "python-2.0",
    "unlicense",
    "cc0-1.0",
    "0bsd",
    "mpl-2.0",
}

_COPYLEFT_LICENSES: set[str] = {
    "gpl-2.0",
    "gpl-3.0",
    "gpl",
    "agpl-3.0",
    "agpl",
    "lgpl-2.1",
    "lgpl-3.0",
    "lgpl",
    "sspl",
    "osl-3.0",
}

_SUSPICIOUS_NAMES: set[str] = {
    "reqeusts",
    "urllib4",
    "colorma",
    "colorama-v2",
    "lodsh",
    "crossenv",
    "python-dateutil-fake",
    "setup-tools",
    "pip-installer",
    # Documented typosquats: crates.io removed rustdecimal (of rust_decimal, 2022) and faster_log
    # and async_println (of fast_log, 2025); github.com/boltdb-go/bolt imitated boltdb/bolt (2025).
    "rustdecimal",
    "faster-log",
    "async-println",
    "github.com/boltdb-go/bolt",
}

_KNOWN_NPM_LICENSES: dict[str, str] = {
    "react": "mit",
    "react-dom": "mit",
    "lodash": "mit",
    "axios": "mit",
    "express": "mit",
    "typescript": "apache-2.0",
    "vitest": "mit",
    "jest": "mit",
}


_KNOWN_PACKAGE_LICENSES: dict[str, str] = {
    "requests": "apache-2.0",
    "urllib3": "mit",
    "certifi": "mpl-2.0",
    "idna": "bsd-3-clause",
    "charset-normalizer": "mit",
    "pytest": "mit",
    "click": "bsd-3-clause",
    "pydantic": "mit",
    "typing-extensions": "python-2.0",
    "jinja2": "bsd-3-clause",
    "markupsafe": "bsd-3-clause",
    "werkzeug": "bsd-3-clause",
    "flask": "bsd-3-clause",
    "fastapi": "mit",
    "starlette": "bsd-3-clause",
    "anyio": "mit",
    "sniffio": "mit",
    "httpx": "bsd-3-clause",
    "httpcore": "bsd-3-clause",
    "h11": "mit",
    "attrs": "mit",
    "pluggy": "mit",
    "iniconfig": "mit",
    "packaging": "apache-2.0",
    "six": "mit",
    "pyyaml": "mit",
    "toml": "mit",
    "tomli": "mit",
    "setuptools": "mit",
    "wheel": "mit",
    "pip": "mit",
    "ruff": "mit",
    "mypy": "mit",
    "black": "mit",
    "flake8": "mit",
    "isort": "mit",
    "hypothesis": "mpl-2.0",
    "coverage": "apache-2.0",
    "virtualenv": "mit",
    "platformdirs": "mit",
    "filelock": "unlicense",
    "rich": "mit",
    "colorama": "bsd-3-clause",
    "tqdm": "mpl-2.0",
    # Strong copyleft (GPL): linking them into proprietary code is restricted. LGPL packages
    # (psycopg2, paramiko, chardet) are not listed: the policy counts LGPL as restricted, and
    # listing them would block ordinary projects that only import them.
    "pyqt5": "gpl-3.0",
    "pyqt6": "gpl-3.0",
    "mysql-connector-python": "gpl-2.0",
    "gnureadline": "gpl-3.0",
}


@dataclass(frozen=True, order=True)
class PinnedPackage:
    path: str
    line: int
    name: str
    version: str


def normalize_name(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def python_lockfiles(root: Path) -> list[str]:
    """The Python lockfiles present at the repository root."""

    return [rel for rel in PYTHON_LOCKFILES if (root / rel).is_file()]


def _from_requirements(rel: str, text: str) -> list[PinnedPackage]:
    pins: list[PinnedPackage] = []
    for line_no, raw in enumerate(text.splitlines(), start=1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        match = _REQUIREMENT.match(line)
        if match:
            pins.append(PinnedPackage(rel, line_no, normalize_name(match[1]), match[2]))
    return pins


def _from_package_tables(rel: str, text: str) -> list[PinnedPackage]:
    """Read [[package]] name/version pairs line by line, keeping each package's line."""

    pins: list[PinnedPackage] = []
    current: dict[str, str] | None = None
    start = 0

    def flush() -> None:
        # The project itself (uv's editable or virtual source) is not a dependency.
        if current and "name" in current and "version" in current and not current.get("local"):
            pins.append(
                PinnedPackage(rel, start, normalize_name(current["name"]), current["version"])
            )

    for line_no, raw in enumerate(text.splitlines(), start=1):
        line = raw.strip()
        if line.startswith("["):
            flush()
            current, start = ({}, line_no) if line == "[[package]]" else (None, 0)
            continue
        if current is None:
            continue
        match = _TOML_STRING.match(line)
        if match and match[1] not in current:
            current[match[1]] = match[2]
        elif line.startswith("source") and ("editable" in line or "virtual" in line):
            current["local"] = "1"
    flush()
    return pins


def _load_json(text: str) -> Any:
    """The parsed document, or None when the text is not JSON the parser can read.

    A lockfile is the audited repository's own file: deeply nested arrays raise
    RecursionError, not ValueError, and must not stop the audit.
    """
    try:
        return json.loads(text)
    except (ValueError, RecursionError):
        return None


def _from_pipfile_lock(rel: str, text: str) -> list[PinnedPackage]:
    data = _load_json(text)
    pins: list[PinnedPackage] = []
    for section in ("default", "develop"):
        packages = data.get(section) if isinstance(data, dict) else None
        if not isinstance(packages, dict):
            continue
        for name, spec in sorted(packages.items()):
            version = spec.get("version", "") if isinstance(spec, dict) else ""
            if isinstance(version, str) and version.startswith("=="):
                pins.append(PinnedPackage(rel, 1, normalize_name(name), version[2:]))
    return pins


def pinned_python_packages(root: Path) -> list[PinnedPackage]:
    """Every exact `name==version` pin in the root's lockfiles and requirement files."""

    pins: list[PinnedPackage] = []
    for rel in sorted({*PYTHON_LOCKFILES, *_REQUIREMENT_FILES}):
        path = root / rel
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        if rel in _PACKAGE_TABLE_LOCKFILES:
            pins.extend(_from_package_tables(rel, text))
        elif rel == "Pipfile.lock":
            pins.extend(_from_pipfile_lock(rel, text))
        else:
            pins.extend(_from_requirements(rel, text))
    return sorted(pins)


def _scan_unpinned_dependencies(root: Path) -> list[dict[str, Any]]:
    unpinned: list[dict[str, Any]] = []
    for req_file in (*_REQUIREMENT_FILES, "requirements.in"):
        p = root / req_file
        if not p.is_file():
            continue
        text = p.read_text(encoding="utf-8", errors="replace")
        for line_no, raw in enumerate(text.splitlines(), start=1):
            line = raw.partition("#")[0].partition(";")[0].strip()
            if not line or line.startswith("-"):
                continue
            if ("==" not in line or re.search(r"==\s*[^\s;#]*\*", line)) and not line.startswith(
                "@"
            ):
                pkg_match = re.match(r"^([A-Za-z0-9_.\-]+)", line)
                if pkg_match:
                    unpinned.append(
                        {
                            "package": normalize_name(pkg_match[1]),
                            "file": req_file,
                            "line": line_no,
                            "specifier": line,
                        }
                    )
    return unpinned


def _from_package_lock_json(path: Path, *, registry_names: bool = False) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    return _from_package_lock_text(
        path.read_text(encoding="utf-8", errors="replace"), registry_names=registry_names
    )


def _from_package_lock_text(text: str, *, registry_names: bool = False) -> list[dict[str, Any]]:
    data = _load_json(text)
    packages: list[dict[str, Any]] = []
    pkgs_dict = data.get("packages", {}) if isinstance(data, dict) else {}
    if not isinstance(pkgs_dict, dict):
        return []
    for pkg_path, spec in pkgs_dict.items():
        if not pkg_path or not isinstance(spec, dict):
            continue
        # Workspace entries and their local links are not public registry packages.
        if registry_names and (
            "node_modules" not in pkg_path.split("/") or spec.get("link") is True
        ):
            continue
        name_field = spec.get("name")
        # npm treats dots, underscores and repeated hyphens as distinct in package names.
        name = name_field if isinstance(name_field, str) and name_field else None
        name = name or pkg_path.split("node_modules/")[-1]
        ver = str(spec.get("version", ""))
        lic = str(spec.get("license", ""))
        integrity = str(spec.get("integrity", ""))
        packages.append(
            {
                "file": "package-lock.json",
                "name": name,
                "version": ver,
                "license": lic,
                "has_hash": bool(integrity),
            }
        )
    return packages


def _from_go_sum(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    packages: list[dict[str, Any]] = []
    seen: set[str] = set()
    text = path.read_text(encoding="utf-8", errors="replace")
    for line in text.splitlines():
        parts = line.strip().split()
        if len(parts) >= 3:
            mod, ver, hash_str = parts[0], parts[1], parts[2]
            clean_ver = ver[:-7] if ver.endswith("/go.mod") else ver
            key = f"{mod}@{clean_ver}"
            if key not in seen:
                seen.add(key)
                packages.append(
                    {
                        "file": "go.sum",
                        "name": mod,
                        "version": clean_ver,
                        "license": "",
                        "has_hash": hash_str.startswith("h1:"),
                    }
                )
    return packages


_GO_REQUIRE = re.compile(r"^\s*(?:require\s+)?(?P<module>[^\s()]+)\s+(?P<version>v[^\s]+)")


def _from_go_mod(
    path: Path, *, registry_names: bool = False, strict: bool = False
) -> list[dict[str, Any]]:
    """Each module go.mod requires (a `require` line or a line in a `require ( ... )` block)."""

    if not path.is_file():
        return []
    packages: list[dict[str, Any]] = []
    in_block = False
    for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.split("//", 1)[0].strip()
        if not line:
            continue
        if re.fullmatch(r"require\s*\(", line):
            in_block = True
            continue
        if in_block and line == ")":
            in_block = False
            continue
        if not (in_block or re.match(r"require\b", line)):
            continue
        match = _GO_REQUIRE.fullmatch(line)
        if strict and not match:
            raise ValueError("unreadable requirement in go.mod")
        if match:
            name = match["module"] if registry_names else match["module"].lower()
            packages.append({"file": "go.mod", "name": name,
                             "version": match["version"], "license": "", "has_hash": False})  # fmt: skip
    if strict and in_block:
        raise ValueError("unfinished require block in go.mod")
    return packages


def _load_toml(path: Path) -> dict[str, Any]:
    try:
        return tomllib.loads(path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, tomllib.TOMLDecodeError):
        return {}


def _from_cargo_lock(path: Path, *, registry_names: bool = False) -> list[dict[str, Any]]:
    """Each crate in Cargo.lock that comes from a registry or git (the project's own crates,
    without a `source`, are not dependencies)."""

    if not path.is_file():
        return []
    packages: list[dict[str, Any]] = []
    for item in _load_toml(path).get("package") or []:
        if not isinstance(item, dict) or not item.get("source"):
            continue
        name = str(item.get("name", ""))
        packages.append({"file": "Cargo.lock", "name": name if registry_names else normalize_name(name),
                         "version": str(item.get("version", "")), "license": "",
                         "has_hash": bool(item.get("checksum"))})  # fmt: skip
    return packages


def _cargo_dependency_tables(data: dict[str, Any]) -> list[Any]:
    tables: list[Any] = [data.get(k) for k in ("dependencies", "dev-dependencies",
                                                "build-dependencies")]  # fmt: skip
    workspace = data.get("workspace")
    if isinstance(workspace, dict):
        tables.append(workspace.get("dependencies"))
    targets = data.get("target")
    for target in targets.values() if isinstance(targets, dict) else ():
        if isinstance(target, dict):
            tables += [target.get(k) for k in ("dependencies", "dev-dependencies",
                                                "build-dependencies")]  # fmt: skip
    return tables


def _cargo_unpinned(path: Path) -> list[dict[str, Any]]:
    """Cargo.toml git dependencies with no `rev` or `tag`: they follow a branch."""

    if not path.is_file():
        return []
    data = _load_toml(path)
    tables = _cargo_dependency_tables(data)
    unpinned: list[dict[str, Any]] = []
    for table in tables:
        if not isinstance(table, dict):
            continue
        for name, spec in table.items():
            if (
                isinstance(spec, dict)
                and spec.get("git")
                and not (spec.get("rev") or spec.get("tag"))
            ):
                branch = f" (branch {spec['branch']})" if spec.get("branch") else ""
                unpinned.append({"package": normalize_name(str(name)), "file": "Cargo.toml",
                                 "line": 0, "specifier": f"git = {spec['git']}{branch}"})  # fmt: skip
    return unpinned


# A lockfile pins every npm dependency, whatever range package.json asks for.
_NPM_LOCKFILES = ("package-lock.json", "npm-shrinkwrap.json", "yarn.lock", "pnpm-lock.yaml",
                  "bun.lock", "bun.lockb")  # fmt: skip
_NPM_EXACT = re.compile(r"^=?v?\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?$")


def _npm_unpinned(root: Path) -> list[dict[str, Any]]:
    """package.json dependencies that are not an exact version, when no lockfile pins them:
    every install may then get other code (`^1.2.0`, `~1.2`, `*`, `latest`, a git branch)."""

    if any((root / name).is_file() for name in _NPM_LOCKFILES):
        return []
    data = _load_json((root / "package.json").read_text(encoding="utf-8", errors="replace")) if (
        root / "package.json"
    ).is_file() else {}  # fmt: skip
    unpinned: list[dict[str, Any]] = []
    for section in ("dependencies", "devDependencies", "optionalDependencies"):
        table = data.get(section) if isinstance(data, dict) else None
        if not isinstance(table, dict):
            continue
        for name, spec in table.items():
            text = str(spec).strip()
            # A local path or a workspace package is not downloaded.
            if text.startswith(("file:", "link:", "workspace:", "portal:")) or _NPM_EXACT.match(
                text
            ):
                continue
            unpinned.append({"package": str(name), "file": "package.json", "line": 0,
                             "specifier": f"{name}@{text}"})  # fmt: skip
    return unpinned


def _pom_dependencies(path: Path, *, resolve_managed: bool = False) -> list[tuple[str, str]]:
    """(groupId:artifactId, version) for each dependency in pom.xml, `${property}` resolved
    from <properties>; a version the parent or a BOM manages is empty."""

    if not path.is_file():
        return []
    try:
        tree = ET.parse(path)
    except (OSError, ET.ParseError):
        return []

    def local(tag: str) -> str:
        return tag.rsplit("}", 1)[-1]

    root = tree.getroot()
    properties: dict[str, str] = {}
    for element in root:
        if local(element.tag) == "properties":
            properties = {local(p.tag): (p.text or "").strip() for p in element}

    # Count the local management declaration as the pin for an otherwise
    # unversioned direct dependency. Never borrow a sibling or profile version.
    managed = set(root.findall("{*}dependencyManagement/{*}dependencies/{*}dependency"))
    direct = set(root.findall("{*}dependencies/{*}dependency"))
    versions: dict[tuple[str, str, str], set[str]] = {}
    missing: list[tuple[str, str, str]] = []
    found: list[tuple[str, str]] = []
    for element in root.iter():
        if local(element.tag) != "dependency":
            continue
        fields = {local(child.tag): (child.text or "").strip() for child in element}
        version = re.sub(r"\$\{([^}]+)\}", lambda m: properties.get(m[1], m[0]),
                         fields.get("version", ""))  # fmt: skip
        if fields.get("groupId") and fields.get("artifactId"):
            package = f"{fields['groupId']}:{fields['artifactId']}"
            key = (package, fields.get("type", "jar"), fields.get("classifier", ""))
            if element in managed:
                versions.setdefault(key, set()).add(version)
            if resolve_managed and element in direct and not version:
                missing.append(key)
            else:
                found.append((package, version))
    for key in missing:
        choices = versions.get(key, set())
        if len(choices) != 1 or not next(iter(choices)):
            found.append((key[0], ""))
    return found


def _from_pom(path: Path, *, resolve_managed: bool = False) -> list[dict[str, Any]]:
    return [
        {"file": "pom.xml", "name": name, "version": version, "license": "", "has_hash": False}
        for name, version in _pom_dependencies(path, resolve_managed=resolve_managed)
    ]


_MAVEN_MOVING = re.compile(r"^[\[(]|^(?:LATEST|RELEASE)$|-SNAPSHOT$")


def _pom_unpinned(path: Path) -> list[dict[str, Any]]:
    """pom.xml dependencies whose version is a range, LATEST, RELEASE or a -SNAPSHOT."""

    return [{"package": name, "file": "pom.xml", "line": 0, "specifier": version}
            for name, version in _pom_dependencies(path) if _MAVEN_MOVING.search(version)]  # fmt: skip


def registry_name_is_safe(ecosystem: str, name: str) -> bool:
    """Reject URLs, local paths, userinfo and control characters before reporting or lookup."""
    if ecosystem == "javascript":
        return bool(re.fullmatch(r"(?:@[A-Za-z0-9._~-]+/)?[A-Za-z0-9._~-]+", name))
    if ecosystem == "go":
        return all(
            part not in ("", ".", "..") and re.fullmatch(r"[A-Za-z0-9._~-]+", part)
            for part in name.split("/")
        )
    if ecosystem == "java":
        return bool(re.fullmatch(r"[A-Za-z0-9_.-]+:[A-Za-z0-9_.-]+", name))
    return bool(re.fullmatch(r"[A-Za-z0-9_.-]+", name))


def _online_licenses(
    packages: list[dict[str, Any]], violations: list[dict[str, str]], policy: str
) -> tuple[list[dict[str, str]], str | None]:
    """Return unresolved pins and any service error retained alongside a local blocker."""

    from .depsdev import DepsDevError, licenses

    # Unknown and undeclared: deps.dev would only repeat a license the lockfile declares.
    unknown = [
        p for p in packages if p.get("license_category") == "UNKNOWN" and not p.get("declared")
    ]
    for package in unknown:
        if not registry_name_is_safe(package["ecosystem"], package["name"]) or any(
            char in package["version"] for char in ("/", "@", ":", "\\", "\n", "\r")
        ):
            raise DepsDevError(f"unsafe package coordinates in {package['file']}")
    pins = ((str(p["ecosystem"]), str(p["name"]), str(p["version"])) for p in unknown)
    error = None
    try:
        found = licenses(pins)
    except DepsDevError:
        # Preserve the usual service error unless the local audit already proved a failure.
        if not any(item["severity"] == "HIGH" for item in violations):
            raise
        found = {}
        error = "The online license lookup failed. Retry when deps.dev is available."
    # A locally classified package is already excluded above. Its bare name
    # must not suppress a different package or version from another lockfile.
    for package in unknown:
        names = found.get(
            (str(package["ecosystem"]), str(package["name"]), str(package["version"]))
        )
        if not names:
            continue
        categories = {
            classify_license(str(package["name"]), license_id, ecosystem=package["ecosystem"])
            for license_id in names
        }
        if "COPYLEFT_RESTRICTED" in categories:
            category = "COPYLEFT_RESTRICTED"
        elif categories == {"PERMISSIVE"}:
            category = "PERMISSIVE"
        else:
            category = "UNKNOWN"
        package["license_category"] = category
        package["license"] = " OR ".join(names)
        if policy == "permissive" and category == "COPYLEFT_RESTRICTED":
            violations.append({
                "severity": "HIGH", "category": "LICENSE_RISK", "package": str(package["name"]),
                "file": str(package["file"]), "license_source": "deps.dev",
                "message": f"Package '{package['name']}' {package['version']} is under "
                f"{', '.join(names)} (deps.dev), a copyleft license restricting proprietary use.",
            })  # fmt: skip

    unresolved = [
        {key: str(package[key]) for key in ("file", "ecosystem", "name", "version")}
        for package in unknown
        if package["license_category"] == "UNKNOWN"
    ]
    return unresolved, error


def classify_license(name: str, declared: str = "", *, ecosystem: str | None = None) -> str:
    norm_declared = declared.strip().lower()
    if norm_declared in _COPYLEFT_LICENSES or any(
        cl in norm_declared for cl in ("gpl", "agpl", "lgpl", "sspl")
    ):
        return "COPYLEFT_RESTRICTED"
    if norm_declared in _PERMISSIVE_LICENSES:
        return "PERMISSIVE"

    # A project named requests in Cargo is not the Python distribution.
    key = normalize_name(name)
    known = _KNOWN_PACKAGE_LICENSES.get(key) if ecosystem in (None, "python") else None
    if not known and ecosystem in (None, "javascript"):
        known = _KNOWN_NPM_LICENSES.get(name)
    if known:
        if known in _COPYLEFT_LICENSES:
            return "COPYLEFT_RESTRICTED"
        if known in _PERMISSIVE_LICENSES:
            return "PERMISSIVE"

    return "UNKNOWN"


def audit_provenance(
    root: Path,
    policy: str = "permissive",
    allow_unpinned: bool = False,
    online: bool = False,
) -> dict[str, Any]:
    root = root.resolve()
    analyzed_lockfiles: list[str] = []

    # 1. Python packages
    py_pins = pinned_python_packages(root)
    py_lock_names = [
        f for f in sorted({*PYTHON_LOCKFILES, *_REQUIREMENT_FILES}) if (root / f).is_file()
    ]
    analyzed_lockfiles.extend(py_lock_names)

    # 2. JS packages
    js_pkgs = _from_package_lock_json(root / "package-lock.json", registry_names=online)
    if (root / "package-lock.json").is_file():
        analyzed_lockfiles.append("package-lock.json")

    # 3. Go packages: go.sum's inventory, and go.mod's requires
    go_pkgs = _from_go_sum(root / "go.sum")
    if (root / "go.sum").is_file():
        analyzed_lockfiles.append("go.sum")
    go_mod_pkgs = _from_go_mod(root / "go.mod", registry_names=online)

    # 4. Rust crates and 5. Java (Maven) dependencies
    other_pkgs = [
        ("go", go_mod_pkgs),
        ("rust", _from_cargo_lock(root / "Cargo.lock", registry_names=online)),
        ("java", _from_pom(root / "pom.xml", resolve_managed=online)),
    ]
    analyzed_lockfiles.extend(
        name
        for name in ("go.mod", "Cargo.lock", "Cargo.toml", "pom.xml", "package.json")
        if (root / name).is_file()
    )

    # Unpinned dependencies
    unpinned = [
        *_scan_unpinned_dependencies(root),
        *_cargo_unpinned(root / "Cargo.toml"),
        *_pom_unpinned(root / "pom.xml"),
        *_npm_unpinned(root),
    ]

    violations: list[dict[str, str]] = []

    # Check unpinned
    if not allow_unpinned:
        for u in unpinned:
            violations.append(
                {
                    "severity": "MEDIUM",
                    "category": "UNPINNED",
                    "package": u["package"],
                    "file": u["file"],
                    "message": f"Dependency '{u['package']}' is not strictly pinned ({u['specifier']}).",
                }
            )

    all_packages: list[dict[str, Any]] = []

    for p in py_pins:
        lic = classify_license(p.name, ecosystem="python")
        all_packages.append(
            {
                "ecosystem": "python",
                "name": p.name,
                "version": p.version,
                "file": p.path,
                "license_category": lic,
            }
        )
        if p.name in _SUSPICIOUS_NAMES:
            violations.append(
                {
                    "severity": "HIGH",
                    "category": "SUSPICIOUS_NAME",
                    "package": p.name,
                    "file": p.path,
                    "message": f"Package '{p.name}' matches known typosquatting heuristic.",
                }
            )
        if policy == "permissive" and lic == "COPYLEFT_RESTRICTED":
            violations.append(
                {
                    "severity": "HIGH",
                    "category": "LICENSE_RISK",
                    "package": p.name,
                    "file": p.path,
                    "message": f"Package '{p.name}' has copyleft license restricting proprietary use.",
                }
            )

    for js_item in js_pkgs:
        lic = classify_license(js_item["name"], js_item.get("license", ""), ecosystem="javascript")
        all_packages.append(
            {
                "ecosystem": "javascript",
                "name": js_item["name"],
                "version": js_item["version"],
                "file": js_item["file"],
                "license_category": lic,
                # What the lockfile declares, even when the classifier does not know it.
                "declared": js_item.get("license", ""),
            }
        )
        if normalize_name(js_item["name"]) in _SUSPICIOUS_NAMES:
            violations.append(
                {
                    "severity": "HIGH",
                    "category": "SUSPICIOUS_NAME",
                    "package": js_item["name"],
                    "file": js_item["file"],
                    "message": f"Package '{js_item['name']}' matches known typosquatting heuristic.",
                }
            )
        if policy == "permissive" and lic == "COPYLEFT_RESTRICTED":
            violations.append(
                {
                    "severity": "HIGH",
                    "category": "LICENSE_RISK",
                    "package": js_item["name"],
                    "file": js_item["file"],
                    "message": f"Package '{js_item['name']}' has copyleft license restricting proprietary use.",
                }
            )

    for go_item in go_pkgs:
        lic = classify_license(go_item["name"], go_item.get("license", ""), ecosystem="go")
        all_packages.append(
            {
                "ecosystem": "go",
                "name": go_item["name"],
                "version": go_item["version"],
                "file": go_item["file"],
                "license_category": lic,
            }
        )

    for ecosystem, items in other_pkgs:
        for item in items:
            lic = classify_license(item["name"], item.get("license", ""), ecosystem=ecosystem)
            all_packages.append({"ecosystem": ecosystem, "name": item["name"],
                                 "version": item["version"], "file": item["file"],
                                 "license_category": lic})  # fmt: skip
            # Match the audit's historical keys without changing the registry coordinates.
            key = normalize_name(item["name"]) if ecosystem == "rust" else item["name"].lower()
            if key in _SUSPICIOUS_NAMES:
                violations.append({
                    "severity": "HIGH", "category": "SUSPICIOUS_NAME", "package": item["name"],
                    "file": item["file"],
                    "message": f"Package '{item['name']}' matches known typosquatting heuristic.",
                })  # fmt: skip

    unverified, lookup_error = (
        _online_licenses(all_packages, violations, policy) if online else ([], None)
    )

    # Compute digest
    tree_str = json.dumps(
        sorted([f"{pkg.get('name')}=={pkg.get('version')}" for pkg in all_packages])
    )
    tree_digest = hashlib.sha256(tree_str.encode("utf-8")).hexdigest()

    perm_count = sum(1 for p in all_packages if p.get("license_category") == "PERMISSIVE")
    copyleft_count = sum(
        1 for p in all_packages if p.get("license_category") == "COPYLEFT_RESTRICTED"
    )
    unknown_count = sum(1 for p in all_packages if p.get("license_category") == "UNKNOWN")

    has_high = any(v["severity"] == "HIGH" for v in violations)
    has_med = any(v["severity"] == "MEDIUM" for v in violations)

    if has_high:
        verdict = "FAIL"
    elif unverified:
        verdict = "NOT_RUN"
    elif has_med:
        verdict = "WARNING"
    else:
        verdict = "PASS"

    return {
        "schema_version": PROVENANCE_SCHEMA_VERSION,
        "generated_at": datetime.now(UTC).isoformat(),
        "root": str(root),
        "policy": policy,
        "verdict": verdict,
        "lockfiles_analyzed": sorted(set(analyzed_lockfiles)),
        "total_packages": len(all_packages),
        "pinned_count": len(all_packages),
        "unpinned_count": len(unpinned),
        "license_summary": {
            "permissive": perm_count,
            "copyleft_restricted": copyleft_count,
            "unknown": unknown_count,
        },
        "dependency_tree_digest": tree_digest,
        "violations": violations,
        **({"unverified_licenses": unverified} if online else {}),
        **({"license_lookup_error": lookup_error} if lookup_error else {}),
    }


def render_provenance_markdown(report: Mapping[str, Any]) -> str:
    verdict = report.get("verdict", "UNKNOWN")
    tot = report.get("total_packages", 0)
    unpinned = report.get("unpinned_count", 0)
    lic_sum = report.get("license_summary", {})
    lockfiles = report.get("lockfiles_analyzed", [])
    violations = report.get("violations", [])
    digest = report.get("dependency_tree_digest", "")[:12]

    lines = [
        "# SDETKit Supply-Chain & License Provenance Radar",
        "",
        (
            f"**Verdict:** `{verdict}` | **Total Packages:** {tot} | "
            f"**Unpinned:** {unpinned} | **Tree Digest:** `{digest}...`"
        ),
        "",
        "### Provenance & License Summary",
        "",
        "| Metric | Count | Evaluation |",
        "|:---|:---:|:---|",
        f"| **Lockfiles Analyzed** | {len(lockfiles)} | `{', '.join(lockfiles) if lockfiles else 'none'}` |",
        f"| **Total Dependency Pins** | {tot} | Active in workspace |",
        f"| **Unpinned Wildcards** | {unpinned} | {'Zero unpinned dependencies' if unpinned == 0 else 'Unpinned packages detected'} |",
        f"| **Permissive Licenses** | {lic_sum.get('permissive', 0)} | MIT / Apache-2.0 / BSD verified |",
        f"| **Copyleft Restricted** | {lic_sum.get('copyleft_restricted', 0)} | {'Clean (zero copyleft viral risk)' if lic_sum.get('copyleft_restricted', 0) == 0 else 'Copyleft contamination risk'} |",
        f"| **Unknown Licenses** | {lic_sum.get('unknown', 0)} | Requires inspection |",
    ]

    if error := report.get("license_lookup_error"):
        lines.extend(["", str(error)])

    if unverified := report.get("unverified_licenses"):
        lines.extend(
            [
                "",
                "### Unverified licenses",
                "",
                "Review these versions manually or retry the online lookup.",
                "",
            ]
        )
        for pin in unverified:
            lines.append(f"- {pin['file']} — `{pin['name']}@{pin['version']}`")

    if violations:
        lines.extend(
            [
                "",
                "### Supply-Chain Findings & Violations",
                "",
                "| Severity | Category | Package | Source File | Finding |",
                "|:---:|:---:|:---|:---|:---|",
            ]
        )
        for v in violations:
            lines.append(
                f"| **{v.get('severity')}** | `{v.get('category')}` | `{v.get('package')}` | "
                f"`{v.get('file')}` | {v.get('message')} |"
            )

    return "\n".join(lines).strip() + "\n"


def provenance_main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="sdetkit provenance",
        description=(
            "Audit dependency lockfiles, copyleft license compliance, and "
            "supply-chain provenance attestations."
        ),
    )
    parser.add_argument(
        "root",
        nargs="?",
        default=".",
        help="Repository root directory to audit (default: .).",
    )
    parser.add_argument(
        "--policy",
        choices=["permissive", "allow-copyleft"],
        default="permissive",
        help="License enforcement policy (default: permissive).",
    )
    parser.add_argument(
        "--allow-unpinned",
        action="store_true",
        help="Do not flag unpinned dependencies as warnings.",
    )
    parser.add_argument(
        "--format",
        choices=["text", "json", "md"],
        default="text",
        help="Output format (default: text).",
    )
    parser.add_argument(
        "--online",
        action="store_true",
        help="Look up the licenses the lockfiles leave unknown (Go, Rust, Maven, often npm) on "
        "deps.dev. Without it the audit makes no network request.",
    )
    parser.add_argument("--out", help="Path to write JSON provenance report.")
    parser.add_argument("--summary-out", help="Path to write Markdown summary report.")

    raw = list(argv) if argv is not None else sys.argv[1:]
    if raw and raw[0] in ("provenance", "license-provenance"):
        raw = raw[1:]
    args = parser.parse_args(raw)

    root_path = Path(args.root).resolve()
    from .depsdev import DepsDevError

    try:
        report = audit_provenance(
            root=root_path,
            policy=args.policy,
            allow_unpinned=args.allow_unpinned,
            online=args.online,
        )
    except DepsDevError as exc:
        sys.stderr.write(f"provenance: the online license lookup failed: {exc}\n")
        return 2

    if error := report.get("license_lookup_error"):
        sys.stderr.write(f"provenance: {error}\n")
    md = render_provenance_markdown(report)

    if args.out:
        out_p = Path(args.out)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(json.dumps(report, indent=2), encoding="utf-8")

    if args.summary_out:
        sum_p = Path(args.summary_out)
        sum_p.parent.mkdir(parents=True, exist_ok=True)
        sum_p.write_text(md, encoding="utf-8")

    if args.format == "json":
        sys.stdout.write(json.dumps(report, indent=2) + "\n")
    elif args.format == "md":
        sys.stdout.write(md)
    else:
        sys.stdout.write(md)

    if report["verdict"] == "NOT_RUN":
        return 2
    return 0 if report.get("verdict") in ("PASS", "WARNING") else 1


main = provenance_main
