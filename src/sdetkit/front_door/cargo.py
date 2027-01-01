"""Resolve the Cargo packages and targets required for an order comparison."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .. import lanes, rust_ci
from ..repo_model import RepoModel
from ..rust_tests import WorkspaceTargets
from ..security import safe_path

DEFAULT = "cargo test"
ALL = "cargo test --workspace"


def selection_problem(model: RepoModel) -> str:
    """Only replay literal selections. Never turn exclusions or features into a full pass."""

    suite = model.test_suites[0]
    if not suite.commands or set(suite.commands) - {DEFAULT, ALL}:
        return (
            "Rust order checks require cargo test or cargo test --workspace at the workspace root."
        )
    for item in model.test_suites:
        if item.unresolved_rust_workspace or item.rust_test_selection not in (
            "",
            "--workspace",
            "--all",
        ):
            return f"Cannot verify the Cargo workspace selection {item.rust_test_selection}."
    # A nested manifest can identify a member or an unrelated project. A separate
    # invocation in that directory may resolve different features than the root.
    for run in rust_ci.ci_runs(model.root, model.ci_files):
        if run.subcommand == "test" and (
            run.folder != suite.working_directory
            or not run.order_supported
            or run.env() != suite.env
        ):
            return f"Cannot reproduce the Cargo workspace selection in {run.source}."
    return ""


def _targets(packages: list[dict[str, Any]], root: Path) -> WorkspaceTargets:
    targets = WorkspaceTargets()
    labels: set[str] = set()
    for package in packages:
        name = package["name"]
        if not name or name in targets.packages:
            raise ValueError("missing or duplicate package name")
        targets.packages.add(name)
        for target in package["targets"]:
            source = safe_path(root, target["src_path"]).relative_to(root).as_posix()
            label = f"{name}/{source}"
            if target["test"]:
                key = (package["id"], target["name"], target["src_path"])
                if key in targets.binaries or label in labels or "::" in label:
                    raise ValueError(f"ambiguous Cargo test target {label}")
                labels.add(label)
                targets.binaries[key] = label
            if target["doctest"]:
                doc = "Doc-tests " + target["name"]
                if doc in targets.docs:
                    raise ValueError(f"ambiguous Cargo documentation target {doc}")
                targets.docs[doc] = f"{name}/{doc}"
    return targets


def selections(model: RepoModel, metadata: dict[str, Any]) -> dict[str, WorkspaceTargets]:
    """Use Cargo's resolved membership, including globs and default-members."""

    root = safe_path(model.root, model.test_suites[0].working_directory)
    if Path(metadata["workspace_root"]).resolve() != root:
        raise ValueError("Cargo resolved a different workspace root")
    members = set(metadata["workspace_members"])
    defaults = set(metadata["workspace_default_members"])
    packages = metadata["packages"]
    if (
        not defaults
        or not defaults <= members
        or len(members) != len(metadata["workspace_members"])
        or len(defaults) != len(metadata["workspace_default_members"])
        or len(members) != len(packages)
        or {item["id"] for item in packages} != members
    ):
        raise ValueError("incomplete workspace package metadata")
    member_dirs = {
        safe_path(root, p["manifest_path"]).parent.relative_to(model.root.resolve()).as_posix()
        for p in packages
    }
    if len(member_dirs) != len(packages):
        raise ValueError("ambiguous workspace manifests")
    if any(s.working_directory not in member_dirs for s in model.test_suites[1:]):
        raise ValueError("a nested crate is outside the resolved workspace")
    plans = {}
    commands = model.test_suites[0].commands
    if DEFAULT in commands:
        plans[DEFAULT] = _targets([p for p in packages if p["id"] in defaults], root)
    # A passing nonvirtual default can omit every member except the root package.
    if ALL in commands or defaults != members:
        plans[ALL] = _targets(packages, root)
    return plans


def prepare(
    model: RepoModel, attempt: Path, toolchain: str
) -> tuple[list[dict[str, Any]], dict[str, WorkspaceTargets], str]:
    prefix = ["rustup", "run", toolchain] if toolchain else []
    runs = []
    try:
        run = lanes.run_tool(
            [
                *prefix,
                "cargo",
                "metadata",
                "--no-deps",
                "--format-version=1",
                "--locked",
                "--offline",
            ],
            cwd=safe_path(model.root, model.test_suites[0].working_directory),
            evidence_dir=attempt,
            name="metadata",
            timeout=30,
            env={"RUSTUP_AUTO_INSTALL": "0", "CARGO_TARGET_DIR": str(attempt.resolve() / "target")},
        )
        runs.append(run)
        if run["rc"] != 0:
            return runs, {}, "Cargo could not resolve the locked workspace offline."
        data = json.loads(Path(run["stdout"]).read_text(encoding="utf-8"))
        return runs, selections(model, data), ""
    except (KeyError, ValueError, TypeError, OSError) as exc:
        return runs, {}, f"Cannot verify Cargo workspace membership: {exc}"
