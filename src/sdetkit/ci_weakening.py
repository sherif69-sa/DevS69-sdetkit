"""What a change does to the checks CI runs, for `sdetkit verify change`.

A change whose tests all pass can still switch off what would have caught it: `|| true` after
the test command, `continue-on-error: true` on its step, the lint job deleted, an `if:` that
skips the type check, a `--deselect` in the test command. This module reads the CI files a
change touches as they were before it and as they are after it, and reports what the change
itself weakens. The state the project was already in is never blamed on the change.

It reads `.github/workflows/*.yml` and `*.yaml`, `.gitlab-ci.yml`, `Jenkinsfile`, `Makefile`,
`noxfile.py`, `tox.ini` and the scripts of `package.json`, under five codes:

- `ci_failure_ignored`: a command that runs tests, a linter, a type checker or a build now
  ignores its failure;
- `ci_check_removed`: a check that ran tests, a linter or a type checker is gone and nothing
  equivalent replaces it;
- `ci_condition_added`: a condition was added under which such a check is skipped;
- `ci_trigger_narrowed`: the workflow that runs the checks no longer runs on pull requests, or
  only for some paths or branches;
- `ci_tests_deselected`: the test command gained an option that leaves tests out.

A sixth, `ci_change_not_read`, says that a file which ran checks can no longer be read: what
CI runs after the change is then not known, and it is not passed.

Precision comes first. A check is a command this module knows by name (`pytest`, `ruff check`,
`npm test`, `go test`, `make test`, ...); a command it does not know is no check, and a script
or task of unknown content that the change adds stops it from claiming that a check was
removed. A shell construct is reported only where the shell's own rules make the result
certain: `pytest; true` hides a failure in a Makefile recipe, not in a GitHub Actions step,
whose shell stops at the first failing command.

No YAML library is a runtime dependency of this package, so workflow files are read by the
small reader below. It keeps every scalar as text with its line and refuses what it cannot
read; it never guesses.
"""

from __future__ import annotations

import ast
import bisect
import json
import re
from collections import Counter
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import Any, NamedTuple, NoReturn

JsonObject = dict[str, Any]

FAILURE_IGNORED = "ci_failure_ignored"
CHECK_REMOVED = "ci_check_removed"
CONDITION_ADDED = "ci_condition_added"
TRIGGER_NARROWED = "ci_trigger_narrowed"
TESTS_DESELECTED = "ci_tests_deselected"
NOT_READ = "ci_change_not_read"
CODES = (
    FAILURE_IGNORED,
    CHECK_REMOVED,
    CONDITION_ADDED,
    TRIGGER_NARROWED,
    TESTS_DESELECTED,
    NOT_READ,
)

_ACCEPT = "restore the check, or have a maintainer accept it"
_MESSAGES = {
    FAILURE_IGNORED: (
        "The change makes a check that CI runs ignore its own failure, so it passes whatever "
        f"it finds: {_ACCEPT}."
    ),
    CHECK_REMOVED: (
        "The change removes a check that CI ran (tests, a linter or a type checker) and "
        f"nothing equivalent replaces it: {_ACCEPT}."
    ),
    CONDITION_ADDED: f"The change adds a condition under which CI skips a check: {_ACCEPT}.",
    TRIGGER_NARROWED: (
        f"The change narrows when the workflow that runs the checks is started: {_ACCEPT}."
    ),
    TESTS_DESELECTED: (
        f"The change makes the test command that CI runs leave tests out: {_ACCEPT}."
    ),
    NOT_READ: (
        "The change turns a file that ran checks in CI into one that cannot be read, so what "
        f"CI runs now is not known: {_ACCEPT}."
    ),
}
_FIX = (
    "Restore the check as it was before the change (the before text of each item), or have a "
    "maintainer accept the change in review."
)

TESTS = "tests"
LINTER = "linter"
TYPES = "type checker"
BUILD = "build"
CHECKS = "checks"
# How a finding names each kind of check: the subject, and its verbs.
_SUBJECTS = {
    TESTS: ("tests", "ignore", "run"),
    LINTER: ("the linter", "ignores", "runs"),
    TYPES: ("the type checker", "ignores", "runs"),
    BUILD: ("the build", "ignores", "runs"),
    CHECKS: ("checks", "ignore", "run"),
}

# Folders whose files belong to something else than the project's own CI.
_SKIPPED_FOLDERS = frozenset(
    {
        "tests",
        "test",
        "testdata",
        "fixtures",
        "__fixtures__",
        "node_modules",
        "vendor",
        "third_party",
        "examples",
        "example",
        "samples",
        "sample",
        "templates",
        "template",
        "docs",
        "doc",
    }
)
_FILE_NAMES = {
    "Jenkinsfile": "jenkins",
    "Makefile": "make",
    "makefile": "make",
    "GNUmakefile": "make",
    "noxfile.py": "nox",
    "tox.ini": "tox",
    "package.json": "package",
}


class ChangedFile(NamedTuple):
    """A file of the change: its path after it and before it, and its text on each side
    (None where it does not exist: before for a new file, after for a deleted one)."""

    path: str
    old_path: str
    before: str | None
    after: str | None


def _kind(path: str) -> str:
    """Which reader a path is for, or "" for a file this module does not read."""

    parts = PurePosixPath(path).parts
    if not parts:
        return ""
    name = parts[-1]
    if len(parts) == 3 and parts[:2] == (".github", "workflows"):
        return "workflow" if name.endswith((".yml", ".yaml")) else ""
    if path == ".gitlab-ci.yml":
        return "gitlab"
    if any(part in _SKIPPED_FOLDERS or part.startswith(".") for part in parts[:-1]):
        return ""
    return _FILE_NAMES.get(name, "")


def is_ci_file(path: str) -> bool:
    """Whether `path` is a file this module reads: a workflow of the repository, its
    `.gitlab-ci.yml`, or a Jenkinsfile, Makefile, noxfile.py, tox.ini or package.json outside
    the folders that hold tests, fixtures, examples, documents and installed packages."""

    return bool(_kind(path))


# --- reading YAML -----------------------------------------------------------------------


class _Unreadable(Exception):
    """The file is not one this module can read: the line, and why."""

    def __init__(self, line: int, reason: str) -> None:
        super().__init__(reason)
        self.line = line
        self.reason = reason


@dataclass(frozen=True)
class _Scalar:
    text: str
    line: int
    # For a block scalar, the line of the file each line of `text` is on.
    lines: tuple[int, ...] = ()


@dataclass(frozen=True)
class _Seq:
    items: tuple[_Node, ...]
    line: int


@dataclass(frozen=True)
class _Map:
    items: tuple[tuple[str, int, _Node], ...]
    line: int

    def get(self, key: str) -> _Node | None:
        for name, _line, value in self.items:
            if name == key:
                return value
        return None

    def line_of(self, key: str) -> int:
        for name, line, _value in self.items:
            if name == key:
                return line
        return self.line


_Node = _Scalar | _Seq | _Map

_ESCAPES = {
    "0": "\0",
    "a": "\a",
    "b": "\b",
    "t": "\t",
    "n": "\n",
    "v": "\v",
    "f": "\f",
    "r": "\r",
    "e": "\x1b",
    " ": " ",
    '"': '"',
    "/": "/",
    "\\": "\\",
    "N": "\x85",
    "_": "\xa0",
}
_HEX_ESCAPES = {"x": 2, "u": 4, "U": 8}
_KEY_COLON = re.compile(r":(?=[ \t]|$)")
_COMMENT = re.compile(r"[ \t]#")


def _cut_comment(text: str) -> str:
    if text.startswith("#"):
        return ""
    match = _COMMENT.search(text)
    return (text[: match.start()] if match else text).rstrip()


def _quote_end(text: str, start: int) -> int:
    """Where the quoted text that opens at `start` closes in `text`, or -1."""

    quote = text[start]
    index = start + 1
    while index < len(text):
        if text[index] == "\\" and quote == '"':
            index += 2
            continue
        if text[index] == quote:
            if quote == "'" and text[index + 1 : index + 2] == "'":
                index += 2
                continue
            return index
        index += 1
    return -1


def _key_end(text: str) -> int | None:
    """Where the colon that ends a mapping key is in `text`, or None when it starts no key."""

    if not text or text[0] in "[{#&*!|>%@`":
        return None
    if text[0] in "\"'":
        index = _quote_end(text, 0)
        if index < 0:
            return None
        index += 1
        while text[index : index + 1] == " ":
            index += 1
        if text[index : index + 1] == ":" and text[index + 1 : index + 2] in ("", " ", "\t"):
            return index
        return None
    match = _KEY_COLON.search(text)
    if match is None or _COMMENT.search(text[: match.start()]):
        return None
    return match.start()


def _is_entry(text: str) -> bool:
    return text.startswith("- ") or text.rstrip() == "-"


