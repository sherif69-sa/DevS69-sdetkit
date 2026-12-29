"""Compare selected files in two local trees without executing project code."""

from __future__ import annotations

import hashlib
import json
import stat
from collections import defaultdict
from pathlib import Path
from typing import Any

_ACTIONS = {
    "BLOCKED": "Restore missing and changed files at their original paths, then rebuild the copy.",
    "INCOMPLETE": "Check the roots, selection, file permissions and links, then repeat the comparison.",
    "REVIEW": "Review extra files for changes to test discovery or fixture selection.",
    "VERIFIED": "Check that the selection covers every test and fixture required by the runner.",
}


def _selection(required: list[str]) -> list[str]:
    if not isinstance(required, list):
        raise ValueError("expected a list of repository-relative paths")
    seen: set[Path] = set()
    for name in required:
        if (
            not isinstance(name, str)
            or not name.strip()
            or any(c in name for c in "\\:\x00\r\n")
            or any(part in {"", ".", ".."} for part in name.split("/"))
        ):
            raise ValueError("use clean relative paths with forward slashes")
        path = Path(name)
        if path in seen:
            raise ValueError(f"duplicate selection: {name}")
        seen.add(path)
    for path in seen:
        if any(parent in seen for parent in path.parents):
            raise ValueError(f"overlapping selection: {path.as_posix()}")
    return sorted(required)


def _mode(path: Path) -> int:
    info = path.lstat()
    if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
        raise ValueError(f"links and reparse points are unsupported: {path.name}")
    return info.st_mode


def _root(path: Path) -> Path:
    absolute = path.absolute()
    for part in (*reversed(absolute.parents), absolute):
        if not stat.S_ISDIR(_mode(part)):
            raise ValueError("expected two existing directories")
    return absolute.resolve(strict=True)


def _inventory(root: Path, selection: list[str], *, baseline: bool) -> dict[str, str]:
    files: dict[str, str] = {}
    for name in selection or ["."]:
        start = root / name
        count = len(files)
        # Validate intermediate directories before visiting a nested selection.
        parent = root
        try:
            for component in Path(name).parts[:-1]:
                parent /= component
                if not stat.S_ISDIR(_mode(parent)):
                    raise NotADirectoryError
            _mode(start)
        except (FileNotFoundError, NotADirectoryError):
            if baseline:
                raise ValueError(f"missing baseline selection: {name}") from None
            continue
        pending = [start]
        while pending:
            path = pending.pop()
            mode = _mode(path)
            if stat.S_ISDIR(mode):
                pending.extend(path.iterdir())
                continue
            key = path.relative_to(root).as_posix()
            if not stat.S_ISREG(mode):
                raise ValueError(f"unsupported file type: {key}")
            with path.open("rb") as stream:
                files[key] = hashlib.file_digest(stream, "sha256").hexdigest()
        if baseline and len(files) == count:
            raise ValueError(f"no baseline files selected under {name}")
    return files


def _digest(files: dict[str, str]) -> str:
    data = json.dumps(sorted(files.items()), ensure_ascii=True, separators=(",", ":"))
    return hashlib.sha256(data.encode("ascii")).hexdigest()


def _renames(
    before: dict[str, str], after: dict[str, str], missing: list[str], added: list[str]
) -> list[dict[str, str]]:
    """Name a possible move only for an unambiguous one-to-one content match."""
    old: dict[str, list[str]] = defaultdict(list)
    new: dict[str, list[str]] = defaultdict(list)
    for key in missing:
        old[before[key]].append(key)
    for key in added:
        new[after[key]].append(key)
    return [
        {"from": key, "to": new[digest][0]}
        for digest, keys in old.items()
        if len(keys) == 1 and len(new[digest]) == 1
        for key in keys
    ]


def assess(base: Path, snapshot: Path, required: list[str]) -> dict[str, Any]:
    """Check file names and bytes in disjoint, static trees. An empty selection means all files."""
    report: dict[str, Any] = {
        "schema_version": "sdetkit.snapshot_review.v1",
        "required": [],
        "base_sha256": None,
        "snapshot_sha256": None,
        "counts": {},
        "missing": [],
        "changed": [],
        "added": [],
        "renamed": [],
    }
    reasons: list[str] = []
    try:
        selection = _selection(required)
        report["required"] = selection
        left = _root(base)
        right = _root(snapshot)
        if left.is_relative_to(right) or right.is_relative_to(left) or left.samefile(right):
            raise ValueError("use separate directories without nesting")
        before = _inventory(left, selection, baseline=True)
        after = _inventory(right, selection, baseline=False)
    except (OSError, ValueError, RuntimeError) as exc:
        status = "INCOMPLETE"
        if isinstance(exc, OSError):
            reasons.append(f"could not read snapshot inputs ({type(exc).__name__})")
        else:
            reasons.append(str(exc))
    else:
        missing = sorted(before.keys() - after.keys())
        added = sorted(after.keys() - before.keys())
        changed = sorted(k for k in before.keys() & after.keys() if before[k] != after[k])
        renamed = _renames(before, after, missing, added)
        report.update(
            base_sha256=_digest(before),
            snapshot_sha256=_digest(after),
            missing=missing,
            changed=changed,
            added=added,
            renamed=renamed,
            counts={
                "base": len(before),
                "snapshot": len(after),
                "unchanged": len(before) - len(missing) - len(changed),
                "missing": len(missing),
                "changed": len(changed),
                "added": len(added),
                "renamed": len(renamed),
            },
        )
        for label, items in (("missing", missing), ("changed", changed), ("added", added)):
            if items:
                reasons.append(f"{label} ({len(items)}): {', '.join(items[:5])}")
        status = "BLOCKED" if missing or changed else "REVIEW" if added else "VERIFIED"
    return {**report, "status": status, "reasons": reasons, "next_action": _ACTIONS[status]}
