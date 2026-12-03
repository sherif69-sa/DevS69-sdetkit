"""`sdetkit repo`: hygiene checks, audit rules and safe fixes for a repository.

This module holds the command entry point, one ``_cmd_*`` handler per subcommand, the
audit runner and the fix planner. The rest lives in sibling modules:

- ``repo_base``: data classes and small shared helpers
- ``repo_args``: the argument parser
- ``repo_inventory``: the file walk and the inventory cache
- ``repo_scan``: the `repo check` scanner and the whitespace fixer
- ``repo_render``: report payloads, SARIF, SBOM and the text renderers
- ``repo_policy``: audit policy, allowlist and baseline
- ``repo_ops``: the operational readiness report
- ``repo_precommit``: the pre-commit configuration helpers
- ``repo_pr``: patch and pull request helpers

Every name that moved is still importable from here. Tests replace the git helpers,
``_plan_repo_fix_audit``, ``_resolve_repo_audit_policy``, ``_load_repo_baseline`` and the
project discovery functions on this module, so the code that calls them stays here.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import difflib
import hashlib
import importlib.metadata as importlib_metadata
import importlib.resources as importlib_resources
import json
import os
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

from . import _toml as _tomllib
from .ops_control import init_layout_at
from .plugins import Finding as PluginFinding
from .plugins import Fix, RuleMeta, load_rule_catalog, merge_packs, normalize_packs, select_rules
from .projects import ProjectsConfigError, discover_projects, resolve_project
from .repo_adoption import build_init_payload, render_init_payload
from .repo_args import _build_repo_parser
from .repo_base import (
    REPO_PRESETS,
    RepoAuditConfigError,
    RepoAuditPolicy,
    RepoFixProjectResult,
    _repo_rule_id,
    _severity_rank,
)
from .repo_base import AllowlistRule as AllowlistRule
from .repo_base import Finding as Finding
from .repo_inventory import INVENTORY_STRICT_MAX_FILES_DEFAULT as INVENTORY_STRICT_MAX_FILES_DEFAULT
from .repo_inventory import INVENTORY_STRICT_MAX_FILES_ENV as INVENTORY_STRICT_MAX_FILES_ENV
from .repo_inventory import SKIP_DIRS as SKIP_DIRS
from .repo_inventory import SKIP_FILES as SKIP_FILES
from .repo_inventory import FileInfo as FileInfo
from .repo_inventory import RepoRuleExecutionContext, _FileInventoryCache, _repo_audit_tree_sig
from .repo_inventory import _inventory_for_root as _inventory_for_root
from .repo_inventory import _iter_files as _iter_files
from .repo_inventory import (
    _resolve_inventory_strict_max_files as _resolve_inventory_strict_max_files,
)
from .repo_ops import _render_repo_ops, build_repo_ops_report
from .repo_ops import _repo_ops_capabilities as _repo_ops_capabilities
from .repo_policy import _allowlist_status as _allowlist_status
from .repo_policy import (
    _apply_repo_audit_policy,
    _baseline_diff,
    _baseline_entries_from_findings,
    _effective_packs,
    _load_repo_baseline,
    _policy_export,
    _policy_lint,
    _project_baseline,
    _resolve_repo_audit_policy,
    _write_repo_baseline,
)
from .repo_policy import _as_str_list as _as_str_list
from .repo_policy import _finding_matches_glob as _finding_matches_glob
from .repo_policy import _load_repo_audit_config as _load_repo_audit_config
from .repo_policy import _normalized_allowlist_entry as _normalized_allowlist_entry
from .repo_policy import _parse_iso_date as _parse_iso_date
from .repo_policy import _repo_audit_profile_defaults as _repo_audit_profile_defaults
from .repo_policy import _repo_finding_fingerprint as _repo_finding_fingerprint
from .repo_policy import _today_date as _today_date
from .repo_pr import (
    _build_pr_body,
    _deterministic_commit_message,
    _github_create_pr,
    _parse_remote_repo,
    _unified_diff_for_edit,
)
from .repo_precommit import _build_precommit_entry as _build_precommit_entry
from .repo_precommit import _default_precommit_config, _precommit_diff, _update_precommit_yaml
from .repo_precommit import _precommit_hook_item as _precommit_hook_item
from .repo_render import _UTC as _UTC
from .repo_render import (
    _aggregate_totals,
    _generate_sbom,
    _needs_fail,
    _needs_fail_repo_audit,
    _render,
    _render_repo_audit,
    _render_repo_audit_aggregate,
    _report_payload,
    _to_ide_diagnostics,
    _to_posix_relpath,
)
from .repo_render import _audit_check_sort_key as _audit_check_sort_key
from .repo_render import _audit_finding_sort_key as _audit_finding_sort_key
from .repo_render import _audit_sorted_payload as _audit_sorted_payload
from .repo_render import _git_commit_sha as _git_commit_sha
from .repo_render import _score as _score
from .repo_render import _sorted_dict_items as _sorted_dict_items
from .repo_render import _to_sarif as _to_sarif
from .repo_scan import BIDI_HIDDEN_CODEPOINTS as BIDI_HIDDEN_CODEPOINTS
from .repo_scan import HIGH_ENTROPY_TOKEN as HIGH_ENTROPY_TOKEN
from .repo_scan import PRIVATE_KEY_FILES as PRIVATE_KEY_FILES
from .repo_scan import PRIVATE_KEY_SUFFIXES as PRIVATE_KEY_SUFFIXES
from .repo_scan import SECRET_PATTERNS as SECRET_PATTERNS
from .repo_scan import SENSITIVE_WORD_PATTERNS as SENSITIVE_WORD_PATTERNS
from .repo_scan import SENSITIVE_WORDS as SENSITIVE_WORDS
from .repo_scan import UNPINNED_DEP_RE as UNPINNED_DEP_RE
from .repo_scan import WORKFLOW_USE_RE as WORKFLOW_USE_RE
from .repo_scan import _apply_baseline as _apply_baseline
from .repo_scan import _apply_fixes, _load_baseline, run_checks
from .repo_scan import _changed_files as _changed_files
from .repo_scan import _fix_text as _fix_text
from .repo_scan import _line_for_offset as _line_for_offset
from .repo_scan import _looks_like_secret_token as _looks_like_secret_token
from .repo_scan import _safe_snippet as _safe_snippet
from .repo_scan import _scan_dependency_hygiene as _scan_dependency_hygiene
from .repo_scan import _scan_python_ast as _scan_python_ast
from .repo_scan import _scan_workflow as _scan_workflow
from .repo_scan import _shannon_entropy as _shannon_entropy
from .report import build_run_record, diff_runs, load_run_record
from .security import SecurityError, ensure_allowed_scheme, safe_path
from .utils.atomicio import atomic_write_text
from .utils.bools import coerce_bool


def _changed_tree(changed: set[str]) -> set[str]:
    out: set[str] = set()
    for item in changed:
        rel = str(item).replace("\\", "/").lstrip("/")
        p = Path(rel) if rel else Path(".")
        while True:
            s = p.as_posix()
            out.add(s)
            if s == ".":
                break
            parent = p.parent
            if parent == p:
                out.add(".")
                break
            p = parent
    return out


@dataclass(frozen=True)
class RepoInitChange:
    path: str
    action: str
    current: str
    desired: str


def _tool_version() -> str:
    try:
        return importlib_metadata.version("sdetkit")
    except importlib_metadata.PackageNotFoundError:
        pyproject = Path(__file__).resolve().parents[2] / "pyproject.toml"
        try:
            payload = _tomllib.loads(pyproject.read_text(encoding="utf-8"))
        except (OSError, TypeError, ValueError):
            return "unknown"
        project = payload.get("project") if isinstance(payload, dict) else None
        version = project.get("version") if isinstance(project, dict) else None
        return version.strip() if isinstance(version, str) and version.strip() else "unknown"


def _config_hash(*, profile: str, packs: tuple[str, ...]) -> str:
    payload = {"packs": list(packs), "profile": profile}
    doc = json.dumps(payload, ensure_ascii=True, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(doc.encode("utf-8")).hexdigest()


def _resolve_root(user_path: str) -> Path:
    """The repository the operator names: any directory, absolute or relative.

    It is the boundary, not a path inside one. Paths inside it (outputs, baselines,
    configs) stay confined to it by `safe_path`, which `--allow-absolute-path` relaxes.
    """
    if "\x00" in user_path:
        raise SecurityError("unsafe path rejected: contains NUL byte")
    return (Path.cwd() / user_path).resolve()


def _iter_template_files(node: Any) -> list[Any]:
    stack = [node]
    files: list[Any] = []
    while stack:
        current = stack.pop()
        if current.is_dir():
            children = list(current.iterdir())
            children.sort(key=lambda item: item.as_posix(), reverse=True)
            stack.extend(children)
            continue
        if current.is_file():
            files.append(current)
    return files


def _load_repo_preset_templates(preset: str) -> dict[str, str]:
    if preset not in REPO_PRESETS:
        raise ValueError(f"unsupported preset: {preset}")
    base = importlib_resources.files("sdetkit.templates").joinpath(preset)
    templates: dict[str, str] = {}
    for entry in _iter_template_files(base):
        if entry.name == "__init__.py":
            continue
        rel = entry.relative_to(base).as_posix()
        templates[rel] = entry.read_bytes().decode("utf-8", errors="replace")
    return templates


def _plan_repo_init(
    root: Path, *, preset: str, force: bool
) -> tuple[list[RepoInitChange], list[str]]:
    changes: list[RepoInitChange] = []
    conflicts: list[str] = []
    for rel, desired in _load_repo_preset_templates(preset).items():
        target = safe_path(root, rel, allow_absolute=False)
        if not target.exists():
            changes.append(RepoInitChange(path=rel, action="create", current="", desired=desired))
            continue
        try:
            current = target.read_text(encoding="utf-8")
        except OSError:
            conflicts.append(rel)
            continue
        if current == desired:
            continue
        if not force:
            conflicts.append(rel)
            continue
        changes.append(RepoInitChange(path=rel, action="update", current=current, desired=desired))
    return changes, sorted(conflicts)


def _print_repo_init_plan(changes: list[RepoInitChange], *, command: str, dry_run: bool) -> None:
    mode = "dry-run" if dry_run else "write"
    if not changes:
        print(f"repo {command} ({mode}): no changes")
        return
    for change in changes:
        print(f"{change.action.upper():<6} {change.path}")
    creates = sum(1 for item in changes if item.action == "create")
    updates = sum(1 for item in changes if item.action == "update")
    print(f"repo {command} ({mode}): {len(changes)} planned (create={creates}, update={updates})")


def _print_repo_init_diff(changes: list[RepoInitChange]) -> None:
    for change in changes:
        diff = difflib.unified_diff(
            change.current.splitlines(keepends=True),
            change.desired.splitlines(keepends=True),
            fromfile=f"a/{change.path}",
            tofile=f"b/{change.path}",
        )
        sys.stdout.write("".join(diff))


def _run_repo_init(
    root: Path,
    *,
    preset: str,
    command: str,
    dry_run: bool,
    force: bool,
    diff: bool,
    output_format: str = "text",
    write_config: bool = False,
) -> int:
    if not root.is_dir():
        # The root is never created: a mistyped --root must not become a new folder.
        reason = "is not a directory" if root.exists() else "does not exist"
        print(f"repo {command}: --root {reason}: {root}", file=sys.stderr)
        return 2
    changes, conflicts = _plan_repo_init(root, preset=preset, force=force)
    if conflicts and command == "init":
        for rel in conflicts:
            print(f"refusing to overwrite existing file: {rel} (use --force)", file=sys.stderr)
        return 2
    if conflicts and command == "apply":
        for rel in conflicts:
            print(f"SKIP   {rel}")
    _print_repo_init_plan(changes, command=command, dry_run=dry_run)
    if diff and changes:
        _print_repo_init_diff(changes)
    payload = build_init_payload(root, preset=preset)
    config_path = root / ".sdetkit" / "config.toml"
    if dry_run:
        if write_config:
            print(
                f"repo {command} (dry-run): would create {config_path.relative_to(root)} if missing"
            )
        print(render_init_payload(payload, fmt=output_format))
        return 0
    for change in changes:
        target = safe_path(root, change.path, allow_absolute=False)
        target.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(target, change.desired)
    print(f"repo {command}: wrote {len(changes)} file(s)")
    if write_config:
        existed = config_path.exists()
        init_layout_at(root, force=False)
        if existed:
            print(f"repo {command}: kept existing {config_path.relative_to(root)}")
        else:
            print(f"repo {command}: wrote {config_path.relative_to(root)}")
    print(render_init_payload(payload, fmt=output_format))
    return 0


def _plan_repo_fix_audit(
    root: Path,
    *,
    profile: str,
    packs: tuple[str, ...],
    policy: RepoAuditPolicy,
    allow_absolute_path: bool,
    force: bool,
    changed_only: bool,
    since_ref: str,
    include_untracked: bool,
    include_staged: bool,
    require_git: bool,
    cache_dir: str,
    no_cache: bool,
    cache_stats: bool,
    jobs: int,
    cache_strategy: str,
    inventory_strict_max_files: int | None,
) -> tuple[list[Fix], list[str], dict[str, Any]]:
    payload = run_repo_audit(
        root,
        profile=profile,
        packs=packs,
        changed_only=changed_only,
        since_ref=since_ref,
        include_untracked=include_untracked,
        include_staged=include_staged,
        require_git=require_git,
        cache_dir=cache_dir,
        no_cache=no_cache,
        cache_stats=cache_stats,
        jobs=jobs,
        cache_strategy=cache_strategy,
        inventory_strict_max_files=inventory_strict_max_files,
    )
    baseline_path = safe_path(root, policy.baseline_path, allow_absolute=allow_absolute_path)
    baseline_doc = _load_repo_baseline(baseline_path)
    actionable, suppression = _apply_repo_audit_policy(
        list(payload.get("findings", [])), policy, baseline_doc.get("entries", [])
    )
    by_rule: dict[str, list[PluginFinding]] = {}
    for item in actionable:
        rule_id = str(item.get("rule_id") or _repo_rule_id(item))
        by_rule.setdefault(rule_id, []).append(
            PluginFinding(
                rule_id=rule_id,
                severity=str(item.get("severity", "warn")),
                message=str(item.get("message", "")),
                path=str(item.get("path", ".")),
                line=int(item.get("line", 1)),
                details={
                    "pack": item.get("pack", "core"),
                    "fixable": coerce_bool(item.get("fixable", False), default=False),
                    "fingerprint": item.get("fingerprint", ""),
                },
                fingerprint=str(item.get("fingerprint", "")),
            )
        )

    catalog = load_rule_catalog()
    fixer_map = catalog.fixer_map()
    fixes: list[Fix] = []
    conflicts: list[str] = []
    for rule_id in sorted(by_rule):
        fixer = fixer_map.get(rule_id)
        if fixer is None:
            continue
        generated = fixer.fix(root, by_rule[rule_id], {"profile": profile, "packs": packs})
        for fix in generated:
            if not force and not fix.safe:
                continue
            approved_changes = []
            for edit in fix.changes:
                target = root / edit.path
                if (
                    target.exists()
                    and target.read_text(encoding="utf-8") != edit.old_text
                    and not force
                ):
                    conflicts.append(edit.path)
                    continue
                approved_changes.append(edit)
            if approved_changes:
                fixes.append(
                    Fix(
                        rule_id=fix.rule_id,
                        description=fix.description,
                        safe=fix.safe,
                        changes=tuple(approved_changes),
                    )
                )

    fixes.sort(key=lambda item: (item.rule_id, item.description))
    conflicts = sorted(set(conflicts))
    return (
        fixes,
        conflicts,
        {"payload": payload, "suppression": suppression, "actionable": actionable},
    )


def _print_fix_plan(fixes: list[Fix], *, apply: bool) -> None:
    mode = "apply" if apply else "dry-run"
    if not fixes:
        print(f"repo fix-audit ({mode}): no changes")
        return
    for fix in fixes:
        for edit in fix.changes:
            print(f"PLAN  {fix.rule_id:<36} {edit.path}")
    print(f"repo fix-audit ({mode}): {sum(len(f.changes) for f in fixes)} file change(s)")


def _run_repo_fix_audit(
    root: Path,
    *,
    profile: str,
    packs: tuple[str, ...],
    policy: RepoAuditPolicy,
    dry_run: bool,
    apply: bool,
    force: bool,
    show_diff: bool,
    patch_path: str | None,
    allow_absolute_path: bool,
    changed_only: bool,
    since_ref: str,
    include_untracked: bool,
    include_staged: bool,
    require_git: bool,
    cache_dir: str,
    no_cache: bool,
    cache_stats: bool,
    jobs: int,
    cache_strategy: str,
    inventory_strict_max_files: int | None,
) -> int:
    fixes, conflicts, _ = _plan_repo_fix_audit(
        root,
        profile=profile,
        packs=packs,
        policy=policy,
        allow_absolute_path=allow_absolute_path,
        force=force,
        changed_only=changed_only,
        since_ref=since_ref,
        include_untracked=include_untracked,
        include_staged=include_staged,
        require_git=require_git,
        cache_dir=cache_dir,
        no_cache=no_cache,
        cache_stats=cache_stats,
        jobs=jobs,
        cache_strategy=cache_strategy,
        inventory_strict_max_files=inventory_strict_max_files,
    )
    if conflicts:
        for rel in conflicts:
            print(f"refusing to overwrite existing file: {rel} (use --force)", file=sys.stderr)
        return 2

    _print_fix_plan(fixes, apply=apply)
    all_edits = sorted([edit for fix in fixes for edit in fix.changes], key=lambda item: item.path)
    patch_data = "".join(
        _unified_diff_for_edit(edit.path, edit.old_text, edit.new_text) for edit in all_edits
    )

    if show_diff and patch_data:
        sys.stdout.write(patch_data)
    if patch_path:
        patch_target = safe_path(root, patch_path, allow_absolute=allow_absolute_path)
        if patch_target.exists() and not force:
            print("refusing to overwrite existing patch output (use --force)", file=sys.stderr)
            return 2
        atomic_write_text(patch_target, patch_data.replace("\r\n", "\n"))

    if dry_run or not apply:
        return 0

    for edit in all_edits:
        target = safe_path(root, edit.path, allow_absolute=False)
        target.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(target, edit.new_text.replace("\r\n", "\n"))
    print(f"repo fix-audit: wrote {len(all_edits)} file(s)")
    return 0


def _git_run(
    root: Path, args: list[str], *, env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(root), *args],
        check=False,
        capture_output=True,
        text=True,
        env=env,
    )


def _git_current_branch(root: Path) -> str:
    proc = _git_run(root, ["rev-parse", "--abbrev-ref", "HEAD"])
    if proc.returncode != 0:
        raise ValueError(proc.stderr.strip() or "unable to determine current branch")
    branch = proc.stdout.strip()
    if not branch:
        raise ValueError("unable to determine current branch")
    return branch


def _git_branch_exists(root: Path, branch: str) -> bool:
    proc = _git_run(root, ["show-ref", "--verify", "--quiet", f"refs/heads/{branch}"])
    return proc.returncode == 0


def _git_changed_files(root: Path, pathspecs: Sequence[str] = ()) -> list[str]:
    proc = _git_run(root, ["status", "--porcelain", *(["--", *pathspecs] if pathspecs else [])])
    if proc.returncode != 0:
        raise ValueError(proc.stderr.strip() or "unable to determine changed files")
    paths = set()
    for line in proc.stdout.splitlines():
        if not line:
            continue
        payload = line[3:] if len(line) >= 4 else line
        right = payload.split(" -> ")[-1].strip()
        if right:
            paths.add(right)
    return sorted(paths)


def _detect_repo_slug(root: Path, remote: str) -> str | None:
    proc = _git_run(root, ["remote", "get-url", remote])
    if proc.returncode != 0:
        return None
    return _parse_remote_repo(proc.stdout.strip())


def _plugin_finding_to_dict(finding: PluginFinding, meta: RuleMeta) -> dict[str, Any]:
    normalized = finding.with_fingerprint()
    path = normalized.path or "."
    details = dict(normalized.details or {})
    pack = str(details.get("pack") or "core")
    return {
        "check": "repo_audit",
        "code": normalized.rule_id,
        "rule_id": normalized.rule_id,
        "severity": normalized.severity,
        "path": path,
        "line": normalized.line or 1,
        "column": 1,
        "message": normalized.message,
        "confidence": "high",
        "remediation": meta.description,
        "rule_title": meta.title,
        "rule_description": meta.description,
        "rule_tags": list(meta.tags),
        "snippet": "",
        "fingerprint": normalized.fingerprint,
        "pack": pack,
        "fixable": bool(meta.supports_fix),
    }


def _git_available(root: Path) -> bool:
    proc = _git_run(root, ["rev-parse", "--is-inside-work-tree"])
    return proc.returncode == 0 and proc.stdout.strip() == "true"


def _git_name_only(root: Path, args: list[str]) -> set[str]:
    proc = _git_run(root, args)
    if proc.returncode != 0:
        raise ValueError(proc.stderr.strip() or "unable to collect changed files")
    return {x.strip() for x in proc.stdout.splitlines() if x.strip()}


def collect_git_changed_files(
    root: Path,
    *,
    since_ref: str,
    include_untracked: bool,
    include_staged: bool,
) -> set[str]:
    changed = set(_git_name_only(root, ["diff", "--name-only"]))
    if include_staged:
        changed.update(_git_name_only(root, ["diff", "--name-only", "--cached"]))
    try:
        changed.update(_git_name_only(root, ["diff", "--name-only", f"{since_ref}...HEAD"]))
    except ValueError:
        # Ignore failures when diffing from since_ref (e.g., invalid ref or no common base);
        # we still return files changed in the working tree, staged area, and untracked files.
        pass
    if include_untracked:
        changed.update(_git_name_only(root, ["ls-files", "--others", "--exclude-standard"]))
    return {x.replace("\\", "/") for x in changed}


def _rule_cache_file(cache_dir: Path, key: str) -> Path:
    return cache_dir / f"{key}.json"


def _rule_cache_key(
    *,
    rule_id: str,
    repo_root: Path,
    profile: str,
    packs: tuple[str, ...],
) -> str:
    repo_identity = repo_root.resolve(strict=False).as_posix()
    material = {
        "tool_version": _tool_version(),
        "rule_id": rule_id,
        "repo_root": repo_identity,
        "config": _config_hash(profile=profile, packs=packs),
        "packs": list(packs),
    }
    payload = json.dumps(material, ensure_ascii=True, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _load_cached_rule(cache_dir: Path, key: str) -> dict[str, Any] | None:
    target = _rule_cache_file(cache_dir, key)
    if not target.exists():
        return None
    try:
        payload = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return payload if isinstance(payload, dict) else None


def _cache_valid(payload: dict[str, Any], manifest: dict[str, str | None]) -> bool:
    deps = payload.get("dependencies")
    if not isinstance(deps, dict):
        return False
    normalized = {str(k): (str(v) if isinstance(v, str) else None) for k, v in deps.items()}
    return normalized == manifest


def _store_rule_cache(
    cache_dir: Path,
    key: str,
    *,
    findings: list[dict[str, Any]],
    dependencies: dict[str, str | None],
) -> None:
    cache_dir.mkdir(parents=True, exist_ok=True)
    doc = {
        "findings": findings,
        "dependencies": {k: dependencies[k] for k in sorted(dependencies)},
    }
    atomic_write_text(
        _rule_cache_file(cache_dir, key),
        json.dumps(doc, ensure_ascii=True, sort_keys=True, indent=2) + "\n",
    )


def run_repo_audit(
    root: Path,
    *,
    profile: str = "default",
    packs: tuple[str, ...] | None = None,
    changed_only: bool = False,
    since_ref: str = "HEAD~1",
    include_untracked: bool = True,
    include_staged: bool = True,
    require_git: bool = False,
    cache_dir: str = ".sdetkit/cache",
    no_cache: bool = False,
    cache_stats: bool = False,
    jobs: int = 1,
    cache_strategy: str = "tree",
    inventory_strict_max_files: int | None = None,
) -> dict[str, Any]:
    catalog = load_rule_catalog()
    selected_packs = packs or normalize_packs(profile, None)
    selected_rules = sorted(select_rules(catalog, selected_packs), key=lambda item: item.meta.id)

    changed_files: set[str] = set()
    incremental_used = False
    if changed_only:
        git_ok = _git_available(root)
        if not git_ok:
            if require_git:
                raise ValueError("git unavailable or current path is not a git repository")
        else:
            changed_files = collect_git_changed_files(
                root,
                since_ref=since_ref,
                include_untracked=include_untracked,
                include_staged=include_staged,
            )
            incremental_used = True

    cache_enabled = not no_cache
    cache_root = root / cache_dir
    inventory = _FileInventoryCache(cache_root, strict_max_files=inventory_strict_max_files)
    changed_tree = (
        _changed_tree(changed_files) if changed_only and incremental_used else changed_files
    )

    def run_one(loaded: Any) -> tuple[str, dict[str, Any], list[dict[str, Any]], int, int]:
        rule_id = loaded.meta.id
        pack_name = next(
            (t.split(":", 1)[1] for t in loaded.meta.tags if t.startswith("pack:")), "core"
        )
        base_key = _rule_cache_key(
            rule_id=rule_id, repo_root=root, profile=profile, packs=selected_packs
        )
        if cache_strategy == "tree":
            key = hashlib.sha256(
                (base_key + ":" + _repo_audit_tree_sig(root, cache_root)).encode("utf-8")
            ).hexdigest()
        elif cache_strategy == "deps":
            key = base_key
        else:
            raise ValueError(f"invalid cache strategy: {cache_strategy!r}")

        cached_doc = _load_cached_rule(cache_root, key) if cache_enabled else None
        cached_doc_dict: dict[str, Any] | None = (
            cached_doc if isinstance(cached_doc, dict) else None
        )
        deps = cached_doc_dict.get("dependencies") if cached_doc_dict is not None else None

        if cached_doc_dict is not None and isinstance(deps, dict) and deps:
            dep_paths = sorted(str(k) for k in deps)

            if changed_only and incremental_used and set(dep_paths).isdisjoint(changed_tree):
                cached_findings = [
                    x for x in cached_doc_dict.get("findings", []) if isinstance(x, dict)
                ]
                check = {
                    "key": loaded.meta.id,
                    "title": loaded.meta.title,
                    "status": "pass" if not cached_findings else "fail",
                    "details": [loaded.meta.description],
                    "pack": pack_name,
                    "supports_fix": loaded.meta.supports_fix,
                }
                return rule_id, check, cached_findings, 1, 0

            manifest = {p: inventory.digest_for(root, p) for p in dep_paths}
            normalized = {
                p: (str(deps.get(p)) if isinstance(deps.get(p), str) else None) for p in dep_paths
            }
            if manifest == normalized:
                cached_findings = [
                    x for x in cached_doc_dict.get("findings", []) if isinstance(x, dict)
                ]
                check = {
                    "key": loaded.meta.id,
                    "title": loaded.meta.title,
                    "status": "pass" if not cached_findings else "fail",
                    "details": [loaded.meta.description],
                    "pack": pack_name,
                    "supports_fix": loaded.meta.supports_fix,
                }
                return rule_id, check, cached_findings, 1, 0

        exec_ctx = RepoRuleExecutionContext(root, inventory, changed_files)
        context: dict[str, Any] = {
            "profile": profile,
            "packs": selected_packs,
            "_exec_ctx": exec_ctx,
        }
        rule_findings = loaded.plugin.run(root, context)
        normalized_findings = [
            _plugin_finding_to_dict(finding, loaded.meta) for finding in rule_findings
        ]

        hit_count = 0
        miss_count = 0
        deps_manifest = exec_ctx.dependency_manifest()
        if cache_enabled and deps_manifest:
            if cached_doc is not None and _cache_valid(cached_doc, deps_manifest):
                hit_count = 1
            else:
                _store_rule_cache(
                    cache_root, key, findings=normalized_findings, dependencies=deps_manifest
                )
                miss_count = 1

        check = {
            "key": loaded.meta.id,
            "title": loaded.meta.title,
            "status": "pass" if not normalized_findings else "fail",
            "details": [loaded.meta.description],
            "pack": pack_name,
            "supports_fix": loaded.meta.supports_fix,
        }
        return rule_id, check, normalized_findings, hit_count, miss_count

    max_workers = max(1, int(jobs))
    if max_workers == 1:
        results = [run_one(rule) for rule in selected_rules]
    else:
        with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as executor:
            futures = [executor.submit(run_one, rule) for rule in selected_rules]
            results = [future.result() for future in futures]

    checks: list[dict[str, Any]] = []
    findings: list[dict[str, Any]] = []
    cache_hits: dict[str, int] = {}
    cache_misses: dict[str, int] = {}
    for rule_id, check, rule_findings, hit_count, miss_count in sorted(
        results, key=lambda item: item[0]
    ):
        checks.append(check)
        findings.extend(rule_findings)
        if hit_count:
            cache_hits[rule_id] = cache_hits.get(rule_id, 0) + hit_count
        if miss_count:
            cache_misses[rule_id] = cache_misses.get(rule_id, 0) + miss_count

    counts = {"info": 0, "warn": 0, "error": 0}
    for finding_item in findings:
        sev = str(finding_item.get("severity", "error"))
        counts[sev] = counts.get(sev, 0) + 1

    checks.sort(key=lambda x: str(x["key"]))
    findings.sort(
        key=lambda x: (str(x.get("path", "")), str(x.get("rule_id", "")), str(x.get("message", "")))
    )
    inventory.save()

    summary: dict[str, Any] = {
        "checks": len(checks),
        "passed": sum(1 for item in checks if item["status"] == "pass"),
        "failed": sum(1 for item in checks if item["status"] == "fail"),
        "ok": not findings,
        "counts": {k: counts[k] for k in sorted(counts)},
        "findings": len(findings),
        "packs": list(selected_packs),
        "incremental": {"used": incremental_used, "changed_files": len(changed_files)},
    }
    if cache_stats:
        summary["cache"] = {
            "hits": {k: cache_hits[k] for k in sorted(cache_hits)},
            "misses": {k: cache_misses[k] for k in sorted(cache_misses)},
        }
    return {
        "schema_version": "1.1.0",
        "root": root.as_posix(),
        "summary": summary,
        "checks": checks,
        "findings": findings,
    }


def list_repo_rules(
    *, profile: str = "default", packs: tuple[str, ...] | None = None
) -> list[dict[str, Any]]:
    catalog = load_rule_catalog()
    selected_packs = packs or normalize_packs(profile, None)
    selected_rules = select_rules(catalog, selected_packs)
    rules = []
    for loaded in selected_rules:
        pack = next((t.split(":", 1)[1] for t in loaded.meta.tags if t.startswith("pack:")), "core")
        rules.append(
            {
                "rule_id": loaded.meta.id,
                "title": loaded.meta.title,
                "description": loaded.meta.description,
                "severity": loaded.meta.default_severity,
                "pack": pack,
                "tags": list(loaded.meta.tags),
                "fixable": loaded.meta.supports_fix,
            }
        )
    rules.sort(key=lambda x: str(x["rule_id"]))
    return rules


def main(argv: list[str] | None = None) -> int:
    try:
        return _repo_main(argv)
    except RepoAuditConfigError as exc:
        # e.g. a truncated .sdetkit/audit-baseline.json: report it, don't traceback.
        print(str(exc), file=sys.stderr)
        return 2


def _cmd_rules(ns: argparse.Namespace) -> int:
    """`sdetkit repo rules list`: print the audit rules of a profile."""
    packs = normalize_packs(ns.profile, ns.pack)
    rules = list_repo_rules(profile=ns.profile, packs=packs)
    if ns.json:
        sys.stdout.write(
            json.dumps(
                {"profile": ns.profile, "packs": list(packs), "rules": rules},
                ensure_ascii=True,
                sort_keys=True,
                indent=2,
            )
            + "\n"
        )
    else:
        for rule in rules:
            print(
                f"{rule['rule_id']:<36} [{rule['pack']}] sev={rule['severity']} fixable={'yes' if rule['fixable'] else 'no'}"
            )
    return 0


def _cmd_projects(ns: argparse.Namespace) -> int:
    """`sdetkit repo projects list`: print the projects of a monorepo."""
    try:
        projects_root = _resolve_root(ns.path)
        source, projects = discover_projects(projects_root, sort=bool(ns.sort))
    except (SecurityError, ProjectsConfigError, OSError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    records = []
    selected_kinds = set(ns.kind)
    for project in projects:
        resolved = resolve_project(projects_root, project)
        project_kind = getattr(resolved, "kind", None) or "unknown"
        if selected_kinds and project_kind not in selected_kinds:
            continue
        records.append(
            {
                "name": resolved.name,
                "kind": project_kind,
                "root": resolved.root_rel,
                "root_resolved": str(resolved.root),
                "config": resolved.config_rel,
                "config_resolved": str(resolved.config_path) if resolved.config_path else None,
                "profile": resolved.profile,
                "packs": list(resolved.packs),
                "baseline": resolved.baseline_rel,
                "exclude": list(resolved.exclude_paths),
            }
        )
    kind_counts: dict[str, int] = {}
    for rec in records:
        kind = str(rec["kind"])
        kind_counts[kind] = kind_counts.get(kind, 0) + 1
    projects_payload = {
        "manifest": source,
        "projects": records,
        "summary": {"count": len(records), "kinds": kind_counts},
    }
    if ns.json:
        sys.stdout.write(
            json.dumps(projects_payload, ensure_ascii=True, sort_keys=True, indent=2) + "\n"
        )
        return 0
    if source:
        print(f"Manifest: {source}")
    for rec in records:
        print(f"- {rec['name']} [{rec['kind']}]: root={rec['root']} baseline={rec['baseline']}")
    if records:
        kind_summary = ", ".join(
            f"{kind}={count}"
            for kind, count in sorted(kind_counts.items(), key=lambda item: item[0])
        )
        print(f"Summary: count={len(records)} kinds={kind_summary}")
    return 0


def _cmd_check(ns: argparse.Namespace, root: Path) -> int:
    """`sdetkit repo check`: scan the tree and report hygiene findings."""
    policy_text = None
    if ns.policy:
        try:
            policy_path = safe_path(root, ns.policy, allow_absolute=bool(ns.allow_absolute_path))
            policy_text = policy_path.read_text(encoding="utf-8")
        except (SecurityError, OSError):
            policy_text = None
    baseline_path = None
    if ns.baseline:
        try:
            baseline_path = safe_path(
                root, ns.baseline, allow_absolute=bool(ns.allow_absolute_path)
            )
        except SecurityError:
            baseline_path = None
    findings = run_checks(
        root,
        profile=ns.profile,
        changed_only=bool(ns.changed_only),
        diff_base=str(ns.diff_base),
        baseline=_load_baseline(baseline_path),
    )
    payload = _report_payload(root, findings, profile=ns.profile, policy_text=policy_text)
    rendered = _render(payload, ns.format)
    if ns.sbom_out:
        try:
            sbom_path = safe_path(root, ns.sbom_out, allow_absolute=bool(ns.allow_absolute_path))
            if sbom_path.exists() and not ns.force:
                print("refusing to overwrite existing SBOM output (use --force)", file=sys.stderr)
                return 2
            atomic_write_text(
                sbom_path,
                json.dumps(_generate_sbom(root), ensure_ascii=True, sort_keys=True, indent=2)
                + "\n",
            )
        except (SecurityError, OSError, ValueError) as exc:
            print(str(exc), file=sys.stderr)
            return 2
    sys.stdout.write(rendered)
    if ns.out:
        try:
            out_path = safe_path(root, ns.out, allow_absolute=bool(ns.allow_absolute_path))
            if out_path.exists() and not ns.force:
                print("refusing to overwrite existing output (use --force)", file=sys.stderr)
                return 2
            atomic_write_text(out_path, rendered)
        except (SecurityError, OSError, ValueError) as exc:
            print(str(exc), file=sys.stderr)
            return 2
    return 1 if _needs_fail(findings, ns.fail_on, ns.min_score) else 0


def _cmd_baseline(ns: argparse.Namespace, root: Path) -> int:
    """`sdetkit repo baseline create|check`: record findings or compare against them."""
    config_file = None
    if ns.config:
        try:
            config_file = safe_path(root, ns.config, allow_absolute=bool(ns.allow_absolute_path))
        except SecurityError as exc:
            print(str(exc), file=sys.stderr)
            return 2
    try:
        policy = _resolve_repo_audit_policy(
            root,
            cli_profile=ns.profile,
            cli_fail_on=getattr(ns, "fail_on", None),
            cli_baseline=ns.baseline
            if getattr(ns, "baseline", None)
            else getattr(ns, "output", None),
            cli_excludes=getattr(ns, "exclude", None),
            cli_disable_rules=None,
            cli_org_packs=None,
            config_path=config_file,
        )
    except RepoAuditConfigError as exc:
        print(str(exc), file=sys.stderr)
        return 2

    try:
        baseline_target = safe_path(
            root,
            (ns.output or policy.baseline_path)
            if ns.baseline_cmd == "create"
            else (ns.baseline or policy.baseline_path),
            allow_absolute=bool(ns.allow_absolute_path),
        )
    except SecurityError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    try:
        findings_payload = run_repo_audit(
            root, profile=policy.profile, packs=_effective_packs(policy, None)
        )
        actionable_findings, _ = _apply_repo_audit_policy(
            findings_payload.get("findings", []), policy, []
        )
        entries = _baseline_entries_from_findings(actionable_findings)
        previous = _load_repo_baseline(baseline_target)
    except RepoAuditConfigError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    if ns.baseline_cmd == "create":
        _write_repo_baseline(baseline_target, entries)
        print(f"baseline created: {baseline_target.relative_to(root).as_posix()}")
        return 0

    old_entries = [x for x in previous.get("entries", []) if isinstance(x, dict)]
    old_fps = {str(x.get("fingerprint")) for x in old_entries}
    new_fps = {str(x.get("fingerprint")) for x in entries}
    unchanged = sorted(old_fps & new_fps)
    new_only = sorted(new_fps - old_fps)
    resolved_fps = sorted(old_fps - new_fps)
    print(f"NEW: {len(new_only)} RESOLVED: {len(resolved_fps)} UNCHANGED: {len(unchanged)}")
    if ns.diff:
        print(_baseline_diff(old_entries, entries))
    if ns.update:
        _write_repo_baseline(baseline_target, entries)
    if policy.fail_on != "none":
        threshold = _severity_rank(policy.fail_on)
        new_items = [x for x in entries if str(x.get("fingerprint")) in set(new_only)]
        if any(_severity_rank(str(x.get("severity", "error"))) >= threshold for x in new_items):
            return 1
    return 0


def _cmd_policy(ns: argparse.Namespace, root: Path) -> int:
    """`sdetkit repo policy lint|export`: validate or print the audit policy."""
    config_file = None
    if ns.config:
        try:
            config_file = safe_path(root, ns.config, allow_absolute=bool(ns.allow_absolute_path))
        except SecurityError as exc:
            print(str(exc), file=sys.stderr)
            return 2
    try:
        policy = _resolve_repo_audit_policy(
            root,
            cli_profile=None,
            cli_fail_on=None,
            cli_baseline=None,
            cli_excludes=None,
            cli_disable_rules=None,
            cli_org_packs=None,
            config_path=config_file,
        )
    except RepoAuditConfigError as exc:
        print(str(exc), file=sys.stderr)
        return 2

    if ns.policy_cmd == "lint":
        code, rendered = _policy_lint(policy, fail_on=ns.fail_on, fmt=ns.format)
        sys.stdout.write(rendered)
        return code

    rendered = (
        json.dumps(
            _policy_export(policy, include_expired=bool(ns.include_expired)),
            ensure_ascii=True,
            sort_keys=True,
            indent=2,
        )
        + "\n"
    )
    if ns.output:
        try:
            out_path = safe_path(root, ns.output, allow_absolute=bool(ns.allow_absolute_path))
            if out_path.exists() and not ns.force:
                print("refusing to overwrite existing output (use --force)", file=sys.stderr)
                return 2
            atomic_write_text(out_path, rendered)
        except (SecurityError, OSError, ValueError) as exc:
            print(str(exc), file=sys.stderr)
            return 2
    else:
        sys.stdout.write(rendered)
    return 0


def _cmd_ops(ns: argparse.Namespace, root: Path) -> int:
    """`sdetkit repo ops`: report operational readiness."""
    payload = build_repo_ops_report(root)
    rendered = _render_repo_ops(payload, ns.format)
    if ns.output:
        try:
            out_path = safe_path(root, ns.output, allow_absolute=bool(ns.allow_absolute_path))
            if out_path.exists() and not ns.force:
                print("refusing to overwrite existing output (use --force)", file=sys.stderr)
                return 2
            atomic_write_text(out_path, rendered)
        except (SecurityError, OSError, ValueError) as exc:
            print(str(exc), file=sys.stderr)
            return 2
    else:
        sys.stdout.write(rendered)
    return 0 if int(payload.get("score", 0)) >= int(ns.min_score) else 1


def _cmd_dev(ns: argparse.Namespace, root: Path) -> int | None:
    """`sdetkit repo dev audit|fix|precommit install`; None when no subcommand matched."""
    if ns.dev_cmd == "audit":
        args = [
            "audit",
            ns.path,
            "--pack",
            ns.pack,
            "--fail-on",
            "error",
            "--allow-absolute-path",
        ]
        if ns.profile:
            args.extend(["--profile", ns.profile])
        if ns.mode == "changed-only":
            args.append("--changed-only")
        return main(args)

    if ns.dev_cmd == "fix":
        args = [
            "fix-audit",
            ns.path,
            "--pack",
            ns.pack,
            "--allow-absolute-path",
        ]
        if ns.profile:
            args.extend(["--profile", ns.profile])
        if ns.mode == "changed-only":
            args.append("--changed-only")
        if ns.diff:
            args.append("--diff")
        if ns.apply:
            args.append("--apply")
        else:
            args.append("--dry-run")
        return main(args)

    if ns.dev_cmd == "precommit" and ns.precommit_cmd == "install":
        target_root = root  # already the resolved <path>; joining it again doubled it
        if not target_root.exists() or not target_root.is_dir():
            print(f"target path does not exist or is not a directory: {ns.path}", file=sys.stderr)
            return 2
        target = target_root / ".pre-commit-config.yaml"
        before = target.read_text(encoding="utf-8") if target.exists() else ""
        creating = not target.exists()
        try:
            after = (
                _default_precommit_config(profile=ns.profile, pack=ns.pack, mode=ns.mode)
                if creating
                else _update_precommit_yaml(
                    before,
                    profile=ns.profile,
                    pack=ns.pack,
                    mode=ns.mode,
                )[0]
            )
        except ValueError as exc:
            if not ns.force:
                print(f"unable to merge existing .pre-commit-config.yaml: {exc}", file=sys.stderr)
                return 2
            after = _default_precommit_config(profile=ns.profile, pack=ns.pack, mode=ns.mode)

        changed = before.replace("\r\n", "\n") != after
        if ns.diff:
            diff = _precommit_diff(before.replace("\r\n", "\n"), after)
            if diff:
                print(diff)
        print(f"precommit install plan: {'create' if creating else 'update'} {target.as_posix()}")
        if not changed:
            print("precommit install: already up to date")
            return 0
        if ns.dry_run or not ns.apply:
            print("precommit install: dry-run (no changes written)")
            return 0
        atomic_write_text(target, after)
        print("precommit install: wrote .pre-commit-config.yaml")
        return 0
    return None


def _cmd_audit_all_projects(ns: argparse.Namespace, root: Path) -> int:
    """`sdetkit repo audit --all-projects`: audit every project of a monorepo."""
    try:
        source, projects = discover_projects(root, sort=bool(ns.sort))
    except (ProjectsConfigError, OSError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    project_runs: list[dict[str, Any]] = []
    failures = 0
    for project in projects:
        resolved = resolve_project(root, project)
        config_file = resolved.config_path
        try:
            policy = _resolve_repo_audit_policy(
                resolved.root,
                cli_profile=ns.profile or resolved.profile,
                cli_fail_on=getattr(ns, "fail_on", None),
                cli_baseline=ns.baseline or _project_baseline(resolved),
                cli_excludes=list(resolved.exclude_paths) + list(ns.exclude or []),
                cli_disable_rules=ns.disable_rule,
                cli_org_packs=ns.org_pack,
                config_path=config_file,
            )
        except RepoAuditConfigError as exc:
            print(str(exc), file=sys.stderr)
            return 2
        if ns.pack:
            packs = _effective_packs(policy, ns.pack)
        elif resolved.packs:
            packs = merge_packs(tuple(resolved.packs), policy.org_packs)
        else:
            packs = _effective_packs(policy, None)
        project_payload = run_repo_audit(
            resolved.root,
            profile=policy.profile,
            packs=packs,
            changed_only=bool(ns.changed_only),
            since_ref=str(ns.since_ref),
            include_untracked=bool(ns.include_untracked),
            include_staged=bool(ns.include_staged),
            require_git=bool(ns.require_git),
            cache_dir=str(ns.cache_dir),
            no_cache=bool(ns.no_cache),
            cache_stats=bool(ns.cache_stats),
            jobs=int(ns.jobs),
            cache_strategy=str(ns.cache_strategy),
            inventory_strict_max_files=ns.inventory_strict_max_files,
        )
        original_findings = [x for x in project_payload.get("findings", []) if isinstance(x, dict)]
        baseline_path = safe_path(
            resolved.root, policy.baseline_path, allow_absolute=bool(ns.allow_absolute_path)
        )
        baseline_doc = _load_repo_baseline(baseline_path)
        actionable, suppression = _apply_repo_audit_policy(
            original_findings, policy, baseline_doc.get("entries", [])
        )
        project_payload["findings"] = original_findings if ns.include_suppressed else actionable
        counts = {"error": 0, "warn": 0, "info": 0}
        for finding in actionable:
            sev = str(finding.get("severity", "error"))
            counts[sev] = counts.get(sev, 0) + 1
        project_summary = cast(dict[str, Any], project_payload.get("summary", {}))
        project_summary["counts"] = {k: counts[k] for k in sorted(counts)}
        project_summary["findings"] = len(actionable)
        project_summary["policy"] = {
            "total_findings": len(original_findings),
            "suppressed_by_baseline": suppression["counts"]["baseline"],
            "suppressed_by_policy": suppression["counts"]["policy"],
            "suppressed_active": suppression["counts"]["suppressed_active"],
            "suppressed_expired": suppression["counts"]["suppressed_expired"],
            "actionable": len(actionable),
        }
        project_payload["summary"] = project_summary
        project_payload["suppressed"] = suppression["suppressed"]
        project_payload["suppressed_expired"] = suppression["expired"]
        run_record = build_run_record(
            project_payload,
            profile=policy.profile,
            packs=packs,
            fail_on=policy.fail_on,
            repo_root=resolved.root_rel,
            config_used=resolved.config_rel,
            incremental_used=bool(project_summary.get("incremental", {}).get("used", False)),
            changed_file_count=int(project_summary.get("incremental", {}).get("changed_files", 0)),
            cache_summary=project_summary.get("cache")
            if isinstance(project_summary.get("cache"), dict)
            else None,
        )
        project_failed = _needs_fail_repo_audit(actionable, policy.fail_on)
        failures += int(project_failed)
        project_runs.append(
            {
                "name": resolved.name,
                "root": resolved.root_rel,
                "summary": project_payload.get("summary", {}),
                "run_record": run_record,
                "failed": project_failed,
            }
        )
    aggregate = {
        "schema_version": "sdetkit.audit.aggregate.v1",
        "root": root.as_posix(),
        "manifest": source,
        "projects": project_runs,
        "totals": _aggregate_totals(project_runs),
        "deltas": {"new": 0, "resolved": 0, "unchanged": 0},
    }
    if ns.ide_output:
        diagnostics: list[dict[str, Any]] = []
        for item in project_runs:
            run_record = item.get("run_record", {})
            findings = run_record.get("findings", []) if isinstance(run_record, dict) else []
            for finding_item in findings:
                if not isinstance(finding_item, dict):
                    continue
                rel_root = str(item.get("root", "")).strip("/")
                finding_path = _to_posix_relpath(str(finding_item.get("path", ".")))
                prefixed = dict(finding_item)
                prefixed["path"] = f"{rel_root}/{finding_path}" if rel_root else finding_path
                diagnostics.append(prefixed)
        ide_doc = _to_ide_diagnostics(diagnostics)
        ide_target = safe_path(root, ns.ide_output, allow_absolute=bool(ns.allow_absolute_path))
        if ide_target.exists() and not ns.force:
            print("refusing to overwrite existing ide output (use --force)", file=sys.stderr)
            return 2
        atomic_write_text(
            ide_target,
            json.dumps(ide_doc, ensure_ascii=True, sort_keys=True, indent=2) + "\n",
        )
    rendered = _render_repo_audit_aggregate(aggregate, ns.format)
    if ns.output:
        out_path = safe_path(root, ns.output, allow_absolute=bool(ns.allow_absolute_path))
        if out_path.exists() and not ns.force:
            print("refusing to overwrite existing output (use --force)", file=sys.stderr)
            return 2
        atomic_write_text(out_path, rendered)
    else:
        sys.stdout.write(rendered)
    return 1 if failures > 0 else 0


def _cmd_audit(ns: argparse.Namespace, root: Path) -> int:
    """`sdetkit repo audit`: run the audit rules for one project or all of them."""
    if ns.all_projects:
        return _cmd_audit_all_projects(ns, root)

    config_file = None
    if ns.config:
        try:
            config_file = safe_path(root, ns.config, allow_absolute=bool(ns.allow_absolute_path))
        except SecurityError as exc:
            print(str(exc), file=sys.stderr)
            return 2
    try:
        policy = _resolve_repo_audit_policy(
            root,
            cli_profile=ns.profile,
            cli_fail_on=getattr(ns, "fail_on", None),
            cli_baseline=ns.baseline,
            cli_excludes=ns.exclude,
            cli_disable_rules=ns.disable_rule,
            cli_org_packs=ns.org_pack,
            config_path=config_file,
        )
    except RepoAuditConfigError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    packs = _effective_packs(policy, ns.pack)
    audit_payload = run_repo_audit(
        root,
        profile=policy.profile,
        packs=packs,
        changed_only=bool(ns.changed_only),
        since_ref=str(ns.since_ref),
        include_untracked=bool(ns.include_untracked),
        include_staged=bool(ns.include_staged),
        require_git=bool(ns.require_git),
        cache_dir=str(ns.cache_dir),
        no_cache=bool(ns.no_cache),
        cache_stats=bool(ns.cache_stats),
        jobs=int(ns.jobs),
        cache_strategy=str(ns.cache_strategy),
        inventory_strict_max_files=ns.inventory_strict_max_files,
    )
    original_findings = [x for x in audit_payload.get("findings", []) if isinstance(x, dict)]
    try:
        baseline_path = safe_path(
            root,
            policy.baseline_path,
            allow_absolute=bool(ns.allow_absolute_path),
        )
    except SecurityError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    baseline_doc = _load_repo_baseline(baseline_path)
    actionable, suppression = _apply_repo_audit_policy(
        original_findings, policy, baseline_doc.get("entries", [])
    )
    if ns.update_baseline:
        _write_repo_baseline(baseline_path, _baseline_entries_from_findings(original_findings))
    audit_payload["findings"] = original_findings if ns.include_suppressed else actionable
    counts = {"error": 0, "warn": 0, "info": 0}
    for finding in actionable:
        sev = str(finding.get("severity", "error"))
        counts[sev] = counts.get(sev, 0) + 1
    audit_summary = cast(dict[str, Any], audit_payload.get("summary", {}))
    audit_summary["counts"] = {k: counts[k] for k in sorted(counts)}
    audit_summary["findings"] = len(actionable)
    audit_summary["policy"] = {
        "total_findings": len(original_findings),
        "suppressed_by_baseline": suppression["counts"]["baseline"],
        "suppressed_by_policy": suppression["counts"]["policy"],
        "suppressed_active": suppression["counts"]["suppressed_active"],
        "suppressed_expired": suppression["counts"]["suppressed_expired"],
        "actionable": len(actionable),
    }
    audit_payload["summary"] = audit_summary
    audit_payload["suppressed"] = suppression["suppressed"]
    audit_payload["suppressed_expired"] = suppression["expired"]
    run_record = build_run_record(
        audit_payload,
        profile=policy.profile,
        packs=packs,
        fail_on=policy.fail_on,
        repo_root=str(root),
        config_used=ns.config,
        incremental_used=coerce_bool(
            audit_summary.get("incremental", {}).get("used", False), default=False
        ),
        changed_file_count=int(audit_summary.get("incremental", {}).get("changed_files", 0)),
        cache_summary=audit_summary.get("cache")
        if isinstance(audit_summary.get("cache"), dict)
        else None,
    )
    if ns.json_schema == "v1" and ns.format == "json":
        audit_payload = run_record

    diff_payload = None
    if ns.diff_against:
        try:
            previous = load_run_record(
                safe_path(root, ns.diff_against, allow_absolute=bool(ns.allow_absolute_path))
            )
            diff_payload = diff_runs(previous, run_record)
            print(
                "NEW: "
                f"{diff_payload['counts']['new']} RESOLVED: {diff_payload['counts']['resolved']} "
                f"UNCHANGED: {diff_payload['counts']['unchanged']}"
            )
        except (ValueError, OSError, SecurityError) as exc:
            print(str(exc), file=sys.stderr)
            return 2

    if ns.emit_run_record:
        try:
            run_target = safe_path(
                root, ns.emit_run_record, allow_absolute=bool(ns.allow_absolute_path)
            )
            if run_target.exists() and not ns.force:
                print("refusing to overwrite existing output (use --force)", file=sys.stderr)
                return 2
            atomic_write_text(
                run_target,
                json.dumps(run_record, ensure_ascii=True, sort_keys=True, indent=2) + "\n",
            )
        except (SecurityError, OSError, ValueError) as exc:
            print(str(exc), file=sys.stderr)
            return 2

    if ns.step_summary:
        summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
        if summary_path:
            actionable = [x for x in run_record.get("findings", []) if not x.get("suppressed")]
            actionable_sorted = sorted(
                actionable,
                key=lambda x: (
                    -_severity_rank(str(x.get("severity", "error"))),
                    str(x.get("rule_id", "")),
                    str(x.get("path", "")),
                ),
            )
            lines = [
                "## sdetkit repo audit summary",
                "",
                f"- total findings: {len(run_record.get('findings', []))}",
                f"- suppressed: {run_record.get('aggregates', {}).get('counts_suppressed', 0)}",
                f"- actionable: {len(actionable)}",
            ]
            if diff_payload is not None:
                lines.append(f"- NEW: {diff_payload['counts']['new']}")
                lines.append(f"- RESOLVED: {diff_payload['counts']['resolved']}")
            lines.extend(["", "### Top 10 actionable findings", ""])
            for item in actionable_sorted[:10]:
                lines.append(
                    f"- [{item.get('severity')}] `{item.get('rule_id')}` `{item.get('path')}`: {item.get('message')}"
                )
            lines.extend(["", "Run: sdetkit repo fix-audit --dry-run", ""])
            try:
                with Path(summary_path).open("a", encoding="utf-8") as handle:
                    handle.write("\n".join(lines))
            except OSError as exc:
                print(str(exc), file=sys.stderr)
                return 2

    rendered = _render_repo_audit(audit_payload, ns.format)
    if ns.ide_output:
        try:
            ide_target = safe_path(root, ns.ide_output, allow_absolute=bool(ns.allow_absolute_path))
            if ide_target.exists() and not ns.force:
                print("refusing to overwrite existing ide output (use --force)", file=sys.stderr)
                return 2
            ide_findings = original_findings if ns.include_suppressed else actionable
            atomic_write_text(
                ide_target,
                json.dumps(
                    _to_ide_diagnostics(ide_findings),
                    ensure_ascii=True,
                    sort_keys=True,
                    indent=2,
                )
                + "\n",
            )
        except (SecurityError, OSError, ValueError) as exc:
            print(str(exc), file=sys.stderr)
            return 2
    if ns.output:
        try:
            out_path = safe_path(root, ns.output, allow_absolute=bool(ns.allow_absolute_path))
            if out_path.exists() and not ns.force:
                print("refusing to overwrite existing output (use --force)", file=sys.stderr)
                return 2
            atomic_write_text(out_path, rendered)
        except (SecurityError, OSError, ValueError) as exc:
            print(str(exc), file=sys.stderr)
            return 2
    else:
        sys.stdout.write(rendered)
    return 1 if _needs_fail_repo_audit(actionable, policy.fail_on) else 0


def _cmd_fix_audit(ns: argparse.Namespace, root: Path) -> int:
    """`sdetkit repo fix-audit`: plan or apply the fixes the audit rules offer."""
    if ns.dry_run and ns.apply:
        print("cannot use --dry-run and --apply together", file=sys.stderr)
        return 2
    if ns.project and ns.all_projects:
        print("cannot use --project with --all-projects", file=sys.stderr)
        return 2
    if ns.project or ns.all_projects:
        try:
            _, projects = discover_projects(root, sort=bool(ns.sort))
        except (ProjectsConfigError, OSError, ValueError) as exc:
            print(str(exc), file=sys.stderr)
            return 2
        selected = projects
        if ns.project:
            selected = [p for p in projects if p.name == ns.project]
            if not selected:
                print(f"unknown project: {ns.project}", file=sys.stderr)
                return 2
        exit_code = 0
        for project in selected:
            resolved = resolve_project(root, project)
            try:
                policy = _resolve_repo_audit_policy(
                    resolved.root,
                    cli_profile=ns.profile or resolved.profile,
                    cli_fail_on="none",
                    cli_baseline=ns.baseline or _project_baseline(resolved),
                    cli_excludes=list(resolved.exclude_paths) + list(ns.exclude or []),
                    cli_disable_rules=ns.disable_rule,
                    cli_org_packs=ns.org_pack,
                    config_path=resolved.config_path,
                )
            except RepoAuditConfigError as exc:
                print(str(exc), file=sys.stderr)
                return 2
            if ns.pack:
                packs = _effective_packs(policy, ns.pack)
            elif resolved.packs:
                packs = merge_packs(tuple(resolved.packs), policy.org_packs)
            else:
                packs = _effective_packs(policy, None)
            rc = _run_repo_fix_audit(
                resolved.root,
                profile=policy.profile,
                packs=packs,
                policy=policy,
                dry_run=bool(ns.dry_run) or not bool(ns.apply),
                apply=bool(ns.apply),
                force=bool(ns.force),
                show_diff=bool(ns.diff),
                patch_path=ns.patch,
                allow_absolute_path=bool(ns.allow_absolute_path),
                changed_only=bool(ns.changed_only),
                since_ref=str(ns.since_ref),
                include_untracked=bool(ns.include_untracked),
                include_staged=bool(ns.include_staged),
                require_git=bool(ns.require_git),
                cache_dir=str(ns.cache_dir),
                no_cache=bool(ns.no_cache),
                cache_stats=bool(ns.cache_stats),
                jobs=int(ns.jobs),
                cache_strategy=str(ns.cache_strategy),
                inventory_strict_max_files=ns.inventory_strict_max_files,
            )
            exit_code = max(exit_code, rc)
        return exit_code
    config_file = None
    if ns.config:
        try:
            config_file = safe_path(root, ns.config, allow_absolute=bool(ns.allow_absolute_path))
        except SecurityError as exc:
            print(str(exc), file=sys.stderr)
            return 2
    try:
        policy = _resolve_repo_audit_policy(
            root,
            cli_profile=ns.profile,
            cli_fail_on="none",
            cli_baseline=ns.baseline,
            cli_excludes=ns.exclude,
            cli_disable_rules=ns.disable_rule,
            cli_org_packs=ns.org_pack,
            config_path=config_file,
        )
    except RepoAuditConfigError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    packs = _effective_packs(policy, ns.pack)
    return _run_repo_fix_audit(
        root,
        profile=policy.profile,
        packs=packs,
        policy=policy,
        dry_run=bool(ns.dry_run) or not bool(ns.apply),
        apply=bool(ns.apply),
        force=bool(ns.force),
        show_diff=bool(ns.diff),
        patch_path=ns.patch,
        allow_absolute_path=bool(ns.allow_absolute_path),
        changed_only=bool(ns.changed_only),
        since_ref=str(ns.since_ref),
        include_untracked=bool(ns.include_untracked),
        include_staged=bool(ns.include_staged),
        require_git=bool(ns.require_git),
        cache_dir=str(ns.cache_dir),
        no_cache=bool(ns.no_cache),
        cache_stats=bool(ns.cache_stats),
        jobs=int(ns.jobs),
        cache_strategy=str(ns.cache_strategy),
        inventory_strict_max_files=ns.inventory_strict_max_files,
    )


def _apply_pr_fix_on_branch(
    ns: argparse.Namespace,
    root: Path,
    project_results: list[RepoFixProjectResult],
    all_fixes: list[Fix],
    all_edits: list[tuple[RepoFixProjectResult, Any]],
) -> int:
    """Write the planned edits on the fix branch, commit them and optionally open the pull request."""
    try:
        current_branch = _git_current_branch(root)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    base_ref = ns.base_ref or current_branch
    if _git_branch_exists(root, ns.branch):
        if not ns.force_branch:
            print(f"branch already exists: {ns.branch} (use --force-branch)", file=sys.stderr)
            return 2
        reset = _git_run(root, ["branch", "-f", ns.branch, base_ref])
        if reset.returncode != 0:
            print(reset.stderr.strip() or "unable to reset branch", file=sys.stderr)
            return 2
    else:
        created = _git_run(root, ["branch", ns.branch, base_ref])
        if created.returncode != 0:
            print(created.stderr.strip() or "unable to create branch", file=sys.stderr)
            return 2
    checked = _git_run(root, ["checkout", ns.branch])
    if checked.returncode != 0:
        print(checked.stderr.strip() or "unable to checkout branch", file=sys.stderr)
        return 2

    edited_paths: list[str] = []
    for project_result, edit in all_edits:
        target = safe_path(project_result.root, edit.path, allow_absolute=False)
        target.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(target, edit.new_text.replace("\r\n", "\n"))
        edited_paths.append(target.relative_to(root).as_posix())

    # Only the files this command edited are staged and committed: other uncommitted or
    # untracked work in the tree (or a --patch file) must not ride along into the PR.
    changed_files = _git_changed_files(root, edited_paths)
    if not changed_files:
        print("no changes")
        return 0

    commit_enabled = bool(ns.apply) if ns.commit is None else bool(ns.commit)
    rule_ids = sorted({fix.rule_id for fix in all_fixes})
    if commit_enabled:
        add_proc = _git_run(root, ["add", "--", *edited_paths])
        if add_proc.returncode != 0:
            print(add_proc.stderr.strip() or "unable to stage changes", file=sys.stderr)
            return 2
        commit_message = _deterministic_commit_message(
            rule_ids=rule_ids,
            file_count=len(changed_files),
            provided=ns.commit_message,
        )
        env = os.environ.copy()
        source_date_epoch = os.environ.get("SOURCE_DATE_EPOCH")
        if source_date_epoch:
            env["GIT_AUTHOR_DATE"] = source_date_epoch
            env["GIT_COMMITTER_DATE"] = source_date_epoch
        cmd = ["commit", "-m", commit_message]
        if ns.author:
            cmd.extend(["--author", ns.author])
        cmd.extend(["--", *edited_paths])
        commit_proc = _git_run(root, cmd, env=env)
        if commit_proc.returncode != 0:
            print(commit_proc.stderr.strip() or "unable to create commit", file=sys.stderr)
            return 2

    if not ns.open_pr:
        print(f"repo pr-fix: branch ready at {ns.branch}")
        return 0

    token = os.environ.get(ns.token_env)
    if not token:
        print(f"missing GitHub token in environment variable: {ns.token_env}", file=sys.stderr)
        return 2
    push_proc = _git_run(root, ["push", "-u", ns.remote, ns.branch])
    if push_proc.returncode != 0:
        print(push_proc.stderr.strip() or "unable to push branch", file=sys.stderr)
        return 2
    repo_slug = ns.repo or _detect_repo_slug(root, ns.remote)
    if not repo_slug:
        print(
            "unable to determine GitHub repository slug (use --repo OWNER/NAME)",
            file=sys.stderr,
        )
        return 2
    if ns.body_file:
        body_file = safe_path(root, str(ns.body_file), allow_absolute=False)
        body_text = body_file.read_text(encoding="utf-8")
    elif ns.body:
        body_text = ns.body
    else:
        body_text = _build_pr_body(
            profile=ns.profile,
            packs=[pack for project in project_results for pack in project.packs],
            rule_ids=rule_ids,
            changed_files=changed_files,
            per_project=project_results if (ns.project or ns.all_projects) else [],
        )
    title = ns.title or f"sdetkit: auto-fix repo audit ({len(changed_files)} files)"
    try:
        pr_resp = _github_create_pr(
            repo_slug=repo_slug,
            token=token,
            head=ns.branch,
            base=base_ref,
            title=title,
            body=body_text,
            draft=bool(ns.draft),
        )
    except urllib.error.HTTPError as exc:
        print(f"GitHub PR creation failed: {exc.code}", file=sys.stderr)
        return 2
    except urllib.error.URLError as exc:
        print(f"GitHub PR creation failed: {exc.reason}", file=sys.stderr)
        return 2
    if ns.labels:
        labels = [item.strip() for item in ns.labels.split(",") if item.strip()]
        if labels:
            issue_url = f"https://api.github.com/repos/{repo_slug}/issues/{pr_resp.get('number')}"
            ensure_allowed_scheme(issue_url, allowed={"https"})
            req = urllib.request.Request(
                issue_url,
                data=json.dumps({"labels": labels}).encode("utf-8"),
                headers={
                    "Accept": "application/vnd.github+json",
                    "Authorization": f"Bearer {token}",
                    "X-GitHub-Api-Version": "2022-11-28",
                    "User-Agent": "sdetkit",
                    "Content-Type": "application/json",
                },
                method="PATCH",
            )
            with urllib.request.urlopen(req, timeout=20):  # nosec B310
                pass
    print(f"Opened PR: {pr_resp.get('html_url', '')}")
    return 0


def _cmd_pr_fix(ns: argparse.Namespace, root: Path) -> int:
    """`sdetkit repo pr-fix`: apply audit fixes on a branch and optionally open a pull request."""
    if ns.dry_run and ns.apply:
        print("cannot use --dry-run and --apply together", file=sys.stderr)
        return 2
    if ns.project and ns.all_projects:
        print("cannot use --project with --all-projects", file=sys.stderr)
        return 2
    if ns.body and ns.body_file:
        print("cannot use --body with --body-file", file=sys.stderr)
        return 2
    if ns.open_pr and not ns.apply:
        print("--open-pr requires --apply", file=sys.stderr)
        return 2

    project_results: list[RepoFixProjectResult] = []
    if ns.project or ns.all_projects:
        try:
            _, projects = discover_projects(root, sort=bool(ns.sort))
        except (ProjectsConfigError, OSError, ValueError) as exc:
            print(str(exc), file=sys.stderr)
            return 2
        selected = projects
        if ns.project:
            selected = [p for p in projects if p.name == ns.project]
            if not selected:
                print(f"unknown project: {ns.project}", file=sys.stderr)
                return 2
        for project in selected:
            resolved = resolve_project(root, project)
            try:
                policy = _resolve_repo_audit_policy(
                    resolved.root,
                    cli_profile=ns.profile or resolved.profile,
                    cli_fail_on="none",
                    cli_baseline=ns.baseline or _project_baseline(resolved),
                    cli_excludes=list(resolved.exclude_paths) + list(ns.exclude or []),
                    cli_disable_rules=ns.disable_rule,
                    cli_org_packs=ns.org_pack,
                    config_path=resolved.config_path,
                )
            except RepoAuditConfigError as exc:
                print(str(exc), file=sys.stderr)
                return 2
            if ns.pack:
                packs = _effective_packs(policy, ns.pack)
            elif resolved.packs:
                packs = merge_packs(tuple(resolved.packs), policy.org_packs)
            else:
                packs = _effective_packs(policy, None)
            fixes, conflicts, _ = _plan_repo_fix_audit(
                resolved.root,
                profile=policy.profile,
                packs=packs,
                policy=policy,
                allow_absolute_path=bool(ns.allow_absolute_path),
                force=bool(ns.force),
                changed_only=bool(ns.changed_only),
                since_ref=str(ns.since_ref),
                include_untracked=bool(ns.include_untracked),
                include_staged=bool(ns.include_staged),
                require_git=bool(ns.require_git),
                cache_dir=str(ns.cache_dir),
                no_cache=bool(ns.no_cache),
                cache_stats=bool(ns.cache_stats),
                jobs=int(ns.jobs),
                cache_strategy=str(ns.cache_strategy),
                inventory_strict_max_files=ns.inventory_strict_max_files,
            )
            if conflicts:
                for rel in conflicts:
                    print(
                        f"refusing to overwrite existing file: {rel} (use --force)",
                        file=sys.stderr,
                    )
                return 2
            edits = tuple(
                sorted([edit for fix in fixes for edit in fix.changes], key=lambda item: item.path)
            )
            project_results.append(
                RepoFixProjectResult(
                    name=resolved.name,
                    root=resolved.root,
                    root_rel=resolved.root_rel,
                    profile=policy.profile,
                    packs=packs,
                    fixes=tuple(fixes),
                    edits=edits,
                )
            )
    else:
        config_file = None
        if ns.config:
            try:
                config_file = safe_path(
                    root, ns.config, allow_absolute=bool(ns.allow_absolute_path)
                )
            except SecurityError as exc:
                print(str(exc), file=sys.stderr)
                return 2
        try:
            policy = _resolve_repo_audit_policy(
                root,
                cli_profile=ns.profile,
                cli_fail_on="none",
                cli_baseline=ns.baseline,
                cli_excludes=ns.exclude,
                cli_disable_rules=ns.disable_rule,
                cli_org_packs=ns.org_pack,
                config_path=config_file,
            )
        except RepoAuditConfigError as exc:
            print(str(exc), file=sys.stderr)
            return 2
        packs = _effective_packs(policy, ns.pack)
        fixes, conflicts, _ = _plan_repo_fix_audit(
            root,
            profile=policy.profile,
            packs=packs,
            policy=policy,
            allow_absolute_path=bool(ns.allow_absolute_path),
            force=bool(ns.force),
            changed_only=bool(ns.changed_only),
            since_ref=str(ns.since_ref),
            include_untracked=bool(ns.include_untracked),
            include_staged=bool(ns.include_staged),
            require_git=bool(ns.require_git),
            cache_dir=str(ns.cache_dir),
            no_cache=bool(ns.no_cache),
            cache_stats=bool(ns.cache_stats),
            jobs=int(ns.jobs),
            cache_strategy=str(ns.cache_strategy),
            inventory_strict_max_files=ns.inventory_strict_max_files,
        )
        if conflicts:
            for rel in conflicts:
                print(f"refusing to overwrite existing file: {rel} (use --force)", file=sys.stderr)
            return 2
        edits = tuple(
            sorted([edit for fix in fixes for edit in fix.changes], key=lambda item: item.path)
        )
        project_results.append(
            RepoFixProjectResult(
                name="root",
                root=root,
                root_rel=".",
                profile=policy.profile,
                packs=packs,
                fixes=tuple(fixes),
                edits=edits,
            )
        )

    all_fixes = [fix for project in project_results for fix in project.fixes]
    _print_fix_plan(all_fixes, apply=bool(ns.apply))
    all_edits = sorted(
        [(project, edit) for project in project_results for edit in project.edits],
        key=lambda item: (item[0].root_rel, item[1].path),
    )
    patch_data = "".join(
        _unified_diff_for_edit(edit.path, edit.old_text, edit.new_text) for _, edit in all_edits
    )
    if ns.diff and patch_data:
        sys.stdout.write(patch_data)
    if ns.patch:
        patch_target = safe_path(root, ns.patch, allow_absolute=bool(ns.allow_absolute_path))
        if patch_target.exists() and not ns.force:
            print("refusing to overwrite existing patch output (use --force)", file=sys.stderr)
            return 2
        atomic_write_text(patch_target, patch_data.replace("\r\n", "\n"))
    if ns.dry_run or not ns.apply:
        return 0
    if not all_edits:
        print("no changes")
        return 0

    return _apply_pr_fix_on_branch(ns, root, project_results, all_fixes, all_edits)


def _cmd_fix(ns: argparse.Namespace, root: Path) -> int:
    """`sdetkit repo fix`: normalise whitespace and line endings."""
    if ns.check and ns.dry_run:
        print("cannot use --check and --dry-run together", file=sys.stderr)
        return 2
    try:
        return _apply_fixes(
            root,
            check=bool(ns.check),
            dry_run=bool(ns.dry_run),
            diff=bool(ns.diff),
            eol=ns.eol,
        )
    except OSError as exc:
        print(str(exc), file=sys.stderr)
        return 2


def _repo_main(argv: list[str] | None) -> int:
    parser = _build_repo_parser()

    ns = parser.parse_args(argv)

    if ns.repo_cmd == "rules":
        return _cmd_rules(ns)

    if ns.repo_cmd == "projects":
        return _cmd_projects(ns)

    target_path = getattr(ns, "path", getattr(ns, "root", "."))
    try:
        root = _resolve_root(target_path)
    except SecurityError as exc:
        print(str(exc), file=sys.stderr)
        return 2

    if (
        getattr(ns, "changed_only", False)
        and getattr(ns, "require_git", False)
        and not _git_available(root)
    ):
        print(
            "--require-git requested but git is unavailable or path is not a git repository",
            file=sys.stderr,
        )
        return 2

    if ns.repo_cmd == "check":
        return _cmd_check(ns, root)

    if ns.repo_cmd == "baseline":
        return _cmd_baseline(ns, root)

    if ns.repo_cmd == "policy":
        return _cmd_policy(ns, root)

    if ns.repo_cmd == "ops":
        return _cmd_ops(ns, root)

    if ns.repo_cmd == "dev":
        dev_rc = _cmd_dev(ns, root)
        if dev_rc is not None:
            return dev_rc

    if ns.repo_cmd == "audit":
        return _cmd_audit(ns, root)

    if ns.repo_cmd == "fix-audit":
        return _cmd_fix_audit(ns, root)

    if ns.repo_cmd == "pr-fix":
        return _cmd_pr_fix(ns, root)

    if ns.repo_cmd in {"init", "apply"}:
        return _run_repo_init(
            root,
            preset=ns.preset,
            command=ns.repo_cmd,
            dry_run=bool(ns.dry_run),
            force=bool(ns.force),
            diff=bool(ns.diff),
            output_format=ns.format,
            write_config=bool(getattr(ns, "write_config", False)),
        )

    return _cmd_fix(ns, root)
