"""Check a saved Git patch against coverage.py JSON without loading project code.

Only Python additions on the new side of text hunks are in scope. Paths must
be repository relative. The producer must establish the revision and test run.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

_HUNK = re.compile(r"@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@(?: .*)?")
_METADATA = (
    "diff --git ",
    "index ",
    "similarity index ",
    "dissimilarity index ",
    "rename from ",
    "rename to ",
    "copy from ",
    "copy to ",
    "new file mode ",
    "deleted file mode ",
    "old mode ",
    "new mode ",
)


def _relative(name: str) -> str:
    if (
        any(c in name for c in ("\\", ":"))
        or any(ord(c) < 32 or ord(c) == 127 for c in name)
        or any(part in ("", ".", "..") for part in name.split("/"))
    ):
        raise ValueError("expected canonical repository-relative paths")
    return name


def _header(line: str, side: str) -> str:
    name = line[4:].removesuffix("\t")
    if name == "/dev/null":
        return ""
    if name.startswith('"') and name.endswith('"'):
        # Git encodes non-ASCII path bytes as octal escapes.
        raw = re.sub(
            rb"\\([0-3][0-7]{2})",
            lambda match: bytes([int(match[1], 8)]),
            name[1:-1].encode(),
        )
        name = raw.decode()
    if not name.startswith(side + "/"):
        raise ValueError("expected Git file headers with a/ and b/ prefixes")
    return _relative(name[2:])


def _changes(text: str) -> dict[str, set[int]]:
    """Consume both hunk lengths, including lines that look like file headers."""
    changes: dict[str, set[int]] = {}
    seen: set[str] = set()
    lines = iter(text.splitlines())
    in_file = False
    has_hunk = False
    path = ""
    old_end = new_end = 0
    for line in lines:
        if line.startswith(("--- ", "diff --git ")):
            if in_file and not has_hunk:
                raise ValueError("file headers without a text hunk")
            in_file = False
        if line.startswith("--- "):
            old = _header(line, "a")
            other = next(lines, "")
            if not other.startswith("+++ "):
                raise ValueError("missing candidate file header")
            path = _header(other, "b")
            if not (path or old) or (path and path in seen):
                raise ValueError("ambiguous or duplicate candidate file")
            if path:
                seen.add(path)
            in_file, has_hunk = True, False
            old_end = new_end = 0
        elif line.startswith("@@"):
            match = _HUNK.fullmatch(line)
            if match is None or not in_file:
                raise ValueError("invalid unified diff hunk")
            old_pos, old_count, pos, count = (int(v) for v in match.groups("1"))
            if (
                (not old_pos and old_count)
                or (not pos and count)
                or (not old_count and not count)
                or (not path and count)
                or (old_count and old_pos < old_end)
                or (count and pos < new_end)
            ):
                raise ValueError("overlapping or invalid hunk ranges")
            old_end, new_end = old_pos + old_count, pos + count
            has_hunk = True
            while old_pos < old_end or pos < new_end:
                record = next(lines, "")
                if record == r"\ No newline at end of file":
                    continue
                if not record or record[0] not in " +-":
                    raise ValueError("truncated or malformed hunk")
                if record[0] == "+" and path.endswith(".py"):
                    stripped = record[1:].strip()
                    if stripped and not stripped.startswith("#"):
                        changes.setdefault(path, set()).add(pos)
                old_pos += record[0] != "+"
                pos += record[0] != "-"
                if old_pos > old_end or pos > new_end:
                    raise ValueError("hunk exceeds declared length")
        elif line and line != r"\ No newline at end of file" and not line.startswith(_METADATA):
            raise ValueError("unexpected content outside a unified diff hunk")
    if in_file and not has_hunk:
        raise ValueError("missing final text hunk")
    return changes


def _unique(items: list[tuple[str, Any]]) -> dict[str, Any]:
    data: dict[str, Any] = {}
    for key, value in items:
        if key in data:
            raise ValueError("duplicate JSON key")
        data[key] = value
    return data


def _lines(values: Any) -> set[int]:
    if not isinstance(values, list) or any(type(n) is not int or n <= 0 for n in values):
        raise ValueError("expected positive integer line numbers")
    if len(values) != len(set(values)):
        raise ValueError("repeated line number")
    return set(values)


def _branches(values: Any, sources: set[int]) -> set[tuple[int, int]]:
    if not isinstance(values, list):
        raise ValueError("missing branch measurements")
    arcs: set[tuple[int, int]] = set()
    for pair in values:
        if (
            not isinstance(pair, list)
            or len(pair) != 2
            or any(type(n) is not int for n in pair)
            or pair[0] not in sources
            or pair[1] == 0
            or (pair[0], pair[1]) in arcs
        ):
            raise ValueError("invalid or duplicated branch")
        arcs.add((pair[0], pair[1]))
    return arcs


@dataclass
class _Measured:
    hit: set[int]
    missed: set[int]
    excluded: set[int]
    taken: set[tuple[int, int]]
    untaken: set[tuple[int, int]]


def _measure(data: Any, branches: bool) -> _Measured:
    if not isinstance(data, dict):
        raise ValueError("missing file measurements")
    hit = _lines(data.get("executed_lines"))
    missed = _lines(data.get("missing_lines"))
    excluded = _lines(data.get("excluded_lines", []))
    if hit & missed or excluded & (hit | missed):
        raise ValueError("conflicting line results")
    taken = _branches(data.get("executed_branches", None if branches else []), hit)
    untaken = _branches(data.get("missing_branches", None if branches else []), hit | missed)
    if taken & untaken or (not branches and (taken or untaken)):
        raise ValueError("conflicting branch results")
    summary = data.get("summary", {})
    counts = {
        "num_statements": len(hit | missed),
        "covered_lines": len(hit),
        "missing_lines": len(missed),
        "excluded_lines": len(excluded),
        "num_branches": len(taken | untaken),
        "covered_branches": len(taken),
        "missing_branches": len(untaken),
    }
    if not isinstance(summary, dict) or any(
        key in summary and (type(summary[key]) is not int or summary[key] != count)
        for key, count in counts.items()
    ):
        raise ValueError("coverage summary differs from measured lines or branches")
    return _Measured(hit, missed, excluded, taken, untaken)


def _reject_constant(value: str) -> None:
    raise ValueError(f"invalid JSON number {value}")


def _read(raw: bytes) -> tuple[bool, dict[str, _Measured]]:
    data = json.loads(raw, object_pairs_hook=_unique, parse_constant=_reject_constant)
    if not isinstance(data, dict) or not isinstance(data.get("meta"), dict):
        raise ValueError("expected coverage.py metadata")
    branches = data["meta"].get("branch_coverage")
    files = data.get("files")
    if not isinstance(branches, bool) or not isinstance(files, dict) or not files:
        raise ValueError("expected branch_coverage flag and nonempty files")
    return branches, {_relative(name): _measure(row, branches) for name, row in files.items()}


def assess(diff: Path, report: Path) -> dict[str, Any]:
    """Inspect saved artifacts. Missing measurements never establish verification."""
    reasons: list[str] = []
    unmeasured: list[str] = []
    rows: list[dict[str, Any]] = []
    result: dict[str, Any] = {
        "schema_version": "sdetkit.coverage_review.v1",
        "status": "INCOMPLETE",
        "reasons": reasons,
        "files": rows,
        "unmeasured": unmeasured,
        "changed_lines": 0,
        "branch_coverage": None,
    }
    try:
        if not diff.is_file() or not report.is_file():
            raise ValueError("provide regular diff and coverage JSON files")
        patch, raw = diff.read_bytes(), report.read_bytes()
        result.update(
            diff_sha256=hashlib.sha256(patch).hexdigest(),
            report_sha256=hashlib.sha256(raw).hexdigest(),
        )
        changes = _changes(patch.decode("utf-8"))
        branches, measured = _read(raw)
    except (OSError, RuntimeError, ValueError) as exc:
        reasons.append(
            "Cannot evaluate coverage: "
            + (exc.strerror if isinstance(exc, OSError) and exc.strerror else str(exc))
        )
        return result
    result["branch_coverage"] = branches
    blocked = False
    for name, changed in sorted(changes.items()):
        data = measured.get(name)
        if data is None:
            unmeasured.append(name)
            reasons.append(f"{name}: file absent from coverage report")
            continue
        covered = sorted(changed & data.hit)
        missing = sorted(changed & data.missed)
        excluded = sorted(changed & data.excluded)
        unclassified = sorted(changed - data.hit - data.missed - data.excluded)
        untaken = [list(pair) for pair in sorted(data.untaken) if pair[0] in changed]
        taken = [list(pair) for pair in sorted(data.taken) if pair[0] in changed]
        rows.append(
            {
                "path": name,
                "covered_lines": covered,
                "missing_lines": missing,
                "excluded_lines": excluded,
                "unclassified_lines": unclassified,
                "executed_branches": taken,
                "missing_branches": untaken,
            }
        )
        result["changed_lines"] += len(covered) + len(missing)
        if not covered and not missing:
            unmeasured.append(name)
            reasons.append(f"{name}: no measured changed statements")
        if excluded:
            reasons.append(f"{name}: review excluded changed lines")
        if unclassified:
            reasons.append(
                f"{name}: changed lines outside statement data may be continuations or stale input"
            )
        if missing or untaken:
            blocked = True
            reasons.append(
                f"{name}: {len(missing)} uncovered statements and {len(untaken)} untested branch exits"
            )
    if not result["changed_lines"]:
        reasons.append("No changed Python statements were measured.")
    if not branches:
        reasons.append("Branch coverage was disabled. Collect coverage.py data with --branch.")
    if blocked:
        result["status"] = "BLOCKED"
    elif result["changed_lines"] and not unmeasured:
        result["status"] = "REVIEW" if reasons else "VERIFIED"
    return result
