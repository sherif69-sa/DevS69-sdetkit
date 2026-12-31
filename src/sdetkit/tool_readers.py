"""Read pytest, ruff and mypy results into findings, from the formats each tool writes for machines.

- pytest: a JUnit XML report written with ``-o junit_family=xunit1`` (which keeps each test's
  file) and ``--tb=short`` (one ``path:line: in function`` header per traceback frame).
- ruff: ``ruff check --output-format json``, and the ``Would reformat:`` lines of
  ``ruff format --check``.
- mypy: ``-O json`` (mypy 1.11 and later), or ``file:line:col: error: message  [code]`` lines.

Every field comes from the tool's report or from the file at the line the tool named. A reader
returns None when the output is not in the format it reads, so the caller can say so instead of
reporting a clean run.
"""

from __future__ import annotations

import json
import re
import shlex
import xml.etree.ElementTree as ET
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path

from .failure_context import called_functions, comparison
from .findings import Comparison, Finding, enclosing_function, relative_path, source_line
from .junit import ReportError, read_report
from .pytest_subtests import parent_id

# How many of a failure's own lines a finding keeps.
_MAX_OUTPUT_LINES = 20


@dataclass
class JunitResult:
    findings: list[Finding] = field(default_factory=list)
    counts: dict[str, int] = field(default_factory=dict)


# `tests/test_cart.py:5: in test_total` (a frame) or `src/x.py:9: TypeError` (the last frame in
# pytest's long style).
_FRAME = re.compile(r"^(?P<file>\S[^\n]*?\.py):(?P<line>\d+): (?:in (?P<func>\S+)|(?P<exc>\S+))$")
_EXCEPTION = re.compile(
    r"^(?P<name>[A-Za-z_][\w.]*(?:Error|Exception|Exit|Interrupt|Failed|Warning))\b"
)


@dataclass(frozen=True)
class _Frame:
    file: str
    line: int
    function: str


def _frames(text: str, root: Path) -> list[_Frame]:
    frames = []
    for raw in text.splitlines():
        match = _FRAME.match(raw.strip())
        if match is None:
            continue
        frames.append(
            _Frame(
                relative_path(match["file"], root),
                int(match["line"]),
                match["func"] or "",
            )
        )
    return frames


def _in_project(frame: _Frame) -> bool:
    return not (
        frame.file.startswith(("../", "/"))
        or ":" in frame.file
        or "site-packages/" in frame.file
        or frame.file.startswith("<")
    )


def _e_lines(text: str) -> list[str]:
    return [
        raw[1:].strip() for raw in text.splitlines() if raw.startswith("E ") and raw[1:].strip()
    ]


def _exception_name(e_lines: Sequence[str]) -> str:
    for line in e_lines:
        if line.startswith("assert ") or line == "assert":
            return "AssertionError"
        match = _EXCEPTION.match(line)
        if match:
            return match["name"].rsplit(".", 1)[-1]
    return ""


def _node_id(file: str, classname: str, name: str) -> str:
    module = file.removesuffix(".py").replace("/", ".")
    if classname == module or not classname.startswith(module + "."):
        return f"{file}::{name}"
    classes = classname[len(module) + 1 :].split(".")
    return "::".join([file, *classes, name])


def _test_fix(
    code: str,
    frame: _Frame | None,
    test_frame: _Frame | None,
    compared: Comparison | None = None,
) -> str:
    if code == "AssertionError" and compared is not None:
        if compared.got_from:
            return (
                f"make {compared.got_from} return {compared.expected}, "
                "or correct the expected value"
            )
        return (
            f"make the code give {compared.expected} instead of {compared.got}, "
            "or correct the expected value"
        )
    if code == "AssertionError":
        return "make the code return what the test expects, or correct the test if its expectation is wrong"
    if not code:
        return "read the failure above and fix its cause"
    if frame is not None and frame != test_frame:
        where = f"{frame.file}:{frame.line}"
        if frame.function:
            where += f" in {frame.function}()"
        return f"fix the {code} raised at {where}"
    return f"fix the {code} raised on that line"


def read_junit(path: Path, root: Path, *, python: Sequence[str]) -> JunitResult | None:
    """The failed tests in a pytest JUnit XML report; None when there is no readable report."""

    try:
        report = read_report(path, pytest=True)
    except ReportError:
        return None
    result = JunitResult(counts={"passed": 0, "failed": 0, "skipped": 0})
    for case in report.cases:
        problem = next(
            (case.find(tag) for tag in ("failure", "error") if case.find(tag) is not None), None
        )
        if problem is None:
            outcome = "skipped" if case.find("skipped") is not None else "passed"
            result.counts[outcome] += 1
            continue
        result.counts["failed"] += 1
        result.findings.append(_test_finding(case, problem, root, python))
    return result


