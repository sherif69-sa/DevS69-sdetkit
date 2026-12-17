"""The Rust half of the `install` lane: does the crate build the way the registry hands it out?

`cargo package` makes the `.crate` file `cargo publish` uploads: the files git does not ignore,
less what the manifest's `include` and `exclude` leave out, with path dependencies turned into
registry ones. Then it builds that file on its own, outside the checkout, the way a project that
depends on the crate builds it. A crate whose checkout builds can fail there, on a module or an
`include_str!` input that `include`, `exclude` or .gitignore leaves out: `cargo publish`
refuses the release, or, with `--no-verify`, users get a crate that does not build. Each such
file is a blocker (`install.build_fails`).

The half runs `cargo package --allow-dirty` in the checkout (the working tree as it is), with
its build in a temporary folder, and puts back a Cargo.lock that cargo changed. It applies to a
crate someone publishes: a `[package]` in the root Cargo.toml that is not `publish = false`,
with the `description` and `license` (or `license-file`) crates.io requires. A crate built
into a Python package (maturin, setuptools-rust) ships through the Python half instead.

What is not the crate's contents reads `not_run` with the reason: no cargo; a registry cargo
cannot reach; a dependency with no version (crates.io needs one), or at a version the registry
does not have yet (a crate of the same repository, published first); a file neither the
checkout nor the package has (one a build makes, or one missing everywhere); and a packaged
build that fails for another reason (a system library a build script needs).

A Cargo.lock the half cannot put back (a file another program holds, a read-only folder) also
reads `not_run`, whatever cargo said: the project is changed, so the result does not count.
The record names what stopped it and how to undo it; the lock as it was is saved with the
evidence.
"""

from __future__ import annotations

import posixpath
import re
import shutil
import subprocess
import tempfile
import tomllib
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from .. import lanes
from . import common

LANE_ID = "install"
VERIFY = "python -m sdetkit attack --lane install"
ENGINE = "cargo package, which builds the .crate file on its own"
INSTALL_TIMEOUT = 1800
RUST_SETUP = "Install Rust, which brings cargo: https://rustup.rs"
_ENV = {"CARGO_TERM_COLOR": "never"}
# rustc's words for a file it could not find: a module's file (it names both places it looked),
# and the input of include_str!, include_bytes! or include!.
_MODULE_FILES = re.compile(r'create file "([^"]+)" or "([^"]+)"')
_UNREADABLE = re.compile(
    r"couldn't read `?([^`\n]+?)`?: "
    r"(?:No such file or directory|The system cannot find the (?:file|path) specified)"
)
_NO_VERSION = re.compile(r"dependency `([^`]+)` does not specify a version")
_NOT_PUBLISHED = re.compile(
    r"no matching package named `([^`]+)` found"
    r"|failed to select a version for the requirement `([^`]+)`"
)
_OFFLINE = (
    "Couldn't resolve host",
    "Could not resolve host",
    "Couldn't resolve proxy",
    "Could not resolve proxy",
    "Couldn't connect to server",
    "Could not connect to server",
    "Failed to connect to",
    "Timeout was reached",
    "download of config.json failed",
    "failed to download",
    "spurious network error",
    "Unable to update registry",
    "failed to update registry",
    "failed to query replaced source registry",
    "SSL connect error",
)
# A curl error in cargo's "Caused by" chain (`[7] Could not connect to server`): libcurl's
# wording changes between versions, its numbered codes do not.
_CURL_ERROR = re.compile(r"^\s*\[\d+\] \S", re.M)
_PYTHON_BUILDERS = ("maturin", "setuptools_rust", "setuptools-rust")
_LIMIT = 200_000


def _toml(path: Path) -> dict[str, Any]:
    try:
        return tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
        return {}


def _field(package: Mapping[str, Any], shared: Mapping[str, Any], key: str) -> Any:
    """A `[package]` field, or the workspace's when the crate inherits it (`key.workspace`)."""

    value = package.get(key)
    if isinstance(value, dict) and value.get("workspace") is True:
        return shared.get(key)
    return value


def _built_by_python(root: Path) -> bool:
    """The crate ships inside a Python package: pyproject.toml builds it with maturin or
    setuptools-rust."""

    system = _toml(root / "pyproject.toml").get("build-system")
    if not isinstance(system, dict):
        return False
    requires = system.get("requires")
    names = [str(system.get("build-backend") or "")]
    names += [str(item) for item in requires] if isinstance(requires, list) else []
    return any(builder in name for name in names for builder in _PYTHON_BUILDERS)


