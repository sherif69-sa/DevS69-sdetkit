"""`sdetkit doctor`: check the repository and the environment, then report the result.

This module holds the command entry point, the checks and the order they run in.
The rest lives in sibling modules:

- ``doctor_base``: constants and the check record helpers
- ``doctor_args``: the argument parser and flag expansion
- ``doctor_upgrade_audit``: the dependency upgrade check
- ``doctor_policy``: policy overrides, the gate and the score
- ``doctor_advice``: recommendations, hints and next actions
- ``doctor_enterprise``: enterprise insights and the follow-up pass output
- ``doctor_evidence``: the evidence pack
- ``doctor_output``: rendering and writing the report

Every name that moved is still importable from here. Tests replace ``_run``, ``_toml``
and the ``_check_*`` functions on this module, so the code that calls them stays here.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Callable
from importlib import import_module, metadata
from pathlib import Path
from typing import Any

from . import _toml, doctor_tool_report
from .doctor_advice import (
    _attach_next_action,
    _build_explain_payload,
    _build_hints,
    _build_quality_summary,
    _recommendations,
    _surface_consistency,
)
from .doctor_args import (
    _apply_profile_and_selection,
    _build_doctor_parser,
    _expand_check_groups,
    _split_cortex_args,
)
from .doctor_base import (
    CHECK_ORDER,
    EXIT_FAILED,
    SCHEMA_VERSION,
    SEVERITY_ORDER,
    _baseline_checks,
    _check_ran,
    _completeness,
    _make_check,
    _parse_check_csv,
    _write_out_file,
)
from .doctor_enterprise import (
    _build_enterprise_insights,
    _emit_next_pass_only,
    _load_adaptive_failure_bundle_signal,
)
from .doctor_output import (
    _apply_snapshot_options,
    _format_doctor_markdown,
    _render_text_report,
    _write_outputs,
)
from .doctor_policy import (
    _apply_policy,
    _calculate_score,
    _evaluate_gate,
    _resolve_policy_path,
    _resolve_threshold,
)
from .doctor_tools import run_tools, tools_disabled
from .doctor_upgrade_audit import _check_upgrade_audit
from .gates.project_env import (
    SDETKIT_SOURCE,
    own_import_names,
    resolve_project_python,
    setup_command,
)
from .import_hazards import find_stdlib_shadowing
from .intelligence.judgment import build_judgment, load_latest_previous_payload
from .repo_model import SDETKIT_INTERNAL, build_repo_model, is_sdetkit_source
from .security import SecurityError
from .state_dir import project_state_dir
from .utils.bools import coerce_bool
from .worktree import uncommitted_changes

# Names that moved to the doctor_* modules when this module was split up stay
# importable from here (`from sdetkit.doctor import NAME`): each is loaded from its new
# module the first time it is asked for, so this module imports none of them unused.
_MOVED: dict[str, str] = {
    "ADAPTIVE_FAILURE_BUNDLE_SCHEMA_VERSION": "doctor_base",
    "DEFAULT_RELEASE_FRESHNESS_BUCKETS": "doctor_base",
    "ENTERPRISE_RERUN_FAILED_COMMAND": "doctor_base",
    "ENTERPRISE_RERUN_HIGH_COMMAND": "doctor_base",
    "EVIDENCE_INCLUDES": "doctor_base",
    "EVIDENCE_MANIFEST_SCHEMA_VERSION": "doctor_base",
    "EVIDENCE_PROFILES": "doctor_base",
    "EVIDENCE_SCHEMA_VERSION": "doctor_base",
    "EXIT_OK": "doctor_base",
    "NEXT_PASS_SCHEMA_VERSION": "doctor_base",
    "_evidence_diagnostics_rows": "doctor_evidence",
    "_evidence_identity": "doctor_output",
    "_evidence_next_commands": "doctor_advice",
    "_format_next_action_text": "doctor_advice",
    "_int_value": "doctor_base",
    "_new_snapshot_evidence": "doctor_output",
    "_next_action_card": "doctor_advice",
    "_read_text": "doctor_base",
    "_select_evidence_rows": "doctor_evidence",
    "_stable_json": "doctor_base",
    "_string_list": "doctor_upgrade_audit",
    "_structured_recommendations": "doctor_evidence",
    "_write_evidence": "doctor_evidence",
}
_MOVED_MODULES = frozenset({"upgrade_audit"})


def __getattr__(name: str) -> Any:
    if name in _MOVED_MODULES:
        value: Any = import_module(f"{__package__}.{name}")
    elif name in _MOVED:
        value = getattr(import_module(f"{__package__}.{_MOVED[name]}"), name)
    else:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    globals()[name] = value
    return value


def _run(cmd: list[str], *, cwd: str | Path | None = None) -> tuple[int, str, str]:
    try:
        p = subprocess.run(
            cmd,
            cwd=str(cwd) if cwd is not None else None,
            text=True,
            encoding="utf-8",
            errors="replace",
            capture_output=True,
        )
    except OSError as exc:  # e.g. git is not installed
        return 127, "", str(exc)
    return p.returncode, p.stdout, p.stderr


def _python_info() -> dict[str, str]:
    return {
        "version": ".".join(str(x) for x in sys.version_info[:3]),
        "implementation": getattr(sys.implementation, "name", "python").capitalize(),
        "executable": sys.executable,
    }


def _package_info() -> dict[str, str]:
    name = "sdetkit"
    try:
        ver = metadata.version(name)
    except Exception:
        ver = "unknown"
    return {"name": name, "version": ver}


def _in_virtualenv() -> bool:
    if os.environ.get("VIRTUAL_ENV"):
        return True
    return sys.prefix != getattr(sys, "base_prefix", sys.prefix)


def _check_pyproject_toml(root: Path) -> tuple[bool, str]:
    path = root / "pyproject.toml"
    if not path.exists():
        return False, "pyproject.toml is missing"
    try:
        with path.open("rb") as f:
            _toml.loads(f.read().decode("utf-8"))
    except Exception as exc:
        return False, f"pyproject.toml parse failed: {exc}"
    return True, "pyproject.toml is valid TOML"


# Files that declare a Python project without pyproject.toml (setuptools before PEP 621).
_LEGACY_PYTHON_PROJECT_FILES = ("setup.py", "setup.cfg")


def _missing_pyproject_check(root: Path) -> dict[str, Any]:
    """A repository without pyproject.toml is not broken: Go, JavaScript or Rust repositories
    have none, and setuptools projects may declare themselves in setup.py or setup.cfg."""

    legacy = [name for name in _LEGACY_PYTHON_PROJECT_FILES if (root / name).is_file()]
    if legacy:
        return _make_check(
            ok=True,
            severity="low",
            summary=f"no pyproject.toml; {legacy[0]} declares the project",
            fix=["Consider adding pyproject.toml with [project] metadata (PEP 621)."],
        )
    return _make_check(
        ok=True,
        severity="high",
        summary="no pyproject.toml: not a Python package, nothing to check",
        skipped=True,
    )


def _project_version_from_pyproject(root: Path) -> tuple[str | None, str | None]:
    path = root / "pyproject.toml"
    if not path.exists():
        return None, "pyproject.toml is missing"
    try:
        payload = _toml.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        return None, f"pyproject.toml parse failed: {exc}"
    if not isinstance(payload, dict):
        return None, "pyproject.toml did not parse to a table"
    project = payload.get("project")
    if not isinstance(project, dict):
        return None, "[project] table is missing"
    version = project.get("version")
    if not isinstance(version, str) or not version.strip():
        return None, "[project].version is missing"
    return version.strip(), None


# Where projects keep their release notes, most common first.
_CHANGELOG_NAMES = (
    "CHANGELOG.md",
    "CHANGES.md",
    "HISTORY.md",
    "NEWS.md",
    "RELEASE_NOTES.md",
    "RELEASES.md",
    "CHANGELOG.rst",
    "CHANGES.rst",
    "HISTORY.rst",
    "NEWS.rst",
    "CHANGELOG.txt",
    "CHANGES.txt",
    "HISTORY.txt",
    "NEWS.txt",
    "CHANGELOG",
    "CHANGES",
    "HISTORY",
    "NEWS",
)


def _release_version(root: Path) -> tuple[str | None, str, str | None]:
    """The version the project releases, the file it comes from, and why it is missing.

    A version computed at build time (PEP 621 `dynamic`, setup.py) or taken from git tags (Go)
    is not missing: there is just no fixed version to look up in the changelog. A project
    with no manifest at all has no version to check.
    """

    pyproject = root / "pyproject.toml"
    if pyproject.is_file():
        try:
            payload = _toml.loads(pyproject.read_text(encoding="utf-8"))
        except Exception as exc:
            return None, "pyproject.toml", f"pyproject.toml parse failed: {exc}"
        project = payload.get("project") if isinstance(payload, dict) else None
        if isinstance(project, dict):
            version = project.get("version")
            if isinstance(version, str) and version.strip():
                return version.strip(), "pyproject.toml", None
            dynamic = project.get("dynamic")
            if isinstance(dynamic, list) and "version" in dynamic:
                return None, "pyproject.toml", None
            return None, "pyproject.toml", "[project].version is missing"
    for name in _LEGACY_PYTHON_PROJECT_FILES:
        if (root / name).is_file():
            return None, name, None
    cargo = root / "Cargo.toml"
    if cargo.is_file():
        try:
            manifest = _toml.loads(cargo.read_text(encoding="utf-8"))
        except Exception:
            return None, "Cargo.toml", None
        package = manifest.get("package") if isinstance(manifest, dict) else None
        workspace = manifest.get("workspace") if isinstance(manifest, dict) else None
        shared = workspace.get("package") if isinstance(workspace, dict) else None
        for table in (package, shared):
            version = table.get("version") if isinstance(table, dict) else None
            if isinstance(version, str) and version.strip():
                return version.strip(), "Cargo.toml", None
        return None, "Cargo.toml", None
    package_json = root / "package.json"
    if package_json.is_file():
        try:
            manifest = json.loads(package_json.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None, "package.json", None
        version = manifest.get("version") if isinstance(manifest, dict) else None
        if isinstance(version, str) and version.strip():
            return version.strip(), "package.json", None
        return None, "package.json", None
    return None, "", None


def _changelog_mentions(text: str, version: str) -> bool:
    """Whether the changelog has a heading for `version`: `## [1.2.3] - 2026-01-15`,
    `## v1.2.3`, `## Version 1.2.3`, or a reStructuredText title `Version 1.2.3`. A
    development or pre-release version (`8.6.0.dev`, `2.0.0-rc.1`) also counts under the
    release it leads to."""

    release = re.match(r"\d+(?:\.\d+)*", version)
    candidates = [re.escape(version)]
    if release and release.group(0) != version:
        candidates.append(re.escape(release.group(0)))
    pattern = re.compile(
        rf"^(?:#+[ \t]*)?\[?(?:(?:version|release)[ \t]+)?v?(?:{'|'.join(candidates)})(?![\w.-])",
        re.M | re.I,
    )
    return bool(pattern.search(text))


def _release_tag_check_script(root: Path) -> str:
    """Return ``[tool.sdetkit.doctor] release_tag_check_script`` when declared."""

    path = root / "pyproject.toml"
    if not path.is_file():
        return ""
    try:
        payload = _toml.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    tool = payload.get("tool") if isinstance(payload, dict) else None
    sdetkit_cfg = tool.get("sdetkit") if isinstance(tool, dict) else None
    doctor_cfg = sdetkit_cfg.get("doctor") if isinstance(sdetkit_cfg, dict) else None
    script = doctor_cfg.get("release_tag_check_script") if isinstance(doctor_cfg, dict) else None
    return script if isinstance(script, str) else ""


def _check_release_meta(
    root: Path,
) -> tuple[bool, str, list[dict[str, Any]], list[str], dict[str, Any]]:
    evidence: list[dict[str, Any]] = []
    fix: list[str] = []
    meta: dict[str, Any] = {}

    version, source, verr = _release_version(root)
    if verr:
        evidence.append({"type": "pyproject_version", "message": verr, "path": "pyproject.toml"})
        fix.append(
            "Fix pyproject.toml syntax."
            if verr.startswith("pyproject.toml parse failed")
            else "Set [project].version in pyproject.toml, or list it in [project].dynamic."
        )
    if version:
        meta["version"] = version
    if source:
        meta["version_source"] = source

    # Release notes may live in a changelog file or elsewhere (GitHub releases, the docs):
    # a changelog that exists must cover the version; none at all is not a failure.
    changelog = next((root / name for name in _CHANGELOG_NAMES if (root / name).is_file()), None)
    meta["changelog"] = changelog.name if changelog else ""
    if changelog is not None and version:
        text = changelog.read_text(encoding="utf-8", errors="replace")
        if not _changelog_mentions(text, version):
            evidence.append(
                {
                    "type": "changelog",
                    "message": f"missing changelog heading for {version}",
                    "path": changelog.name,
                }
            )
            fix.append(
                f"Add a {changelog.name} heading for {version} (e.g., ## [{version}] or ## v{version})."
            )

    # The release workflow/tag-check wiring is a repository convention, so it is
    # only verified when the repository declares its tag-check script.
    tag_check_script = _release_tag_check_script(root)
    if tag_check_script:
        wf_candidates = [
            root / ".github" / "workflows" / "release.yml",
            root / ".github" / "workflows" / "release.yaml",
        ]
        wf = next((x for x in wf_candidates if x.exists()), None)
        if wf is None:
            evidence.append(
                {
                    "type": "missing_file",
                    "message": "release workflow is missing",
                    "path": ".github/workflows/release.yml",
                }
            )
            fix.append(f"Add .github/workflows/release.yml that runs {tag_check_script}.")
        elif tag_check_script not in wf.read_text(encoding="utf-8", errors="replace"):
            evidence.append(
                {
                    "type": "workflow",
                    "message": f"release workflow does not run {tag_check_script}",
                    "path": wf.relative_to(root).as_posix(),
                }
            )
            fix.append(
                f"Update the release workflow to run {tag_check_script} on the resolved tag."
            )

        if not (root / tag_check_script).exists():
            evidence.append(
                {
                    "type": "missing_file",
                    "message": "release tag/version check script missing",
                    "path": tag_check_script,
                }
            )
            fix.append(f"Add {tag_check_script} used by the release workflow.")

    ok = not bool(evidence)
    # Nothing declares a version, a changelog or a release script: nothing to check.
    meta["checked"] = bool(source or changelog is not None or tag_check_script)
    if not ok:
        summary = "release metadata missing or inconsistent"
    elif not meta["checked"]:
        summary = "no version, changelog or release script to check"
    elif version:
        summary = f"release metadata present for v{version}"
        if changelog is None:
            summary += "; no changelog file"
    elif changelog is not None:
        summary = f"release metadata present; no fixed version to look up in {changelog.name}"
    else:
        summary = "release metadata present; no fixed version and no changelog file"
    return ok, summary, evidence, fix, meta


def _is_ignored_binary(p: Path) -> bool:
    if any(part.endswith(".egg-info") for part in p.parts):
        return True
    if p.suffix.lower() == ".pyc":
        return True
    return "__pycache__" in p.parts


def _scan_non_ascii(root: Path) -> tuple[list[str], list[str]]:
    bad_rel: list[str] = []
    bad_stderr: list[str] = []
    for top in ("src", "tools"):
        base = root / top
        if not base.exists():
            continue
        for fp in base.rglob("*"):
            if not fp.is_file() or _is_ignored_binary(fp):
                continue
            try:
                b = fp.read_bytes()
            except OSError:
                continue
            if any(x >= 0x80 for x in b):
                rel = fp.relative_to(root).as_posix()
                bad_rel.append(rel)
                bad_stderr.append(f"non-ascii: {rel}")
    bad_rel.sort()
    bad_stderr.sort()
    return bad_rel, bad_stderr


# The fix for each CI group `_check_ci_workflows` finds missing.
_CI_GROUP_FIX = {
    "ci": "Add minimal CI workflow",
    "quality": "Add a CI step that runs a linter or formatter",
    "security": "Add a CI step that runs a security scanner",
}


def _check_ci_workflows(root: Path) -> tuple[list[dict[str, Any]], list[str]]:
    """Require CI that tests, lints and scans, on whichever CI system the repo uses."""

    model = build_repo_model(root)
    # A quality or security group is met by what a CI file runs, not by its name: a
    # `security.yml` that only echoes a line scans nothing.
    groups: dict[str, tuple[list[str], list[str], str]] = {
        "ci": (
            [
                ".github/workflows/ci.yml",
                ".github/workflows/ci.yaml",
                ".github/workflows/tests.yml",
            ],
            list(model.ci_systems),
            "a CI system (GitHub Actions, GitLab CI, Jenkins, CircleCI or Azure Pipelines)",
        ),
        "quality": (
            [],
            list(model.ci_quality_tools()),
            "a CI file that runs a linter or formatter",
        ),
        "security": (
            [],
            list(model.ci_security_tools()),
            "a CI file that runs a security scanner",
        ),
    }
    missing_groups: list[str] = []
    evidence: list[dict[str, Any]] = []
    for group, (options, detected, wanted) in groups.items():
        if detected or any((root / option).exists() for option in options):
            continue
        missing_groups.append(group)
        evidence.append(
            {
                "type": "missing_group",
                "message": f"missing required workflow group: {group} (needs {wanted})",
                "path": ", ".join(options) or "CI files",
            }
        )
    return evidence, missing_groups


# The fix for each file `_check_security_files` finds missing.
_SECURITY_FILE_FIX = {
    "SECURITY.md": "Add SECURITY.md",
    "CONTRIBUTING.md": "Add CONTRIBUTING.md",
    "CODE_OF_CONDUCT.md": "Add CODE_OF_CONDUCT.md",
    "LICENSE": "Add a LICENSE file",
}


def _check_security_files(root: Path) -> tuple[list[dict[str, Any]], list[str]]:
    groups = {
        "SECURITY.md": ["SECURITY.md"],
        "CONTRIBUTING.md": ["CONTRIBUTING.md"],
        "CODE_OF_CONDUCT.md": ["CODE_OF_CONDUCT.md"],
        "LICENSE": ["LICENSE", "LICENSE.txt", "LICENSE.md"],
    }
    missing: list[str] = []
    evidence: list[dict[str, Any]] = []
    for group, options in groups.items():
        if not any((root / option).exists() for option in options):
            missing.append(group)
            evidence.append(
                {
                    "type": "missing_file",
                    "message": f"missing required security/governance file: {group}",
                    "path": ", ".join(options) or "CI files",
                }
            )
    return evidence, missing


def _check_pre_commit(root: Path) -> bool:
    if not (root / ".pre-commit-config.yaml").exists():
        return False
    rc1, _o1, _e1 = _run([sys.executable, "-m", "pre_commit", "--version"], cwd=root)
    if rc1 != 0:
        return False
    rc2, _o2, _e2 = _run([sys.executable, "-m", "pre_commit", "validate-config"], cwd=root)
    return rc2 == 0


def _check_deps(root: Path, python: str = sys.executable) -> bool:
    """`pip check` in `python`: True when its installed packages agree with each other."""

    cmd = [python, "-m", "pip", "check"]
    uv = shutil.which("uv")
    if python == sys.executable and importlib.util.find_spec("pip") is None and uv:
        # uv-created environments ship without pip; "No module named pip" is not a conflict.
        cmd = [uv, "pip", "check", "--python", python]
    rc, out, err = _run(cmd, cwd=root)
    if rc != 0 and uv and "No module named pip" in out + err:
        rc, _o, _e = _run([uv, "pip", "check", "--python", python], cwd=root)
    return rc == 0


def _project_interpreter(root: Path) -> str | None:
    """The interpreter the project's dependencies are installed in, or None when none is.

    SDETKit's own interpreter counts when the project is installed in it too.
    """

    env = resolve_project_python(root, None)
    if env.source != SDETKIT_SOURCE:
        return env.executable
    names = own_import_names(root)
    if any(importlib.util.find_spec(name) is not None for name in sorted(names)):
        return sys.executable
    return None


def _deps_check(root: Path) -> dict[str, Any]:
    """`pip check` in the project's environment; not run when the project has none."""

    python = _project_interpreter(root)
    if python is None:
        return _make_check(
            ok=False,
            severity="high",
            summary=(
                "not run: no environment of the project's own was found to run pip check in; "
                f"create it with `{setup_command(root)}`"
            ),
            skipped=True,
        )
    deps_ok = _check_deps(root, python)
    return _make_check(
        ok=deps_ok,
        severity="high",
        summary="pip dependency graph is consistent"
        if deps_ok
        else "pip dependency issues detected",
        evidence=[]
        if deps_ok
        else [{"type": "dependency", "message": f"pip check in {python} reported conflicts"}],
        fix=[] if deps_ok else [f"Run `{python} -m pip check` and resolve the conflicts."],
        skipped=False,
        meta={"python": python},
    )


