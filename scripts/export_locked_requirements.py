"""Write the hash-checked install files in locks/ from uv.lock.

Every workflow, Dockerfile.runtime and scripts/bootstrap.sh install their dependencies with

    python -m pip install --require-hashes -r locks/<set>.txt

and the project itself with --no-deps and --no-build-isolation (an editable install, or in
Dockerfile.runtime a wheel), so pip checks the hash of every file it downloads and the
project build fetches nothing.
Each set below is one `uv export` of uv.lock. Used by `make lock` and the Dependabot
lock-refresh job after scripts/refresh_uv_lock.sh; CI runs it with --check.
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LOCKS = ROOT / "locks"

# Set name -> (extras, dependency groups). Each project set also gets the `build` group, so
# the project's own editable install can build without network.
PROJECT_SETS: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    "runtime": ((), ()),
    "dev-test": (("dev", "test"), ()),
    "dev-packaging": (("dev", "packaging"), ()),
    "dev-test-docs": (("dev", "test", "docs"), ()),
    "test-requirements": ((), ("test-requirements",)),
    "docs-requirements": ((), ("docs-requirements",)),
    "test-docs-requirements": ((), ("test-requirements", "docs-requirements")),
    "release": (("packaging",), ("test-requirements", "docs-requirements")),
    "pytest": ((), ("pytest",)),
    "fuzz": ((), ("fuzz",)),
}
# Set name -> the one dependency group it installs, without the project's dependencies.
TOOL_SETS: dict[str, str] = {
    "uv": "lock",
    "pip-audit": "audit",
    "cyclonedx-bom": "sbom",
    "pre-commit": "pre-commit",
    "cmake": "cmake",
}


def _uv() -> list[str]:
    found = shutil.which("uv")
    return [found] if found else [sys.executable, "-m", "uv"]


def export_args(name: str) -> list[str]:
    args = ["export", "--frozen", "--format", "requirements-txt", "--no-header"]
    args += ["--no-emit-project", "--no-default-groups"]
    if name in TOOL_SETS:
        return [*args, "--only-group", TOOL_SETS[name]]
    extras, groups = PROJECT_SETS[name]
    for extra in extras:
        args += ["--extra", extra]
    for group in ("build", *groups):
        args += ["--group", group]
    return args


def header(name: str) -> str:
    return (
        f"# Hash-checked install set `{name}`, generated from uv.lock by\n"
        "# scripts/export_locked_requirements.py (`make lock`); do not edit by hand.\n"
        f"#   python -m pip install --require-hashes -r locks/{name}.txt\n"
    )


def render(name: str) -> str:
    done = subprocess.run(
        [*_uv(), *export_args(name)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    if done.returncode != 0:
        raise SystemExit(f"uv export failed for locks/{name}.txt:\n{done.stderr}")
    body = done.stdout.replace("\r\n", "\n")
    return header(name) + body


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--check", action="store_true", help="fail if a file in locks/ is out of date"
    )
    args = parser.parse_args(argv)

    names = [*PROJECT_SETS, *TOOL_SETS]
    stale = []
    for name in names:
        path = LOCKS / f"{name}.txt"
        content = render(name)
        current = path.read_text(encoding="utf-8") if path.exists() else None
        if current == content:
            continue
        if args.check:
            stale.append(path.relative_to(ROOT).as_posix())
            continue
        LOCKS.mkdir(exist_ok=True)
        path.write_text(content, encoding="utf-8", newline="\n")
        print(f"wrote {path.relative_to(ROOT).as_posix()}")
    expected = {f"{name}.txt" for name in names}
    extra = sorted(p.name for p in LOCKS.glob("*.txt") if p.name not in expected)
    if extra:
        stale += [f"locks/{name} (not a known set)" for name in extra]
    if stale:
        print("Out of date with uv.lock; run `make lock`:", *stale, sep="\n  ")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
