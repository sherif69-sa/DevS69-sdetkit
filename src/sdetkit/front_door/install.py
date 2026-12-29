"""The `install` lane: does the package work when someone installs it fresh? (plan 2.2, 3.8)

The checkout can hide a broken package: the tests import from the source tree, with every
development dependency installed. This lane installs the project the way a user does, with
`pip install .` (not editable) into a new virtual environment, then, from a folder outside the
checkout:

- imports every top-level module the installed distribution holds (its RECORD), so a module
  left out of the package, or a dependency missing from the project's metadata, fails here;
- runs every console script it declares with `--help`, so an entry point that names a missing
  function fails here.

A confirmed failure is a blocker. Timeouts and an unreachable index leave checks untested.
When pip cannot reach the package index the lane is `not_run` with
the reason, never a pass. It applies to a Python project with packaging metadata
(`[project]` or `[build-system]` in pyproject.toml, setup.py or setup.cfg); to an npm package
someone installs (a package.json with a name, not private), which `install_npm` packs and
installs the same way; and to a crate someone publishes, which `install_cargo` packages and
builds on its own. A project that is more than one gets each, in one record.
"""

from __future__ import annotations

import json
import shutil
import sys
import tempfile
import tomllib
from pathlib import Path
from typing import Any

from .. import lanes
from ..repo_model import RepoModel
from . import common, install_cargo, install_npm

LANE_ID = "install"
VERIFY = "python -m sdetkit attack --lane install"
INSTALL_TIMEOUT = 900
RUN_TIMEOUT = 120
_OFFLINE = (
    "NewConnectionError",
    "Temporary failure in name resolution",
    "getaddrinfo failed",
    "Network is unreachable",
    "No connection could be made",
    "ProxyError",
)
# Run in the new environment: the distribution's top-level modules and console scripts.
_INSPECT = """
import importlib.metadata as metadata, json, sys
dist = metadata.distribution(sys.argv[1])
modules = set()
for file in dist.files or []:
    parts = file.parts
    if not parts or parts[0] in ("..", "__pycache__") or parts[0].endswith((".dist-info", ".data")):
        continue
    if len(parts) == 1 and file.suffix == ".py":
        modules.add(file.stem)
    elif len(parts) > 1 and file.suffix == ".py" and parts[0].isidentifier():
        modules.add(parts[0])
scripts = sorted(ep.name for ep in dist.entry_points if ep.group == "console_scripts")
print(json.dumps({"modules": sorted(modules), "scripts": scripts}))
"""


def _pyproject(root: Path) -> dict[str, Any]:
    try:
        return tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
        return {}


def _python_package(root: Path) -> bool:
    data = _pyproject(root)
    return bool("project" in data or "build-system" in data) or any(
        (root / name).is_file() for name in ("setup.py", "setup.cfg")
    )


def applies(model: RepoModel) -> bool:
    """The project is a package someone installs."""

    root = model.root
    return (
        _python_package(root)
        or install_npm.package(root) is not None
        or install_cargo.crate(root) is not None
    )


def _tail(path: str, limit: int = 1500) -> str:
    try:
        text = Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    return text.strip()[-limit:]


def _blocker(message: str, evidence: str, fix: str, rule: str) -> dict[str, Any]:
    return lanes.build_finding(
        severity="blocker",
        location={"command": VERIFY},
        message=message,
        evidence=evidence or message,
        fix=fix,
        verify=VERIFY,
        rule_id=f"{LANE_ID}.{rule}",
    )