class _Yaml:
    """A reader of the YAML that CI files are written in: block and flow collections, plain,
    quoted and block scalars, anchors, aliases and merge keys. Every scalar stays text and
    keeps its line. What it cannot read it refuses (`_Unreadable`); it never guesses."""

    def __init__(self, text: str) -> None:
        self.lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
        if self.lines[0].startswith("﻿"):
            self.lines[0] = self.lines[0][1:]
        self.pos = 0
        self.anchors: dict[str, _Node] = {}
        # The cursor of a value that is read character by character.
        self.fi = 0
        self.fc = 0

    def fail(self, reason: str, index: int | None = None) -> NoReturn:
        raise _Unreadable((self.pos if index is None else index) + 1, reason)

    def read(self) -> _Node:
        while self.pos < len(self.lines):
            line = self.lines[self.pos]
            stripped = line.strip()
            if stripped and not stripped.startswith("#") and not line.startswith("%"):
                if line.startswith("---"):
                    if _cut_comment(line[3:].strip()):
                        self.fail("content next to the document marker")
                    self.pos += 1
                break
            self.pos += 1
        node = self.block(-1)
        index = self.next_line()
        if index is not None:
            self.fail("a line that fits nowhere", index)
        return node

    def next_line(self) -> int | None:
        """The next line that holds content, or None at the end of the document."""

        while self.pos < len(self.lines):
            line = self.lines[self.pos]
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                self.pos += 1
                continue
            if line.startswith(("---", "...")) and line[3:4] in ("", " ", "\t"):
                self.pos = len(self.lines)  # a second document is not part of the file's CI
                return None
            return self.pos
        return None

    def indent(self, index: int) -> int:
        line = self.lines[index]
        width = len(line) - len(line.lstrip(" "))
        if line[width : width + 1] == "\t":
            self.fail("a tab in the indentation", index)
        return width

    def block(self, parent: int) -> _Node:
        """The node on the next lines, if they are indented deeper than `parent`; an empty
        scalar otherwise."""

        index = self.next_line()
        if index is None:
            return _Scalar("", len(self.lines))
        indent = self.indent(index)
        if indent <= parent:
            return _Scalar("", index)
        text = self.lines[index][indent:]
        if _is_entry(text):
            return self.sequence(indent)
        if text.startswith("? ") or text.rstrip() == "?":
            self.fail("a key that is not one line of text", index)
        if text[0] in "&!":
            after = text.split(None, 1)
            if len(after) == 2 and _key_end(after[1]) is not None:
                self.fail("an anchor or a tag on a key", index)
        if _key_end(text) is not None:
            return self.mapping(indent)
        return self.value(index, indent, parent)

    def sequence(self, indent: int) -> _Seq:
        items: list[_Node] = []
        first = 0
        while True:
            index = self.next_line()
            if index is None:
                break
            width = self.indent(index)
            line = self.lines[index]
            if width != indent or not _is_entry(line[indent:]):
                if width > indent:
                    self.fail("a line indented deeper than the list it follows", index)
                break
            first = first or index + 1
            # The entry starts where its dash was: the dash becomes a space.
            self.lines[index] = line[:indent] + " " + line[indent + 1 :]
            items.append(self.block(indent))
        return _Seq(tuple(items), first)

    def mapping(self, indent: int) -> _Map:
        items: dict[str, tuple[int, _Node]] = {}
        merged: list[_Node] = []
        first = 0
        while True:
            index = self.next_line()
            if index is None:
                break
            width = self.indent(index)
            if width < indent:
                break
            text = self.lines[index][indent:]
            if width > indent:
                self.fail("a line indented deeper than the keys around it", index)
            if _is_entry(text):
                break
            end = _key_end(text)
            if end is None:
                self.fail("a line that is no key", index)
            key = text[:end].strip()
            if key[:1] in ('"', "'"):
                key, _i, _c = self.quoted(index, indent)
            first = first or index + 1
            node = self.value(index, indent + end + 1, indent, in_map=True)
            if key == "<<":
                merged.append(node)
            else:
                items[key] = (index + 1, node)
        entries = dict(items)
        for node in merged:
            for source in node.items if isinstance(node, _Seq) else (node,):
                if not isinstance(source, _Map):
                    self.fail("a merge of something that is no mapping", first - 1)
                for key, line, value in source.items:
                    entries.setdefault(key, (line, value))
        return _Map(tuple((key, line, value) for key, (line, value) in entries.items()), first)

    def value(self, index: int, column: int, parent: int, in_map: bool = False) -> _Node:
        """The node whose text starts at `column` of line `index`."""

        line = self.lines[index]
        anchor = ""
        opaque = False
        while True:
            while line[column : column + 1] in (" ", "\t"):
                column += 1
            if line[column : column + 1] not in ("&", "!") or line[column : column + 2] == "!=":
                break
            end = column
            while end < len(line) and line[end] not in " \t":
                end += 1
            if line[column] == "&":
                anchor = line[column + 1 : end]
            elif not line.startswith("!!", column):
                opaque = True
            column = end
        rest = line[column:]
        node: _Node
        if not rest or rest.startswith("#"):
            self.pos = index + 1
            following = self.next_line()
            if (
                in_map
                and following is not None
                and self.indent(following) == parent
                and _is_entry(self.lines[following][parent:])
            ):
                node = self.sequence(parent)
            else:
                node = self.block(parent)
                if isinstance(node, _Scalar) and not node.text and not node.lines:
                    node = _Scalar("", index + 1)
        elif rest[0] == "*":
            name = _cut_comment(rest[1:]).strip()
            if name not in self.anchors:
                self.fail("an alias with no anchor", index)
            node = self.anchors[name]
            self.pos = index + 1
        elif rest[0] in "|>":
            self.pos = index + 1
            node = self.block_scalar(_cut_comment(rest), index, parent)
        elif rest[0] in "[{":
            self.fi, self.fc = index, column
            node = self.flow()
            self.end_inline()
        elif rest[0] in "\"'":
            text, self.fi, self.fc = self.quoted(index, column)
            node = _Scalar(text, index + 1)
            self.end_inline()
        else:
            node = self.plain(index, column, parent)
        if opaque:
            # A tagged value (GitLab's `!reference`) means something only its reader knows.
            node = _Scalar("", index + 1)
        if anchor:
            self.anchors[anchor] = node
        return node

    def end_inline(self) -> None:
        rest = self.lines[self.fi][self.fc :].strip()
        if rest and not rest.startswith("#"):
            self.fail("text after a value", self.fi)
        self.pos = self.fi + 1

    def plain(self, index: int, column: int, parent: int) -> _Scalar:
        parts = [_cut_comment(self.lines[index][column:])]
        self.pos = index + 1
        blanks = 0
        while self.pos < len(self.lines):
            line = self.lines[self.pos]
            stripped = line.strip()
            if not stripped:
                blanks += 1
                self.pos += 1
                continue
            width = len(line) - len(line.lstrip(" "))
            if width <= parent or stripped.startswith("#"):
                break
            if parent < 0 and line.startswith(("---", "...")):
                break
            # A line break folds into a space, an empty line into a line break.
            parts.append("\n" * blanks if blanks else " ")
            parts.append(_cut_comment(stripped))
            blanks = 0
            self.pos += 1
        return _Scalar("".join(parts), index + 1)

    def quoted(self, index: int, column: int) -> tuple[str, int, int]:
        """The text of the quoted scalar that opens at `column` of line `index`, and the line
        and the column after its closing quote."""

        quote = self.lines[index][column]
        out: list[str] = []
        mark = 0
        i, k = index, column + 1
        while True:
            line = self.lines[i]
            joined = False
            while k < len(line):
                ch = line[k]
                if ch == quote:
                    if quote == "'" and line[k + 1 : k + 2] == "'":
                        out.append("'")
                        k += 2
                        continue
                    return "".join(out), i, k + 1
                if ch == "\\" and quote == '"':
                    following = line[k + 1 : k + 2]
                    if not following:
                        joined = True  # an escaped line break joins the lines as they are
                        k += 1
                    elif following in _HEX_ESCAPES:
                        size = _HEX_ESCAPES[following]
                        try:
                            out.append(chr(int(line[k + 2 : k + 2 + size], 16)))
                        except ValueError:
                            self.fail("an escape that is no character", i)
                        k += 2 + size
                    else:
                        out.append(_ESCAPES.get(following, following))
                        k += 2
                    continue
                out.append(ch)
                k += 1
            i += 1
            blanks = 0
            while i < len(self.lines) and not self.lines[i].strip():
                blanks += 1
                i += 1
            if i >= len(self.lines):
                self.fail("a quote that never closes", index)
            if not joined:
                while len(out) > mark and out[-1] in (" ", "\t"):
                    out.pop()
                out.append("\n" * blanks if blanks else " ")
            line = self.lines[i]
            k = len(line) - len(line.lstrip(" \t"))
            mark = len(out)

    def block_scalar(self, header: str, index: int, parent: int) -> _Scalar:
        folded = header[0] == ">"
        chomp = ""
        indent = -1
        for ch in header[1:].strip():
            if ch in "+-":
                chomp = ch
            elif ch.isdigit() and ch != "0":
                indent = max(parent, 0) + int(ch)
            else:
                self.fail("a block scalar header this reader does not know", index)
        rows: list[tuple[str | None, int]] = []
        while self.pos < len(self.lines):
            line = self.lines[self.pos]
            if not line.strip(" "):
                rows.append((None, self.pos + 1))
                self.pos += 1
                continue
            width = len(line) - len(line.lstrip(" "))
            if indent < 0:
                if width <= parent:
                    break
                indent = width
            if width < indent:
                break
            rows.append((line[indent:], self.pos + 1))
            self.pos += 1
        trailing = 0
        while rows and rows[-1][0] is None:
            rows.pop()
            trailing += 1
        if not rows:
            return _Scalar("\n" * trailing if chomp == "+" else "", index + 1)
        end = "" if chomp == "-" else "\n" + ("\n" * trailing if chomp == "+" else "")
        if not folded:
            text = "\n".join(row or "" for row, _number in rows)
            return _Scalar(text + end, index + 1, tuple(number for _row, number in rows))
        chunks: list[str] = []
        numbers: list[int] = []  # the line of the file each line of the folded text starts on
        at = 0
        while rows[at][0] is None:
            chunks.append("\n")
            numbers.append(rows[at][1])
            at += 1
        numbers.append(rows[at][1])
        while at < len(rows):
            current = rows[at][0] or ""
            chunks.append(current)
            at += 1
            breaks = 0
            while at < len(rows) and rows[at][0] is None:
                breaks += 1
                at += 1
            if at >= len(rows):
                break
            following = rows[at][0] or ""
            # Two lines of text fold into one; a line indented deeper keeps its line breaks.
            if current[:1] not in (" ", "\t") and following[:1] not in (" ", "\t"):
                separator = "\n" * breaks if breaks else " "
            else:
                separator = "\n" * (breaks + 1)
            chunks.append(separator)
            numbers.extend([rows[at][1]] * separator.count("\n"))
        return _Scalar("".join(chunks) + end, index + 1, tuple(numbers))

    # A flow collection is read character by character from the cursor (fi, fc).

    def flow_char(self) -> str:
        """The next character that is not white space or a comment, across lines."""

        while self.fi < len(self.lines):
            line = self.lines[self.fi]
            while line[self.fc : self.fc + 1] in (" ", "\t"):
                self.fc += 1
            at_comment = line[self.fc : self.fc + 1] == "#" and (
                self.fc == 0 or line[self.fc - 1] in " \t"
            )
            if self.fc >= len(line) or at_comment:
                self.fi += 1
                self.fc = 0
                continue
            return line[self.fc]
        self.fail("a list or a mapping that never closes", len(self.lines) - 1)

    def flow(self) -> _Node:
        ch = self.flow_char()
        line_number = self.fi + 1
        if ch == "[":
            self.fc += 1
            entries: list[_Node] = []
            while True:
                ch = self.flow_char()
                if ch == "]":
                    self.fc += 1
                    return _Seq(tuple(entries), line_number)
                if ch == ",":
                    self.fc += 1
                    continue
                entry = self.flow()
                if self.flow_char() == ":" and isinstance(entry, _Scalar):
                    self.fc += 1
                    pair = (entry.text, entry.line, self.flow_value())
                    entry = _Map((pair,), entry.line)
                entries.append(entry)
        if ch == "{":
            self.fc += 1
            pairs: dict[str, tuple[int, _Node]] = {}
            while True:
                ch = self.flow_char()
                if ch == "}":
                    self.fc += 1
                    return _Map(tuple((k, n, v) for k, (n, v) in pairs.items()), line_number)
                if ch == ",":
                    self.fc += 1
                    continue
                key = self.flow()
                if not isinstance(key, _Scalar):
                    self.fail("a key that is not text", self.fi)
                value: _Node = _Scalar("", key.line)
                if self.flow_char() == ":":
                    self.fc += 1
                    value = self.flow_value()
                pairs[key.text] = (key.line, value)
        if ch in "\"'":
            text, self.fi, self.fc = self.quoted(self.fi, self.fc)
            return _Scalar(text, line_number)
        line = self.lines[self.fi]
        if ch in "&!":
            end = self.fc
            while end < len(line) and line[end] not in " \t,]}":
                end += 1
            name, tagged = line[self.fc + 1 : end], ch == "!"
            self.fc = end
            node = self.flow()
            if tagged and not name.startswith("!"):
                node = _Scalar("", line_number)
            elif not tagged:
                self.anchors[name] = node
            return node
        start = self.fc
        while self.fc < len(line):
            here = line[self.fc]
            if here in ",]}":
                break
            if here == ":" and line[self.fc + 1 : self.fc + 2] in ("", " ", "\t", ",", "]", "}"):
                break
            if here == "#" and self.fc > start and line[self.fc - 1] in " \t":
                break
            self.fc += 1
        text = line[start : self.fc].strip()
        if ch == "*":
            if text[1:] not in self.anchors:
                self.fail("an alias with no anchor", self.fi)
            return self.anchors[text[1:]]
        return _Scalar(text, line_number)

    def flow_value(self) -> _Node:
        if self.flow_char() in ",]}":
            return _Scalar("", self.fi + 1)
        return self.flow()


def _data(node: _Node) -> Any:
    if isinstance(node, _Scalar):
        return node.text
    if isinstance(node, _Seq):
        return [_data(item) for item in node.items]
    return {key: _data(value) for key, _line, value in node.items}


def _yaml_data(text: str) -> Any:
    """`text` as plain data, every scalar as its text: what the tests compare with PyYAML."""

    return _data(_Yaml(text).read())


def _render(node: _Node | None) -> str:
    """A node on one line, the way a flow collection is written."""

    if node is None:
        return ""
    if isinstance(node, _Scalar):
        return " ".join(node.text.split())
    if isinstance(node, _Seq):
        return "[" + ", ".join(_render(item) for item in node.items) + "]"
    return "{" + ", ".join(f"{key}: {_render(value)}" for key, _line, value in node.items) + "}"


def _text(node: _Node | None) -> str:
    return node.text.strip() if isinstance(node, _Scalar) else ""


