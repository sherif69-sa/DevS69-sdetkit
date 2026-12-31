"""Bind each field-corpus job to the wheel built by its plan job."""

from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import json
import os
import subprocess
import tomllib
from pathlib import Path


def check_installed(version: str, digest: str) -> None:
    import sdetkit

    dist = importlib.metadata.distribution("sdetkit")
    if dist.version != version or dist.metadata["Name"] != "sdetkit":
        raise SystemExit("Installed sdetkit does not match pyproject.toml")
    origin = json.loads(dist.read_text("direct_url.json") or "{}")
    if origin.get("archive_info", {}).get("hashes", {}).get("sha256") != digest:
        raise SystemExit("pip did not install the corpus wheel")
    package = Path(sdetkit.__file__).resolve()
    if not any(
        str(file) == "sdetkit/__init__.py" and Path(file.locate()).resolve() == package
        for file in dist.files or ()
    ):
        raise SystemExit("The imported sdetkit is outside the installed distribution")
    print(f"Installed sdetkit {version} from {package} (wheel SHA-256 {digest})")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=("build", "verify", "installed"))
    parser.add_argument("directory", type=Path)
    parser.add_argument(
        "--requirements", type=Path, help="Write a new pip requirements file for the verified wheel"
    )
    args = parser.parse_args()
    if args.requirements is not None and args.stage != "verify":
        parser.error("--requirements is only available for verify")
    project = tomllib.loads(Path("pyproject.toml").read_text(encoding="utf-8"))["project"]
    version = project["version"]
    wheels = list(args.directory.glob("*.whl"))
    if len(wheels) != 1 or wheels[0].is_symlink() or not wheels[0].is_file():
        raise SystemExit("Expected exactly one regular wheel file")
    if project["name"] != "sdetkit" or not wheels[0].name.startswith(f"sdetkit-{version}-"):
        raise SystemExit("The wheel does not match pyproject.toml")
    with wheels[0].open("rb") as wheel:
        digest = hashlib.file_digest(wheel, "sha256").hexdigest()
    source = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    if args.stage == "build":
        print(f"source_sha={source}\nwheel_sha256={digest}")
        return
    if source != os.environ.get("SOURCE_SHA"):
        raise SystemExit("The checkout differs from the commit that built the wheel")
    if digest != os.environ.get("WHEEL_SHA256"):
        raise SystemExit("The wheel differs from the one built for the corpus")
    if args.requirements is not None:
        # Bind pip to these exact bytes even if the wheel changes before installation.
        requirement = f"{wheels[0].absolute().as_uri()} --hash=sha256:{digest}\n"
        try:
            with args.requirements.open("x", encoding="utf-8") as output:
                output.write(requirement)
        except OSError as exc:
            raise SystemExit(f"Cannot create fresh corpus requirements file: {exc}") from exc
    if args.stage == "installed":
        check_installed(version, digest)


if __name__ == "__main__":
    main()