def _check_clean_tree(root: Path) -> bool:
    rc, out, _e = _run(["git", "status", "--porcelain"], cwd=root)
    if rc != 0:
        return False
    return not uncommitted_changes(out)


def _check_repo_readiness(root: Path) -> tuple[list[dict[str, Any]], list[str]]:
    required = [
        "scripts/bootstrap.sh",
        "ci.sh",
        "quality.sh",
        "security.sh",
        "scripts/check_repo_layout.py",
        ".pre-commit-config.yaml",
    ]
    missing: list[str] = []
    evidence: list[dict[str, Any]] = []
    for rel in required:
        if not (root / rel).exists():
            missing.append(rel)
            evidence.append(
                {"type": "missing_file", "message": f"missing required file: {rel}", "path": rel}
            )

    layout = root / "scripts" / "check_repo_layout.py"
    if layout.exists():
        rc, out, err = _run([sys.executable, "scripts/check_repo_layout.py"], cwd=root)
        if rc != 0:
            missing.append("scripts/check_repo_layout.py:failed")
            msg = (err.strip() or out.strip() or "repo layout check failed").splitlines()[0]
            evidence.append(
                {"type": "repo_layout", "message": msg, "path": "scripts/check_repo_layout.py"}
            )

    pc = root / ".pre-commit-config.yaml"
    if pc.exists():
        content = pc.read_text(encoding="utf-8", errors="replace")
        for hook_id in ("ruff", "ruff-format", "mypy"):
            if f"id: {hook_id}" not in content:
                missing.append(f"pre-commit hook: {hook_id}")
                evidence.append(
                    {
                        "type": "pre_commit_hook",
                        "message": f"missing pre-commit hook id: {hook_id}",
                        "path": ".pre-commit-config.yaml",
                    }
                )

    return evidence, missing