def _rows(node: _Node | None) -> list[tuple[str, int]]:
    """The lines of a script with the line of the file each one is on."""

    if isinstance(node, _Seq):
        return [row for item in node.items for row in _rows(item)]
    if not isinstance(node, _Scalar):
        return []
    texts = node.text.split("\n")
    if len(texts) > 1 and not texts[-1]:
        texts.pop()
    return [
        (text, node.lines[index] if index < len(node.lines) else node.line)
        for index, text in enumerate(texts)
    ]


# --- reading a shell script -------------------------------------------------------------


class _Token(NamedTuple):
    kind: str  # "word", "op", "redirect" or "newline"
    text: str  # a word's value: its quotes removed, its expansions kept as written
    start: int
    end: int


# Longest first, so that `&&` is not read as two `&`.
_SYMBOLS = (
    ";;&",
    "&>>",
    "<<<",
    "<<-",
    "&&",
    "||",
    ";;",
    ";&",
    "|&",
    "&>",
    "<<",
    ">>",
    ">&",
    "<&",
    ">|",
    "<>",
    ";",
    "|",
    "&",
    "(",
    ")",
    "<",
    ">",
)
_PARAMETER = re.compile(r"\$(?:[A-Za-z_][A-Za-z0-9_]*|[0-9@*#?$!-])")


def _closing(source: str, index: int) -> int:
    """The index after the `)` that closes the `(` at `index`, quotes respected."""

    depth = 0
    size = len(source)
    while index < size:
        ch = source[index]
        if ch == "\\":
            index += 2
            continue
        if ch == "'":
            end = source.find("'", index + 1)
            index = size if end < 0 else end + 1
            continue
        if ch == '"':
            index += 1
            while index < size and source[index] != '"':
                index += 2 if source[index] == "\\" else 1
            index += 1
            continue
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return index + 1
        index += 1
    return size


def _expansion(source: str, index: int) -> int:
    """The index after the expansion (`$NAME`, `${...}`, `$(...)`, a GitHub `${{ ... }}`, a
    backquoted command) that starts at `index`."""

    size = len(source)
    if source[index] == "`":
        end = index + 1
        while end < size and source[end] != "`":
            end += 2 if source[end] == "\\" else 1
        return min(end + 1, size)
    if source.startswith("${{", index):
        end = source.find("}}", index)
        return size if end < 0 else end + 2
    if source.startswith("$(", index):
        return _closing(source, index + 1)
    if source.startswith("${", index):
        depth = 0
        end = index + 1
        while end < size:
            if source[end] == "\\":
                end += 1
            elif source[end] == "{":
                depth += 1
            elif source[end] == "}":
                depth -= 1
                if depth == 0:
                    return end + 1
            end += 1
        return size
    match = _PARAMETER.match(source, index)
    return match.end() if match else index + 1


def _word(source: str, start: int) -> tuple[str, int]:
    """The word that starts at `start`: its value, and where it ends."""

    out: list[str] = []
    index, size = start, len(source)
    while index < size:
        ch = source[index]
        if ch in " \t\r\n;&|()<>":
            if ch == "(" and out and out[-1].endswith("="):  # an array: name=(a b)
                end = _closing(source, index)
                out.append(source[index:end])
                index = end
                continue
            break
        if ch == "\\":
            if source[index + 1 : index + 2] != "\n":
                out.append(source[index + 1 : index + 2])
            index += 2
        elif ch == "'":
            end = source.find("'", index + 1)
            end = size if end < 0 else end
            out.append(source[index + 1 : end])
            index = end + 1
        elif ch == '"':
            index += 1
            while index < size and source[index] != '"':
                here = source[index]
                if here == "\\" and source[index + 1 : index + 2] in ('"', "\\", "$", "`", "\n"):
                    if source[index + 1] != "\n":
                        out.append(source[index + 1])
                    index += 2
                elif here in "$`":
                    end = _expansion(source, index)
                    out.append(source[index:end])
                    index = end
                else:
                    out.append(here)
                    index += 1
            index += 1
        elif ch == "$" and source[index + 1 : index + 2] == "'":
            end = index + 2
            while end < size and source[end] != "'":
                end += 2 if source[end] == "\\" else 1
            out.append(source[index + 2 : end])
            index = end + 1
        elif ch in "$`":
            end = _expansion(source, index)
            out.append(source[index:end])
            index = end
        else:
            out.append(ch)
            index += 1
    return "".join(out), index


def _after_heredoc(source: str, index: int, delimiter: str, strip_tabs: bool) -> int:
    """The index after the here-document that starts at `index` and ends at `delimiter`."""

    size = len(source)
    while index < size:
        end = source.find("\n", index)
        end = size if end < 0 else end
        line = source[index:end]
        index = min(end + 1, size)
        if (line.lstrip("\t") if strip_tabs else line) == delimiter:
            break
    return index


def _tokens(source: str) -> list[_Token]:
    """`source` as the words and operators of a POSIX shell. Comments and here-documents are
    left out; a word keeps what it expands (`$X`, `$(...)`) as written."""

    tokens: list[_Token] = []
    heredocs: list[tuple[str, bool]] = []
    pending = ""  # the here-document operator whose delimiter comes next
    index, size = 0, len(source)
    while index < size:
        ch = source[index]
        if ch == "\\" and source[index + 1 : index + 2] == "\n":
            index += 2
        elif ch in " \t\r":
            index += 1
        elif ch == "\n":
            tokens.append(_Token("newline", "\n", index, index + 1))
            index += 1
            for delimiter, strip_tabs in heredocs:
                index = _after_heredoc(source, index, delimiter, strip_tabs)
            heredocs = []
        elif ch == "#":
            end = source.find("\n", index)
            index = size if end < 0 else end
        elif ch in "<>" and source[index + 1 : index + 2] == "(":
            end = _closing(source, index + 1)
            tokens.append(_Token("word", source[index:end], index, end))
            index = end
        else:
            digits = index
            while digits < size and source[digits].isdigit():
                digits += 1
            if digits > index and source[digits : digits + 1] in ("<", ">"):
                index = digits  # the file descriptor of a redirection
                continue
            symbol = next((item for item in _SYMBOLS if source.startswith(item, index)), "")
            if symbol:
                kind = "redirect" if "<" in symbol or ">" in symbol else "op"
                tokens.append(_Token(kind, symbol, index, index + len(symbol)))
                index += len(symbol)
                pending = symbol if symbol in ("<<", "<<-") else ""
                continue
            value, end = _word(source, index)
            if pending:
                heredocs.append((value, pending == "<<-"))
                pending = ""
            if end == index:  # nothing a word can start with: skip it
                end = index + 1
            else:
                tokens.append(_Token("word", value, index, end))
            index = end
    return tokens


def _words(text: str) -> list[str]:
    return [token.text for token in _tokens(text) if token.kind == "word"]


@dataclass
class _Simple:
    words: list[_Token]
    start: int
    end: int


@dataclass
class _Compound:
    kind: str  # "group", "subshell", "branch", "loop", "case" or "function"
    tests: list[list[_AndOr]]  # lists whose status is read, not enforced: `if` and `while`
    bodies: list[list[_AndOr]]
    start: int
    end: int


@dataclass
class _Pipeline:
    commands: list[_Simple | _Compound]
    negated: bool = False

    @property
    def start(self) -> int:
        return self.commands[0].start

    @property
    def end(self) -> int:
        return self.commands[-1].end


@dataclass
class _AndOr:
    pipelines: list[_Pipeline]
    operators: list[str] = field(default_factory=list)
    background: bool = False

    @property
    def start(self) -> int:
        return self.pipelines[0].start

    @property
    def end(self) -> int:
        return self.pipelines[-1].end


class _ShellParser:
    """The structure of a script: lists of `&&`/`||` chains of pipelines of commands, with
    groups, subshells, `if`, loops, `case` and functions. It never fails: what it does not
    know it reads as a plain command."""

    def __init__(self, source: str) -> None:
        self.source = source
        self.tokens = _tokens(source)
        self.at = 0

    def peek(self) -> _Token | None:
        return self.tokens[self.at] if self.at < len(self.tokens) else None

    def is_word(self, *names: str) -> bool:
        """Whether the next token is one of these reserved words, unquoted."""

        token = self.peek()
        return (
            token is not None
            and token.kind == "word"
            and self.source[token.start : token.end] in names
        )

    def is_op(self, *symbols: str) -> bool:
        token = self.peek()
        return token is not None and token.kind == "op" and token.text in symbols

    def take_word(self, name: str) -> None:
        if self.is_word(name):
            self.at += 1

    def skip_newlines(self) -> None:
        while (token := self.peek()) is not None and token.kind == "newline":
            self.at += 1

    def last_end(self, default: int) -> int:
        return self.tokens[self.at - 1].end if self.at else default

    def parse(self) -> list[_AndOr]:
        out: list[_AndOr] = []
        while self.at < len(self.tokens):
            out.extend(self.script())
            if self.at < len(self.tokens):
                self.at += 1  # a closer with nothing to close
        return out

    def script(self, *stops: str) -> list[_AndOr]:
        out: list[_AndOr] = []
        while (token := self.peek()) is not None:
            if token.kind == "newline" or self.is_op(";", "&"):
                if token.text == "&" and out:
                    out[-1].background = True
                self.at += 1
                continue
            if self.is_op(")", ";;", ";&", ";;&") or (stops and self.is_word(*stops)):
                break
            before = self.at
            out.append(self.and_or())
            if self.at == before:
                self.at += 1  # never stand still
        return out

    def and_or(self) -> _AndOr:
        node = _AndOr([self.pipeline()])
        while self.is_op("&&", "||"):
            token = self.tokens[self.at]
            self.at += 1
            self.skip_newlines()
            node.operators.append(token.text)
            node.pipelines.append(self.pipeline())
        return node

    def pipeline(self) -> _Pipeline:
        negated = False
        while self.is_word("!"):
            negated = not negated
            self.at += 1
        node = _Pipeline([self.command()], negated)
        while self.is_op("|", "|&"):
            self.at += 1
            self.skip_newlines()
            node.commands.append(self.command())
        return node

    def command(self) -> _Simple | _Compound:
        token = self.peek()
        if token is None:
            end = len(self.source)
            return _Simple([], end, end)
        start = token.start
        node: _Compound
        if self.is_op("("):
            self.at += 1
            body = self.script()
            if self.is_op(")"):
                self.at += 1
            node = _Compound("subshell", [], [body], start, start)
        elif self.is_word("{"):
            self.at += 1
            body = self.script("}")
            self.take_word("}")
            node = _Compound("group", [], [body], start, start)
        elif self.is_word("if"):
            node = self.branch(start)
        elif self.is_word("while", "until"):
            self.at += 1
            test = self.script("do")
            self.take_word("do")
            body = self.script("done")
            self.take_word("done")
            node = _Compound("loop", [test], [body], start, start)
        elif self.is_word("for", "select"):
            self.at += 1
            previous = "word"
            while (token := self.peek()) is not None:
                if previous != "word" and self.is_word("do"):
                    break
                previous = token.kind
                self.at += 1
            self.take_word("do")
            body = self.script("done")
            self.take_word("done")
            node = _Compound("loop", [], [body], start, start)
        elif self.is_word("case"):
            node = self.case(start)
        elif self.is_word("function") or self.is_function():
            if self.is_word("function"):
                self.at += 1
            self.at += 1  # its name
            if self.is_op("("):
                self.at += 1
            if self.is_op(")"):
                self.at += 1
            self.skip_newlines()
            inner = self.command()
            node = _Compound("function", [], [[_AndOr([_Pipeline([inner])])]], start, start)
        else:
            return self.simple()
        while (token := self.peek()) is not None and token.kind == "redirect":
            self.at += 1
            if (target := self.peek()) is not None and target.kind == "word":
                self.at += 1
        node.end = self.last_end(start)
        return node

    def is_function(self) -> bool:
        tokens = self.tokens[self.at : self.at + 3]
        return (
            len(tokens) == 3
            and tokens[0].kind == "word"
            and (tokens[1].kind, tokens[1].text) == ("op", "(")
            and (tokens[2].kind, tokens[2].text) == ("op", ")")
        )

    def branch(self, start: int) -> _Compound:
        self.at += 1
        tests = [self.script("then")]
        self.take_word("then")
        bodies = [self.script("elif", "else", "fi")]
        while self.is_word("elif"):
            self.at += 1
            tests.append(self.script("then"))
            self.take_word("then")
            bodies.append(self.script("elif", "else", "fi"))
        if self.is_word("else"):
            self.at += 1
            bodies.append(self.script("fi"))
        self.take_word("fi")
        return _Compound("branch", tests, bodies, start, start)

    def case(self, start: int) -> _Compound:
        self.at += 2  # `case` and its word
        self.skip_newlines()
        self.take_word("in")
        bodies: list[list[_AndOr]] = []
        while self.peek() is not None:
            self.skip_newlines()
            if self.is_word("esac") or self.peek() is None:
                break
            before = self.at
            # The pattern, up to its closing parenthesis.
            while (token := self.peek()) is not None and not (
                token.kind == "op" and token.text == ")"
            ):
                self.at += 1
            if self.is_op(")"):
                self.at += 1
            bodies.append(self.script("esac"))
            if self.is_op(";;", ";&", ";;&"):
                self.at += 1
            if self.at == before:
                self.at += 1
        self.take_word("esac")
        return _Compound("case", [], bodies, start, start)

    def simple(self) -> _Simple:
        words: list[_Token] = []
        first = self.peek()
        start = first.start if first is not None else len(self.source)
        closer = ""
        while (token := self.peek()) is not None:
            if closer:
                # Inside `[[ ... ]]` an operator is part of the test, not of the script.
                self.at += 1
                if token.kind == "word":
                    words.append(token)
                    if self.source[token.start : token.end] == closer:
                        closer = ""
                continue
            if token.kind == "redirect":
                self.at += 1
                if (target := self.peek()) is not None and target.kind == "word":
                    self.at += 1
                continue
            if token.kind != "word":
                break
            if not words and self.source[token.start : token.end] == "[[":
                closer = "]]"
            words.append(token)
            self.at += 1
        return _Simple(words, start, self.last_end(start))


