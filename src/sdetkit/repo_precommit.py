"""Build and update the pre-commit configuration for `sdetkit repo dev precommit install`."""

from __future__ import annotations

import difflib
import re


def _build_precommit_entry(*, profile: str | None, pack: str, mode: str) -> str:
    args = ["sdetkit", "repo", "audit", "--pack", pack]
    if profile:
        args.extend(["--profile", profile])
    if mode == "changed-only":
        args.append("--changed-only")
    args.extend(["--fail-on", "error"])
    return " ".join(args)


def _precommit_hook_item(*, profile: str | None, pack: str, mode: str, indent: int = 6) -> str:
    pad = " " * indent
    entry = _build_precommit_entry(profile=profile, pack=pack, mode=mode)
    lines = [
        f"{pad}- id: sdetkit-repo-audit",
        f"{pad}  name: sdetkit repo audit",
        f"{pad}  entry: {entry}",
        f"{pad}  language: system",
        f"{pad}  pass_filenames: false",
    ]
    return "\n".join(lines)


def _default_precommit_config(*, profile: str | None, pack: str, mode: str) -> str:
    hook = _precommit_hook_item(profile=profile, pack=pack, mode=mode, indent=6)
    return f"repos:\n  - repo: local\n    hooks:\n{hook}\n"


def _update_precommit_yaml(
    existing: str, *, profile: str | None, pack: str, mode: str
) -> tuple[str, str]:
    normalized = existing.replace("\r\n", "\n")
    lines = normalized.split("\n")
    hook_idx = next(
        (
            i
            for i, line in enumerate(lines)
            if re.match(r"^\s*-\s+id:\s*sdetkit-repo-audit\s*$", line)
        ),
        None,
    )
    if hook_idx is not None:
        start = hook_idx
        indent = len(lines[hook_idx]) - len(lines[hook_idx].lstrip(" "))
        end = hook_idx + 1
        while end < len(lines):
            cur = lines[end]
            cur_indent = len(cur) - len(cur.lstrip(" "))
            # The hook ends at the next line no deeper than its "- id:" (a sibling hook,
            # or a following key such as "ci:" that must be kept).
            if cur.strip() and not cur.lstrip(" ").startswith("#") and cur_indent <= indent:
                break
            end += 1
        repl = _precommit_hook_item(profile=profile, pack=pack, mode=mode, indent=indent).split(
            "\n"
        )
        updated = "\n".join(lines[:start] + repl + lines[end:]).rstrip("\n") + "\n"
        return updated, "updated"

    repo_key_idx = next((i for i, line in enumerate(lines) if line.strip() == "repos:"), None)
    if repo_key_idx is None:
        raise ValueError("no top-level repos: section found")
    insert_at = len(lines)
    for idx in range(repo_key_idx + 1, len(lines)):
        line = lines[idx]
        if not line.strip() or line.lstrip(" ").startswith("#"):
            continue
        if not line.startswith(" ") and ":" in line:
            insert_at = idx
            break
    block = [
        "  - repo: local",
        "    hooks:",
        *_precommit_hook_item(profile=profile, pack=pack, mode=mode, indent=6).split("\n"),
    ]
    updated_lines = lines[:insert_at]
    if updated_lines and updated_lines[-1].strip():
        updated_lines.append("")
    updated_lines.extend(block)
    updated_lines.extend(lines[insert_at:])
    updated = "\n".join(updated_lines).rstrip("\n") + "\n"
    return updated, "added"


def _precommit_diff(before: str, after: str) -> str:
    if before == after:
        return ""
    return "\n".join(
        difflib.unified_diff(
            before.splitlines(),
            after.splitlines(),
            fromfile=".pre-commit-config.yaml(old)",
            tofile=".pre-commit-config.yaml(new)",
            lineterm="",
        )
    )