def _check_tools() -> tuple[list[str], list[str]]:
    want_bins = ["git", "python3"]
    want_mods = {"pytest": "pytest", "ruff": "ruff"}
    present: set[str] = set()
    for t in want_bins:
        if shutil.which(t):
            present.add(t)
    for tool, mod in want_mods.items():
        if shutil.which(tool) or importlib.util.find_spec(mod) is not None:
            present.add(tool)
    missing = sorted([t for t in (want_bins + list(want_mods)) if t not in present])
    return sorted(present), missing


def _resolve_rerun_failed_checks(
    *, workspace_root: Path, scope: str, severity: str | None = None
) -> list[str]:
    previous_payload, _ = load_latest_previous_payload(
        workspace_root=workspace_root,
        workflow="doctor",
        scope=scope,
    )
    if not isinstance(previous_payload, dict):
        return []
    failed: list[str] = []
    next_actions = previous_payload.get("next_actions", [])
    if isinstance(next_actions, list):
        for item in next_actions:
            if not isinstance(item, dict):
                continue
            check_id = str(item.get("id", "")).strip()
            item_severity = str(item.get("severity", "")).strip().lower()
            if severity and item_severity != severity:
                continue
            if check_id in CHECK_ORDER:
                failed.append(check_id)
    if not failed:
        failed_checks = previous_payload.get("failed_checks", [])
        if isinstance(failed_checks, list):
            for check_id in failed_checks:
                cid = str(check_id).strip()
                if cid in CHECK_ORDER:
                    failed.append(cid)
    return sorted(set(failed), key=CHECK_ORDER.index)