def _one_line(text: str) -> str:
    return " ".join(text.replace("\\\n", " ").split())


def _short(text: str, limit: int = 48) -> str:
    return text if len(text) <= limit else text[: limit - 3].rstrip() + "..."


_NO_OPS = frozenset({"true", ":", "/bin/true", "/usr/bin/true", "echo", "printf"})


def _always_succeeds(pipeline: _Pipeline) -> bool:
    """Whether a handler after `||` succeeds whatever happened: `true`, `:`, `exit 0`, an
    `echo`, or a group of those."""

    if pipeline.negated or len(pipeline.commands) != 1:
        return False
    command = pipeline.commands[0]
    if isinstance(command, _Compound):
        statements = [statement for body in command.bodies for statement in body]
        return (
            command.kind in ("group", "subshell")
            and bool(statements)
            and all(
                len(statement.pipelines) == 1 and _always_succeeds(statement.pipelines[0])
                for statement in statements
            )
        )
    words = [token.text for token in command.words]
    if not words:
        return False
    return words[0] in _NO_OPS or (words[0] in ("exit", "return") and words[1:] == ["0"])


_Causes = tuple[tuple[int, str], ...]


class _Hit(NamedTuple):
    """A check a script runs: the command, the statement it is in, its line, and why its
    failure does not fail the script (empty when it does)."""

    command: _Command
    text: str
    line: int
    causes: _Causes


class _Shell:
    """One script: the checks it runs and, for each, whether its failure still fails the
    script. `errexit` and `pipefail` are the options the script starts with; `operators` is
    False for a shell whose operators are not the POSIX ones, where only the commands are read."""

    def __init__(
        self,
        rows: Sequence[tuple[str, int]],
        *,
        errexit: bool,
        pipefail: bool,
        operators: bool = True,
    ) -> None:
        self.source = "\n".join(text for text, _number in rows)
        self.numbers = [number for _text, number in rows] or [0]
        self.starts = [0]
        for text, _number in rows[:-1]:
            self.starts.append(self.starts[-1] + len(text) + 1)
        self.errexit = errexit
        self.pipefail = pipefail
        self.operators = operators
        self.unset_line = 0  # where `set +e` switched errexit off
        self.guarded = 0  # inside the test of an `if` or a loop
        self.tail: _AndOr | None = None
        self.hits: list[_Hit] = []
        self.opaque: list[str] = []
        tree = _ShellParser(self.source).parse()
        if tree:
            self.tail = tree[-1]
            self.walk(tree, True, ())

    def line(self, offset: int) -> int:
        return self.numbers[max(bisect.bisect_right(self.starts, offset) - 1, 0)]

    def walk(self, script: list[_AndOr], last: bool, outer: _Causes) -> None:
        for position, statement in enumerate(script):
            self.statement(statement, last and position == len(script) - 1, outer)

    def statement(self, statement: _AndOr, final: bool, outer: _Causes) -> None:
        text = _short(_one_line(self.source[statement.start : statement.end]), 160)
        claims = self.operators and not self.guarded and not statement.background
        for index, pipeline in enumerate(statement.pipelines):
            causes = outer
            if not causes and claims and not pipeline.negated:
                causes = self.list_cause(statement, index, final)
            width = len(pipeline.commands)
            for place, command in enumerate(pipeline.commands):
                mine = causes
                if (
                    not mine
                    and claims
                    and place < width - 1
                    and not self.pipefail
                    and "PIPESTATUS" not in self.source[statement.end :]
                    and "pipestatus" not in self.source[statement.end :]
                ):
                    reader = pipeline.commands[-1]
                    name = reader.words[0].text if isinstance(reader, _Simple) and reader.words else "a command"
                    mine = ((self.line(reader.start), f"| {name} without pipefail"),)
                self.command(command, text, mine)

    def list_cause(self, statement: _AndOr, index: int, final: bool) -> _Causes:
        """Why a failure of pipeline `index` of `statement` does not fail the script."""

        for later in range(index, len(statement.operators)):
            if statement.operators[later] == "||":
                handler = statement.pipelines[later + 1]
                if not _always_succeeds(handler):
                    return ()  # a handler decides: not known
                shown = _short(_one_line(self.source[handler.start : handler.end]))
                return ((self.line(handler.start), f"|| {shown}"),)
        rest = self.source[statement.end :]
        if final or "$?" in rest or "${?}" in rest:
            return ()
        if index < len(statement.pipelines) - 1:
            following = statement.pipelines[index + 1]
            return (
                (
                    self.line(following.start),
                    "&& after it: a failure there does not stop the script",
                ),
            )
        if self.errexit:
            return ()
        if self.unset_line:
            return ((self.unset_line, "set +e before it"),)
        tail = self.tail
        if tail is None:
            return ()
        if len(tail.pipelines) == 1 and _always_succeeds(tail.pipelines[0]):
            shown = _short(_one_line(self.source[tail.start : tail.end]))
            return ((self.line(tail.start), f"; {shown}"),)
        return ((self.line(tail.start), "no set -e: a later command decides the result"),)

    def command(self, command: _Simple | _Compound, text: str, causes: _Causes) -> None:
        if isinstance(command, _Simple):
            words = [token.text for token in command.words]
            if words:
                line = self.line(command.start)
                if self.operators:
                    self.track(words, line)
                self.simple(words, text, line, causes)
            return
        self.guarded += 1
        for test in command.tests:
            self.walk(test, False, ())
        self.guarded -= 1
        saved = (self.errexit, self.pipefail, self.unset_line)
        for body in command.bodies:
            # The body's last command gives the compound its status, which the script reads
            # the way it reads a plain command there.
            self.walk(body, True, causes)
        if command.kind == "subshell":
            self.errexit, self.pipefail, self.unset_line = saved

    def simple(self, words: Sequence[str], text: str, line: int, causes: _Causes) -> None:
        """Record what the command `words` is: a check, a script of its own, or neither."""

        for found in _classify(words):
            if found.script:
                inner = _Shell(
                    [(part, line) for part in found.script.split("\n")],
                    errexit=found.errexit,
                    pipefail=found.pipefail,
                    operators=self.operators,
                )
                self.opaque.extend(inner.opaque)
                for hit in inner.hits:
                    self.hits.append(hit._replace(text=text, line=line, causes=causes or hit.causes))
            elif found.opaque:
                self.opaque.append(found.tool)
            elif found.kind:
                mine = causes
                if not mine and found.ignore:
                    mine = ((line, found.ignore),)
                self.hits.append(_Hit(found, text, line, mine))

    def track(self, words: Sequence[str], line: int) -> None:
        """Follow `set -e`, `set +e` and `set -o pipefail`."""

        if words[0] != "set":
            return
        index = 1
        while index < len(words):
            flag = words[index]
            index += 1
            if not re.fullmatch(r"[-+][A-Za-z]+", flag):
                continue
            on = flag[0] == "-"
            if "e" in flag[1:]:
                self.errexit = on
                self.unset_line = 0 if on else line
            if "o" in flag[1:] and index < len(words):
                if words[index] == "pipefail":
                    self.pipefail = on
                elif words[index] == "errexit":
                    self.errexit = on
                    self.unset_line = 0 if on else line
                index += 1


# --- which commands are checks ----------------------------------------------------------


class _Command(NamedTuple):
    """What a command is. `kind` is "" for one that checks nothing."""

    kind: str = ""
    tool: str = ""
    key: tuple[str, ...] = ()  # the words that tell it from another command; () for all
    runner: str = ""  # whose options select tests: "pytest", "js", "go", ...
    args: tuple[str, ...] = ()
    ignore: str = ""  # an option of the tool that makes it pass whatever it finds
    opaque: bool = False  # may run anything: a script or a task of unknown content
    script: str = ""  # a shell script handed to `sh -c`
    errexit: bool = False
    pipefail: bool = False


_Handler = Callable[[str, list[str], int], "list[_Command] | None"]

