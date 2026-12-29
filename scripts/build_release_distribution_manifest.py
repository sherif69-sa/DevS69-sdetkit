#!/usr/bin/env python3
from __future__ import annotations

import argparse
import hashlib
import json
import re
from pathlib import Path

TAG_RE = re.compile(r"^v\d+\.\d+\.\d+$")
SHA_RE = re.compile(r"^[0-9a-f]{40}$")
SCHEMA_VERSION = "sdetkit.release_distribution_manifest.v1"


def _release_files(dist_dir: Path, version: str) -> list[Path]:
    # Both workflows upload dist/*, so an extra build must stop the release.
    if dist_dir.is_symlink() or not dist_dir.is_dir():
        raise ValueError("release build needs a distribution directory without symlinks")
    paths = sorted(dist_dir.iterdir())
    for path in paths:
        if path.is_symlink() or not path.is_file():
            raise ValueError(f"expected a regular file in the release build: {path.name}")

    wheels = [path for path in paths if path.name.endswith(".whl")]
    sdists = [path for path in paths if path.name.endswith(".tar.gz")]
    if not wheels:
        raise ValueError("release build did not produce a wheel")
    if not sdists:
        raise ValueError("release build did not produce an sdist")
    if len(paths) != 2:
        raise ValueError("release build must contain exactly one wheel and one sdist")

    # Wheel names allow a build number before the Python, ABI and platform tags.
    tag = r"[A-Za-z0-9_]+(?:\.[A-Za-z0-9_]+)*"
    wheel = rf"sdetkit-{re.escape(version)}-(?:[0-9][A-Za-z0-9_.]*-)?{tag}-{tag}-{tag}\.whl"
    if not re.fullmatch(wheel, wheels[0].name):
        raise ValueError(f"expected a wheel for sdetkit {version}, got {wheels[0].name}")
    if sdists[0].name != f"sdetkit-{version}.tar.gz":
        raise ValueError(f"expected an sdist for sdetkit {version}, got {sdists[0].name}")
    return paths


def build_manifest(
    *,
    dist_dir: Path,
    tag: str,
    version: str,
    source_sha: str,
) -> dict[str, object]:
    if not TAG_RE.fullmatch(tag):
        raise ValueError("release tag must match vX.Y.Z")
    if tag.removeprefix("v") != version:
        raise ValueError("release tag and package version do not match")
    if not SHA_RE.fullmatch(source_sha):
        raise ValueError("source SHA must be a 40-character lowercase hexadecimal value")

    files = []
    for path in _release_files(dist_dir, version):
        data = path.read_bytes()
        if not data:
            raise ValueError(f"empty release distribution: {path.name}")
        files.append(
            {"name": path.name, "size_bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}
        )

    return {
        "schema_version": SCHEMA_VERSION,
        "source_sha": source_sha,
        "tag": tag,
        "version": version,
        "files": files,
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Build or verify the release distribution manifest"
    )
    parser.add_argument("--dist-dir", type=Path, default=Path("dist"))
    parser.add_argument("--tag", required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--source-sha", required=True)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--out", type=Path, help="write the build manifest")
    mode.add_argument("--verify", type=Path, help="compare downloads with this build manifest")
    args = parser.parse_args()

    payload = build_manifest(
        dist_dir=args.dist_dir,
        tag=args.tag,
        version=args.version,
        source_sha=args.source_sha,
    )
    if args.verify is not None:
        expected = json.loads(args.verify.read_text(encoding="utf-8"))
        if expected != payload:
            raise ValueError("downloaded distributions do not match the build manifest")
        print(f"Verified both release files for {args.tag} at {args.source_sha}")
        return 0
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps(payload, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