def run(model: RepoModel, ctx: lanes.LaneContext) -> dict[str, Any]:
    halves: list[tuple[str, dict[str, Any]]] = []
    if _python_package(ctx.root):
        halves.append(("Python", _run_python(ctx)))
    manifest = install_npm.package(ctx.root)
    if manifest is not None:
        halves.append(("npm", install_npm.run(ctx, manifest)))
    package = install_cargo.crate(ctx.root)
    if package is not None:
        halves.append(("Rust", install_cargo.run(ctx, package)))
    if not halves:
        return common.not_run(
            LANE_ID, ctx, common.engine("pip install ., npm pack or cargo package"),
            "Not a package someone installs: no Python packaging metadata ([project] or "
            "[build-system] in pyproject.toml, setup.py, setup.cfg), no package.json with a "
            "name that is not private, and no published crate in Cargo.toml.",
            setup="Run the lane on a Python, npm or Rust package.",
        )  # fmt: skip
    if len(halves) == 1:
        return halves[0][1]
    return _merge(ctx, halves)


def _merge(ctx: lanes.LaneContext, halves: list[tuple[str, dict[str, Any]]]) -> dict[str, Any]:
    """Keep blockers and missing checks from every applicable package manager."""
    records = [record for _, record in halves]
    engine = common.engine("; ".join(str(record["engine"]["name"]) for record in records))
    runs = [run for record in records for run in record["tool_runs"]]
    findings = [finding for record in records for finding in record["findings"]]
    gaps = [f"{kind}: {r['not_run_reason']}" for kind, r in halves if r.get("not_run_reason")]
    setup = list(dict.fromkeys(str(r["setup_command"]) for r in records if r.get("setup_command")))
    return common.install_result(
        ctx, engine, runs, findings, incomplete=gaps, setup="\n".join(setup) or VERIFY
    )