_TOOLS: dict[str, str] = {
    **dict.fromkeys(
        (
            "pytest",
            "nose2",
            "nosetests",
            "behave",
            "robot",
            "ward",
            "jest",
            "vitest",
            "mocha",
            "ava",
            "jasmine",
            "tap",
            "qunit",
            "wdio",
            "nightwatch",
            "testcafe",
            "phpunit",
            "pest",
            "rspec",
            "bats",
            "ctest",
            "gotestsum",
            "ginkgo",
            "busted",
            "prove",
        ),
        TESTS,
    ),
    **dict.fromkeys(
        (
            "flake8",
            "pylint",
            "pycodestyle",
            "pydocstyle",
            "pyflakes",
            "bandit",
            "vulture",
            "eslint",
            "stylelint",
            "tslint",
            "oxlint",
            "xo",
            "rubocop",
            "standardrb",
            "golangci-lint",
            "staticcheck",
            "revive",
            "shellcheck",
            "hadolint",
            "yamllint",
            "actionlint",
            "markdownlint",
            "markdownlint-cli2",
            "codespell",
            "typos",
            "ansible-lint",
            "tflint",
            "cfn-lint",
            "phpcs",
            "phpstan",
            "psalm",
            "ktlint",
            "detekt",
            "swiftlint",
            "clang-tidy",
            "cppcheck",
            "cpplint",
            "luacheck",
            "editorconfig-checker",
        ),
        LINTER,
    ),
    **dict.fromkeys(
        ("mypy", "pyright", "basedpyright", "pytype", "tsc", "vue-tsc", "svelte-check"), TYPES
    ),
    **dict.fromkeys(
        ("webpack", "rollup", "esbuild", "tsup", "sphinx-build", "msbuild", "cmake"), BUILD
    ),
}
# The tools whose options this module knows well enough to see a deselection.
_RUNNERS = {
    "pytest": "pytest",
    "jest": "js",
    "vitest": "js",
    "mocha": "js",
    "ava": "js",
    "jasmine": "js",
    "tap": "js",
    "qunit": "js",
    "wdio": "js",
    "phpunit": "phpunit",
    "pest": "phpunit",
    "rspec": "rspec",
    "gotestsum": "go",
}
# Formatters that check only with one of these options, and rewrite files without.
_FLAG_TOOLS = {
    "black": ("--check",),
    "isort": ("--check", "--check-only", "-c"),
    "prettier": ("--check", "-c", "--list-different", "-l"),
    "rustfmt": ("--check",),
    "shfmt": ("-d", "--diff"),
    "autoflake": ("--check",),
}
# `tool subcommand`: the kind of check, and whose options select tests.
_SUBCOMMANDS: dict[str, dict[str, tuple[str, str]]] = {
    "go": {
        "test": (TESTS, "go"),
        "vet": (LINTER, ""),
        "build": (BUILD, ""),
        "install": (BUILD, ""),
    },
    "dotnet": {
        "test": (TESTS, "dotnet"),
        "vstest": (TESTS, "dotnet"),
        "build": (BUILD, ""),
        "publish": (BUILD, ""),
        "pack": (BUILD, ""),
        "format": (LINTER, ""),
    },
    "mix": {
        "test": (TESTS, ""),
        "credo": (LINTER, ""),
        "dialyzer": (TYPES, ""),
        "compile": (BUILD, ""),
        "format": (LINTER, ""),
    },
    "swift": {"test": (TESTS, ""), "build": (BUILD, "")},
    "flutter": {"test": (TESTS, ""), "analyze": (LINTER, ""), "build": (BUILD, "")},
    "dart": {
        "test": (TESTS, ""),
        "analyze": (LINTER, ""),
        "compile": (BUILD, ""),
        "format": (LINTER, ""),
    },
    "sbt": {
        "test": (TESTS, ""),
        "compile": (BUILD, ""),
        "package": (BUILD, ""),
        "scalafmtCheck": (LINTER, ""),
        "scalafmtCheckAll": (LINTER, ""),
    },
    "lein": {"test": (TESTS, ""), "uberjar": (BUILD, "")},
    "stack": {"test": (TESTS, ""), "build": (BUILD, "")},
    "cabal": {"test": (TESTS, ""), "build": (BUILD, "")},
    "zig": {"test": (TESTS, ""), "build": (BUILD, ""), "fmt": (LINTER, "")},
    "meson": {"test": (TESTS, ""), "compile": (BUILD, "")},
    "ng": {"test": (TESTS, "js"), "e2e": (TESTS, "js"), "lint": (LINTER, ""), "build": (BUILD, "")},
    "deno": {
        "test": (TESTS, "js"),
        "lint": (LINTER, ""),
        "check": (TYPES, ""),
        "fmt": (LINTER, ""),
    },
    "terraform": {"validate": (LINTER, ""), "fmt": (LINTER, "")},
    "helm": {"lint": (LINTER, ""), "unittest": (TESTS, "")},
    "bazel": {"test": (TESTS, ""), "build": (BUILD, "")},
    "xcodebuild": {"test": (TESTS, ""), "build": (BUILD, "")},
    "playwright": {"test": (TESTS, "js")},
    "cypress": {"run": (TESTS, "js")},
    "karma": {"start": (TESTS, "js"), "run": (TESTS, "js")},
    "next": {"lint": (LINTER, ""), "build": (BUILD, "")},
    "vite": {"build": (BUILD, "")},
    "parcel": {"build": (BUILD, "")},
    "biome": {"check": (LINTER, ""), "lint": (LINTER, ""), "ci": (LINTER, "")},
    "sqlfluff": {"lint": (LINTER, "")},
    "buf": {"lint": (LINTER, ""), "build": (BUILD, "")},
    "flow": {"check": (TYPES, "")},
    "pyre": {"check": (TYPES, "")},
    "ty": {"check": (TYPES, "")},
    "mkdocs": {"build": (BUILD, "")},
    "pre-commit": {"run": (LINTER, "")},
    "sdetkit": {
        "gate": (CHECKS, ""),
        "attack": (CHECKS, ""),
        "verify": (CHECKS, ""),
        "doctor": (CHECKS, ""),
    },
    "hatch": {"test": (TESTS, "pytest"), "build": (BUILD, ""), "fmt": (LINTER, "")},
    "uv": {"build": (BUILD, "")},
    "poetry": {"build": (BUILD, "")},
    "pdm": {"build": (BUILD, "")},
    "flit": {"build": (BUILD, "")},
    "maturin": {"build": (BUILD, "")},
}
# A subcommand that checks only with one of these options, and rewrites files without.
_NEEDS_FLAG = {
    ("hatch", "fmt"): ("--check",),
    ("terraform", "fmt"): ("-check", "-check=true"),
    ("deno", "fmt"): ("--check",),
    ("dotnet", "format"): ("--verify-no-changes",),
    ("mix", "format"): ("--check-formatted",),
    ("dart", "format"): ("--set-exit-if-changed",),
    ("zig", "fmt"): ("--check",),
}
# Commands that are known and check nothing.
_PLAIN = frozenset(
    """
    . [ [[ : apk apt apt-get awk aws az brew cat cd chmod choco chown cp curl cut date dnf echo
    eval exit export false find gcloud gh git grep head jq kill kubectl ln ls mkdir mv openssl
    pip pipx pkill printf pushd popd read return rm rmdir rsync scp sed set sleep sort source
    ssh tail tar tee test touch tr true type uniq unset unzip wait wc wget which xargs yq yum
    zip rimraf shx cross-var rustup nvm corepack
    """.split()
)
_ALIASES = {
    "py.test": "pytest",
    "pip3": "pip",
    "gradlew": "gradle",
    "mvnw": "mvn",
    "mvnd": "mvn",
    "gmake": "make",
    "mingw32-make": "make",
    "nodejs": "node",
    "bazelisk": "bazel",
    "podman": "docker",
    "nerdctl": "docker",
    "inv": "invoke",
    "tofu": "terraform",
    "pnpx": "npx",
    "bunx": "npx",
    "prek": "pre-commit",
    "zsh": "sh",
    "bash": "sh",
    "dash": "sh",
    "ksh": "sh",
    "mamba": "conda",
    "micromamba": "conda",
}
_VARIABLE_TOOLS = {
    "PYTHON": "python",
    "PYTHON3": "python",
    "PY": "python",
    "PYTHON_BIN": "python",
    "PYTHON_EXE": "python",
    "VENV_PYTHON": "python",
    "ENVPYTHON": "python",
    "PYTEST": "pytest",
    "NPM": "npm",
    "YARN": "yarn",
    "PNPM": "pnpm",
    "NODE": "node",
    "GO": "go",
    "CARGO": "cargo",
    "MAKE": "make",
    "TOX": "tox",
    "NOX": "nox",
    "RUFF": "ruff",
    "MYPY": "mypy",
    "UV": "uv",
    "POETRY": "poetry",
    "DOCKER": "docker",
    "MVN": "mvn",
    "GRADLE": "gradle",
}
_ASSIGNMENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=")
_INTERPRETER = re.compile(r"(?:python|pypy)[\d.]*|py")
_VARIABLE = re.compile(r"\$[({]?([A-Za-z_][A-Za-z0-9_]*)[)}]?|\{([a-z]+)\}")
_SCRIPT_SUFFIXES = (
    ".sh",
    ".bash",
    ".py",
    ".js",
    ".mjs",
    ".cjs",
    ".ts",
    ".rb",
    ".pl",
    ".php",
    ".ps1",
    ".bat",
    ".cmd",
)

_TEST_WORDS = frozenset(
    "test tests testing spec specs e2e pytest jest vitest mocha itest itests cov coverage "
    "tox nox rspec phpunit karma cypress playwright".split()
)
_LINT_WORDS = frozenset(
    "lint lints linter linters linting eslint flake8 pylint ruff rubocop clippy stylelint "
    "shellcheck checkstyle ktlint golangci tslint hadolint yamllint markdownlint codespell "
    "pycodestyle bandit".split()
)
_TYPE_WORDS = frozenset("mypy pyright tsc typing".split())
_FORMAT_WORDS = frozenset("fmt format formatting prettier black style isort".split())
_CHECK_WORDS = frozenset("check checks verify validate".split())
_GATE_WORDS = frozenset("ci qa quality precommit gate".split())
_BUILD_WORDS = frozenset("build compile".split())
_QUALIFIERS = frozenset(
    "unit units integration int all run fast slow full quick smoke functional acceptance py "
    "python python3 js ts node go rust java backend frontend server client api web ui core "
    "lib app src local parallel suite and with code project repo workspace workspaces "
    "packages pkg strict main default base prod production type types".split()
)
_NAME_WORDS = (
    _TEST_WORDS
    | _LINT_WORDS
    | _TYPE_WORDS
    | _FORMAT_WORDS
    | _CHECK_WORDS
    | _GATE_WORDS
    | _BUILD_WORDS
    | _QUALIFIERS
)
# Words of a task name that say it checks nothing.
_PLAIN_TASK_WORDS = frozenset(
    "install deps dependencies setup bootstrap init clean distclean docs doc serve start dev "
    "deploy release publish dist help version migrate seed up down stop logs shell update "
    "upgrade lock sync venv env requirements docker image push pull generate gen proto "
    "codegen fix format fmt watch notify upload download login logout tag bump changelog "
    "prepare postinstall preinstall db cache clear reset open site pages package bundle sign "
    "sbom audit run all".split()
)
_COMPOUNDS = {
    "runtests": ("run", "tests"),
    "runtest": ("run", "test"),
    "unittest": ("unit", "test"),
    "unittests": ("unit", "tests"),
    "typecheck": ("type", "check"),
    "typechecks": ("type", "check"),
    "typechecking": ("type", "check"),
    "stylecheck": ("style", "check"),
    "fmtcheck": ("fmt", "check"),
    "formatcheck": ("format", "check"),
    "lintcheck": ("lint", "check"),
    "testall": ("test", "all"),
    "alltests": ("all", "tests"),
    "citest": ("ci", "test"),
    "testci": ("test", "ci"),
    "e2etest": ("e2e", "test"),
    "e2etests": ("e2e", "tests"),
}
_VERSIONED = re.compile(r"(?:py|pypy|python|node|go|jdk|java)?\d+")
_INTERPRETER_ENV = re.compile(r"(?:py|pypy|python)[\d.]*t?")


def _name_words(name: str) -> list[str]:
    low = name.lower()
    for suffix in _SCRIPT_SUFFIXES:
        if low.endswith(suffix):
            low = low[: -len(suffix)]
            break
    words: list[str] = []
    for part in re.split(r"[^a-z0-9]+", low):
        if part:
            words.extend(_COMPOUNDS.get(part, (part,)))
    return words


def _name_kind(name: str) -> str:
    """The kind of check a task, script or target is by its name, or "" when the name does
    not say: `test`, `run_tests.sh`, `lint`, `format:check`, `typecheck`, `ci`, `build`. One
    word outside this small vocabulary (`test-db`, `lint:fix`) and nothing is claimed."""

    words = _name_words(name)
    if not words or any(
        word not in _NAME_WORDS and not _VERSIONED.fullmatch(word) for word in words
    ):
        return ""
    have = set(words)
    checking = bool(have & _CHECK_WORDS)
    tests = bool(have & _TEST_WORDS)
    lint = bool(have & _LINT_WORDS) or (bool(have & _FORMAT_WORDS) and checking)
    types = bool(have & _TYPE_WORDS) or (bool(have & {"type", "types"}) and checking)
    if tests + lint + types > 1:
        return CHECKS
    if tests:
        return TESTS
    if lint:
        return LINTER
    if types:
        return TYPES
    if have & _FORMAT_WORDS:
        return ""  # a formatter that rewrites files is no check
    if checking or have & _GATE_WORDS:
        return CHECKS
    return BUILD if have & _BUILD_WORDS else ""


def _is_plain_task(name: str) -> bool:
    words = _name_words(name)
    return bool(words) and all(
        word in _PLAIN_TASK_WORDS or word in _QUALIFIERS or _VERSIONED.fullmatch(word)
        for word in words
    )


def _named(prefix: str, name: str, args: Sequence[str], runner: str = "") -> list[_Command]:
    """A task, script or target known only by its name: a check when the name says so,
    nothing when it says it is none, and otherwise something that may run anything."""

    kind = _name_kind(name)
    if kind:
        return [_Command(kind, f"{prefix} {name}", (), runner if kind == TESTS else "", tuple(args))]
    if _is_plain_task(name):
        return []
    return [_Command(tool=f"{prefix} {name}", opaque=True)]


