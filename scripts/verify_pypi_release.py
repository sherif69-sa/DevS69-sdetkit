#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

SCHEMA_VERSION = "sdetkit.pypi_release_verification.v1"
# Right after an upload, PyPI's JSON API and its simple index can each lag: a release that is
# not found yet, or that lists only some of its files. Wait up to 5 minutes for both.
ATTEMPTS = 20
DELAY_SECONDS = 15.0


def _distribution_hashes(rows: object, *, from_pypi: bool) -> dict[str, str]:
    """Reject ambiguous inventories before comparing them by filename."""
    if not isinstance(rows, list):
        raise ValueError("expected a list of distributions")
    result: dict[str, str] = {}
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("invalid distribution record")
        name = row.get("filename" if from_pypi else "name")
        if not isinstance(name, str) or not name or name in result:
            raise ValueError("missing or duplicate distribution filename")
        if from_pypi and row.get("yanked"):
            raise ValueError(f"PyPI has yanked {name}")
        hashes = row.get("digests") if from_pypi else row
        digest = hashes.get("sha256") if isinstance(hashes, dict) else None
        if not isinstance(digest, str) or not digest:
            raise ValueError(f"missing SHA-256 for {name}")
        result[name] = digest
    if not from_pypi:
        if (
            len(result) != 2
            or not any(name.endswith(".whl") for name in result)
            or not any(name.endswith(".tar.gz") for name in result)
        ):
            raise ValueError("the release manifest requires one wheel and one sdist")
        if any(not re.fullmatch(r"[0-9a-f]{64}", digest) for digest in result.values()):
            raise ValueError("invalid SHA-256 in release manifest")
    return result


def compare_distribution_hashes(
    manifest: dict[str, Any],
    pypi_payload: dict[str, Any],
) -> dict[str, object]:
    expected = _distribution_hashes(manifest.get("files"), from_pypi=False)
    actual = _distribution_hashes(pypi_payload.get("urls"), from_pypi=True)
    return {
        "schema_version": SCHEMA_VERSION,
        "ok": actual == expected,
        "expected": expected,
        "actual": actual,
        "missing": sorted(set(expected) - set(actual)),
        "unexpected": sorted(set(actual) - set(expected)),
        "digest_mismatches": sorted(
            name for name in set(expected) & set(actual) if expected[name] != actual[name]
        ),
    }


def fetch_sdetkit_release(
    version: str,
    *,
    attempts: int = ATTEMPTS,
    delay_seconds: float = DELAY_SECONDS,
    sleep: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    url = f"https://pypi.org/pypi/sdetkit/{version}/json"
    for attempt in range(1, attempts + 1):
        try:
            with urllib.request.urlopen(url, timeout=15) as response:
                payload = json.load(response)
            if not isinstance(payload, dict):
                raise ValueError("PyPI response must be a JSON object")
            return payload
        except urllib.error.HTTPError as error:
            # Not there yet (404), or PyPI itself failing (5xx): ask again. Anything else is final.
            if (error.code != 404 and error.code < 500) or attempt == attempts:
                raise
            why = (
                "did not resolve the release yet" if error.code == 404 else f"returned {error.code}"
            )
        except urllib.error.URLError as error:
            if attempt == attempts:
                raise
            why = f"was not reachable ({error.reason})"
        print(f"PyPI propagation attempt {attempt}/{attempts}: PyPI {why}")
        sleep(delay_seconds)
    raise RuntimeError("PyPI release lookup exhausted without a response")


def verify_release(
    manifest: dict[str, Any],
    fetch: Callable[[], dict[str, Any]],
    *,
    attempts: int = ATTEMPTS,
    delay_seconds: float = DELAY_SECONDS,
    sleep: Callable[[float], None] = time.sleep,
) -> dict[str, object]:
    """Compare PyPI's files with the manifest until PyPI lists all of them. A file whose digest
    differs, or a file the manifest does not have, is not a delay: that fails at once."""

    for attempt in range(1, attempts + 1):
        result = compare_distribution_hashes(manifest, fetch())
        if result["ok"] or result["digest_mismatches"] or result["unexpected"]:
            return result
        if attempt == attempts:
            return result
        print(
            f"PyPI propagation attempt {attempt}/{attempts}: not listed yet: "
            + ", ".join(result["missing"])  # type: ignore[arg-type]
        )
        sleep(delay_seconds)
    raise RuntimeError("unreachable")


def install_from_index(
    version: str,
    *,
    attempts: int = ATTEMPTS,
    delay_seconds: float = DELAY_SECONDS,
    run: Callable[[list[str]], int] = lambda argv: subprocess.run(argv, check=False).returncode,
    sleep: Callable[[float], None] = time.sleep,
) -> bool:
    """Install `sdetkit==version` from PyPI's simple index, as a user would, waiting for the
    index to serve it."""

    argv = [
        sys.executable,
        "-m",
        "pip",
        "install",
        "--no-cache-dir",
        "--index-url",
        "https://pypi.org/simple/",
        f"sdetkit=={version}",
    ]
    for attempt in range(1, attempts + 1):
        if run(argv) == 0:
            return True
        if attempt < attempts:
            print(f"PyPI's index does not serve sdetkit=={version} yet ({attempt}/{attempts})")
            sleep(delay_seconds)
    return False


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify PyPI files against a release manifest")
    parser.add_argument("--version", required=True)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument(
        "--install",
        action="store_true",
        help="Then install the release from PyPI's simple index, as a user would",
    )
    args = parser.parse_args()

    if args.manifest.resolve() == args.out.resolve():
        parser.error("--out must differ from --manifest")
    result: dict[str, object] = {
        "schema_version": SCHEMA_VERSION,
        "version": args.version,
        "ok": False,
        "files_ok": False,
        "install_status": "not_run" if args.install else "not_requested",
    }
    # An interruption during either retry loop must not leave an old success on disk.
    args.out.parent.mkdir(parents=True, exist_ok=True)
    pending = {**result, "error": "Verification incomplete"}
    args.out.write_text(json.dumps(pending, sort_keys=True) + "\n", encoding="utf-8")

    stage = "Reading the release manifest"
    try:
        manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
        if (
            not isinstance(manifest, dict)
            or manifest.get("version") != args.version
            or manifest.get("tag") != f"v{args.version}"
        ):
            result["error"] = "Manifest version and tag must match --version"
        else:
            _distribution_hashes(manifest.get("files"), from_pypi=False)
            stage = "Checking PyPI distribution hashes"
            result.update(verify_release(manifest, lambda: fetch_sdetkit_release(args.version)))
            result["files_ok"] = result["ok"]
            if result["files_ok"] is True and args.install:
                stage = "Installing the release from PyPI"
                result["install_status"] = "failed"
                result["ok"] = install_from_index(args.version)
                if result["ok"] is True:
                    result["install_status"] = "passed"
                else:
                    result["error"] = f"sdetkit=={args.version} did not install from PyPI's index"
    except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError) as exc:
        result["ok"] = False
        result["error"] = f"{stage} failed ({type(exc).__name__})"

    args.out.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps(result, sort_keys=True))
    if "error" in result:
        print(result["error"], file=sys.stderr)
    return 0 if result["ok"] is True else 1


if __name__ == "__main__":
    raise SystemExit(main())