def _baseline_snapshot_path(root: Path) -> Path:
    return root / ".sdetkit" / "doctor.snapshot.json"


def _baseline_cmd(argv: list[str]) -> int:
    bp = argparse.ArgumentParser(prog="doctor baseline")
    bp.add_argument("action", choices=["write", "check"])
    bp.add_argument("--path", default=None)
    bp.add_argument("--diff", action="store_true")
    bp.add_argument("--diff-context", type=int, default=3)
    ns, extra = bp.parse_known_args(argv)
    if extra and extra[0] == "--":
        extra = extra[1:]

    root = Path.cwd()
    snap = Path(ns.path) if isinstance(ns.path, str) and ns.path else _baseline_snapshot_path(root)
    if not snap.is_absolute():
        snap = root / snap
    snap.parent.mkdir(parents=True, exist_ok=True)

    base = [
        "--checkup",
        "--dev",
        "--ci",
        "--deps",
        "--repo",
        "--fail-on",
        "high",
        "--format",
        "json",
    ]
    # Keep baseline snapshots stable by default, but never conflict with caller filters.
    if "--only" not in extra and "--skip" not in extra:
        base.extend(["--skip", "clean_tree"])
    if ns.action == "write":
        return main(base + ["--snapshot", str(snap)] + list(extra))

    diff_args: list[str] = []
    if getattr(ns, "diff", False):
        diff_args.append("--diff")
        diff_args.extend(["--diff-context", str(getattr(ns, "diff_context", 3))])

    return main(base + ["--diff-snapshot", str(snap)] + diff_args + list(extra))


def _treatments(root: Path) -> list[dict[str, Any]]:
    steps: list[dict[str, Any]] = []

    cmd = [sys.executable, "-m", "ruff", "check", "--fix", "."]
    rc, stdout_text, stderr_text = _run(cmd, cwd=root)
    steps.append(
        {
            "id": "ruff_fix",
            "cmd": cmd,
            "rc": rc,
            "ok": rc == 0,
            "stdout": stdout_text,
            "stderr": stderr_text,
        }
    )

    cmd = [sys.executable, "-m", "ruff", "format", "."]
    rc, stdout_text, stderr_text = _run(cmd, cwd=root)
    steps.append(
        {
            "id": "ruff_format_apply",
            "cmd": cmd,
            "rc": rc,
            "ok": rc == 0,
            "stdout": stdout_text,
            "stderr": stderr_text,
        }
    )

    return steps


def _plan_id(payload: dict[str, Any]) -> str:
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode(
        "utf-8"
    )
    return hashlib.sha256(raw).hexdigest()[:12]


def _build_plan(ns, is_selected) -> dict[str, Any]:
    actions: list[dict[str, Any]] = []
    actions.append(
        {
            "id": "ruff_fix",
            "cmd": [sys.executable, "-m", "ruff", "check", "--fix", "."],
            "reason": "Apply safe autofixes.",
            "affects_checks": [],
        }
    )
    actions.append(
        {
            "id": "ruff_format_apply",
            "cmd": [sys.executable, "-m", "ruff", "format", "."],
            "reason": "Normalize formatting.",
            "affects_checks": [],
        }
    )
    if getattr(ns, "pre_commit", False) and is_selected("pre_commit"):
        actions.append(
            {
                "id": "pre_commit_run",
                "cmd": [sys.executable, "-m", "pre_commit", "run", "-a"],
                "reason": "Apply repo hooks consistently.",
                "affects_checks": ["pre_commit"],
            }
        )
    plan: dict[str, Any] = {"actions": actions}
    plan["plan_id"] = _plan_id(plan)
    return plan


def _apply_plan(plan: dict[str, Any], root: Path) -> tuple[list[dict[str, Any]], bool]:
    steps: list[dict[str, Any]] = []
    for a in plan.get("actions", []):
        cmd = a.get("cmd")
        if not isinstance(cmd, list) or not cmd:
            continue
        rc, stdout_text, stderr_text = _run(cmd, cwd=root)
        steps.append(
            {
                "id": a.get("id"),
                "cmd": cmd,
                "rc": rc,
                "ok": rc == 0,
                "stdout": stdout_text,
                "stderr": stderr_text,
            }
        )
    ok = all(coerce_bool(s.get("ok"), default=False) for s in steps)
    return steps, ok


def _load_policy(root: Path, policy_path: str | None) -> dict[str, Any]:
    try:
        path = _resolve_policy_path(root, policy_path)
    except SecurityError as exc:
        return {"_error": f"policy path rejected: {exc}", "_path": str(policy_path or "")}
    if not path.exists():
        return {}
    try:
        payload = _toml.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        return {"_error": f"policy parse failed: {exc}", "_path": str(path)}
    return payload if isinstance(payload, dict) else {}