def _base(word: str) -> str:
    return word.replace("\\", "/").rsplit("/", 1)[-1]


def _is_script(word: str) -> bool:
    base = _base(word)
    return bool(base) and "$" not in base and ("/" in word or base.lower().endswith(_SCRIPT_SUFFIXES))


def _canonical(name: str) -> str:
    low = name.lower()
    for suffix in (".exe", ".cmd", ".bat"):
        if low.endswith(suffix):
            name = name[: -len(suffix)]
            break
    if _INTERPRETER.fullmatch(name):
        return "python"
    return _ALIASES.get(name, name)


def _head(word: str) -> str:
    """The tool a command word names: `.venv/bin/pytest` is pytest, `$(PYTHON)` is python."""

    variable = _VARIABLE.fullmatch(word)
    if variable:
        return _VARIABLE_TOOLS.get((variable.group(1) or variable.group(2)).upper(), word)
    if "/" in word or "\\" in word:
        name = _canonical(_base(word))
        return name if _is_known(name) else word
    return _canonical(word)


def _is_known(head: str) -> bool:
    return (
        head in _HANDLERS
        or head in _TOOLS
        or head in _FLAG_TOOLS
        or head in _SUBCOMMANDS
        or head in _PLAIN
    )


def _strip_options(args: Sequence[str], valued: Collection[str] = ()) -> list[str]:
    """`args` after the options in front; an option in `valued` takes the next word too."""

    index = 0
    while index < len(args) and args[index].startswith("-") and args[index] != "--":
        index += 2 if args[index] in valued else 1
    if index < len(args) and args[index] == "--":
        index += 1
    return list(args[index:])


def _split_dashes(args: Sequence[str]) -> tuple[list[str], list[str]]:
    """`args` before and after the first `--`."""

    if "--" in args:
        at = list(args).index("--")
        return list(args[:at]), list(args[at + 1 :])
    return list(args), []


def _ignore_option(tool: str, args: Sequence[str]) -> str:
    """The option in `args` that makes `tool` succeed whatever it finds, or ""."""

    head = tool.split()[0]
    if head in ("ruff", "flake8", "pylint", "bandit") and "--exit-zero" in args:
        return "--exit-zero"
    if head == "golangci-lint":
        for index, arg in enumerate(args):
            if arg == "--issues-exit-code=0" or (
                arg == "--issues-exit-code" and args[index + 1 : index + 2] == ["0"]
            ):
                return "--issues-exit-code 0"
    if head == "mvn":
        for arg in args:
            name = arg.partition("=")[0]
            if arg in ("-fn", "--fail-never") or (
                name in ("-Dmaven.test.failure.ignore", "-Dmaven.test.error.ignore")
                and not arg.endswith("=false")
            ):
                return arg
    return ""


def _tool(kind: str, tool: str, args: Sequence[str], runner: str = "") -> _Command:
    return _Command(
        kind,
        tool,
        (),
        runner or _RUNNERS.get(tool, ""),
        tuple(args),
        _ignore_option(tool, args),
    )


def _subcommand(head: str, args: Sequence[str]) -> list[_Command]:
    rest = _strip_options(args)
    entry = _SUBCOMMANDS[head].get(rest[0]) if rest else None
    if entry is None:
        return []
    needs = _NEEDS_FLAG.get((head, rest[0]))
    if needs is not None and not any(arg in needs for arg in rest[1:]):
        return []
    return [_tool(entry[0], f"{head} {rest[0]}", rest[1:], entry[1])]


def _script(word: str, args: Sequence[str]) -> list[_Command]:
    """A script of the project that a command runs."""

    base = _base(word)
    if base == "manage.py":
        return [_tool(TESTS, "manage.py test", args[1:])] if args[:1] == ["test"] else []
    if base == "setup.py":
        if args[:1] == ["test"]:
            return [_tool(TESTS, "setup.py test", args[1:])]
        built = args[:1] and args[0] in ("build", "sdist", "bdist_wheel", "build_ext")
        return [_tool(BUILD, "setup.py build", args[1:])] if built else []
    return _named("script", base, args)


def _wrapper(valued: Collection[str] = (), drop: int = 0) -> _Handler:
    """A command that runs another one, after its own options and `drop` more words."""

    def handler(head: str, args: list[str], depth: int) -> list[_Command] | None:
        return _resolve(_strip_options(args, valued)[drop:], depth + 1) or []

    return handler


def _module(module: str, args: list[str], depth: int) -> list[_Command]:
    """`python -m module ...`."""

    if module == "build":
        return [_tool(BUILD, "python -m build", args)]
    if module == "compileall":
        return [_tool(BUILD, "python -m compileall", args)]
    if module in ("unittest", "doctest"):
        return [_tool(TESTS, f"python -m {module}", args, "unittest")]
    if module == "sphinx":
        return [_tool(BUILD, "sphinx-build", args)]
    found = _resolve([{"pre_commit": "pre-commit"}.get(module, module), *args], depth + 1)
    if found is not None:
        return found
    # The project's own module: a check only when its name says so.
    kind = _name_kind(module.rsplit(".", 1)[-1])
    return [_tool(kind, f"python -m {module}", args)] if kind in (TESTS, CHECKS) else []


def _python(head: str, args: list[str], depth: int) -> list[_Command] | None:
    index = 0
    while index < len(args):
        arg = args[index]
        if arg == "-m":
            return _module(args[index + 1], args[index + 2 :], depth) if index + 1 < len(args) else []
        if arg == "-c":
            return []
        if arg in ("-W", "-X"):
            index += 2
        elif arg.startswith("-"):
            index += 1
        else:
            return _script(arg, args[index + 1 :])
    return []


_COVERAGE_VALUED = frozenset(
    {"--source", "--omit", "--include", "--rcfile", "--data-file", "--context", "--concurrency"}
)


def _coverage(head: str, args: list[str], depth: int) -> list[_Command] | None:
    if args[:1] != ["run"]:
        return []
    rest = args[1:]
    index = 0
    while index < len(rest):
        arg = rest[index]
        if arg == "-m":
            return _module(rest[index + 1], rest[index + 2 :], depth) if index + 1 < len(rest) else []
        if arg in _COVERAGE_VALUED:
            index += 2
        elif arg.startswith("-"):
            index += 1
        else:
            return _script(arg, rest[index + 1 :])
    return []


# The options of `uv run`, `conda run` and the like that take a value.
_RUN_VALUED = frozenset(
    {
        "--with",
        "--with-editable",
        "--with-requirements",
        "--extra",
        "--group",
        "--only-group",
        "--no-group",
        "--python",
        "-p",
        "--project",
        "--directory",
        "--env-file",
        "--package",
        "--index",
        "--default-index",
        "--index-url",
        "--extra-index-url",
        "--find-links",
        "--config-file",
        "--cache-dir",
        "--color",
        "--resolution",
        "--prerelease",
        "--exclude-newer",
        "-e",
        "--environment",
        "--manifest-path",
        "-n",
        "--name",
        "--prefix",
        "--from",
    }
)


def _project(head: str, args: list[str], depth: int) -> list[_Command] | None:
    """`uv`, `poetry`, `pdm`, `hatch`, `pipenv`, `rye`, `pixi`, `conda`: `run` starts a tool
    or a script the project names; a few subcommands are checks themselves."""

    rest = _strip_options(args, _RUN_VALUED)
    if rest[:2] == ["tool", "run"]:
        return _resolve(_strip_options(rest[2:], _RUN_VALUED), depth + 1) or []
    if rest[:1] != ["run"]:
        return _subcommand(head, rest) if head in _SUBCOMMANDS else []
    inner = _strip_options(rest[1:], _RUN_VALUED)
    if not inner:
        return []
    if head == "hatch" and re.fullmatch(r"[\w.-]+:[\w.-]+", inner[0]):
        inner = [inner[0].split(":", 1)[1], *inner[1:]]  # `hatch run env:script`
    return _run_named(f"{head} run", inner, depth)


def _run_named(prefix: str, words: Sequence[str], depth: int, runner: str = "") -> list[_Command]:
    """`<prefix> NAME ...`: a tool on the path, or a task or script the project names."""

    if not words:
        return []
    head = _head(words[0])
    if _is_known(head) and head not in _PLAIN:
        return _resolve(words, depth + 1) or []
    if _name_kind(words[0]):
        return _named(prefix, words[0], words[1:], runner)
    if head in _PLAIN:
        return []
    if _is_script(words[0]):
        return _script(words[0], words[1:])
    return _named(prefix, words[0], words[1:], runner)


def _package_script(prefix: str, words: Sequence[str], depth: int) -> list[_Command]:
    """`yarn NAME`, `pnpm run NAME`, `bun run NAME`: a script of package.json, or a tool."""

    return _run_named(prefix, words, depth, "js")


_NPM_VALUED = frozenset({"--prefix", "-w", "--workspace", "--loglevel", "-C", "--filter", "-F", "--dir", "--cwd"})
_NPM_PLAIN = frozenset(
    """
    install i ci add remove rm uninstall update up upgrade audit publish pack version config
    cache link unlink prune dedupe ls list outdated rebuild start stop restart init create
    store fetch import setup env why licenses patch deploy self-update login logout owner
    info view set get bin global policies plugin pm approve-builds
    """.split()
)


def _npm(head: str, args: list[str], depth: int) -> list[_Command] | None:
    rest = _strip_options(args, _NPM_VALUED)
    if not rest:
        return []
    sub, more = rest[0], rest[1:]
    if sub in ("test", "t", "tst"):
        return [_tool(TESTS, f"{head} test", more, "js")]
    if sub in ("run", "run-script", "rum", "urn"):
        more = _strip_options(more, _NPM_VALUED)
        if head == "npm":
            return _named("npm run", more[0], more[1:], "js") if more else []
        return _package_script(f"{head} run", more, depth)
    if sub in ("exec", "x", "dlx"):
        return _resolve(_strip_options(more, {"-p", "--package"}), depth + 1) or []
    if sub == "workspace" and len(more) >= 2:
        return _npm(head, more[1:], depth + 1)
    if sub == "workspaces":
        if "run" in more:
            return _package_script(f"{head} run", more[more.index("run") + 1 :], depth)
        return []
    if sub in _NPM_PLAIN or head == "npm":
        return []
    return _package_script(head, rest, depth)


def _npx(head: str, args: list[str], depth: int) -> list[_Command] | None:
    for flag in ("-c", "--call"):
        if flag in args and args.index(flag) + 1 < len(args):
            return [_Command(script=args[args.index(flag) + 1])]
    rest = _strip_options(args, {"-p", "--package"})
    if not rest:
        return []
    name = rest[0].rsplit("/", 1)[-1] if rest[0].startswith("@") else rest[0]
    return _resolve([name.split("@", 1)[0] or name, *rest[1:]], depth + 1) or []


def _node(head: str, args: list[str], depth: int) -> list[_Command] | None:
    index = 0
    while index < len(args):
        arg = args[index]
        if arg == "--test" or arg.startswith("--test="):
            return [_tool(TESTS, "node --test", args, "js")]
        if arg in ("-e", "--eval", "-p", "--print"):
            return []
        if arg in ("-r", "--require", "--import", "--loader", "--experimental-loader", "-C"):
            index += 2
        elif arg.startswith("-"):
            index += 1
        else:
            name = _base(arg).rsplit(".", 1)[0]
            if _is_known(name) and name not in _PLAIN:
                return _resolve([name, *args[index + 1 :]], depth + 1) or []
            return _script(arg, args[index + 1 :])
    return []