def _test_finding(
    case: ET.Element, problem: ET.Element, root: Path, python: Sequence[str]
) -> Finding:
    name = case.get("name", "")
    classname = case.get("classname", "")
    file = relative_path(case.get("file", ""), root) if case.get("file") else ""
    text = (problem.text or "").strip()
    message_attr = (problem.get("message") or "").strip()
    frames = [frame for frame in _frames(text, root) if _in_project(frame)]
    e_lines = [_without_root(line, root) for line in _e_lines(text)]
    code = _exception_name(e_lines) or _exception_name(message_attr.splitlines())
    if message_attr == "collection failure" and not classname:
        return _collection_finding(name, file, frames, e_lines, code, root, python)

    test_frames = [frame for frame in frames if frame.file == file]
    test_frame = test_frames[-1] if test_frames else None
    deepest = frames[-1] if frames else None
    if test_frame is not None:
        line: int | None = test_frame.line
    elif case.get("line", "").isdigit():
        line = int(case.get("line", "0")) + 1  # xunit1 gives the definition's 0-based line
    else:
        line = None
    node_id = _node_id(file, classname, name) if file else f"{classname}::{name}"
    first_message = (
        message_attr.splitlines()[0] if message_attr else (e_lines[0] if e_lines else "failed")
    )
    # The frames below the test (where the error was raised), in pytest's own words.
    below = len(frames) - frames[::-1].index(test_frame) if test_frame else 0
    raised = [
        f"{frame.file}:{frame.line}: in {frame.function}"
        if frame.function
        else f"{frame.file}:{frame.line}"
        for frame in frames[below:]
    ]
    # Read from the failing line itself, so only when a frame of the test named it.
    compared = (
        comparison(root, file, line, e_lines)
        if test_frame is not None and code == "AssertionError"
        else None
    )
    called = called_functions(root, file, line) if test_frame is not None else ()
    return Finding(
        id=f"pytest:{node_id}",
        tool="pytest",
        kind="test",
        severity="high",
        message=first_message,
        file=file or (deepest.file if deepest else ""),
        line=line if file else (deepest.line if deepest else None),
        code=code,
        symbol=name,
        source_line=source_line(root, file, line) if file else "",
        output=tuple([*raised, *e_lines][-_MAX_OUTPUT_LINES:]),
        fix=_test_fix(code, deepest, test_frame, compared),
        verify=(*python, "-m", "pytest", parent_id(node_id)),
        comparison=compared,
        called=called,
    )


# `File "/abs/tests/test_x.py", line 3` in a SyntaxError's E lines.
_FILE_LINE = re.compile(r'File "(?P<file>[^"]+)", line (?P<line>\d+)')


def _collection_finding(
    name: str,
    file: str,
    frames: Sequence[_Frame],
    e_lines: Sequence[str],
    code: str,
    root: Path,
    python: Sequence[str],
) -> Finding:
    """A test module pytest could not import: nothing in it ran."""

    # xunit1 names the module's file; otherwise pytest gives its dotted name.
    target = file or name.replace(".", "/") + ".py"
    line = next((frame.line for frame in reversed(frames) if frame.file == target), None)
    for text in e_lines:
        match = _FILE_LINE.search(text)
        if match and relative_path(match["file"], root) == target:
            line = int(match["line"])
    shown = [_without_root(text, root) for text in e_lines]
    error = next(
        (text for text in reversed(shown) if _EXCEPTION.match(text)), shown[-1] if shown else ""
    )
    return Finding(
        id=f"pytest:{target}",
        tool="pytest",
        kind="test",
        severity="high",
        message=f"pytest could not collect {target}: {error}".rstrip(": "),
        file=target,
        line=line,
        code=code or "collection error",
        source_line=source_line(root, target, line),
        output=tuple(shown[-_MAX_OUTPUT_LINES:]),
        fix=f"fix the import or syntax error so pytest can collect {target}; none of its tests ran",
        verify=(*python, "-m", "pytest", target),
    )


def _without_root(text: str, root: Path) -> str:
    for prefix in {str(root), str(root.resolve()), root.as_posix(), root.resolve().as_posix()}:
        text = text.replace(prefix + "\\", "").replace(prefix + "/", "")
    return text