def _doctor_cortex_main(argv: list[str]) -> int | None:
    diagnose, prescribe, output_format, out_path, inner_args = _split_cortex_args(argv)

    if not diagnose and not prescribe:
        return None
    if diagnose and prescribe:
        print("doctor: error: --diagnose and --prescribe are mutually exclusive", file=sys.stderr)
        raise SystemExit(2)
    if output_format == "md":
        print(
            "doctor: error: --diagnose/--prescribe support --format text or --format json",
            file=sys.stderr,
        )
        raise SystemExit(2)
    if output_format not in {"text", "json"}:
        print("doctor: error: --format must be text or json for Cortex output", file=sys.stderr)
        raise SystemExit(2)

    import io
    from contextlib import redirect_stdout

    captured = io.StringIO()
    with redirect_stdout(captured):
        rc = main([*inner_args, "--checkup", "--format", "json"])

    raw = captured.getvalue()
    try:
        doctor_payload = json.loads(raw)
    except json.JSONDecodeError:
        print("doctor: error: could not build Cortex contract from doctor JSON", file=sys.stderr)
        return rc if rc else 2

    from . import doctor_diagnosis

    failure_bundle_path = ""
    for index, token in enumerate(argv):
        if token == "--failure-bundle" and index + 1 < len(argv):
            failure_bundle_path = argv[index + 1]
            break
        if token.startswith("--failure-bundle="):
            failure_bundle_path = token.split("=", 1)[1]
            break

    if failure_bundle_path and isinstance(doctor_payload, dict):
        doctor_payload["adaptive_failure_bundle"] = _load_adaptive_failure_bundle_signal(
            Path(failure_bundle_path)
        )

    diagnosis_contract = doctor_diagnosis.build_diagnosis_payload(doctor_payload)
    target_path = Path(out_path) if out_path else None

    if prescribe:
        from . import doctor_prescriptions

        prescription_contract = doctor_prescriptions.build_prescription_payload(diagnosis_contract)
        doctor_prescriptions.write_output(
            prescription_contract,
            target_path,
            output_format=output_format,
        )
    else:
        doctor_diagnosis.write_output(
            diagnosis_contract,
            target_path,
            output_format=output_format,
        )

    return 0


def _resolve_check_selection(
    parser: argparse.ArgumentParser, ns: argparse.Namespace, root: Path
) -> tuple[set[str], set[str]]:
    """Validate the selection flags and return the `--only` and `--skip` check ids."""
    only_raw = _parse_check_csv(ns.only)
    skip_raw = _parse_check_csv(ns.skip)
    if only_raw and skip_raw:
        parser.error("use only one of --only or --skip")
    unknown = sorted({x for x in (only_raw + skip_raw) if x not in CHECK_ORDER})
    if unknown:
        parser.error("unknown check id(s): " + ", ".join(unknown))
    only_set = set(only_raw)
    skip_set = set(skip_raw)
    if ns.enterprise_rerun_failed and ns.enterprise_rerun_high:
        parser.error("use only one of --enterprise-rerun-failed or --enterprise-rerun-high")
    if ns.enterprise_next_pass_only and (ns.enterprise_rerun_failed or ns.enterprise_rerun_high):
        parser.error("--enterprise-next-pass-only cannot be combined with rerun mode flags.")
    if ns.enterprise_next_pass_exit_code and not ns.enterprise_next_pass_only:
        parser.error("--enterprise-next-pass-exit-code requires --enterprise-next-pass-only.")
    if ns.enterprise_rerun_top is not None and not (
        ns.enterprise_rerun_failed or ns.enterprise_rerun_high
    ):
        parser.error(
            "--enterprise-rerun-top requires --enterprise-rerun-failed or --enterprise-rerun-high."
        )
    if ns.enterprise_rerun_top is not None and ns.enterprise_rerun_top <= 0:
        parser.error("--enterprise-rerun-top must be >= 1.")
    if ns.enterprise_rerun_failed or ns.enterprise_rerun_high:
        if ns.no_workspace:
            parser.error("enterprise rerun modes require workspace history (omit --no-workspace).")
        scope_name = root.name or "repo"
        rerun_severity = "high" if ns.enterprise_rerun_high else None
        failed_only = _resolve_rerun_failed_checks(
            workspace_root=Path(ns.workspace_root),
            scope=scope_name,
            severity=rerun_severity,
        )
        if not failed_only:
            if ns.enterprise_rerun_high:
                parser.error(
                    "--enterprise-rerun-high found no high-severity failed checks in latest workspace doctor run."
                )
            parser.error(
                "--enterprise-rerun-failed found no failed checks in latest workspace doctor run."
            )
        if ns.enterprise_rerun_top is not None:
            failed_only = failed_only[: ns.enterprise_rerun_top]
        only_set = set(failed_only)
        skip_set = set()
        ns.enterprise = True
    if ns.enterprise_next_pass_only:
        ns.enterprise = True
    return only_set, skip_set