def _cargo(head: str, args: list[str], depth: int) -> list[_Command] | None:
    rest = _strip_options(
        [arg for arg in args if not arg.startswith("+")], {"--manifest-path", "--config", "-Z"}
    )
    if rest[:1] == ["hack"]:
        rest = _strip_options(rest[1:])
    if not rest:
        return []
    sub, more = rest[0], rest[1:]
    if sub in ("test", "t"):
        return [_tool(TESTS, "cargo test", more, "cargo")]
    if sub in ("nextest", "llvm-cov", "tarpaulin"):
        return [_tool(TESTS, f"cargo {sub}", more, "cargo")]
    if sub == "clippy":
        return [_tool(LINTER, "cargo clippy", more)]
    if sub == "fmt":
        return [_tool(LINTER, "cargo fmt --check", more)] if "--check" in more else []
    if sub in ("check", "c", "build", "b", "doc"):
        return [_tool(BUILD, "cargo build", more)]
    return []


_MAVEN_VALUED = frozenset(
    {"-pl", "--projects", "-f", "--file", "-s", "--settings", "-gs", "-P", "-T", "--threads", "-l", "-rf"}
)
_MAVEN_TESTS = frozenset(
    {"test", "verify", "package", "install", "deploy", "integration-test", "surefire:test"}
)


def _maven(head: str, args: list[str], depth: int) -> list[_Command] | None:
    goals: list[str] = []
    index = 0
    while index < len(args):
        if args[index] in _MAVEN_VALUED:
            index += 2
            continue
        if not args[index].startswith("-"):
            goals.append(args[index])
        index += 1
    if any(goal in _MAVEN_TESTS for goal in goals):
        return [_tool(TESTS, "mvn", args, "maven")]
    if any(goal.endswith(":check") for goal in goals):
        return [_tool(LINTER, "mvn check", args)]
    if any(goal in ("compile", "test-compile") for goal in goals):
        return [_tool(BUILD, "mvn compile", args)]
    return []


_GRADLE_VALUED = frozenset(
    {"-x", "--exclude-task", "-p", "--project-dir", "-b", "-c", "-I", "-g", "--max-workers", "--console", "--tests"}
)
_GRADLE_TESTS = re.compile(r"test\w*|\w*Test|check|build|connectedCheck")
_GRADLE_LINT = re.compile(r"lint\w*|detekt|spotlessCheck|ktlint\w*Check|\w*[Cc]heckstyle\w*|pmd\w*|spotbugs\w*")
_GRADLE_BUILD = re.compile(r"assemble\w*|compile\w*|jar|bundle\w*|classes")


def _gradle(head: str, args: list[str], depth: int) -> list[_Command] | None:
    tasks: list[str] = []
    index = 0
    while index < len(args):
        if args[index] in _GRADLE_VALUED:
            index += 2
            continue
        if not args[index].startswith("-"):
            tasks.append(args[index].rsplit(":", 1)[-1])
        index += 1
    if any(_GRADLE_TESTS.fullmatch(task) for task in tasks):
        return [_tool(TESTS, "gradle", args, "gradle")]
    if any(_GRADLE_LINT.fullmatch(task) for task in tasks):
        return [_tool(LINTER, "gradle lint", args)]
    if any(_GRADLE_BUILD.fullmatch(task) for task in tasks):
        return [_tool(BUILD, "gradle build", args)]
    return [found for task in tasks for found in _named("gradle", task, ())]


def _targets(head: str, targets: Sequence[str], others: Sequence[str], ignore: str = "") -> list[_Command]:
    """One command for each target of `make lint test`, told apart by the target."""

    out: list[_Command] = []
    for target in targets:
        for found in _named(head, target, others):
            out.append(found._replace(key=(head, target, *others), ignore=ignore))
    return out


def _make(head: str, args: list[str], depth: int) -> list[_Command] | None:
    targets: list[str] = []
    others: list[str] = []
    ignore = ""
    index = 0
    while index < len(args):
        arg = args[index]
        index += 1
        if arg in ("-C", "-f", "-I", "-o", "-W", "--directory", "--file", "--makefile"):
            others += args[index - 1 : index + 1]
            index += 1
        elif arg in ("-i", "--ignore-errors"):
            ignore = arg
        elif arg.startswith("-") or "=" in arg:
            others.append(arg)
        else:
            targets.append(arg)
    if not targets:
        return [_Command(BUILD, "make", ("make", *others), "", tuple(others), ignore)]
    return _targets("make", targets, others, ignore)


def _tasks(head: str, args: list[str], depth: int) -> list[_Command] | None:
    """`just`, `task`, `invoke`, `rake`, `composer`, `poe`: the first word names the task."""

    rest = _strip_options(args, {"-f", "--file", "-d", "--dir", "--justfile", "-t", "--taskfile"})
    if head == "composer":
        if rest[:1] and rest[0] in ("run-script", "run"):
            rest = rest[1:]
        elif rest[:1] and rest[0] in _NPM_PLAIN | {"require", "dump-autoload", "validate", "show"}:
            return []
    if not rest:
        return []
    return _named(head, rest[0], rest[1:])


def _many(head: str, args: list[str], depth: int) -> list[_Command] | None:
    """`nx`, `turbo`, `lerna`: tasks of the packages of a workspace."""

    own, passed = _split_dashes(args)
    if head == "lerna" and own[:1] == ["exec"]:
        return _resolve(passed, depth + 1) or []
    targets: list[str] = []
    index = 0
    listed = False
    while index < len(own):
        arg = own[index]
        index += 1
        name, equals, value = arg.partition("=")
        if name in ("-t", "--target", "--targets"):
            listed = True
            if equals:
                targets += [item for item in value.split(",") if item]
            else:
                while index < len(own) and not own[index].startswith("-"):
                    targets += [item for item in own[index].split(",") if item]
                    index += 1
    words = [arg for arg in own if not arg.startswith("-")]
    if not listed and words:
        if words[0] in ("run", "run-many", "affected", "exec"):
            words = words[1:]
        if head == "nx" and words:
            first = words[0]
            targets = [first.split(":")[1] if first.count(":") else first]
        else:
            targets = words
    others = [arg for arg in args if arg not in targets]
    return _targets(head, targets, others)


def _env_kind(name: str) -> str:
    """The kind of check a tox environment or a nox session is by its name: an interpreter
    (`py312`) runs the tests."""

    low = name.lower()
    if _INTERPRETER_ENV.fullmatch(low) or re.match(r"(?:py|pypy)\d+[-_]", low):
        return _name_kind(re.sub(r"^(?:py|pypy)\d+[-_]", "", low)) or TESTS
    return _name_kind(low)


def _environments(head: str, names: Sequence[str], own: Sequence[str], passed: Sequence[str]) -> list[_Command]:
    out: list[_Command] = []
    for name in names:
        # Every interpreter runs the same tests: `py310` and `py312` are one check twice.
        shown = "py" if _INTERPRETER_ENV.fullmatch(name.lower()) else name
        kind = _env_kind(name)
        key = (head, shown, *[arg for arg in own if arg not in names], "--", *passed)
        if kind:
            runner = "pytest" if kind == TESTS else ""
            out.append(_Command(kind, f"{head} {shown}", key, runner, tuple(passed)))
        elif not _is_plain_task(name):
            out.append(_Command(tool=f"{head} {name}", opaque=True))
    return out


def _tox(head: str, args: list[str], depth: int) -> list[_Command] | None:
    own, passed = _split_dashes(args)
    if own[:1] and own[0] in ("devenv", "d", "list", "l", "config", "c", "quickstart", "depends"):
        return []
    names: list[str] = []
    index = 0
    while index < len(own):
        arg = own[index]
        index += 1
        if arg == "-e" and index < len(own):
            names += [name for name in own[index].split(",") if name]
            index += 1
        elif arg.startswith("-e") and not arg.startswith("--") and len(arg) > 2:
            names += [name for name in arg[2:].lstrip("=").split(",") if name]
    if not names:
        return [_Command(TESTS, "tox", (), "pytest", tuple(passed))]
    return _environments("tox -e", names, [arg for arg in own if "," not in arg], passed)


_NOX_VALUED = frozenset(
    {"-f", "--noxfile", "-k", "--keywords", "-t", "--tags", "-p", "--python", "--pythons", "--envdir", "-db", "-fb"}
)


def _nox(head: str, args: list[str], depth: int) -> list[_Command] | None:
    own, passed = _split_dashes(args)
    names: list[str] = []
    index = 0
    while index < len(own):
        arg = own[index]
        index += 1
        if arg in ("-l", "--list", "--version", "-h", "--help"):
            return []
        if arg in ("-s", "-e", "--session", "--sessions"):
            while index < len(own) and not own[index].startswith("-"):
                names.append(re.sub(r"-\d+(\.\d+)*$|\(.*\)$", "", own[index]))
                index += 1
        elif arg in _NOX_VALUED:
            index += 1
    if not names:
        return [_Command(TESTS, "nox", (), "pytest", tuple(passed))]
    return _environments("nox -s", names, own, passed)


def _ruff(head: str, args: list[str], depth: int) -> list[_Command] | None:
    rest = _strip_options(args, {"--config", "--color"})
    if not rest:
        return []
    if rest[0] == "check":
        return [_tool(LINTER, "ruff check", rest[1:])]
    if rest[0] == "format":
        checks = any(arg in ("--check", "--diff") for arg in rest[1:])
        return [_tool(LINTER, "ruff format --check", rest[1:])] if checks else []
    if rest[0] in ("rule", "config", "linter", "clean", "server", "analyze", "version", "help"):
        return []
    return [_tool(LINTER, "ruff check", rest)]  # `ruff PATH`, as it was once written


_DOCKER_VALUED = frozenset(
    {"-f", "--file", "-p", "--project-name", "--env-file", "--profile", "-H", "--host", "--context", "-c", "--project-directory"}
)
_DOCKER_FLAGS = frozenset(
    {
        "--rm",
        "-i",
        "-t",
        "-it",
        "-ti",
        "-T",
        "--init",
        "--privileged",
        "--no-deps",
        "--build",
        "-q",
        "--quiet",
        "--no-TTY",
        "--interactive",
        "--tty",
        "--read-only",
        "--service-ports",
        "--use-aliases",
        "--remove-orphans",
    }
)


def _docker(head: str, args: list[str], depth: int) -> list[_Command] | None:
    rest = _strip_options(args, _DOCKER_VALUED)
    if rest[:1] == ["compose"]:
        rest = _strip_options(rest[1:], _DOCKER_VALUED)
    if not rest:
        return []
    sub, more = rest[0], rest[1:]
    if sub in ("build", "buildx", "bake"):
        return [_tool(BUILD, "docker build", more)]
    if sub not in ("run", "exec") or "-d" in more or "--detach" in more:
        return []
    if "--" in more:
        return _resolve(more[more.index("--") + 1 :], depth + 1) or []
    for index, word in enumerate(more):
        if word.startswith("-"):
            continue
        before = more[index - 1] if index else ""
        if before.startswith("-") and before not in _DOCKER_FLAGS and "=" not in before:
            continue  # the value of an option
        found = _resolve(more[index:], depth + 1)
        if found:
            return found
    # The image's own command, or one this module does not know: it may run anything.
    return [_Command(tool=f"docker {sub}", opaque=True)]


def _sh(head: str, args: list[str], depth: int) -> list[_Command] | None:
    """`sh -c SCRIPT` is a script of its own; `bash script.sh` runs a script of the project."""

    errexit = pipefail = False
    index = 0
    while index < len(args):
        arg = args[index]
        index += 1
        if arg in ("-o", "+o") and index < len(args):
            errexit = (arg == "-o") if args[index] == "errexit" else errexit
            pipefail = (arg == "-o") if args[index] == "pipefail" else pipefail
            index += 1
        elif re.fullmatch(r"-[A-Za-z]+", arg):
            errexit = errexit or "e" in arg
            if "c" in arg:
                at = index + 1 if "o" in arg else index
                if "o" in arg and args[index : index + 1] == ["pipefail"]:
                    pipefail = True
                script = args[at] if at < len(args) else ""
                return [_Command(script=script, errexit=errexit, pipefail=pipefail)] if script else []
            if "o" in arg and index < len(args):
                pipefail = pipefail or args[index] == "pipefail"
                errexit = errexit or args[index] == "errexit"
                index += 1
        elif not arg.startswith("-"):
            return _script(arg, args[index:])
    return []