def _int(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


# How ruff has coded a file it cannot parse: E999 (to 0.4), no code (0.5 to 0.11) and
# invalid-syntax (0.12 on). None of them works with `--select` in a ruff that writes it.
_RUFF_SYNTAX_CODES = frozenset({"", "E999", "invalid-syntax"})


def _ruff_location(item: dict[str, object]) -> tuple[int | None, int | None]:
    raw_location = item.get("location")
    location: dict[str, object] = raw_location if isinstance(raw_location, dict) else {}
    return _int(location.get("row")), _int(location.get("column"))


def read_ruff(stdout: str, root: Path, *, ruff: Sequence[str]) -> list[Finding] | None:
    """The violations in `ruff check --output-format json` output; None when it is not that JSON."""

    try:
        items = json.loads(stdout or "")
    except json.JSONDecodeError:
        return None
    if not isinstance(items, list):
        return None
    findings = []
    for item in items:
        if not isinstance(item, dict):
            continue
        file = relative_path(str(item.get("filename") or ""), root)
        row, column = _ruff_location(item)
        code = str(item.get("code") or "")
        message = str(item.get("message") or "")
        syntax_error = code in _RUFF_SYNTAX_CODES
        if syntax_error:
            code = ""
        fix_text, safe = _ruff_fix(item, code, file, ruff)
        findings.append(
            Finding(
                id=f"ruff:{file}:{row}:{column}:{code or 'syntax'}",
                tool="ruff",
                kind="lint",
                severity="high" if syntax_error else "medium",
                message=message,
                file=file,
                line=row,
                column=column,
                code=code or "syntax-error",
                symbol=enclosing_function(root, file, row),
                source_line=source_line(root, file, row),
                output=(f"{code} {message}".strip(),),
                fix=fix_text,
                fix_safe=safe,
                verify=(*ruff, "check", "--no-fix", *(["--select", code] if code else []), file),
            )
        )
    return findings


def _ruff_fix(
    item: dict[str, object], code: str, file: str, ruff: Sequence[str]
) -> tuple[str, bool]:
    fix = item.get("fix")
    if isinstance(fix, dict):
        what = str(fix.get("message") or "ruff has a fix")
        applicability = str(fix.get("applicability") or "")
        command = shlex.join([*ruff, "check", "--fix", "--select", code, file])
        if applicability == "safe":
            return f"{what}; ruff marks this fix safe, and `{command}` applies it", True
        if applicability == "unsafe":
            return (
                f"{what}; ruff marks this fix unsafe, so review it before `{command} --unsafe-fixes`",
                False,
            )
        return f"{what}, by hand", False
    if not code:
        return (
            "fix the syntax error; nothing else in this file can be checked until it parses",
            False,
        )
    url = str(item.get("url") or "")
    name = str(item.get("name") or code)
    return (
        f"fix by hand; ruff's rule {name}: {url}" if url else f"fix by hand (ruff rule {name})"
    ), False


_WOULD_REFORMAT = re.compile(r"^Would reformat: (?P<file>.+?)\s*$", re.MULTILINE)


def ruff_format_json(output: str) -> list[object] | None:
    """The diagnostics of `ruff format --check --output-format json` (ruff 0.16 and later) at
    the start of `output`, before anything ruff wrote to stderr; None when there are none."""

    text = (output or "").lstrip()
    if not text.startswith("["):
        return None
    try:
        items, _ = json.JSONDecoder().raw_decode(text)
    except json.JSONDecodeError:
        return None
    return items if isinstance(items, list) else None


def read_ruff_format(output: str, root: Path, *, ruff: Sequence[str]) -> list[Finding]:
    """One finding per file `ruff format --check` would reformat.

    Reads the JSON of `--output-format json` and, from a ruff before 0.16, its
    `Would reformat:` lines. A file ruff cannot parse is left to `ruff check`, which reports it.
    """

    places: list[tuple[str, int | None, int | None, str]] = []
    items = ruff_format_json(output)
    if items is None:
        for match in _WOULD_REFORMAT.finditer(output or ""):
            places.append((relative_path(match["file"], root), None, None, match.group(0).strip()))
    for item in items or ():
        if not isinstance(item, dict) or str(item.get("code") or "") in _RUFF_SYNTAX_CODES:
            continue
        file = relative_path(str(item.get("filename") or ""), root)
        row, column = _ruff_location(item)
        where = ":".join(str(part) for part in (file, row, column) if part is not None)
        message = str(item.get("message") or "File would be reformatted")
        places.append((file, row, column, f"{where}: {message}"))

    findings: list[Finding] = []
    seen: set[str] = set()
    for file, row, column, said in places:
        if file in seen:
            continue
        seen.add(file)
        findings.append(
            Finding(
                id=f"ruff-format:{file}",
                tool="ruff",
                kind="format",
                severity="low",
                message="ruff format would reformat this file",
                file=file,
                line=row,
                column=column,
                code="format",
                source_line=source_line(root, file, row),
                output=(said,),
                fix=f"`{shlex.join([*ruff, 'format', file])}` reformats it",
                fix_safe=True,
                verify=(*ruff, "format", "--check", file),
            )
        )
    return findings


_MYPY_FIXES = {
    "return-value": "return a value of the declared type, or change the declared return type",
    "arg-type": "pass an argument of the type the function declares, or change the parameter's annotation",
    "assignment": "assign a value of the declared type, or change the variable's annotation",
    "attr-defined": "use an attribute the type has, or add it to the class",
    "name-defined": "define or import the name before it is used",
    "union-attr": "handle the union's other types (often None) before using the attribute",
    "call-arg": "call the function with the arguments it declares",
    "index": "index the value with a key or position its type accepts",
    "operator": "use operand types the operator supports",
    "import-not-found": "install the package in the project environment, or correct the import",
    "import-untyped": "install the package's type stubs, or mark the import as untyped",
    "no-untyped-def": "add type annotations to the function",
    "var-annotated": "add a type annotation to the variable",
    "override": "make the method's signature match the method it overrides",
}
_MYPY_FALLBACK_FIX = "change the code or its annotations so mypy accepts it"

_MYPY_LINE = re.compile(
    r"^(?P<file>(?:[A-Za-z]:)?[^:\n]+?\.pyi?):(?P<line>\d+):(?:(?P<column>\d+):)?\s*"
    r"(?P<severity>error|note|warning):\s*(?P<message>.*?)(?:\s+\[(?P<code>[a-z0-9-]+)\])?\s*$"
)


@dataclass(frozen=True)
class _MypyRecord:
    file: str
    line: int | None
    column: int | None
    severity: str
    message: str
    code: str
    hint: str = ""


def _mypy_records(output: str) -> tuple[list[_MypyRecord], bool]:
    """mypy's messages and whether the output was its JSON format."""

    records: list[_MypyRecord] = []
    json_lines = 0
    for raw in (output or "").splitlines():
        text = raw.strip()
        if text.startswith("{"):
            try:
                item = json.loads(text)
            except json.JSONDecodeError:
                item = None
            if isinstance(item, dict) and "file" in item and "message" in item:
                json_lines += 1
                column = item.get("column")
                records.append(
                    _MypyRecord(
                        file=str(item["file"]),
                        line=item.get("line") if isinstance(item.get("line"), int) else None,
                        # mypy's JSON counts columns from 0 and gives -1 when it has none.
                        column=column + 1 if isinstance(column, int) and column >= 0 else None,
                        severity=str(item.get("severity") or "error"),
                        message=str(item["message"]),
                        code=str(item.get("code") or ""),
                        hint=str(item.get("hint") or ""),
                    )
                )
                continue
        match = _MYPY_LINE.match(text)
        if match:
            records.append(
                _MypyRecord(
                    file=match["file"],
                    line=int(match["line"]),
                    column=int(match["column"]) if match["column"] else None,
                    severity=match["severity"],
                    message=match["message"],
                    code=match["code"] or "",
                )
            )
    return records, json_lines > 0


def read_mypy(output: str, root: Path, *, mypy: Sequence[str]) -> list[Finding] | None:
    """mypy's errors, each with the notes that follow it; None when the output has none of its
    message lines (mypy failed before checking anything)."""

    records, _ = _mypy_records(output)
    if not records:
        return None
    findings: list[Finding] = []
    for record in records:
        file = relative_path(record.file, root)
        if record.severity == "note":
            if findings and findings[-1].file == file:
                last = findings[-1]
                findings[-1] = replace(
                    last, output=(*last.output, record.message)[:_MAX_OUTPUT_LINES]
                )
            continue
        if record.severity != "error":
            continue
        findings.append(
            Finding(
                id=f"mypy:{file}:{record.line}:{record.column}:{record.code}",
                tool="mypy",
                kind="type",
                severity="high",
                message=record.message,
                file=file,
                line=record.line,
                column=record.column,
                code=record.code,
                symbol=enclosing_function(root, file, record.line),
                source_line=source_line(root, file, record.line),
                output=tuple(item for item in (record.message, record.hint) if item),
                fix=record.hint or _MYPY_FIXES.get(record.code, _MYPY_FALLBACK_FIX),
                verify=(*mypy, file),
            )
        )
    return findings