def _run_selected_checks(
    ns: argparse.Namespace,
    root: Path,
    data: dict[str, Any],
    release_any: bool,
    _is_selected: Callable[[str], bool],
) -> list[bool]:
    """Run every selected check, record it in `data` and return the pass/fail list."""
    score_items: list[bool] = []

    if _is_selected("stdlib_shadowing"):
        shadow = find_stdlib_shadowing(Path("."))
        if shadow:
            data["checks"]["stdlib_shadowing"] = _make_check(
                ok=False,
                severity="high",
                summary="stdlib shadowing detected",
                evidence=[
                    {
                        "type": "shadowing",
                        "message": f"stdlib module shadowed: {name}",
                        "path": f"src/{name}.py",
                    }
                    for name in shadow
                ],
                fix=["Rename modules under src/ that match Python stdlib module names."],
                meta={"shadow": shadow},
            )
            data["checks"]["stdlib_shadowing"]["shadow"] = shadow
            sys.stderr.write("[WARN] stdlib-shadow: " + ", ".join(shadow) + "\n")
            score_items.append(False)
        else:
            data["checks"]["stdlib_shadowing"] = _make_check(
                ok=True,
                severity="high",
                summary="no stdlib shadowing detected",
                evidence=[],
                fix=["Keep src/ module names distinct from Python standard library modules."],
                meta={"shadow": []},
            )
            data["checks"]["stdlib_shadowing"]["shadow"] = []
            score_items.append(True)
    else:
        data["checks"]["stdlib_shadowing"] = _make_check(
            ok=True,
            severity="high",
            summary="stdlib shadowing check not selected",
            evidence=[],
            fix=[],
            skipped=True,
            meta={"shadow": []},
        )
        data["checks"]["stdlib_shadowing"]["shadow"] = []

    if ns.dev and _is_selected("venv"):
        venv_ok = _in_virtualenv()
        data["venv_ok"] = venv_ok
        data["checks"]["venv"] = _make_check(
            ok=venv_ok,
            summary="virtual environment is active"
            if venv_ok
            else "virtual environment is not active (recommended for stable tooling/deps)",
            severity="high" if release_any else "low",
            evidence=[] if venv_ok else [{"type": "environment", "message": "VIRTUAL_ENV not set"}],
            fix=[] if venv_ok else ["python -m venv .venv && source .venv/bin/activate"],
        )
        score_items.append(venv_ok)

    if ns.dev and _is_selected("dev_tools"):
        present, missing = _check_tools()
        data["tools"] = present
        data["missing"] = missing
        tools_ok = not bool(missing)
        data["checks"]["dev_tools"] = _make_check(
            ok=tools_ok,
            severity="medium",
            summary="all required developer tools are available"
            if tools_ok
            else "some developer tools are missing",
            evidence=[] if tools_ok else [{"type": "missing_tools", "message": ", ".join(missing)}],
            fix=[] if tools_ok else ["Install required developer tools listed in evidence."],
        )
        score_items.append(tools_ok)
    else:
        data.setdefault("missing", [])

    if ns.pyproject and _is_selected("pyproject") and not (root / "pyproject.toml").exists():
        data["pyproject_ok"] = True
        data["checks"]["pyproject"] = _missing_pyproject_check(root)
        if _check_ran(data["checks"]["pyproject"]):
            score_items.append(True)
    elif ns.pyproject and _is_selected("pyproject"):
        pyproject_ok, pyproject_summary = _check_pyproject_toml(root)
        data["pyproject_ok"] = pyproject_ok
        data["checks"]["pyproject"] = _make_check(
            ok=pyproject_ok,
            severity="high",
            summary=pyproject_summary,
            evidence=[]
            if pyproject_ok
            else [{"type": "parse", "message": pyproject_summary, "path": "pyproject.toml"}],
            fix=[] if pyproject_ok else ["Fix pyproject.toml syntax."],
        )
        score_items.append(pyproject_ok)
    if release_any and _is_selected("release_meta"):
        rel_ok, rel_summary, rel_ev, rel_fix, rel_meta = _check_release_meta(root)
        data["release_meta_ok"] = rel_ok
        data["checks"]["release_meta"] = _make_check(
            ok=rel_ok,
            severity="high",
            summary=rel_summary,
            evidence=rel_ev,
            fix=rel_fix,
            skipped=not rel_meta.get("checked", True),
            meta=rel_meta,
        )
        if _check_ran(data["checks"]["release_meta"]):
            score_items.append(rel_ok)

    if ns.ascii and _is_selected("ascii"):
        bad, bad_err = _scan_non_ascii(root)
        data["non_ascii"] = bad
        check_ok = not bool(bad)
        data["checks"]["ascii"] = _make_check(
            ok=check_ok,
            severity="medium",
            summary="only ASCII content found under src/ and tools/"
            if check_ok
            else "non-ASCII bytes detected under src/ or tools/",
            evidence=[
                {"type": "non_ascii", "message": "non-ASCII bytes detected", "path": rel}
                for rel in bad
            ],
            fix=[]
            if check_ok
            else ["Replace non-ASCII bytes or relocate binary artifacts outside src/ and tools/."],
            skipped=False,
        )
        score_items.append(check_ok)
        for line in bad_err:
            sys.stderr.write(line + "\n")

    if ns.ci and _is_selected("ci_workflows"):
        ci_evidence, ci_missing_groups = _check_ci_workflows(root)
        sec_evidence, sec_missing = _check_security_files(root)
        data["ci_missing"] = ci_missing_groups
        data["security_missing"] = sec_missing

        ci_ok = not bool(ci_missing_groups)
        data["checks"]["ci_workflows"] = _make_check(
            ok=ci_ok,
            severity="high",
            summary="required CI workflows found"
            if ci_ok
            else f"missing workflow groups: {', '.join(ci_missing_groups)}",
            evidence=ci_evidence,
            # One fix per missing group: a project whose CI runs its tests is not told to add
            # a CI workflow.
            fix=[_CI_GROUP_FIX[group] for group in ci_missing_groups],
            skipped=False,
        )
        score_items.append(ci_ok)

        sec_ok = not bool(sec_missing)
        data["checks"]["security_files"] = _make_check(
            ok=sec_ok,
            severity="medium",
            summary="required governance/security files found"
            if sec_ok
            else f"missing files: {', '.join(sec_missing)}",
            evidence=sec_evidence,
            fix=[_SECURITY_FILE_FIX[name] for name in sec_missing],
            skipped=False,
        )
        score_items.append(sec_ok)

    if ns.pre_commit and _is_selected("pre_commit"):
        pc_ok = _check_pre_commit(root)
        data["pre_commit_ok"] = pc_ok
        data["checks"]["pre_commit"] = _make_check(
            ok=pc_ok,
            severity="medium",
            summary="pre-commit is installed and configuration is valid"
            if pc_ok
            else "pre-commit is missing or configuration is invalid",
            evidence=[]
            if pc_ok
            else [
                {
                    "type": "tooling",
                    "message": "pre-commit unavailable or invalid config",
                    "path": ".pre-commit-config.yaml",
                }
            ],
            fix=[] if pc_ok else ["Install pre-commit and run pre-commit validate-config."],
            skipped=False,
        )
        score_items.append(pc_ok)

    if ns.deps and _is_selected("deps"):
        deps_check = _deps_check(root)
        data["checks"]["deps"] = deps_check
        if deps_check["status"] != "not_run":
            data["deps_ok"] = bool(deps_check["ok"])
            score_items.append(bool(deps_check["ok"]))

    if ns.clean_tree and _is_selected("clean_tree"):
        ct_ok = _check_clean_tree(root)
        data["clean_tree_ok"] = ct_ok
        data["checks"]["clean_tree"] = _make_check(
            ok=ct_ok,
            severity="high" if release_any else "low",
            summary="working tree is clean" if ct_ok else "working tree has uncommitted changes",
            evidence=[]
            if ct_ok
            else [{"type": "git", "message": "git status --porcelain returned changes"}],
            fix=[] if ct_ok else ["Commit or stash local changes."],
            skipped=False,
        )
        score_items.append(ct_ok)

    if ns.repo_readiness and _is_selected("repo_readiness") and not is_sdetkit_source(root):
        # bootstrap.sh, ci.sh, quality.sh, security.sh and check_repo_layout.py are sdetkit's own.
        data["checks"]["repo_readiness"] = _make_check(
            ok=False, severity="high", summary=f"not run: {SDETKIT_INTERNAL}", skipped=True
        )
    elif ns.repo_readiness and _is_selected("repo_readiness"):
        rr_evidence, rr_missing = _check_repo_readiness(root)
        data["repo_readiness_missing"] = rr_missing
        rr_ok = not bool(rr_missing)
        data["checks"]["repo_readiness"] = _make_check(
            ok=rr_ok,
            severity="high",
            summary="repo readiness checks passed" if rr_ok else "repo readiness issues detected",
            evidence=rr_evidence,
            fix=[]
            if rr_ok
            else [
                "Add missing gate scripts and required templates.",
                "Ensure scripts/check_repo_layout.py passes.",
                "Add required pre-commit hooks: ruff, ruff-format, mypy.",
            ],
            skipped=False,
        )
        score_items.append(rr_ok)

    if ns.upgrade_audit and _is_selected("upgrade_audit"):
        ua_ok, ua_summary, ua_evidence, ua_fix, ua_meta = _check_upgrade_audit(
            root,
            offline=bool(ns.upgrade_audit_offline),
            signals=ns.upgrade_audit_signals,
            policies=ns.upgrade_audit_policies,
            packages=ns.upgrade_audit_packages,
            groups=ns.upgrade_audit_groups,
            sources=ns.upgrade_audit_sources,
            metadata_sources=ns.upgrade_audit_metadata_sources,
            lanes=ns.upgrade_audit_lanes,
            queries=ns.upgrade_audit_queries,
            impact_areas=ns.upgrade_audit_impact_areas,
            manifest_actions=ns.upgrade_audit_manifest_actions,
            validation_commands=ns.upgrade_audit_validation_commands,
            repo_usage_tiers=ns.upgrade_audit_repo_usage_tiers,
            release_freshness=ns.upgrade_audit_release_freshness,
            min_release_age_days=ns.upgrade_audit_min_release_age_days,
            max_release_age_days=ns.upgrade_audit_max_release_age_days,
            used_in_repo_only=bool(ns.upgrade_audit_used_in_repo_only),
            outdated_only=bool(ns.upgrade_audit_outdated_only),
            top=ns.upgrade_audit_top,
        )
        data["upgrade_audit_ok"] = ua_ok
        data["checks"]["upgrade_audit"] = _make_check(
            ok=ua_ok,
            severity="medium" if ua_ok else "high",
            summary=ua_summary,
            evidence=ua_evidence,
            fix=ua_fix,
            skipped=False,
            meta=ua_meta,
        )
        score_items.append(ua_ok)
    return score_items