def crate(root: Path) -> dict[str, Any] | None:
    """The root Cargo.toml's `[package]`, its version resolved, when it is a crate someone
    publishes to a registry; otherwise None."""

    data = _toml(root / "Cargo.toml")
    package = data.get("package")
    if not isinstance(package, dict) or not isinstance(package.get("name"), str):
        return None
    workspace = data.get("workspace")
    shared = workspace.get("package") if isinstance(workspace, dict) else None
    shared = shared if isinstance(shared, dict) else {}
    publish = _field(package, shared, "publish")
    if publish is False or publish == []:
        return None
    if not _field(package, shared, "description"):
        return None
    if not (_field(package, shared, "license") or _field(package, shared, "license-file")):
        return None
    if _built_by_python(root):
        return None
    return {**package, "version": str(_field(package, shared, "version") or "0.0.0")}


def _read(path: str) -> str:
    try:
        return Path(path).read_text(encoding="utf-8", errors="replace")[-_LIMIT:]
    except OSError:
        return ""


def _put_back(lock: Path, before: bytes | None) -> str | None:
    """Put Cargo.lock back as the lane found it: absent, or with the bytes it had.

    Returns what stopped it, or None when the file is as it was.
    """

    try:
        if before is None:
            lock.unlink(missing_ok=True)
        elif not lock.is_file() or lock.read_bytes() != before:
            lock.write_bytes(before)
    except OSError as exc:
        return f"{type(exc).__name__}: {exc}"
    return None


def _keep(evidence_dir: Path, before: bytes) -> Path | None:
    """The lock as the lane found it, saved with the evidence; None when it could not be saved."""

    kept = evidence_dir / "Cargo.lock.before"
    try:
        kept.parent.mkdir(parents=True, exist_ok=True)
        kept.write_bytes(before)
    except OSError:
        return None
    return kept


def _checkout_changed(
    ctx: lanes.LaneContext,
    engine: Mapping[str, Any],
    runs: Sequence[Mapping[str, Any]],
    before: bytes | None,
    stopped: str,
) -> dict[str, Any]:
    """`cargo package` wrote Cargo.lock and it could not be put back.

    The lane changed the project, so whatever cargo said is not reported as a result: the
    record says what is changed and how to undo it.
    """

    if before is None:
        undo = "Delete Cargo.lock (the project had none)"
    else:
        kept = _keep(Path(ctx.evidence_dir), before)
        undo = (
            "Restore Cargo.lock from version control (git checkout -- Cargo.lock)"
            if kept is None
            else f"Copy {kept} over Cargo.lock"
        )
    return common.not_run(
        LANE_ID, ctx, engine,
        "`cargo package` changed Cargo.lock, and sdetkit could not put it back as it was "
        f"({stopped}): the checkout is not as the lane found it, so its result does not count.",
        setup=f"{undo}, then run the lane again.", runs=runs,
    )  # fmt: skip


def _package_relative(text: str, name: str, version: str) -> str | None:
    """A path rustc printed, relative to the packaged crate's folder, or None when it is
    somewhere else (another crate's source)."""

    path = text.strip().replace("\\", "/")
    if path.startswith("/") or re.match(r"^[A-Za-z]:/", path):
        marker = f"/package/{name}-{version}/"
        if marker not in path:
            return None
        path = path.split(marker, 1)[1]
    path = posixpath.normpath(path)
    return None if path.startswith("../") or path in (".", "..") else path


def missing_files(output: str, name: str, version: str) -> list[tuple[str, ...]]:
    """Each file the packaged build could not find, as the places rustc looked for it."""

    found: list[tuple[str, ...]] = []
    for match in _MODULE_FILES.finditer(output):
        places = tuple(
            rel for rel in (_package_relative(g, name, version) for g in match.groups()) if rel
        )
        if places and places not in found:
            found.append(places)
    for match in _UNREADABLE.finditer(output):
        rel = _package_relative(match.group(1), name, version)
        if rel and (rel,) not in found:
            found.append((rel,))
    return found


