"""Dependency licenses from deps.dev (https://deps.dev), for `experimental provenance --online`.

go.mod, Cargo.lock and pom.xml hold no licenses, and package-lock.json often leaves them out,
so an offline audit reads those dependencies' licenses as unknown. deps.dev knows the declared
licenses of every version on npm, Go, crates.io, Maven Central and PyPI. Online only, and only
for a dependency whose license is still unknown: a project with none makes no request.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterable
from typing import Any

VERSION_URL = "https://api.deps.dev/v3/systems/{system}/packages/{name}/versions/{version}"
TIMEOUT = 20
MAX_LOOKUPS = 300
# sdetkit's ecosystems, in deps.dev's names.
SYSTEMS = {"python": "pypi", "javascript": "npm", "go": "go", "rust": "cargo", "java": "maven"}

Fetch = Callable[[str], Any]


class DepsDevError(RuntimeError):
    """deps.dev could not be reached."""


def _fetch(url: str) -> Any:
    request = urllib.request.Request(url, headers={"User-Agent": "sdetkit-provenance"})  # noqa: S310
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as response:  # noqa: S310  # nosec B310
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None  # deps.dev does not know this version
        raise DepsDevError(f"could not reach deps.dev (https://api.deps.dev): {exc}") from exc
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        raise DepsDevError(f"could not reach deps.dev (https://api.deps.dev): {exc}") from exc


def version_url(ecosystem: str, name: str, version: str) -> str:
    return VERSION_URL.format(
        system=SYSTEMS[ecosystem],
        name=urllib.parse.quote(name, safe=""),
        version=urllib.parse.quote(version, safe=""),
    )


def licenses(
    packages: Iterable[tuple[str, str, str]], *, fetch: Fetch | None = None
) -> dict[tuple[str, str, str], list[str]]:
    """{(ecosystem, name, version): its declared licenses} for each package deps.dev knows."""

    fetch = fetch or _fetch  # looked up at call time, so a test can replace it
    found: dict[tuple[str, str, str], list[str]] = {}
    wanted = sorted({p for p in packages if p[0] in SYSTEMS and p[1] and p[2]})[:MAX_LOOKUPS]
    for ecosystem, name, version in wanted:
        try:
            data = fetch(version_url(ecosystem, name, version))
        except DepsDevError:
            if not found:
                raise
            # Keep completed lookups. The caller lists all remaining pins as unverified.
            break
        if not isinstance(data, dict):
            continue
        key = data.get("versionKey")
        if not isinstance(key, dict) or (
            key.get("system"),
            key.get("name"),
            key.get("version"),
        ) != (SYSTEMS[ecosystem].upper(), name, version):
            continue
        declared = data.get("licenses")
        if (
            isinstance(declared, list)
            and declared
            and all(isinstance(item, str) and item.strip() for item in declared)
        ):
            found[(ecosystem, name, version)] = declared
    return found
