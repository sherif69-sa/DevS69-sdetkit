"""One problem a tool found in the project, with the evidence and the command that proves a fix.

A finding is built only from what a tool reported: a location, the tool's own words, or a
command and its output. It never holds a guess. `sdetkit doctor` reads pytest, ruff and mypy
into findings (see `tool_readers`), and every report it prints reads from the same list.
"""

from __future__ import annotations

import ast
import shlex
from collections.abc import Sequence
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

SEVERITY_RANK = {"low": 1, "medium": 2, "high": 3}

# The order a report lists findings in: what breaks the code first.
KIND_ORDER = ("tool_error", "test", "type", "lint", "format")


@dataclass(frozen=True)
class Comparison:
    """What a failing `assert got == expected` compared, in pytest's own words.

    ``expected`` is the side the test wrote as a literal (or a name such as ``expected``);
    ``got_from`` is the call that produced ``got``, as pytest printed it. ``restates`` are the
    lines of pytest's output this summary says again, so a report can leave them out.
    """

    expected: str
    got: str
    got_from: str = ""
    restates: tuple[str, ...] = ()

    def text(self) -> str:
        text = f"expected {self.expected}, got {self.got}"
        return f"{text} from {self.got_from}" if self.got_from else text

    def as_dict(self) -> dict[str, Any]:
        return {"expected": self.expected, "got": self.got, "from": self.got_from or None}


@dataclass(frozen=True)
class CalledFunction:
    """A function or class the failing line calls, and where the project defines it."""

    name: str
    file: str
    line: int

    def text(self) -> str:
        return f"{self.name}() at {self.file}:{self.line}"

    def as_dict(self) -> dict[str, Any]:
        return {"name": self.name, "file": self.file, "line": self.line}


@dataclass(frozen=True)
class Finding:
    id: str
    tool: str
    kind: str
    severity: str
    message: str
    file: str = ""
    line: int | None = None
    column: int | None = None
    code: str = ""
    # The function the line is in (a test's name for a failing test).
    symbol: str = ""
    source_line: str = ""
    # The tool's own lines about this problem, as it printed them.
    output: tuple[str, ...] = ()
    fix: str = ""
    # The tool certifies its own fix as safe to apply without review.
    fix_safe: bool = False
    verify: tuple[str, ...] = ()
    cause_id: str | None = None
    # A failing test: what its assertion compared, and the project code its failing line calls.
    comparison: Comparison | None = None
    called: tuple[CalledFunction, ...] = ()

    def location_text(self) -> str:
        if not self.file:
            return ""
        parts = [self.file]
        if self.line is not None:
            parts.append(str(self.line))
            if self.column is not None:
                parts.append(str(self.column))
        return ":".join(parts)

    def verify_text(self) -> str:
        return shlex.join(self.verify)

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "tool": self.tool,
            "kind": self.kind,
            "severity": self.severity,
            "location": {"file": self.file, "line": self.line, "column": self.column},
            "code": self.code,
            "symbol": self.symbol,
            "message": self.message,
            "evidence": {
                "source_line": self.source_line,
                "output": list(self.output),
                "comparison": self.comparison.as_dict() if self.comparison else None,
                "called": [item.as_dict() for item in self.called],
            },
            "cause_id": self.cause_id,
            "fix": {"text": self.fix, "safe": self.fix_safe},
            "verify": list(self.verify),
        }


def sort_findings(findings: Sequence[Finding]) -> list[Finding]:
    """Most severe first, then tests before types before lint, then by place in the code."""

    def key(item: Finding) -> tuple[int, int, str, int, int]:
        kind = KIND_ORDER.index(item.kind) if item.kind in KIND_ORDER else len(KIND_ORDER)
        return (
            -SEVERITY_RANK.get(item.severity, 0),
            kind,
            item.file,
            item.line or 0,
            item.column or 0,
        )

    return sorted(findings, key=key)


def at_or_above(findings: Sequence[Finding], threshold: str) -> list[Finding]:
    floor = SEVERITY_RANK.get(threshold, SEVERITY_RANK["high"])
    return [item for item in findings if SEVERITY_RANK.get(item.severity, 0) >= floor]


def relative_path(path_text: str, root: Path) -> str:
    """A tool's path as a path from the project root, with forward slashes (a report written on
    Windows reads the same everywhere)."""

    path = Path(path_text.replace("\\", "/"))
    if path.is_absolute():
        try:
            path = path.resolve().relative_to(root.resolve())
        except (OSError, ValueError):
            return path.as_posix()
    return path.as_posix().removeprefix("./")


@lru_cache(maxsize=256)
def _lines(path: Path) -> tuple[str, ...]:
    try:
        return tuple(path.read_text(encoding="utf-8", errors="replace").splitlines())
    except OSError:
        return ()


def source_line(root: Path, file: str, line: int | None) -> str:
    """The text of a 1-based line, as it is in the file now."""

    if not file or not line or line < 1:
        return ""
    lines = _lines(root / file)
    return lines[line - 1].strip() if line <= len(lines) else ""


@lru_cache(maxsize=256)
def parse_python(path: Path) -> ast.Module | None:
    """The file's syntax tree, or None when it cannot be read or parsed."""

    try:
        return ast.parse(path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, SyntaxError, ValueError):
        return None


@lru_cache(maxsize=256)
def _functions(path: Path) -> tuple[tuple[int, int, str], ...]:
    tree = parse_python(path)
    if tree is None:
        return ()
    spans = []
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            spans.append((node.lineno, node.end_lineno or node.lineno, node.name))
    return tuple(spans)


def enclosing_function(root: Path, file: str, line: int | None) -> str:
    """The innermost function a line is in, or "" at module level."""

    if not file.endswith(".py") or not line:
        return ""
    inside = [span for span in _functions(root / file) if span[0] <= line <= span[1]]
    return max(inside)[2] if inside else ""


def clear_caches() -> None:
    """Forget file contents read so far (a later run must see the files as they are then)."""

    _lines.cache_clear()
    _functions.cache_clear()
    parse_python.cache_clear()