def _evaluate_results(
    ns: argparse.Namespace,
    root: Path,
    data: dict[str, Any],
    score_items: list[bool],
    _is_selected: Callable[[str], bool],
) -> tuple[bool, list[str]]:
    """Apply the policy and the gate, then attach the score, next actions and hints."""
    policy = _load_policy(root, ns.policy)
    if policy.get("_error"):
        sys.stderr.write(str(policy["_error"]) + "\n")
    unknown_policy_checks, strict_error = _apply_policy(data["checks"], policy, strict=ns.strict)
    if strict_error:
        data["checks"]["policy_strict"] = _make_check(
            ok=False,
            severity="high",
            summary=strict_error,
            evidence=[{"type": "policy", "message": strict_error}],
            fix=["Remove unknown check ids from policy file or disable --strict."],
        )
    if unknown_policy_checks:
        sys.stderr.write(
            f"[WARN] unknown policy checks ignored: {', '.join(unknown_policy_checks)}\n"
        )

    threshold = _resolve_threshold(ns, policy)
    gate_ok, failed_checks = _evaluate_gate(data["checks"], threshold)
    data["selected_checks"] = [cid for cid in CHECK_ORDER if _is_selected(cid)]
    next_actions: list[dict[str, Any]] = []
    for cid in CHECK_ORDER:
        chk = data["checks"].get(cid)
        if not isinstance(chk, dict):
            continue
        if chk.get("skipped"):
            continue
        if chk.get("ok") is False:
            next_actions.append(
                {
                    "id": cid,
                    "severity": chk.get("severity"),
                    "summary": chk.get("summary"),
                    "fix": chk.get("fix", []),
                }
            )
    next_actions.sort(
        key=lambda x: (-SEVERITY_ORDER.get(str(x.get("severity")), 0), str(x.get("id")))
    )
    data["next_actions"] = next_actions

    try:
        policy_resolved = _resolve_policy_path(root, ns.policy)
        policy_path_text = str(policy_resolved)
    except SecurityError:
        policy_path_text = str(ns.policy) if ns.policy else str(root / "sdetkit.policy.toml")

    data["policy"] = {
        "path": policy_path_text,
        "strict": bool(ns.strict),
        "fail_on": threshold,
    }
    data["score"] = _calculate_score(score_items)
    data["recommendations"] = _recommendations(data)
    data["hints"] = _build_hints(data)
    data["quality"] = _build_quality_summary(
        data["checks"],
        selected_checks=data["selected_checks"],
        hints=data["hints"],
    )
    if ns.enterprise:
        data["enterprise"] = _build_enterprise_insights(data)
    return gate_ok, failed_checks


def _finalize_payload(
    ns: argparse.Namespace,
    root: Path,
    data: dict[str, Any],
    gate_ok: bool,
    failed_checks: list[str],
) -> None:
    """Attach the judgment, the overall verdict and the optional explain section."""
    scope_name = root.name or "repo"
    previous_payload = None
    previous_summary = None
    stability = 0.7
    if not ns.no_workspace:
        previous_payload, _ = load_latest_previous_payload(
            workspace_root=Path(ns.workspace_root),
            workflow="doctor",
            scope=scope_name,
        )
    prev_score = previous_payload.get("score") if isinstance(previous_payload, dict) else None
    cur_score = data.get("score")
    # Compare only two measured scores: a run where no check ran has nothing to compare.
    if isinstance(prev_score, int) and isinstance(cur_score, int):
        if cur_score < prev_score:
            stability = 0.35
            previous_summary = "regressing"
        elif cur_score > prev_score:
            stability = 0.85
            previous_summary = "improving"
        else:
            pass

    finding_items = [
        {
            "id": f"doctor:{row.get('id', 'unknown')}",
            "kind": str(row.get("id", "check")),
            "severity": str(row.get("severity", "medium")),
            "priority": 70 if str(row.get("severity", "medium")) == "high" else 45,
            "why_it_matters": str(row.get("summary", "")),
            "next_action": str((row.get("fix") or ["Review doctor findings"])[0]),
            "message": str(row.get("summary", "")),
        }
        for row in data.get("next_actions", [])[:10]
        if isinstance(row, dict)
    ]
    contradictory = []
    surface = _surface_consistency(data, data.get("checks", {}))
    if isinstance(surface, dict) and not bool(surface.get("ok", True)):
        contradictory.append(
            {
                "id": "doctor:surface-consistency",
                "kind": "cross_surface_disagreement",
                "message": "Doctor cross-surface aliases disagree with check outcomes.",
            }
        )
    supporting = [
        {"kind": "failed_check", "id": item.get("id"), "severity": item.get("severity")}
        for item in data.get("next_actions", [])
        if isinstance(item, dict)
    ]
    doctor_ok = bool(gate_ok)
    blocking = any(str(item.get("severity", "")) == "high" for item in data.get("next_actions", []))
    data["judgment"] = build_judgment(
        workflow="doctor",
        findings=finding_items,
        supporting_evidence=supporting,
        conflicting_evidence=contradictory,
        completeness=_completeness(data.get("quality")),
        stability=stability,
        previous_summary=previous_summary,
        workflow_ok=doctor_ok,
        blocking=blocking,
    )

    data["ok"] = doctor_ok
    if failed_checks:
        data["failed_checks"] = failed_checks
    if isinstance(getattr(ns, "apply_plan", None), str) and ns.apply_plan:
        data["post_plan_ok"] = coerce_bool(data.get("ok"), default=False) and coerce_bool(
            data.get("plan_ok"), default=False
        )
    if getattr(ns, "explain", False):
        data["explain"] = _build_explain_payload(data)


def _runs_tools(ns: argparse.Namespace) -> bool:
    """Plain doctor runs the project's tools; the checkup and its history modes do not."""

    if ns.checkup or tools_disabled():
        return False
    return not (
        ns.enterprise_next_pass_only or ns.enterprise_rerun_failed or ns.enterprise_rerun_high
    )


# Options that take a value: the `baseline` subcommand scan in main() skips their argument.
_OPTIONS_WITH_VALUE = {
    "--format",
    "--timeout",
    "--fail-on",
    "--policy",
    "--out",
    "--only",
    "--skip",
    "--bundle",
    "--evidence-dir",
    "--apply-plan",
    "--snapshot",
    "--diff-snapshot",
    "--upgrade-audit-signal",
    "--upgrade-audit-policy",
    "--upgrade-audit-package",
    "--upgrade-audit-group",
    "--upgrade-audit-source",
    "--upgrade-audit-metadata-source",
    "--upgrade-audit-lane",
    "--upgrade-audit-query",
    "--upgrade-audit-impact-area",
    "--upgrade-audit-manifest-action",
    "--upgrade-audit-validation-command",
    "--upgrade-audit-repo-usage-tier",
    "--upgrade-audit-release-freshness",
    "--upgrade-audit-top",
    "--upgrade-audit-min-release-age-days",
    "--upgrade-audit-max-release-age-days",
    "--report-artifact-dir",
    "--failure-vector-bundle",
}