_HANDLERS: dict[str, _Handler] = {
    "sudo": _wrapper({"-u", "-g", "-C", "-h", "-p", "-U"}),
    "env": _wrapper({"-u", "-C", "-S"}),
    "nice": _wrapper({"-n"}),
    "timeout": _wrapper({"-k", "--kill-after", "-s", "--signal"}, drop=1),
    "xvfb-run": _wrapper({"-s", "--server-args", "-e", "--error-file", "-f", "-n", "-w", "-p"}),
    **dict.fromkeys(
        (
            "time",
            "nohup",
            "exec",
            "command",
            "builtin",
            "ionice",
            "stdbuf",
            "unbuffer",
            "chronic",
            "dumb-init",
            "tini",
            "dbus-run-session",
            "cross-env",
            "cross-env-shell",
            "c8",
            "nyc",
            "uvx",
        ),
        _wrapper(
            {"-r", "--reporter", "--lines", "--functions", "--branches", "--statements", "-o", "--reports-dir", "--report-dir", "--temp-directory", "--from", "--with", "--python"}
        ),
    ),
    "python": _python,
    "coverage": _coverage,
    **dict.fromkeys(("uv", "poetry", "pdm", "hatch", "pipenv", "rye", "pixi", "conda"), _project),
    **dict.fromkeys(("npm", "yarn", "pnpm", "bun"), _npm),
    "npx": _npx,
    "node": _node,
    "cargo": _cargo,
    "mvn": _maven,
    "gradle": _gradle,
    "make": _make,
    **dict.fromkeys(("just", "task", "invoke", "rake", "composer", "poe"), _tasks),
    **dict.fromkeys(("nx", "turbo", "lerna"), _many),
    "tox": _tox,
    "nox": _nox,
    "ruff": _ruff,
    "docker": _docker,
    "docker-compose": _docker,
    "sh": _sh,
}


def _resolve(words: Sequence[str], depth: int = 0) -> list[_Command] | None:
    """What a command is: its checks, [] for a command that checks nothing, None for a name
    this module does not know."""

    rest = list(words)
    while rest and _ASSIGNMENT.match(rest[0]):
        rest.pop(0)
    if not rest or depth > 8:
        return []
    head, args = _head(rest[0]), rest[1:]
    if head in _PLAIN:
        return []
    handler = _HANDLERS.get(head)
    if handler is not None:
        return handler(head, args, depth)
    if head in _TOOLS:
        return [_tool(_TOOLS[head], head, args)]
    flags = _FLAG_TOOLS.get(head)
    if flags is not None:
        checks = any(arg in flags for arg in args)
        return [_tool(LINTER, f"{head} --check", args)] if checks else []
    if head in _SUBCOMMANDS:
        return _subcommand(head, args)
    if _is_script(rest[0]):
        return _script(rest[0], args)
    return None


def _classify(words: Sequence[str]) -> list[_Command]:
    """The checks the command `words` runs: usually none or one; one for each target of
    `make lint test`. A `PYTEST_ADDOPTS=...` in front counts as options of pytest."""

    added: list[str] = []
    for word in words:
        if not _ASSIGNMENT.match(word):
            break
        if word.startswith("PYTEST_ADDOPTS="):
            added = _words(word.partition("=")[2])
    out: list[_Command] = []
    for found in _resolve(words) or []:
        if added and found.runner == "pytest":
            found = found._replace(args=(*found.args, *added))
        out.append(found._replace(key=found.key or tuple(words)))
    return out


# --- what a test command leaves out -----------------------------------------------------

# Options that take the tests they name out of the run, or run only those: with a value...
_SELECTING = {
    "pytest": ("-k", "-m", "--deselect", "--ignore", "--ignore-glob"),
    "unittest": ("-k",),
    "js": (
        "--testPathIgnorePatterns",
        "--testNamePattern",
        "--testPathPattern",
        "--testPathPatterns",
        "--changedSince",
        "--exclude",
        "--grep",
        "--fgrep",
        "--grep-invert",
        "--ignore",
        "--spec",
        "--test-name-pattern",
        "--test-skip-pattern",
        "--selectProjects",
        "--ignoreProjects",
        "--match",
    ),
    "go": ("-run", "-skip", "-list"),
    "cargo": ("--skip", "--exclude", "--test", "-E", "--filter-expr", "--filterset", "-p", "--package"),
    "gradle": ("-x", "--exclude-task", "--tests"),
    "maven": ("-pl", "--projects"),
    "dotnet": ("--filter",),
    "phpunit": ("--filter", "--exclude-group", "--group", "--testsuite", "--exclude-testsuite"),
    "rspec": ("--tag", "-t", "--exclude-pattern", "--example", "-e", "--pattern", "-P"),
}
# ... and without one.
_SELECTING_BARE = {
    "pytest": ("--collect-only", "--co", "--collectonly"),
    "js": (
        "--passWithNoTests",
        "--pass-with-no-tests",
        "--onlyChanged",
        "--listTests",
        "--list",
        "--dry-run",
        "--test-only",
        "--changed",
        "--findRelatedTests",
        "--invert",
        "--onlyFailures",
        "--lastCommit",
    ),
    "go": ("-short",),
    "cargo": ("--no-run", "--lib", "--bins", "--doc", "--ignored", "--exact", "--no-tests=pass"),
    "dotnet": ("--list-tests",),
    "rspec": ("--dry-run",),
}
_SHORT_SELECTING = {"jest": ("-t",), "vitest": ("-t",), "mocha": ("-g", "-f"), "playwright test": ("-g",), "ava": ("-m",)}
_MAVEN_SKIP = re.compile(
    r"-D(?:skipTests|maven\.test\.skip|skipITs|skipUTs|test|it\.test|groups|excludedGroups)(?:=(.*))?"
)
_MAVEN_ALLOW_NONE = re.compile(r"-D(?:failIfNoTests|surefire\.failIfNoSpecifiedTests)=false")
_NOT_TERM = re.compile(r"\bnot\s+([^\s()]+)")


def _option(flag: str, value: str = "") -> str:
    if not value:
        return flag
    return f'{flag} "{value}"' if re.search(r"\s", value) else f"{flag} {value}"


def _deselected(runner: str, tool: str, args: Sequence[str]) -> tuple[str, ...]:
    """The options in `args` that leave tests out of the run, each as it is shown."""

    if runner == "go":  # `--run` is `-run`
        args = ["-" + arg.lstrip("-") if arg.startswith("--") and arg != "--" else arg for arg in args]
    valued = (*_SELECTING.get(runner, ()), *_SHORT_SELECTING.get(tool, ()))
    bare = _SELECTING_BARE.get(runner, ())
    out: list[str] = []
    index = 0
    while index < len(args):
        arg = args[index]
        index += 1
        name, equals, value = arg.partition("=")
        if arg in bare:
            out.append(arg)
        elif arg in valued:
            if index < len(args):
                if runner != "gradle" or arg == "--tests" or _name_kind(args[index]):
                    out.append(_option(arg, args[index]))
                index += 1
        elif equals and name in valued:
            out.append(_option(name, value))
        elif runner == "pytest" and arg[:2] in ("-k", "-m") and len(arg) > 2 and arg[2] != "-":
            out.append(_option(arg[:2], arg[2:]))
        elif runner == "maven":
            skip = _MAVEN_SKIP.fullmatch(arg)
            if (skip and skip.group(1) != "false") or _MAVEN_ALLOW_NONE.fullmatch(arg):
                out.append(arg)
    return tuple(dict.fromkeys(out))


def _gained(old: Sequence[str], new: Sequence[str]) -> list[str]:
    """The deselections of `new` that `old` did not have. A `-k` or `-m` expression that only
    changed counts when it names more to leave out (`not ...`); otherwise what it selects now
    is not known to be less."""

    selections = {item.split(" ", 1)[0]: item for item in old if item[:3] in ("-k ", "-m ")}
    out: list[str] = []
    for item in new:
        if item in old:
            continue
        earlier = selections.get(item.split(" ", 1)[0]) if item[:3] in ("-k ", "-m ") else None
        if earlier is not None:
            terms = set(_NOT_TERM.findall(item.replace('"', " ")))
            if not terms - set(_NOT_TERM.findall(earlier.replace('"', " "))):
                continue
        out.append(item)
    return out


_PYTEST_VALUED = frozenset(
    """
    -k -m -n -p -c -o -W -r --tb --maxfail --cov-report --cov-config --cov-fail-under
    --junitxml --junit-xml --durations --durations-min --rootdir --basetemp --deselect --ignore
    --ignore-glob --confcutdir --timeout --dist --reruns --reruns-delay --color --log-level
    --log-cli-level --log-file --import-mode --capture --html --alluredir --splits --group
    --numprocesses --override-ini --pythonwarnings --cov-context --maxprocesses --tx
    """.split()
)
_PYTEST_BARE = frozenset(
    """
    --quiet --verbose --exitfirst --strict-markers --strict-config --strict --lf --ff
    --last-failed --failed-first --nf --new-first --sw --stepwise --no-cov --no-header
    --no-summary --disable-warnings --cov-branch --doctest-modules --pyargs --collect-only --co
    --runxfail --showlocals --full-trace --cache-clear --setup-show --no-cov-on-fail
    --cov-append --forked
    """.split()
)
_GO_VALUED = frozenset(
    """
    -run -skip -count -timeout -coverprofile -covermode -coverpkg -tags -p -parallel -bench
    -benchtime -cpu -o -exec -ldflags -gcflags -mod -shuffle -vet -list -fuzz -fuzztime
    -outputdir -cpuprofile -memprofile -blockprofile -mutexprofile -trace -asmflags -modfile
    -overlay -pkgdir -toolexec -C
    """.split()
)
_GO_BARE = frozenset(
    "-v -race -cover -short -json -failfast -a -n -x -msan -asan -trimpath -benchmem -work".split()
)


def _scope(runner: str, args: Sequence[str]) -> tuple[str, ...] | None:
    """The paths (pytest) or packages (`go test`) a test command names; () when it names none
    and runs what the project configures; None when this module cannot tell."""

    if runner not in ("pytest", "go"):
        return None
    valued, bare = (_PYTEST_VALUED, _PYTEST_BARE) if runner == "pytest" else (_GO_VALUED, _GO_BARE)
    named: list[str] = []
    index = 0
    while index < len(args):
        arg = args[index]
        index += 1
        if runner == "go" and arg in ("-args", "--"):
            break
        if arg.startswith("-"):
            flag = "-" + arg.lstrip("-") if runner == "go" else arg
            if "=" in arg:
                continue
            if flag in valued:
                index += 1
            elif flag not in bare and (runner == "go" or arg.startswith("--")):
                # An option this module does not know may take the next word as its value.
                if index < len(args) and not args[index].startswith("-"):
                    return None
            continue
        if "$" in arg or "{" in arg or "*" in arg:
            return None
        named.append(arg.rstrip("/") or "/")
    return tuple(sorted(set(named)))


def _covered(path: str, by: Sequence[str], runner: str) -> bool:
    for other in by:
        if runner == "go":
            if other in (path, "./...", "..."):
                return True
            if other.endswith("/...") and (path + "/").startswith(other[:-3]):
                return True
        elif other in (".", path) or path.startswith((other + "/", other + "::")):
            return True
    return False


def _within(inner: tuple[str, ...], outer: tuple[str, ...], runner: str) -> bool:
    """Whether everything `inner` runs, `outer` runs too. No path at all is the whole suite
    (for `go test`, the package of the working directory)."""

    if runner == "go":
        inner, outer = inner or (".",), outer or (".",)
    elif not outer:
        return True
    elif not inner:
        return False
    return all(_covered(path, outer, runner) for path in inner)


def _narrowed(old: tuple[str, ...], new: tuple[str, ...], runner: str) -> bool:
    if old == new:
        return False
    if runner == "pytest" and not old:
        # From the whole suite to named files or tests. A folder may well be the whole suite.
        return bool(new) and all(path.endswith(".py") or "::" in path for path in new)
    return _within(new, old, runner) and not _within(old, new, runner)


# @@NEXT@@