def _run_python(ctx: lanes.LaneContext) -> dict[str, Any]:
    engine = common.engine("pip install . into a new virtual environment")
    python = lanes.find_tool(sys.executable)
    if python is None:
        return common.not_run(LANE_ID, ctx, engine, "No Python interpreter to build a venv with.")
    work = Path(tempfile.mkdtemp(prefix="sdetkit-install-"))
    try:
        return _check(ctx, engine, python, work)
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _check(
    ctx: lanes.LaneContext, engine: dict[str, Any], python: str, work: Path
) -> dict[str, Any]:
    runs: list[dict[str, Any]] = []
    venv = work / "venv"
    runs.append(lanes.run_tool([python, "-m", "venv", str(venv)], cwd=work,
                               evidence_dir=ctx.evidence_dir, name="venv", interpreter=python,
                               timeout=RUN_TIMEOUT))  # fmt: skip
    bin_dir = venv / ("Scripts" if sys.platform == "win32" else "bin")
    venv_python = bin_dir / ("python.exe" if sys.platform == "win32" else "python")
    if runs[-1]["rc"] is None:
        return common.not_run(
            LANE_ID,
            ctx,
            engine,
            "Creating the virtual environment timed out.",
            setup=VERIFY,
            runs=runs,
        )
    if runs[-1]["rc"] != 0 or not venv_python.is_file():
        return common.not_run(LANE_ID, ctx, engine, "Could not create a virtual environment.",
                              runs=runs)  # fmt: skip
    report = work / "pip-report.json"
    env = {"PIP_DISABLE_PIP_VERSION_CHECK": "1", "PIP_NO_INPUT": "1"}
    runs.append(lanes.run_tool(
        [str(venv_python), "-m", "pip", "install", "--report", str(report), str(ctx.root)],
        cwd=work, evidence_dir=ctx.evidence_dir, name="pip-install", interpreter=str(venv_python),
        timeout=INSTALL_TIMEOUT, env=env,
    ))  # fmt: skip
    if runs[-1]["rc"] is None:
        return common.not_run(
            LANE_ID, ctx, engine, "`pip install .` timed out.", setup=VERIFY, runs=runs
        )
    if runs[-1]["rc"] != 0:
        output = _tail(runs[-1]["stderr"], 4000) + _tail(runs[-1]["stdout"], 4000)
        offline = any(marker in output for marker in _OFFLINE)
        if not offline and "(from versions: none)" in output:
            # A misspelt dependency reads the same as an index pip cannot reach: ask the index
            # for pip itself, which every index has.
            runs.append(lanes.run_tool(
                [str(venv_python), "-m", "pip", "index", "versions", "pip"], cwd=work,
                evidence_dir=ctx.evidence_dir, name="pip-index-probe",
                interpreter=str(venv_python), timeout=RUN_TIMEOUT, env=env,
            ))  # fmt: skip
            offline = runs[-1]["rc"] != 0
        if offline:
            return common.not_run(LANE_ID, ctx, engine,
                                  "pip could not reach the package index to install the project.",
                                  setup="Run it where pip can reach the index.", runs=runs)  # fmt: skip
        return common.install_result(ctx, engine, runs, [_blocker(
            "`pip install .` fails on a fresh environment",
            _tail(runs[-1]["stderr"]) or _tail(runs[-1]["stdout"]),
            "Fix the packaging metadata or build so the project installs: read pip's error.",
            "install_fails",
        )])  # fmt: skip
    try:
        installed = json.loads(report.read_text(encoding="utf-8"))["install"]
        name = next(str(item["metadata"]["name"]) for item in installed if item.get("requested"))
    except (OSError, ValueError, KeyError, StopIteration, TypeError):
        return common.not_run(LANE_ID, ctx, engine,
                              "pip installed the project but wrote no report naming it.",
                              runs=runs)  # fmt: skip
    runs.append(lanes.run_tool([str(venv_python), "-I", "-c", _INSPECT, name], cwd=work,
                               evidence_dir=ctx.evidence_dir, name="inspect",
                               interpreter=str(venv_python), timeout=RUN_TIMEOUT))  # fmt: skip
    if runs[-1]["rc"] != 0:
        reason = "timed out" if runs[-1]["rc"] is None else "failed"
        return common.not_run(
            LANE_ID,
            ctx,
            engine,
            f"Inspecting the installed {name} {reason}.",
            setup=VERIFY,
            runs=runs,
        )
    try:
        provided = json.loads(Path(runs[-1]["stdout"]).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return common.not_run(
            LANE_ID, ctx, engine, f"Could not read what the installed {name} provides.", runs=runs
        )
    findings: list[dict[str, Any]] = []
    incomplete: list[str] = []
    for module in provided.get("modules") or []:
        runs.append(lanes.run_tool([str(venv_python), "-I", "-c", f"import {module}"], cwd=work,
                                   evidence_dir=ctx.evidence_dir, name=f"import-{module}",
                                   interpreter=str(venv_python), timeout=RUN_TIMEOUT))  # fmt: skip
        if runs[-1]["rc"] is None:
            incomplete.append(f"`import {module}` timed out.")
            continue
        if runs[-1]["rc"] != 0:
            error = _tail(runs[-1]["stderr"])
            findings.append(_blocker(
                f"`import {module}` fails after a fresh `pip install .`",
                error,
                "Declare every package the module imports in the project's dependencies, and "
                "include every module and data file in the package.",
                "import_fails",
            ))  # fmt: skip
    for script in provided.get("scripts") or []:
        path = bin_dir / (f"{script}.exe" if sys.platform == "win32" else script)
        runs.append(lanes.run_tool([str(path), "--help"], cwd=work, evidence_dir=ctx.evidence_dir,
                                   name=f"script-{script}", interpreter=str(venv_python),
                                   timeout=RUN_TIMEOUT))  # fmt: skip
        if runs[-1]["rc"] is None:
            incomplete.append(f"`{script} --help` timed out.")
            continue
        error = _tail(runs[-1]["stderr"])
        if runs[-1]["rc"] != 0 and "Traceback" in error:
            findings.append(_blocker(
                f"The `{script}` command crashes after a fresh `pip install .`",
                error,
                "Point the console script at a function that exists, and declare what it imports.",
                "script_fails",
            ))  # fmt: skip
    return common.install_result(ctx, engine, runs, findings, incomplete=incomplete)


LANE = lanes.Lane(id=LANE_ID, applies=applies, run=run)