def _ignored(root: Path, rel: str) -> bool:
    """Git ignores the file, so `cargo package` leaves it out of a crate in a git checkout."""

    git = lanes.find_tool("git")
    if git is None:
        return False
    try:
        done = subprocess.run(
            [git, "check-ignore", "-q", "--", rel],
            cwd=root,
            capture_output=True,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return done.returncode == 0


def _error_line(output: str) -> str:
    """The last line cargo starts with `error`, for a reason the lane cannot judge."""

    lines = [line.strip() for line in output.splitlines() if line.strip().startswith("error")]
    return lines[-1] if lines else "read the cargo-package output"


def _lane(
    ctx: lanes.LaneContext,
    engine: Mapping[str, Any],
    runs: Sequence[Mapping[str, Any]],
    findings: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    return lanes.build_lane(
        lane=LANE_ID,
        status=lanes.FAILED if findings else lanes.PASSED,
        engine=engine,
        evidence_dir=ctx.evidence_dir,
        tool_runs=runs,
        findings=findings,
    )


def _left_out(root: Path, rel: str, evidence: str) -> dict[str, Any]:
    if _ignored(root, rel):
        why, fix = (
            "git ignores it, so the package leaves it out",
            f"Commit {rel} (take it out of .gitignore), or make it in build.rs into OUT_DIR.",
        )
    else:
        why, fix = (
            "the package leaves it out",
            f"Add {rel} to `include` in Cargo.toml (or take it out of `exclude`).",
        )
    return lanes.build_finding(
        severity="blocker",
        location={"command": VERIFY},
        message=f"The published crate does not build: it needs {rel}, and {why}",
        evidence=f"{evidence} (the checkout has {rel})",
        fix=fix,
        verify=VERIFY,
        rule_id=f"{LANE_ID}.build_fails",
    )


def run(ctx: lanes.LaneContext, package: Mapping[str, Any]) -> dict[str, Any]:
    """The Rust half of the install lane, on the crate whose `[package]` is `package`."""

    engine = common.engine(ENGINE)
    cargo = lanes.find_tool("cargo")
    if cargo is None:
        return common.not_run(
            LANE_ID, ctx, engine,
            "cargo is not installed: the crate cannot be packaged and built.", setup=RUST_SETUP,
        )  # fmt: skip
    work = Path(tempfile.mkdtemp(prefix="sdetkit-install-cargo-"))
    lock = ctx.root / "Cargo.lock"
    before = lock.read_bytes() if lock.is_file() else None
    try:
        packed = lanes.run_tool(
            [cargo, "package", "--allow-dirty", "--no-metadata",
             "--target-dir", str(work / "target")],
            cwd=ctx.root, evidence_dir=ctx.evidence_dir, name="cargo-package",
            timeout=INSTALL_TIMEOUT, env=_ENV,
        )  # fmt: skip
    finally:
        stopped = _put_back(lock, before)
        shutil.rmtree(work, ignore_errors=True)
    runs = [packed]
    if stopped is not None:
        return _checkout_changed(ctx, engine, runs, before, stopped)
    if packed["rc"] == 0:
        return _lane(ctx, engine, runs, [])
    if packed["rc"] is None:
        return common.not_run(LANE_ID, ctx, engine,
                              "`cargo package` did not finish in time.",
                              setup="Run it where the build has more time.", runs=runs)  # fmt: skip
    output = f"{_read(str(packed['stderr']))}\n{_read(str(packed['stdout']))}"
    name, version = str(package["name"]), str(package["version"])
    findings: list[dict[str, Any]] = []
    unbuilt: list[str] = []
    for places in missing_files(output, name, version):
        found = next((rel for rel in places if (ctx.root / rel).is_file()), None)
        if found is None:
            unbuilt.append(places[0])
        else:
            findings.append(_left_out(ctx.root, found, _error_line(output)))
    if findings:
        return _lane(ctx, engine, runs, findings)
    if unbuilt:
        return common.not_run(
            LANE_ID, ctx, engine,
            "The packaged crate needs files that neither the checkout nor the package has (made "
            f"by a build, or missing everywhere): {', '.join(sorted(set(unbuilt))[:5])}.",
            setup="cargo build, then run the lane again.", runs=runs,
        )  # fmt: skip
    reason, setup = _why_not(output)
    return common.not_run(LANE_ID, ctx, engine, reason, setup=setup, runs=runs)


def _why_not(output: str) -> tuple[str, str]:
    """The reason and the next step for a `cargo package` that failed for a reason that is not
    a file the package leaves out."""

    no_version = _NO_VERSION.search(output)
    if no_version:
        dependency = no_version.group(1)
        return (
            f"`cargo package` refuses: the dependency `{dependency}` has no version, and the "
            "registry needs one.",
            f"Give `{dependency}` a version in Cargo.toml (or set `publish = false` if the crate "
            "is not published), then run the lane again.",
        )
    if any(marker in output for marker in _OFFLINE) or _CURL_ERROR.search(output):
        return (
            "cargo could not reach the registry to build the packaged crate.",
            "Run it where cargo can reach the registry.",
        )
    unpublished = _NOT_PUBLISHED.search(output)
    if unpublished:
        dependency = unpublished.group(1) or unpublished.group(2)
        return (
            f"The packaged crate depends on `{dependency}` at a version the registry does not "
            "have yet (a crate of this repository, published first?).",
            "Publish that crate first, then run the lane again.",
        )
    return (
        f"`cargo package` fails, and not for a file the package leaves out: {_error_line(output)}",
        "Read cargo's error in the cargo-package output, fix it, then run the lane again.",
    )