def main(argv: list[str] | None = None) -> int:
    cortex_rc = _doctor_cortex_main(list(argv) if argv is not None else sys.argv[1:])
    if cortex_rc is not None:
        return cortex_rc

    raw = list(argv) if argv is not None else None
    args0 = raw if raw is not None else list(sys.argv[1:])
    i = 0
    while i < len(args0):
        a = args0[i]
        if a in _OPTIONS_WITH_VALUE:
            i += 2
            continue
        if a == "baseline":
            return _baseline_cmd(args0[i + 1 :])
        i += 1

    parser = _build_doctor_parser()

    ns = parser.parse_args(list(argv) if argv is not None else None)

    if ns.report_contract:
        # The top-level CLI renders the report contract before doctor runs; this path
        # serves `python -m sdetkit.doctor --report-contract` the same way.
        from .cli import _run_doctor_report_contract

        rc = _run_doctor_report_contract(
            ["doctor", *(list(argv) if argv is not None else sys.argv[1:])]
        )
        return 0 if rc is None else rc
    if ns.report_artifact_dir or ns.failure_vector_bundle:
        parser.error("--report-artifact-dir and --failure-vector-bundle require --report-contract")

    if ns.diagnose and ns.prescribe:
        parser.error("--diagnose and --prescribe are mutually exclusive")

    if (ns.diagnose or ns.prescribe) and ns.format == "md":
        parser.error("--diagnose/--prescribe support --format text or --format json")

    if ns.format == "markdown":
        ns.format = "md"
    if ns.format == "json":
        ns.json = True
    root = Path.cwd()
    if not ns.workspace_root:
        # Doctor's run history is kept in the user's cache, not in the project (finding #8).
        ns.workspace_root = str(project_state_dir(root) / "workspace")
    if ns.list_checks:
        sys.stdout.write("\n".join(CHECK_ORDER) + "\n")
        return 0

    only_set, skip_set = _resolve_check_selection(parser, ns, root)

    _apply_profile_and_selection(ns, only_set)

    def _is_selected(check_id: str) -> bool:
        if only_set:
            return check_id in only_set
        if skip_set:
            return check_id not in skip_set
        return True

    release_any = bool(ns.release or getattr(ns, "release_full", False))

    plan = _build_plan(ns, _is_selected)

    if getattr(ns, "plan", False):
        payload = {"ok": True, "plan": plan}
        rendered = json.dumps(payload) + "\n"
        if ns.out:
            if not _write_out_file(Path(ns.out), rendered):
                return EXIT_FAILED
        else:
            sys.stdout.write(rendered)
        return 0

    plan_steps: list[dict[str, Any]] = []
    plan_ok = True
    if isinstance(getattr(ns, "apply_plan", None), str) and ns.apply_plan:
        if ns.apply_plan != plan.get("plan_id"):
            payload = {
                "schema_version": SCHEMA_VERSION,
                "ok": False,
                "error": {
                    "code": "plan_id_mismatch",
                    "message": "apply plan id does not match generated plan",
                },
                "expected": plan.get("plan_id"),
                "provided": ns.apply_plan,
                "plan": plan,
            }
            rendered = json.dumps(payload) + "\n"
            if ns.out:
                _write_out_file(Path(ns.out), rendered)
            else:
                sys.stdout.write(rendered)
            return EXIT_FAILED
        plan_steps, plan_ok = _apply_plan(plan, root)

    _expand_check_groups(ns, release_any, _is_selected)

    treat_steps: list[dict[str, Any]] = []
    data_treat_ok = True

    if ns.treat or getattr(ns, "treat_only", False):
        treat_steps = _treatments(root)
        data_treat_ok = all(coerce_bool(s.get("ok"), default=False) for s in treat_steps)
        if getattr(ns, "treat_only", False):
            payload = {
                "ok": data_treat_ok,
                "treatments": treat_steps,
                "treatments_ok": data_treat_ok,
                "post_treat_ok": data_treat_ok,
            }
            rendered = json.dumps(payload) + "\n"
            if ns.out:
                if not _write_out_file(Path(ns.out), rendered):
                    return EXIT_FAILED
            else:
                sys.stdout.write(rendered)
            return 0 if data_treat_ok else 2

    data: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "python": _python_info(),
        "package": _package_info(),
        "checks": _baseline_checks(),
    }
    if ns.enterprise:
        data["profile"] = "enterprise"
        data["profile_mode"] = "full_scan"
        data["rerun_top"] = (
            int(ns.enterprise_rerun_top) if ns.enterprise_rerun_top is not None else None
        )
        if ns.enterprise_rerun_failed:
            data["profile_mode"] = "rerun_failed"
        elif ns.enterprise_rerun_high:
            data["profile_mode"] = "rerun_high"
    if ns.treat:
        data["treatments"] = treat_steps
        data["treatments_ok"] = data_treat_ok

    if isinstance(getattr(ns, "apply_plan", None), str) and ns.apply_plan:
        data["plan"] = plan
        data["plan_steps"] = plan_steps
        data["plan_ok"] = plan_ok

    score_items = _run_selected_checks(ns, root, data, release_any, _is_selected)

    gate_ok, failed_checks = _evaluate_results(ns, root, data, score_items, _is_selected)

    is_json = bool(ns.format == "json" or ns.json)
    tool_report = None
    threshold = str(data["policy"]["fail_on"])
    if _runs_tools(ns):
        show_progress = not is_json and ns.format == "text" and not ns.pr
        tool_report = run_tools(
            root,
            quick=bool(ns.quick),
            timeout=ns.timeout,
            progress=doctor_tool_report.progress_printer() if show_progress else None,
        )
        gate_ok = doctor_tool_report.attach(data, tool_report, threshold) and gate_ok

    _finalize_payload(ns, root, data, gate_ok, failed_checks)
    if tool_report is not None:
        data["verdict"] = doctor_tool_report.build_doctor_verdict(data, tool_report, threshold)

    if ns.enterprise_next_pass_only:
        return _emit_next_pass_only(ns, data)

    _attach_next_action(data)
    card = (
        doctor_tool_report.next_action_card(data, tool_report) if tool_report is not None else None
    )
    if card is not None:
        data["next_action"] = card
    if is_json:
        output = json.dumps(data, sort_keys=True) + "\n"
    elif ns.format == "md" or ns.pr:
        output = _format_doctor_markdown(data)
        if tool_report is not None:
            output = doctor_tool_report.render_markdown(tool_report) + output
    elif tool_report is not None:
        output = doctor_tool_report.render_text(data, tool_report, root.name or "project")
    else:
        output = _render_text_report(ns, data)

    output, gate_ok = _apply_snapshot_options(ns, data, output, gate_ok, is_json=is_json)

    return _write_outputs(ns, root, data, output, gate_ok=gate_ok, is_json=is_json)


if __name__ == "__main__":
    raise SystemExit(main())
