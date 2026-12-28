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
removed, as does a file that runs steps from other files (GitLab's `include`, a Jenkins
shared library). A shell construct is reported only where the shell's own rules make the result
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
import posixpath
import re
import warnings
from collections import Counter
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from functools import cached_property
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
    # A tagged value (GitLab's `!reference [...]`): what it holds only its reader knows.
    opaque: bool = False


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
        if self.lines[0].startswith("\ufeff"):
            self.lines[0] = self.lines[0][1:]
        self.pos = 0
        # Where a second document starts (`---`), when the file has one.
        self.following: int | None = None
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
                # The end of this document: a second one is read on its own.
                self.following = self.pos if line.startswith("---") else None
                self.pos = len(self.lines)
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
            node = _Scalar("", index + 1, opaque=True)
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
            # `[&a ]`: an anchor on an empty value.
            node = _Scalar("", line_number) if self.flow_char() in ",]}" else self.flow()
            if tagged and not name.startswith("!"):
                node = _Scalar("", line_number, opaque=True)
            elif not tagged:
                self.anchors[name] = node
            return node
        if ch in ",]}":
            # `[a}`: a bracket that closes another collection (each loop above reads its own
            # closer and its commas). Read on, it would never move the cursor.
            self.fail("a bracket that closes nothing", self.fi)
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


def read_yaml(text: str) -> Any:
    """A CI file as plain data, every scalar as its text, or None when this reader cannot read
    it: it refuses what it cannot read, and never guesses."""

    try:
        return _yaml_data(text)
    except _Unreadable:
        return None


def _render(node: _Node | None) -> str:
    """A node on one line, the way a flow collection is written."""

    if node is None:
        return ""
    if isinstance(node, _Scalar):
        return " ".join(node.text.split())
    if isinstance(node, _Seq):
        return "[" + ", ".join(_render(item) for item in node.items) + "]"
    return (
        "{"
        + ", ".join(
            f"{key}: {_render(value)}" if _render(value) else key
            for key, _line, value in node.items
        )
        + "}"
    )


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


def _ends(statement: _AndOr) -> bool:
    """Whether `statement` ends the script whenever it is reached: an `exit` on its own, not
    one that depends on another command (`... && exit 0`), one in a pipeline (which runs in a
    shell of its own) or one in the background."""

    if statement.background or len(statement.pipelines) != 1:
        return False
    commands = statement.pipelines[0].commands
    return (
        len(commands) == 1
        and isinstance(commands[0], _Simple)
        and bool(commands[0].words)
        and commands[0].words[0].text == "exit"
    )


_Causes = tuple[tuple[int, str], ...]


class _Hit(NamedTuple):
    """A check a script runs: the command, the statement it is in, its line, and why its
    failure does not fail the script (empty when it does)."""

    command: _Command
    text: str
    line: int
    causes: _Causes
    # The folder it runs in after the script's own `cd`s ("" where the script started).
    directory: str = ""


# The folder CI starts in, by the name each CI gives it: GitHub's workspace, GitLab's project
# folder, Jenkins' workspace.
_WORKSPACE = re.compile(
    r"(?:\$\{\{\s*github\.workspace\s*\}\}|\$\{env\.WORKSPACE\}"
    r"|\$(?:GITHUB_WORKSPACE|CI_PROJECT_DIR|WORKSPACE)(?![A-Za-z0-9_])"
    r"|\$\{(?:GITHUB_WORKSPACE|CI_PROJECT_DIR|WORKSPACE)\})(?=/|$)"
)
# A folder named from there (`$GITHUB_WORKSPACE/web`), not from where a script started.
_ROOT = "//"
# A folder only CI knows when it runs (`$OLDPWD` before any `cd`, a stack that is empty).
_SOMEWHERE = "$PWD"


def _unknown(folder: str) -> bool:
    """Whether `folder` is one only CI knows: named by a variable or a command, from the root
    of the machine or from the home folder. It may be any folder."""

    return (
        "$" in folder
        or "`" in folder
        or (folder.startswith(("/", "~")) and not folder.startswith(_ROOT))
    )


def _join(base: str, path: str) -> str:
    """The folder `cd path` goes to from `base` ("" for the folder the script started in). The
    folder CI starts in, by its variable, is `//`; a folder only CI knows stays as it is
    written, and so does one joined to it."""

    if not path:
        return base
    root = _WORKSPACE.match(path)
    if root:
        base, path = _ROOT, path[root.end() :].lstrip("/") or "."
    elif path.startswith(_ROOT) or _unknown(path):
        return path
    if _unknown(base):
        return f"{base}/{path}"
    joined = posixpath.normpath(posixpath.join(base or ".", path))
    return "" if joined == "." else joined


def _folder(base: str, path: str) -> str:
    """The folder of the repository a command runs in: `path` (where its script went) from
    `base` (where the script started); "" for where the file's commands start."""

    joined = _join(_join("", base), path)
    return joined[len(_ROOT) :] if joined.startswith(_ROOT) else joined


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
        self.directory = ""  # where the script's `cd`s went
        self.previous = _SOMEWHERE  # where `cd -` goes
        self.stack: list[str] = []  # what `pushd` kept for `popd`
        self.guarded = 0  # inside the test of an `if` or a loop
        self.tail: _AndOr | None = None
        # Where the script last reads a status (`$?`) or a pipeline's (`PIPESTATUS`): a
        # statement before it may have its failure read there.
        self.reads_status = max(self.source.rfind("$?"), self.source.rfind("${?}"))
        self.reads_pipe = max(self.source.rfind("PIPESTATUS"), self.source.rfind("pipestatus"))
        self.hits: list[_Hit] = []
        self.opaque: list[str] = []
        # The checks after an `exit` that always ends the script, which never run, and the
        # line and text of that `exit`.
        self.unreached: list[_Hit] = []
        self.ended = (0, "")
        tree = _ShellParser(self.source).parse()
        if tree:
            end = next(
                (place for place, part in enumerate(tree) if self.operators and _ends(part)),
                len(tree) - 1,
            )
            self.tail = tree[end]
            self.walk(tree[: end + 1], True, ())
            if end < len(tree) - 1:
                stop = tree[end]
                self.ended = (self.line(stop.start), _one_line(self.source[stop.start : stop.end]))
                reached, opaque = self.hits, len(self.opaque)
                self.hits = []
                self.walk(tree[end + 1 :], True, ())
                self.unreached, self.hits = self.hits, reached
                del self.opaque[opaque:]  # what never runs adds nothing unknown to CI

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
                    and self.reads_pipe < statement.end
                ):
                    reader = pipeline.commands[-1]
                    name = (
                        reader.words[0].text
                        if isinstance(reader, _Simple) and reader.words
                        else "a command"
                    )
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
        if final or self.reads_status >= statement.end:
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
                self.track(words, line)
                self.simple(words, text, line, causes)
            return
        self.guarded += 1
        for test in command.tests:
            self.walk(test, False, ())
        self.guarded -= 1
        saved = (self.errexit, self.pipefail, self.unset_line, self.directory, self.previous)
        stack = list(self.stack)
        for body in command.bodies:
            # The body's last command gives the compound its status, which the script reads
            # the way it reads a plain command there.
            self.walk(body, True, causes)
        if command.kind == "subshell":
            self.errexit, self.pipefail, self.unset_line, self.directory, self.previous = saved
            self.stack = stack

    def simple(self, words: Sequence[str], text: str, line: int, causes: _Causes) -> None:
        """Record what the command `words` is: a check, a script of its own, or neither."""

        for found in _classify(words):
            if found.script:
                # `sh -c SCRIPT` runs a POSIX shell, whatever runs the command itself.
                inner = _Shell(
                    [(part, line) for part in found.script.split("\n")],
                    errexit=found.errexit,
                    pipefail=found.pipefail,
                )
                self.opaque.extend(inner.opaque)
                for hit in inner.hits:
                    self.hits.append(
                        hit._replace(
                            text=text,
                            line=line,
                            causes=causes or hit.causes,
                            directory=_join(self.directory, hit.directory),
                        )
                    )
            elif found.opaque:
                self.opaque.append(found.tool)
            elif found.kind:
                mine = causes
                if not mine and found.ignore:
                    mine = ((line, found.ignore),)
                self.hits.append(_Hit(found, text, line, mine, self.directory))

    def track(self, words: Sequence[str], line: int) -> None:
        """Follow `cd`, `pushd` and `popd`, and in a POSIX shell `set -e`, `set +e` and
        `set -o pipefail`."""

        if words[0] in ("cd", "pushd", "popd"):
            options = [
                word for word in words[1:] if word == "--" or re.fullmatch(r"-[LPe@]+", word)
            ]
            self.move(words[0], [word for word in words[1:] if word not in options])
            return
        if words[0] != "set" or not self.operators:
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

    def move(self, command: str, args: Sequence[str]) -> None:
        """Where `cd`, `pushd` or `popd` with `args` (options left out) goes. `cd` alone goes
        home; `cd -` back to where the last move left; `popd` to what `pushd` kept. A move this
        does not follow (`pushd +1`, `popd` with nothing kept) goes where only CI knows."""

        here = self.directory
        if command == "popd":
            self.directory = self.stack.pop() if self.stack and not args else _SOMEWHERE
        elif command == "pushd" and not args:
            self.directory = self.stack.pop() if self.stack else _SOMEWHERE
            self.stack.append(here)
        elif command == "pushd":
            self.stack.append(here)
            self.directory = (
                _SOMEWHERE if re.fullmatch(r"[+-]\d+", args[0]) else _join(here, args[0])
            )
        elif args[:1] == ["-"]:
            self.directory = self.previous
        else:
            self.directory = _join(here, args[0] if args else "~")
        self.previous = here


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
    "sbom audit run".split()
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
    """Whether a task's name says it checks nothing: `install`, `docs`, `deploy-prod`. A name
    of qualifiers only (`all`, `unit`) says nothing either way."""

    words = _name_words(name)
    return (
        bool(words)
        and any(word in _PLAIN_TASK_WORDS for word in words)
        and all(
            word in _PLAIN_TASK_WORDS or word in _QUALIFIERS or _VERSIONED.fullmatch(word)
            for word in words
        )
    )


def _named(prefix: str, name: str, args: Sequence[str], runner: str = "") -> list[_Command]:
    """A task, script or target known only by its name: a check when the name says so,
    nothing when it says it is none, and otherwise something that may run anything."""

    kind = _name_kind(name)
    if kind:
        return [
            _Command(kind, f"{prefix} {name}", (), runner if kind == TESTS else "", tuple(args))
        ]
    if _is_plain_task(name):
        return []
    return [_Command(tool=f"{prefix} {name}", opaque=True)]


def _base(word: str) -> str:
    return word.replace("\\", "/").rsplit("/", 1)[-1]


def _is_script(word: str) -> bool:
    base = _base(word)
    return (
        bool(base) and "$" not in base and ("/" in word or base.lower().endswith(_SCRIPT_SUFFIXES))
    )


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
            return (
                _module(args[index + 1], args[index + 2 :], depth) if index + 1 < len(args) else []
            )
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
            return (
                _module(rest[index + 1], rest[index + 2 :], depth) if index + 1 < len(rest) else []
            )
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


_NPM_VALUED = frozenset(
    {"--prefix", "-w", "--workspace", "--loglevel", "-C", "--filter", "-F", "--dir", "--cwd"}
)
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
    {
        "-pl",
        "--projects",
        "-f",
        "--file",
        "-s",
        "--settings",
        "-gs",
        "-P",
        "-T",
        "--threads",
        "-l",
        "-rf",
    }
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
    {
        "-x",
        "--exclude-task",
        "-p",
        "--project-dir",
        "-b",
        "-c",
        "-I",
        "-g",
        "--max-workers",
        "--console",
        "--tests",
    }
)
_GRADLE_TESTS = re.compile(r"test\w*|\w*Test|check|build|connectedCheck")
_GRADLE_LINT = re.compile(
    r"lint\w*|detekt|spotlessCheck|ktlint\w*Check|\w*[Cc]heckstyle\w*|pmd\w*|spotbugs\w*"
)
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


def _targets(
    head: str, targets: Sequence[str], others: Sequence[str], ignore: str = ""
) -> list[_Command]:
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


def _environments(
    head: str, names: Sequence[str], own: Sequence[str], passed: Sequence[str]
) -> list[_Command]:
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
    {
        "-f",
        "--noxfile",
        "-k",
        "--keywords",
        "-t",
        "--tags",
        "-p",
        "--python",
        "--pythons",
        "--envdir",
        "-db",
        "-fb",
    }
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
    {
        "-f",
        "--file",
        "-p",
        "--project-name",
        "--env-file",
        "--profile",
        "-H",
        "--host",
        "--context",
        "-c",
        "--project-directory",
    }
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
                return (
                    [_Command(script=script, errexit=errexit, pipefail=pipefail)] if script else []
                )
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
    # `bundle exec rspec`; `bundle install` runs nothing after its subcommand.
    "bundle": _wrapper({"--gemfile"}, drop=1),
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
            {
                "-r",
                "--reporter",
                "--lines",
                "--functions",
                "--branches",
                "--statements",
                "-o",
                "--reports-dir",
                "--report-dir",
                "--temp-directory",
                "--from",
                "--with",
                "--python",
            }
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
    if "$" in rest[0] or "`" in rest[0]:
        # A command named by a variable or an expression: it may run anything.
        return [_Command(tool=rest[0], opaque=True)]
    kind = _name_kind(_base(head))
    if kind in (TESTS, LINTER, TYPES):
        # A tool this module does not know, whose name says what it checks: `run-tests`.
        return [_tool(kind, _base(head), args)]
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
    "cargo": (
        "--skip",
        "--exclude",
        "--test",
        "-E",
        "--filter-expr",
        "--filterset",
        "-p",
        "--package",
    ),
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
_SHORT_SELECTING = {
    "jest": ("-t",),
    "vitest": ("-t",),
    "mocha": ("-g", "-f"),
    "playwright test": ("-g",),
    "ava": ("-m",),
}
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
        args = [
            "-" + arg.lstrip("-") if arg.startswith("--") and arg != "--" else arg for arg in args
        ]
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


# Options that run only what they name (the first one narrows the run, another one widens it)
# and options that hold one pattern (`go test -skip`): a new value is not known to be less.
_INCLUSIVE = frozenset(
    """
    -run -list --test -p --package -E --filter-expr --filterset --tests -pl --projects --filter
    --group --testsuite --tag -t --example -e --pattern -P --testNamePattern --testPathPattern
    --testPathPatterns --changedSince --grep --fgrep --spec --selectProjects --match -g -f -m
    --test-name-pattern -skip --grep-invert
    """.split()
)


def _gained(old: Sequence[str], new: Sequence[str]) -> list[str]:
    """The deselections of `new` that `old` did not have. A `-k` or `-m` expression that only
    changed counts when it names more to leave out (`not ...`); otherwise what it selects now
    is not known to be less. Another value for an option that runs only what it names (a
    second `-p`, a new `--tests` filter next to the old one) is not known to be less either."""

    names = {item.split(" ", 1)[0] for item in old}
    selections = {item.split(" ", 1)[0]: item for item in old if item[:3] in ("-k ", "-m ")}
    out: list[str] = []
    for item in new:
        if item in old:
            continue
        name = item.split(" ", 1)[0]
        earlier = selections.get(name) if item[:3] in ("-k ", "-m ") else None
        if earlier is not None:
            terms = set(_NOT_TERM.findall(item.replace('"', " ")))
            if not terms - set(_NOT_TERM.findall(earlier.replace('"', " "))):
                continue
        elif name in _INCLUSIVE and name in names:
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


# --- what one version of a CI file runs -------------------------------------------------


class _Condition(NamedTuple):
    """A condition under which CI skips a check: where it is set (`level`: the step, the job,
    the stage), how a finding names it (`keyword`), its text and its line."""

    level: str
    keyword: str
    text: str
    line: int


@dataclass(frozen=True)
class _Check:
    """A check one version of a CI file runs, and what keeps its failure from failing CI."""

    path: str
    file_kind: str
    container: str  # the job, stage, target, script, environment or session it is in
    place: str  # how a finding names where it is: "job test, step Test"
    kind: str
    tool: str
    family: str  # what tells it from other checks: `npm test` and `yarn test` are one
    key: tuple[str, ...]
    runner: str
    args: tuple[str, ...]
    line: int
    text: str
    causes: _Causes = ()
    conditions: tuple[_Condition, ...] = ()
    directory: str = ""  # the folder it runs in, "" for where CI starts
    # What starts the file's CI, of what a change waits for: 2 for its pull request, 1 for a
    # push of it, 0 for neither (a schedule, a manual run). Only a workflow says.
    reach: int = 2

    @cached_property
    def scope(self) -> tuple[str, ...] | None:
        return _scope(self.runner, self.args)


@dataclass
class _Model:
    """What one version of a CI file runs: its checks, the commands of unknown content, the
    jobs, stages, targets, scripts, environments or sessions it has and, for a workflow, its
    `on`."""

    checks: list[_Check] = field(default_factory=list)
    opaque: list[str] = field(default_factory=list)
    containers: set[str] = field(default_factory=set)
    on: _Node | None = None
    on_line: int = 1
    # The file runs steps defined in other files (GitLab's `include`, a Jenkins shared library
    # or `load`): a check gone from it may run from there.
    external: bool = False
    # The checks written after an `exit` that ends their script first, each with the line and
    # the text of that `exit`: they never run.
    unreached: list[tuple[_Check, int, str]] = field(default_factory=list)


class _Where(NamedTuple):
    path: str
    file_kind: str
    container: str
    place: str
    directory: str = ""


_PACKAGE_MANAGERS = frozenset({"npm", "yarn", "pnpm", "bun"})


def _family(tool: str) -> str:
    """What tells a check from another: `npm test`, `yarn run test` and `pnpm test` all run the
    `test` script of package.json (`bun test` is bun's own test runner)."""

    words = tool.split()
    if not words or words[0] not in _PACKAGE_MANAGERS or words[:2] == ["bun", "test"]:
        return tool
    rest = [word for word in words[1:] if word not in ("run", "run-script")]
    return f"script {rest[0]}" if rest else tool


def _check(
    command: _Command,
    where: _Where,
    *,
    line: int,
    text: str,
    causes: _Causes,
    conditions: tuple[_Condition, ...] = (),
    directory: str = "",
) -> _Check:
    return _Check(
        path=where.path,
        file_kind=where.file_kind,
        container=where.container,
        place=where.place,
        kind=command.kind,
        tool=command.tool,
        family=_family(command.tool),
        key=command.key,
        runner=command.runner,
        args=command.args,
        line=line,
        text=text,
        causes=causes,
        conditions=conditions,
        directory=_folder(where.directory, directory),
    )


def _add_script(
    model: _Model,
    rows: Sequence[tuple[str, int]],
    where: _Where,
    *,
    errexit: bool,
    pipefail: bool,
    operators: bool = True,
    causes: _Causes = (),
    conditions: tuple[_Condition, ...] = (),
) -> None:
    """The checks a shell script runs, each with what keeps its failure from failing CI: the
    script's own (`|| true`), then `causes` (`continue-on-error: true`)."""

    shell = _Shell(rows, errexit=errexit, pipefail=pipefail, operators=operators)
    model.opaque.extend(shell.opaque)
    for hit in shell.hits:
        model.checks.append(
            _check(
                hit.command,
                where,
                line=hit.line,
                text=hit.text,
                causes=(*hit.causes, *causes),
                conditions=conditions,
                directory=hit.directory,
            )
        )
    for hit in shell.unreached:
        check = _check(
            hit.command, where, line=hit.line, text=hit.text, causes=(), directory=hit.directory
        )
        model.unreached.append((check, *shell.ended))


def _add_command(
    model: _Model, words: Sequence[str], where: _Where, *, line: int, text: str, causes: _Causes
) -> None:
    """The checks one command that no shell runs (a tox or nox command) runs."""

    for found in _classify(words):
        if found.script:
            shell = _Shell(
                [(part, line) for part in found.script.split("\n")],
                errexit=found.errexit,
                pipefail=found.pipefail,
            )
            model.opaque.extend(shell.opaque)
            for hit in shell.hits:
                model.checks.append(
                    _check(
                        hit.command,
                        where,
                        line=line,
                        text=text,
                        causes=(*hit.causes, *causes),
                        directory=hit.directory,
                    )
                )
        elif found.opaque:
            model.opaque.append(found.tool)
        elif found.kind:
            own: _Causes = ((line, found.ignore),) if found.ignore else ()
            model.checks.append(_check(found, where, line=line, text=text, causes=(*own, *causes)))


def _shell_flags(words: Sequence[str]) -> tuple[bool, bool]:
    """Whether the options `words` give a shell (`-e`, `-eo pipefail`, `-o errexit`) turn on
    errexit, and pipefail."""

    errexit = pipefail = False
    index = 0
    while index < len(words):
        word = words[index]
        index += 1
        if not re.fullmatch(r"[-+][A-Za-z]+", word):
            continue
        on = word[0] == "-"
        if "e" in word[1:]:
            errexit = on
        if "o" in word[1:] and index < len(words):
            if words[index] == "pipefail":
                pipefail = on
            elif words[index] == "errexit":
                errexit = on
            index += 1
    return errexit, pipefail


_SHELLS = frozenset({"sh", "bash", "zsh", "dash", "ksh"})
_WINDOWS_SHELLS = frozenset({"pwsh", "powershell", "cmd"})


def _get(node: _Node | None, *keys: str) -> _Node | None:
    for key in keys:
        node = node.get(key) if isinstance(node, _Map) else None
    return node


def _is_true(node: _Node | None) -> bool:
    """A YAML `true`, or GitHub's expression of it (`${{ true }}`); an expression whose value
    CI knows only when it runs is not one."""

    return (
        isinstance(node, _Scalar)
        and not node.opaque
        and _expression(node.text) in ("true", "True", "TRUE")
    )


def _texts(node: _Node | None) -> list[str]:
    """A scalar's text, or the texts of a list of scalars."""

    if isinstance(node, _Scalar):
        return [node.text.strip()] if node.text.strip() else []
    if isinstance(node, _Seq):
        return [item.text.strip() for item in node.items if isinstance(item, _Scalar)]
    return []


def _has_opaque(node: _Node | None) -> bool:
    if isinstance(node, _Scalar):
        return node.opaque
    if isinstance(node, _Seq):
        return any(_has_opaque(item) for item in node.items)
    if isinstance(node, _Map):
        return any(_has_opaque(value) for _key, _line, value in node.items)
    return False


# --- GitHub Actions ---------------------------------------------------------------------

# `if:` expressions under which a check still runs whenever CI runs.
_NEVER_SKIPS = frozenset(
    {
        "always()",
        "!cancelled()",
        "success()",
        "success() || failure()",
        "failure() || success()",
        "true",
    }
)
# Actions that run a check, by the kind of check.
_CHECK_ACTIONS = {
    "golangci/golangci-lint-action": LINTER,
    "pre-commit/action": LINTER,
    "astral-sh/ruff-action": LINTER,
    "chartboost/ruff-action": LINTER,
    "psf/black": LINTER,
}


def _expression(text: str) -> str:
    """An `if:` without its `${{ }}`, its white space made single."""

    text = text.strip()
    if text.startswith("${{") and text.endswith("}}"):
        text = text[3:-2]
    return " ".join(text.split())


def _if(node: _Map, level: str) -> tuple[_Condition, ...]:
    """The `if:` of a job or a step, when it can skip it."""

    value = node.get("if")
    text = _render(value)
    if value is None or not text or _expression(text) in _NEVER_SKIPS:
        return ()
    return (_Condition(level, "if:", f"if: {text}", node.line_of("if")),)


def _on_windows(node: _Node | None) -> bool:
    """Whether `runs-on` names a Windows runner, whose default shell is PowerShell."""

    return any("windows" in text.lower() and "${{" not in text for text in _texts(node))


def _step_shell(shell: str, windows: bool) -> tuple[bool, bool, bool] | None:
    """(errexit, pipefail, POSIX operators) of a step's shell, None for one that is no shell
    (`python`). GitHub runs a step with no shell as `bash -e {0}`, with `bash` as
    `bash --noprofile --norc -eo pipefail {0}` and with `sh` as `sh -e {0}`."""

    shell = shell.strip()
    if not shell:
        return (False, False, False) if windows else (True, False, True)
    if "${{" in shell:
        return (False, False, False)  # chosen when CI runs: its operators are not known
    if shell == "bash":
        return (True, True, True)
    if shell == "sh":
        return (True, False, True)
    words = _words(shell)
    head = _canonical(_base(words[0])) if words else ""
    if head in _WINDOWS_SHELLS:
        return (False, False, False)
    if head in _SHELLS and "{0}" in shell:
        errexit, pipefail = _shell_flags(words[1:])
        return (errexit, pipefail, True)
    return None


def _read_workflow(path: str, text: str) -> _Model:
    model = _Model()
    root = _Yaml(text).read()
    if not isinstance(root, _Map):
        return model
    model.on, model.on_line = root.get("on"), root.line_of("on")
    jobs = root.get("jobs")
    if not isinstance(jobs, _Map):
        return model
    shell = _text(_get(root, "defaults", "run", "shell"))
    folder = _text(_get(root, "defaults", "run", "working-directory"))
    addopts = _get(root, "env", "PYTEST_ADDOPTS")
    for job_id, _line, job in jobs.items:
        model.containers.add(job_id)
        if isinstance(job, _Map):
            _read_job(model, path, job_id, job, shell, folder, addopts)
    reach = _reach(model.on)
    model.checks = [replace(check, reach=reach) for check in model.checks]
    return model


def _reach(on: _Node | None) -> int:
    """What starts a workflow, of what CI on a change waits for: 2 for pull requests, 1 for
    pushes, 0 for neither."""

    events = _events(on)
    if any(event in events for event in _PULL_REQUESTS):
        return 2
    return 1 if "push" in events else 0


def _with_addopts(model: _Model, start: int, node: _Node | None) -> None:
    """`PYTEST_ADDOPTS` from the `env` of a workflow, a job or a step: pytest reads it as
    options of its command line, so the pytest commands the step runs (from `start` on) get
    them as theirs. A value CI knows only when it runs is not read."""

    value = _text(node) if isinstance(node, _Scalar) and not node.opaque else ""
    if not value or "${{" in value:
        return
    for index in range(start, len(model.checks)):
        check = model.checks[index]
        # One in front of the command is the shell's, and wins.
        if check.runner == "pytest" and "PYTEST_ADDOPTS=" not in check.text:
            model.checks[index] = replace(
                check,
                args=(*check.args, *_words(value)),
                text=f"{check.text} (PYTEST_ADDOPTS: {value})",
            )


def _read_job(
    model: _Model,
    path: str,
    job_id: str,
    job: _Map,
    shell: str,
    folder: str,
    addopts: _Node | None = None,
) -> None:
    called = _text(job.get("uses"))
    if called:
        # A reusable workflow: what it runs is in another file.
        model.opaque.append(f"uses {called.partition('@')[0]}")
        return
    causes: _Causes = ()
    if _is_true(job.get("continue-on-error")):
        causes = ((job.line_of("continue-on-error"), "continue-on-error: true on the job"),)
    conditions = _if(job, "job")
    windows = _on_windows(job.get("runs-on"))
    shell = _text(_get(job, "defaults", "run", "shell")) or shell
    folder = _text(_get(job, "defaults", "run", "working-directory")) or folder
    addopts = _get(job, "env", "PYTEST_ADDOPTS") or addopts
    steps = job.get("steps")
    for step in steps.items if isinstance(steps, _Seq) else ():
        if not isinstance(step, _Map):
            continue
        name = _text(step.get("name")) or _text(step.get("id"))
        where = _Where(
            path,
            "workflow",
            job_id,
            f"job {job_id}, step {name}" if name else f"job {job_id}",
            _text(step.get("working-directory")) or folder,
        )
        step_causes = causes
        if _is_true(step.get("continue-on-error")):
            line = step.line_of("continue-on-error")
            step_causes = ((line, "continue-on-error: true on the step"), *causes)
        step_conditions = (*_if(step, "step"), *conditions)
        action = _text(step.get("uses"))
        if action:
            _read_action(model, action, where, step.line_of("uses"), step_causes, step_conditions)
            continue
        run = step.get("run")
        if run is None:
            continue
        semantics = _step_shell(_text(step.get("shell")) or shell, windows)
        if semantics is None or _has_opaque(run):
            model.opaque.append(f"run in job {job_id}")
            continue
        errexit, pipefail, operators = semantics
        start = len(model.checks)
        _add_script(
            model,
            _rows(run),
            where,
            errexit=errexit,
            pipefail=pipefail,
            operators=operators,
            causes=step_causes,
            conditions=step_conditions,
        )
        _with_addopts(model, start, _get(step, "env", "PYTEST_ADDOPTS") or addopts)


def _read_action(
    model: _Model,
    action: str,
    where: _Where,
    line: int,
    causes: _Causes,
    conditions: tuple[_Condition, ...],
) -> None:
    name = action.partition("@")[0].strip()
    if name.startswith(("./", "docker://")):
        model.opaque.append(f"uses {name}")  # a local action or an image: may run anything
        return
    kind = _CHECK_ACTIONS.get(name.lower())
    if not kind and _action_kind(name) in _REMOVABLE:
        # An action this module does not know whose name says it checks: it may run a check.
        model.opaque.append(f"uses {name}")
        return
    if kind:
        tool = f"uses {name}"
        model.checks.append(
            _check(
                _Command(kind, tool, (tool,)),
                where,
                line=line,
                text=f"uses: {action}",
                causes=causes,
                conditions=conditions,
            )
        )


def _action_kind(name: str) -> str:
    """The kind of check an action is by its repository's name: `org/run-tests-action`."""

    parts = name.lower().split("/")
    words = [
        word
        for word in re.split(r"[^a-z0-9]+", parts[1] if len(parts) > 1 else parts[0])
        if word and word not in ("action", "actions", "gh", "github")
    ]
    return _name_kind("-".join(words)) if words else ""


# --- GitLab CI --------------------------------------------------------------------------

# Top-level keys of .gitlab-ci.yml that are no job.
_GITLAB_KEYWORDS = frozenset(
    {
        "after_script",
        "before_script",
        "cache",
        "default",
        "image",
        "include",
        "services",
        "spec",
        "stages",
        "types",
        "variables",
        "workflow",
    }
)
_SKIPPING_WHEN = frozenset({"manual", "never", "on_failure"})


def _gitlab_job(
    name: str, jobs: Mapping[str, _Map], seen: tuple[str, ...] = ()
) -> tuple[dict[str, tuple[int, _Node]], bool]:
    """A job's keys and their lines, with those of the jobs it `extends` (its own win), and
    whether every job it extends is in the file."""

    job = jobs[name]
    keys: dict[str, tuple[int, _Node]] = {}
    known = True
    parents = job.get("extends")
    if parents is not None and (not _texts(parents) or _has_opaque(parents)):
        known = False
    for parent in _texts(parents):
        if parent in jobs and parent not in seen and parent != name:
            inherited, complete = _gitlab_job(parent, jobs, (*seen, name))
            keys.update(inherited)
            known = known and complete
        else:
            known = False  # from an included file
    for key, line, value in job.items:
        if key != "extends":
            keys[key] = (line, value)
    return keys, known


def _rules_skip(node: _Node) -> bool:
    """Whether `rules` can leave a job out: a rule with a condition, or one that says `never`,
    `manual` or `on_failure`."""

    if not isinstance(node, _Seq):
        return True
    for rule in node.items:
        if not isinstance(rule, _Map):
            return True
        if any(rule.get(key) is not None for key in ("if", "changes", "exists")):
            return True
        if _text(rule.get("when")) in _SKIPPING_WHEN:
            return True
    return False


def _gitlab_conditions(keys: Mapping[str, tuple[int, _Node]]) -> tuple[_Condition, ...]:
    out: list[_Condition] = []
    if "rules" in keys and _rules_skip(keys["rules"][1]):
        line, node = keys["rules"]
        out.append(_Condition("job", "rules:", f"rules: {_render(node)}", line))
    for key in ("only", "except"):
        if key in keys:
            line, node = keys[key]
            if key == "only" and sorted(_texts(node)) == ["branches", "tags"]:
                continue  # where a job runs without `only`
            out.append(_Condition("job", f"{key}:", f"{key}: {_render(node)}", line))
    if "when" in keys:
        line, node = keys["when"]
        when = _text(node)
        if when in _SKIPPING_WHEN:
            out.append(_Condition("job", f"when: {when}", f"when: {when}", line))
    return tuple(out)


def _read_gitlab(path: str, text: str) -> _Model:
    model = _Model()
    reader = _Yaml(text)
    root = reader.read()
    if (
        isinstance(root, _Map)
        and [key for key, _line, _value in root.items] == ["spec"]
        and reader.following is not None
    ):
        # A header of inputs: the pipeline is the second document.
        second = _Yaml(text)
        second.pos = reader.following
        root = second.read()
    if not isinstance(root, _Map):
        return model
    model.external = root.get("include") is not None
    jobs = {
        name: node
        for name, _line, node in root.items
        if name not in _GITLAB_KEYWORDS and isinstance(node, _Map)
    }
    for name in jobs:
        if name.startswith("."):
            continue  # a template: it runs as part of the jobs that extend it
        model.containers.add(name)
        keys, known = _gitlab_job(name, jobs)
        if "trigger" in keys:
            model.opaque.append(f"trigger in job {name}")  # a child or another pipeline
            continue
        if not known:
            model.opaque.append(f"extends in job {name}")
        where = _Where(path, "gitlab", name, f"job {name}")
        causes: _Causes = ()
        if "allow_failure" in keys and _is_true(keys["allow_failure"][1]):
            causes = ((keys["allow_failure"][0], "allow_failure: true on the job"),)
        conditions = _gitlab_conditions(keys)
        # `before_script` and `script` run in one shell; `after_script` in another, whose
        # failure does not fail the job.
        for names in (("before_script", "script"), ("after_script",)):
            nodes = [keys[key][1] for key in names if key in keys]
            if any(_has_opaque(node) for node in nodes):
                model.opaque.append(f"{' '.join(names)} in job {name}")
            rows = [row for node in nodes for row in _rows(node)]
            start = len(model.checks)
            _add_script(
                model,
                rows,
                where,
                errexit=True,
                # The runner may run the script with pipefail: no claim on a pipe.
                pipefail=True,
                causes=causes,
                conditions=conditions,
            )
            if names == ("after_script",):
                model.checks[start:] = [
                    replace(
                        check,
                        causes=(
                            (check.line, "in after_script, whose failure does not fail the job"),
                            *check.causes,
                        ),
                    )
                    for check in model.checks[start:]
                ]
    return model


# --- Jenkinsfile ------------------------------------------------------------------------


class _Gtok(NamedTuple):
    """A name, a string or a punctuation mark of a Groovy file."""

    kind: str  # "name", "string" or "mark"
    text: str  # a string's value
    line: int
    at: int  # where it starts in the file
    rows: tuple[tuple[str, int], ...] = ()  # a string's lines, each with its line in the file


_GROOVY_ESCAPES = {"n": "\n", "t": "\t", "r": "\r", "b": "\b", "f": "\f"}


def _groovy_text(raw: str) -> str:
    return re.sub(r"\\(.)", lambda match: _GROOVY_ESCAPES.get(match.group(1), match.group(1)), raw)


def _groovy_tokens(text: str) -> list[_Gtok]:
    """The names, strings and punctuation of a Groovy file, its comments left out."""

    tokens: list[_Gtok] = []
    index, line, size = 0, 1, len(text)
    while index < size:
        ch = text[index]
        if ch == "\n":
            line += 1
            index += 1
        elif ch in " \t\r\f":
            index += 1
        elif text.startswith("//", index):
            end = text.find("\n", index)
            index = size if end < 0 else end
        elif text.startswith("/*", index):
            end = text.find("*/", index + 2)
            if end < 0:
                raise _Unreadable(line, "a comment that never closes")
            line += text.count("\n", index, end)
            index = end + 2
        elif ch in "'\"":
            quote = ch * 3 if text.startswith(ch * 3, index) else ch
            start = end = index + len(quote)
            while not text.startswith(quote, end):
                if end >= size or (len(quote) == 1 and text[end] == "\n"):
                    raise _Unreadable(line, "a string that never closes")
                end += 2 if text[end] == "\\" else 1
            raw = text[start:end]
            rows = tuple(
                (_groovy_text(piece), line + number) for number, piece in enumerate(raw.split("\n"))
            )
            tokens.append(_Gtok("string", "\n".join(row for row, _n in rows), line, index, rows))
            line += raw.count("\n")
            index = end + len(quote)
        elif ch.isalpha() or ch in "_$":
            end = index + 1
            while end < size and (text[end].isalnum() or text[end] in "_$"):
                end += 1
            tokens.append(_Gtok("name", text[index:end], line, index))
            index = end
        else:
            tokens.append(_Gtok("mark", ch, line, index))
            index += 1
    return tokens


def _is_mark(token: _Gtok | None, marks: str) -> bool:
    return token is not None and token.kind == "mark" and token.text in marks


@dataclass
class _Gblock:
    """A `{ ... }` block of a Groovy file: the name it belongs to (`stage`, `when`,
    `catchError`) and its call's arguments."""

    head: str
    args: tuple[_Gtok, ...]
    line: int
    start: int
    end: int = 0
    children: list[_Gblock] = field(default_factory=list)


def _block_head(tokens: Sequence[_Gtok], index: int) -> tuple[str, tuple[_Gtok, ...]]:
    """What the block opened at `index` belongs to: `stage('Test') {` to stage, with its
    arguments; `when {` to when."""

    before = tokens[index - 1] if index else None
    if before is not None and before.kind == "name":
        return before.text, ()
    if not _is_mark(before, ")"):
        return "", ()
    depth, at = 0, index - 1
    while at >= 0:
        if _is_mark(tokens[at], ")"):
            depth += 1
        elif _is_mark(tokens[at], "("):
            depth -= 1
            if depth == 0:
                break
        at -= 1
    name = tokens[at - 1] if at > 0 and tokens[at - 1].kind == "name" else None
    return (name.text if name else ""), tuple(tokens[at + 1 : index - 1])


def _named_args(tokens: Sequence[_Gtok]) -> dict[str, _Gtok]:
    """The `key: value` arguments whose value is one name or one string."""

    out: dict[str, _Gtok] = {}
    for at in range(len(tokens) - 2):
        name, colon, value = tokens[at], tokens[at + 1], tokens[at + 2]
        following = tokens[at + 3] if at + 3 < len(tokens) else None
        if (
            name.kind == "name"
            and _is_mark(colon, ":")
            and (following is None or _is_mark(following, ","))
        ):
            out[name.text] = value
    return out


def _step_arguments(tokens: Sequence[_Gtok], index: int) -> tuple[_Gtok, ...] | None:
    """The arguments of the step whose name is at `index` (`sh 'make test'`,
    `sh(script: 'make test', returnStatus: true)`), or None when the name is no call."""

    following = tokens[index + 1] if index + 1 < len(tokens) else None
    if following is None:
        return None
    if _is_mark(following, "("):
        depth, at = 0, index + 1
        while at < len(tokens):
            if _is_mark(tokens[at], "("):
                depth += 1
            elif _is_mark(tokens[at], ")"):
                depth -= 1
                if depth == 0:
                    break
            at += 1
        return tuple(tokens[index + 2 : at])
    named = following.kind == "name" and _is_mark(
        tokens[index + 2] if index + 2 < len(tokens) else None, ":"
    )
    if following.kind != "string" and not named:
        return None
    # Without parentheses: arguments up to the first that is not followed by a comma.
    at = index + 1
    while at < len(tokens):
        if tokens[at].kind == "name" and _is_mark(
            tokens[at + 1] if at + 1 < len(tokens) else None, ":"
        ):
            at += 2
        at += 1
        if not _is_mark(tokens[at] if at < len(tokens) else None, ","):
            break
        at += 1
    end = min(at, len(tokens))
    if end < len(tokens) and _is_mark(tokens[end], "+.["):
        end += 1  # `sh 'pytest ' + options`: the script is an expression
    return tuple(tokens[index + 1 : end])


def _step_script(args: Sequence[_Gtok]) -> _Gtok | None:
    """The script a step runs, when it is one string written out."""

    named = _named_args(args)
    if "script" in named:
        value = named["script"]
        return value if value.kind == "string" else None
    if args and args[0].kind == "string" and (len(args) == 1 or _is_mark(args[1], ",")):
        return args[0]
    return None


# The steps that run a script, and whether it is a POSIX shell script.
_JENKINS_STEPS = {"sh": True, "bat": False, "powershell": False, "pwsh": False}


def _first_string(block: _Gblock) -> str:
    return next((token.text for token in block.args if token.kind == "string"), "")


def _read_jenkins(path: str, text: str) -> _Model:
    model = _Model()
    tokens = _groovy_tokens(text)
    stack = [_Gblock("", (), 1, 0)]
    steps: list[tuple[tuple[_Gblock, ...], int, tuple[_Gtok, ...]]] = []
    for index, token in enumerate(tokens):
        if _is_mark(token, "{"):
            head, args = _block_head(tokens, index)
            block = _Gblock(head, args, token.line, token.at)
            stack[-1].children.append(block)
            stack.append(block)
            if head == "stage" and _first_string(block):
                model.containers.add(_first_string(block))
        elif _is_mark(token, "}"):
            if len(stack) == 1:
                raise _Unreadable(token.line, "a brace that closes nothing")
            stack.pop().end = token.at + 1
        elif token.kind == "name" and token.text in _JENKINS_STEPS:
            call = _step_arguments(tokens, index)
            if call is not None:
                steps.append((tuple(stack), index, call))
        elif token.kind == "name" and token.text in ("Library", "library", "load"):
            # `@Library('ci') _`, `library 'ci'`, `load 'ci/steps.groovy'`: steps from elsewhere.
            before = tokens[index - 1] if index else None
            model.external = model.external or (
                _is_mark(before, "@")
                if token.text == "Library"
                else bool(_step_arguments(tokens, index))
            )
    if len(stack) > 1:
        raise _Unreadable(stack[-1].line, "a brace that never closes")
    for blocks, index, args in steps:
        _read_jenkins_step(model, path, text, tokens, blocks, index, args)
    return model


def _read_jenkins_step(
    model: _Model,
    path: str,
    text: str,
    tokens: Sequence[_Gtok],
    blocks: Sequence[_Gblock],
    index: int,
    args: Sequence[_Gtok],
) -> None:
    step = tokens[index]
    stage = next((block for block in reversed(blocks) if block.head == "stage"), None)
    title = _first_string(stage) if stage is not None else ""
    folder = ""
    for block in blocks:
        if block.head == "dir" and _first_string(block):
            folder = _join(folder, _first_string(block))
    where = _Where(
        path, "jenkins", title or "pipeline", f"stage {title}" if title else "pipeline", folder
    )
    causes: list[tuple[int, str]] = []
    for block in blocks:
        result = _named_args(block.args).get("buildResult") if block.head == "catchError" else None
        if result is not None and result.text == "SUCCESS":
            causes.append((block.line, "catchError(buildResult: 'SUCCESS')"))
    status = _named_args(args).get("returnStatus")
    prior = tokens[index - 1] if index else None
    used = _is_mark(prior, "=(!,:?") or (prior is not None and prior.text == "return")
    if status is not None and status.text == "true" and not used:
        causes.append((step.line, "returnStatus: true, and the status is not read"))
    conditions = tuple(
        _Condition("stage", "when", f"when {_one_line(text[child.start : child.end])}", child.line)
        for child in (stage.children if stage is not None else ())
        if child.head == "when"
    )
    script = _step_script(args)
    if script is None:
        model.opaque.append(f"{step.text} in {where.place}")
        return
    rows = list(script.rows)
    errexit, pipefail, operators = True, False, _JENKINS_STEPS[step.text]  # `sh -xe`
    first = next((row.strip() for row, _line in rows if row.strip()), "")
    if operators and first.startswith("#!"):
        words = first[2:].split()
        if words and _base(words[0]) == "env":
            words = words[1:]
        if not words or _base(words[0]) not in _SHELLS:
            model.opaque.append(f"{step.text} in {where.place}")
            return
        errexit, pipefail = _shell_flags(words[1:])
    _add_script(
        model,
        rows,
        where,
        errexit=errexit,
        pipefail=pipefail,
        operators=operators,
        causes=tuple(causes),
        conditions=conditions,
    )


# --- Makefile ---------------------------------------------------------------------------

_MAKE_ASSIGNMENT = re.compile(
    r"(?:(?:export|override|private)\s+)*([^\s:#=?+!()$]+)\s*(:::=|::=|:=|\?=|\+=|!=|=)(.*)",
    re.DOTALL,
)
_MAKE_RULE = re.compile(r"([^:=#]+?)\s*::?(?!=)(.*)", re.DOTALL)
_MAKE_CONDITIONAL = re.compile(r"(?:ifeq|ifneq|ifdef|ifndef|else|endif)\b")
_MAKE_PREFIX = re.compile(r"[@+\-\s]*")


def _make_lines(text: str) -> list[tuple[str, int, bool]]:
    """The logical lines of a Makefile: (text, its first line, whether it is a recipe line).
    A backslash at the end of a line joins the next one."""

    lines = text.replace("\r\n", "\n").split("\n")
    out: list[tuple[str, int, bool]] = []
    index = 0
    while index < len(lines):
        first, current = index, lines[index]
        recipe = current.startswith("\t")
        while current.endswith("\\") and index + 1 < len(lines):
            index += 1
            following = lines[index]
            if recipe:
                # The shell reads the backslash and the line break; make drops the tab.
                current += "\n" + following.removeprefix("\t")
            else:
                current = current[:-1] + " " + following.strip()
        out.append((current[1:] if recipe else current, first + 1, recipe))
        index += 1
    return out


def _make_expand(text: str, variables: Mapping[str, str], target: str, depth: int = 0) -> str:
    """`text` with the Makefile's own variables expanded (`$(PYTEST_FLAGS)`), `$$` as `$` and
    `$@` as the target; a variable it does not define stays as it is written."""

    out: list[str] = []
    index = 0
    while index < len(text):
        ch = text[index]
        if ch != "$" or index + 1 >= len(text):
            out.append(ch)
            index += 1
            continue
        following = text[index + 1]
        if following in "({":
            closer = ")" if following == "(" else "}"
            level, end = 0, index + 1
            while end < len(text):
                if text[end] == following:
                    level += 1
                elif text[end] == closer:
                    level -= 1
                    if level == 0:
                        break
                end += 1
            name = text[index + 2 : end]
            if name in variables and depth < 10:
                out.append(_make_expand(variables[name], variables, target, depth + 1))
            else:
                out.append(text[index : end + 1])
            index = end + 1
            continue
        out.append({"$": "$", "@": target}.get(following, text[index : index + 2]))
        index += 2
    return "".join(out)


def _read_make(path: str, text: str) -> _Model:
    model = _Model()
    variables: dict[str, str] = {}
    recipes: dict[str, list[tuple[str, int]]] = {}
    ignored: dict[str, int] = {}  # target ("" for every one) -> the line of its `.IGNORE`
    oneshell = False
    current: list[str] = []
    in_define = False
    for body, number, recipe in _make_lines(text):
        if in_define:
            in_define = body.strip() != "endef"
            continue
        if recipe and current:
            for target in current:
                recipes[target].append((body, number))
            continue
        line = re.split(r"(?<!\\)#", body, maxsplit=1)[0].strip()
        if not line or _MAKE_CONDITIONAL.match(line):
            continue  # a blank line, a comment or a conditional does not end a recipe
        if re.match(r"define\b", line):
            in_define, current = True, []
            continue
        assignment = _MAKE_ASSIGNMENT.fullmatch(line)
        if assignment:
            name, operator, value = assignment.groups()
            if operator == "?=":
                variables.setdefault(name, value.strip())
            elif operator == "+=":
                variables[name] = f"{variables.get(name, '')} {value.strip()}".strip()
            elif operator == "!=":
                variables.pop(name, None)  # a command's output: not known here
            else:
                variables[name] = value.strip()
            current = []
            continue
        rule = _MAKE_RULE.fullmatch(line)
        current = []
        if rule is None:
            continue  # a directive: include, export, vpath
        targets = rule.group(1).split()
        prerequisites, _semicolon, inline = rule.group(2).partition(";")
        if "=" in prerequisites or any("%" in target for target in targets):
            continue  # a target's own variable, or a pattern rule
        if ".IGNORE" in targets:
            for name in prerequisites.split() or [""]:
                ignored[name] = number
        oneshell = oneshell or ".ONESHELL" in targets
        current = [target for target in targets if not target.startswith(".")]
        for target in current:
            model.containers.add(target)
            recipes.setdefault(target, [])
            if inline.strip():
                recipes[target].append((inline.strip(), number))
    errexit, pipefail = _shell_flags(_words(variables.get(".SHELLFLAGS", "")))
    shell = _words(_make_expand(variables.get("SHELL", "sh"), variables, ""))
    operators = bool(shell) and _canonical(_base(shell[0])) in _SHELLS
    for target, lines in recipes.items():
        where = _Where(path, "make", target, f"target {target}")
        rows: list[tuple[str, int]] = []
        first: _Causes = ()
        for body, number in lines:
            prefix = _MAKE_PREFIX.match(body)
            command = body[prefix.end() if prefix else 0 :]
            causes: _Causes = ((number, "- prefix"),) if prefix and "-" in prefix.group(0) else ()
            causes += tuple((ignored[name], ".IGNORE") for name in (target, "") if name in ignored)
            expanded = _make_expand(command, variables, target)
            if oneshell:
                rows.append((expanded, number))
                first = first or causes
                continue
            start = len(model.checks)
            _add_script(
                model,
                [(expanded, number)],
                where,
                errexit=errexit,
                pipefail=pipefail,
                operators=operators,
                causes=causes,
            )
            if prefix and "-" in prefix.group(0):
                # The evidence shows the prefix that ignores the failure.
                model.checks[start:] = [
                    replace(check, text=f"-{check.text}") for check in model.checks[start:]
                ]
        if rows:
            # `.ONESHELL`: the whole recipe is one script, its first line's prefix for all.
            _add_script(
                model,
                rows,
                where,
                errexit=errexit,
                pipefail=pipefail,
                operators=operators,
                causes=first,
            )
    return model


# --- package.json -----------------------------------------------------------------------

_JSON_ATOM = re.compile(r"-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?|true|false|null")
_JSON_STRING = re.compile(r'"(?:[^"\\\n]|\\.)*"')


class _Json:
    """A reader of JSON that keeps the line of every value, in the YAML reader's nodes."""

    def __init__(self, text: str) -> None:
        self.text = text
        self.at = 0
        self.line = 1

    def fail(self, reason: str) -> NoReturn:
        raise _Unreadable(self.line, reason)

    def space(self) -> str:
        """The next character that is not white space ("" at the end)."""

        while self.at < len(self.text) and self.text[self.at] in " \t\r\n\ufeff":
            if self.text[self.at] == "\n":
                self.line += 1
            self.at += 1
        return self.text[self.at : self.at + 1]

    def read(self) -> _Node:
        node = self.value()
        if self.space():
            self.fail("text after the document")
        return node

    def value(self) -> _Node:
        ch = self.space()
        line = self.line
        if ch == '"':
            return _Scalar(self.string(), line)
        if ch not in ("{", "["):
            match = _JSON_ATOM.match(self.text, self.at)
            if match is None:
                self.fail("a value this reader does not know")
            self.at = match.end()
            return _Scalar(match.group(0), line)
        self.at += 1
        closer = "}" if ch == "{" else "]"
        pairs: dict[str, tuple[int, _Node]] = {}
        items: list[_Node] = []
        if self.space() == closer:
            self.at += 1
        else:
            while True:
                if ch == "{":
                    if self.space() != '"':
                        self.fail("a key that is not a string")
                    key_line, key = self.line, self.string()
                    if self.space() != ":":
                        self.fail("a key without its value")
                    self.at += 1
                    pairs[key] = (key_line, self.value())
                else:
                    items.append(self.value())
                following = self.space()
                self.at += 1
                if following == closer:
                    break
                if following != ",":
                    self.fail("a comma that is missing")
        if ch == "[":
            return _Seq(tuple(items), line)
        return _Map(tuple((key, number, node) for key, (number, node) in pairs.items()), line)

    def string(self) -> str:
        match = _JSON_STRING.match(self.text, self.at)
        if match is None:
            self.fail("a string that does not end")
        self.at = match.end()
        try:
            value = json.loads(match.group(0))
        except ValueError:
            self.fail("a string with an escape JSON does not have")
        return str(value)


def _read_package(path: str, text: str) -> _Model:
    model = _Model()
    root = _Json(text).read()
    scripts = root.get("scripts") if isinstance(root, _Map) else None
    if not isinstance(scripts, _Map):
        return model
    for name, line, value in scripts.items:
        model.containers.add(name)
        if isinstance(value, _Scalar):
            # npm runs a script with `sh -c`: no errexit, no pipefail.
            where = _Where(path, "package", name, f"script {name}")
            _add_script(model, [(value.text, line)], where, errexit=False, pipefail=False)
    return model


# --- tox.ini ----------------------------------------------------------------------------

_IniSection = dict[str, tuple[int, list[tuple[str, int]]]]
_TOX_FACTOR = re.compile(r"([\w.!{},-]+):\s+(.*)", re.DOTALL)


def _ini(text: str) -> dict[str, _IniSection]:
    """The sections of an INI file: each key's line and its value's lines, each with its line
    in the file; comment lines left out."""

    sections: dict[str, _IniSection] = {}
    section: _IniSection | None = None
    key = ""
    for number, raw in enumerate(text.replace("\r\n", "\n").split("\n"), start=1):
        stripped = raw.strip()
        if not stripped or stripped[0] in "#;":
            continue
        if raw[0] in " \t":
            if section is not None and key in section:
                section[key][1].append((stripped, number))
            continue
        if stripped.startswith("[") and stripped.endswith("]"):
            section = sections.setdefault(stripped[1:-1].strip(), {})
            key = ""
            continue
        cuts = [index for index in (stripped.find("="), stripped.find(":")) if index > 0]
        if section is None or not cuts:
            key = ""
            continue
        key = stripped[: min(cuts)].strip()
        value = stripped[min(cuts) + 1 :].strip()
        section[key] = (number, [(value, number)] if value else [])
    return sections


def _braces(text: str) -> list[str]:
    """`py{311,312}-lint` as `py311-lint` and `py312-lint`."""

    match = re.search(r"\{([^{}]*)\}", text)
    if match is None:
        return [text]
    head, tail = text[: match.start()], text[match.end() :]
    return [
        name for part in match.group(1).split(",") for name in _braces(head + part.strip() + tail)
    ]


def _names(rows: Iterable[tuple[str, int]]) -> list[str]:
    """The names of a tox list (`py{311,312}, lint`), its braces expanded."""

    names: list[str] = []
    for text, _line in rows:
        depth, start = 0, 0
        for index, ch in enumerate(text + ","):
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
            elif ch in ", " and depth == 0:
                if text[start:index].strip():
                    names += _braces(text[start:index].strip())
                start = index + 1
    return names


def _factors_match(expression: str, env: str) -> bool:
    """Whether a tox factor condition (`py311,py312`, `py311-django`, `!lint`) holds for
    `env`."""

    factors = set(env.split("-"))
    return any(
        all(
            (name[1:] not in factors) if name.startswith("!") else (name in factors)
            for name in alternative.split("-")
            if name
        )
        for alternative in _names([(expression, 0)])
    )


def _tox_commands(rows: Sequence[tuple[str, int]]) -> list[tuple[str, int]]:
    """A tox command list, one command each, a backslash at the end joining the next line."""

    out: list[tuple[str, int]] = []
    pending, first = "", 0
    for text, number in rows:
        if not pending:
            first = number
        pending = f"{pending} {text}" if pending else text
        if pending.endswith("\\"):
            pending = pending[:-1].rstrip()
            continue
        out.append((pending, first))
        pending = ""
    if pending:
        out.append((pending, first))
    return out


def _read_tox(path: str, text: str) -> _Model:
    model = _Model()
    sections = _ini(text)
    base = sections.get("testenv", {})
    own: dict[str, _IniSection] = {}
    for name, section in sections.items():
        if name.startswith("testenv:"):
            for env in _braces(name.partition(":")[2].strip()):
                own[env] = section
    listed = sections.get("tox", {})
    envs = _names((listed.get("env_list") or listed.get("envlist") or (0, []))[1]) + list(own)
    if not envs and "testenv" in sections:
        envs = ["py"]
    for env in dict.fromkeys(envs):
        model.containers.add(env)
        section = own.get(env, {})
        where = _Where(path, "tox", env, f"env {env}")
        outcome = section.get("ignore_outcome") or base.get("ignore_outcome")
        causes: _Causes = ()
        if outcome is not None and " ".join(t for t, _n in outcome[1]).lower() == "true":
            causes = ((outcome[0], "ignore_outcome = true"),)
        for key in ("commands_pre", "commands"):
            entry = section.get(key) or base.get(key)
            for command, number in _tox_commands(entry[1] if entry else []):
                factor = _TOX_FACTOR.fullmatch(command)
                if factor:
                    if not _factors_match(factor.group(1), env):
                        continue
                    command = factor.group(2)
                ignored = command.startswith("-")
                _add_command(
                    model,
                    # tox runs a command itself, not with a shell.
                    _words(command[1:] if ignored else command),
                    where,
                    line=number,
                    text=command,
                    causes=((number, "- prefix"), *causes) if ignored else causes,
                )
    return model


# --- noxfile.py -------------------------------------------------------------------------


def _session_name(function: ast.FunctionDef | ast.AsyncFunctionDef) -> str | None:
    """The name of the nox session a function is, or None when it is none."""

    for decorator in function.decorator_list:
        target = decorator.func if isinstance(decorator, ast.Call) else decorator
        if ast.unparse(target) not in ("nox.session", "session"):
            continue
        for keyword in decorator.keywords if isinstance(decorator, ast.Call) else ():
            value = keyword.value
            if keyword.arg == "name" and isinstance(value, ast.Constant):
                return str(value.value)
        return function.name
    return None


def _session_calls(nodes: Iterable[ast.AST], session: str) -> Iterator[ast.Call]:
    """The `session.run(...)` calls in `nodes`, outside the functions defined there."""

    for node in nodes:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
            continue
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr in ("run", "run_always")
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == session
        ):
            yield node
        yield from _session_calls(ast.iter_child_nodes(node), session)


def _success_codes(call: ast.Call, source: str) -> _Causes:
    """`success_codes=[0, 1]`: exit code 1, the code of a failing check, counts as success."""

    for keyword in call.keywords:
        value = keyword.value
        if keyword.arg != "success_codes" or not isinstance(value, (ast.List, ast.Tuple, ast.Set)):
            continue
        codes = {item.value for item in value.elts if isinstance(item, ast.Constant)}
        if 1 in codes:
            return ((value.lineno, f"success_codes={ast.get_source_segment(source, value)}"),)
    return ()


def _read_nox(path: str, text: str) -> _Model:
    try:
        with warnings.catch_warnings():
            # The project's own warnings (an invalid escape) are not this report's to print.
            warnings.simplefilter("ignore", SyntaxWarning)
            tree = ast.parse(text)
    except SyntaxError as exc:
        raise _Unreadable(exc.lineno or 1, "Python that does not parse") from None
    model = _Model()
    for node in tree.body:
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        name = _session_name(node)
        if name is None:
            continue
        model.containers.add(name)
        where = _Where(path, "nox", name, f"session {name}")
        session = node.args.args[0].arg if node.args.args else "session"
        for call in _session_calls(node.body, session):
            words = [
                arg.value
                if isinstance(arg, ast.Constant) and isinstance(arg.value, str)
                else "$ARG"
                for arg in call.args
            ]
            if not words or words[0] == "$ARG":
                model.opaque.append(f"session.run in session {name}")
                continue
            _add_command(
                model,
                words,
                where,
                line=call.lineno,
                text=_one_line(ast.get_source_segment(text, call) or ""),
                causes=_success_codes(call, text),
            )
    return model


_READERS: dict[str, Callable[[str, str], _Model]] = {
    "workflow": _read_workflow,
    "gitlab": _read_gitlab,
    "jenkins": _read_jenkins,
    "make": _read_make,
    "package": _read_package,
    "tox": _read_tox,
    "nox": _read_nox,
}


def _read(kind: str, path: str, text: str) -> _Model:
    try:
        return _READERS[kind](path, text)
    except RecursionError:
        raise _Unreadable(1, "nesting deeper than this reader follows") from None
    except (ValueError, IndexError, KeyError, TypeError, AttributeError):
        # A construct the reader does not follow: what CI runs is not known, and the rest
        # of `verify change` still runs.
        raise _Unreadable(1, "a construct this reader does not follow") from None


# --- what the change weakens ------------------------------------------------------------

# The kinds of check whose removal, or a condition on which, weakens CI.
_REMOVABLE = frozenset({TESTS, LINTER, TYPES, CHECKS})
# Files that name their checks for CI to run (a target, a script, an environment, a session):
# CI that runs one that is gone fails, so a check is removed only from one that is still there.
_TASK_FILES = frozenset({"make", "package", "tox", "nox"})


class _Evidence(NamedTuple):
    code: str
    path: str
    line: int
    what: str
    before: str
    after: str
    at: int = 0  # the line of the check it is about: items on one line read in file order


@dataclass
class _Side:
    """One file of the change, as CI reads it before and after the change."""

    file: ChangedFile
    old_kind: str
    new_kind: str
    before: _Model | None
    after: _Model | None
    gone: str  # what a check that is no longer there became


def _checks(model: _Model | None) -> list[_Check]:
    return list(model.checks) if model is not None else []


def _side(file: ChangedFile, evidence: list[_Evidence]) -> _Side | None:
    old_kind = _kind(file.old_path) if file.before is not None else ""
    new_kind = _kind(file.path) if file.after is not None else ""
    before = after = None
    if old_kind and file.before is not None:
        try:
            before = _read(old_kind, file.old_path, file.before)
        except _Unreadable:
            return None  # what CI ran before is not known: nothing is blamed on the change
    if new_kind and file.after is not None:
        try:
            after = _read(new_kind, file.path, file.after)
        except _Unreadable as exc:
            if before is not None and before.checks:
                evidence.append(
                    _Evidence(
                        NOT_READ,
                        file.path,
                        exc.line,
                        f"the file can no longer be read ({exc.reason})",
                        "(read)",
                        "(not readable)",
                    )
                )
            return None
    if before is None and after is None:
        return None
    if after is not None:
        gone = "(removed)"
    elif file.path == file.old_path:
        gone = "(file deleted)"
    else:
        gone = f"(moved to {file.path}, where CI does not read it)"
    return _Side(file, old_kind, new_kind, before, after, gone)


# The files that are CI themselves, not tasks CI calls: a check moves between them (from
# GitLab to GitHub Actions) and stays the same check.
_PIPELINES = frozenset({"workflow", "gitlab", "jenkins"})


def _group(kind: str) -> str:
    return "pipeline" if kind in _PIPELINES else kind


def _same_place(new: _Check, old: _Check) -> bool:
    """Whether `new` runs where `old` ran: in the same kind of CI, in the same folder. A folder
    only CI knows (`cd "$DIR"`) may be any, so it is never called another one."""

    if _group(new.file_kind) != _group(old.file_kind):
        return False
    return new.directory == old.directory or _unknown(new.directory) or _unknown(old.directory)


def _match(old: _Check, new: _Check) -> int:
    """How well `new` stands for `old`: 0 when it is another check."""

    if new.family != old.family or not _same_place(new, old):
        return 0
    if new.key == old.key:
        return 4
    before, after = old.scope, new.scope
    if before is None or after is None or before == after:
        return 3
    if _within(before, after, old.runner) or _within(after, before, old.runner):
        return 2
    return 0  # both name the tests they run, and they are other tests


def _identity(check: _Check, same: bool) -> tuple[str, ...]:
    """What makes two checks the same check outright: the command, its folder, the kind of CI
    file and, when `same`, its job, target or script."""

    return (
        check.container if same else "",
        _group(check.file_kind),
        check.directory,
        check.family,
        *check.key,
    )


def _pair(
    old: list[_Check], new: list[_Check], *, by_container: bool
) -> tuple[list[tuple[_Check, _Check]], list[_Check], list[_Check]]:
    """The checks of `old` and `new` that are the same check (best matches first, those in the
    same job, target or script before others), and those left over on each side."""

    pairs: list[tuple[_Check, _Check]] = []
    for same in (True, False) if by_container else (False,):
        taken_old: set[int] = set()
        taken_new: set[int] = set()
        # The same command in the same place first, found without comparing every check with
        # every other: most of a file is what it was, and a file may run thousands of checks.
        identical: dict[tuple[str, ...], list[int]] = {}
        for j, after in enumerate(new):
            identical.setdefault(_identity(after, same), []).append(j)
        for i, before in enumerate(old):
            for j in identical.get(_identity(before, same), []):
                # A check moved to another file is the same check only where it runs as often.
                if j not in taken_new and (by_container or new[j].reach >= before.reach):
                    taken_old.add(i)
                    taken_new.add(j)
                    pairs.append((before, new[j]))
                    break
        scored = sorted(
            (-score, i, j)
            for i, before in enumerate(old)
            if i not in taken_old
            for j, after in enumerate(new)
            if j not in taken_new
            and (not same or after.container == before.container)
            and (by_container or after.reach >= before.reach)
            and (score := _match(before, after))
        )
        for _score, i, j in scored:
            if i not in taken_old and j not in taken_new:
                taken_old.add(i)
                taken_new.add(j)
                pairs.append((old[i], new[j]))
        old = [check for i, check in enumerate(old) if i not in taken_old]
        new = [check for j, check in enumerate(new) if j not in taken_new]
    return pairs, old, new


def _now_ignored(old: _Check, new: _Check) -> list[_Evidence]:
    if old.causes or not new.causes:
        return []  # a check that ignored its failure before is not the change's
    subject, ignores, _runs = _SUBJECTS[new.kind]
    return [
        _Evidence(
            FAILURE_IGNORED,
            new.path,
            line,
            f"{subject} now {ignores} failure ({why})",
            old.text,
            new.text,
            new.line,
        )
        for line, why in new.causes
    ]


def _terms(condition: _Condition) -> frozenset[str]:
    """The parts an `if:` joins with `&&`, each with its white space made single."""

    expression = _expression(condition.text.partition(":")[2])
    terms: list[str] = []
    depth, quote, start = 0, "", 0
    for index, ch in enumerate(expression):
        if quote:
            quote = "" if ch == quote else quote
        elif ch in "'\"":
            quote = ch
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        elif depth == 0 and expression.startswith("&&", index) and index >= start:
            terms.append(expression[start:index])
            start = index + 2
    terms.append(expression[start:])
    return frozenset(" ".join(term.split()) for term in terms if term.strip())


def _now_skippable(old: _Check, new: _Check) -> list[_Evidence]:
    if new.kind not in _REMOVABLE:
        return []
    subject = _SUBJECTS[new.kind][0]
    known = {condition.text for condition in old.conditions}
    out: list[_Evidence] = []
    for condition in new.conditions:
        if condition.text in known:
            continue
        base = condition.keyword.split(" ", 1)[0]
        same = [
            earlier
            for earlier in old.conditions
            if earlier.level == condition.level and earlier.keyword.split(" ", 1)[0] == base
        ]
        before = "(none)"
        if same:
            # A condition that was there and changed: only one that gained a term is narrower.
            narrower = [
                earlier.text
                for earlier in same
                if base == "if:" and _terms(earlier) < _terms(condition)
            ]
            if not narrower:
                continue
            before = narrower[0]
        out.append(
            _Evidence(
                CONDITION_ADDED,
                new.path,
                condition.line,
                f"{subject} can now be skipped ({condition.keyword} on the {condition.level})",
                before,
                condition.text,
                new.line,
            )
        )
    return out


def _now_deselected(old: _Check, new: _Check) -> list[_Evidence]:
    if new.kind != TESTS or not new.runner or new.runner != old.runner:
        return []
    whats = [
        f"the test command gained {item}"
        for item in _gained(
            _deselected(old.runner, old.tool, old.args), _deselected(new.runner, new.tool, new.args)
        )
    ]
    before, after = old.scope, new.scope
    if before is not None and after is not None and _narrowed(before, after, new.runner):
        whats.append(f"the test command now runs only {', '.join(after)}")
    return [
        _Evidence(TESTS_DESELECTED, new.path, new.line, what, old.text, new.text, new.line)
        for what in whats
    ]


def _not_weaker(new: _Check, old: _Check) -> bool:
    """Whether `new` fails CI whenever `old` did: no failure it ignores, started by as much, no
    condition more (compared in the same kind of file only: GitLab's `rules` and a workflow's
    `if:` say things differently)."""

    if (new.causes and not old.causes) or new.reach < old.reach:
        return False
    if new.file_kind != old.file_kind:
        return True
    return not {c.text for c in new.conditions} - {c.text for c in old.conditions}


def _covers(new: _Check, old: _Check) -> bool:
    """Whether `new` runs what `old` ran, as strictly."""

    if new.family != old.family or not _same_place(new, old):
        return False
    before, after = old.scope, new.scope
    in_scope = before is None or after is None or _within(before, after, old.runner)
    return in_scope and _not_weaker(new, old)


def _replaces(new: _Check, old: _Check) -> bool:
    """Whether a check the change adds stands for one it removes: the same kind of check by
    another tool (`make test` for `pytest`), or the same tool on as much."""

    if new.family == old.family:
        return _covers(new, old)
    return _same_place(new, old) and new.kind in (old.kind, CHECKS) and _not_weaker(new, old)


def _removed(
    sides: Sequence[_Side],
    loose_old: Sequence[_Check],
    loose_new: Sequence[_Check],
    others: Callable[[], Iterable[tuple[str, str]]] | None,
) -> list[_Evidence]:
    candidates = [check for check in loose_old if check.kind in _REMOVABLE]
    if not candidates:
        return []
    by_path = {side.file.old_path: side for side in sides if side.before is not None}
    # Whether the change adds a command of unknown content to CI: it may run the check that is
    # gone (a target, script, environment or session only its own file runs).
    unknown = _adds_unknown([side for side in sides if _PIPELINES & {side.old_kind, side.new_kind}])
    cached: list[_Check] | None = None

    def untouched() -> list[_Check]:
        nonlocal cached
        if cached is None:
            cached = []
            for path, text in others() if others is not None else ():
                kind = _kind(path)
                if kind in _PIPELINES:
                    try:
                        cached += _read(kind, path, text).checks
                    except _Unreadable:
                        continue
        return cached

    # The checks the change adds, by file, job (target, script) and tool: where a check that
    # is gone may run now.
    added: dict[tuple[str, str, str], list[_Check]] = {}
    for new in loose_new:
        added.setdefault((new.path, new.container, new.family), []).append(new)
    out: list[_Evidence] = []
    for check in candidates:
        side = by_path[check.path]
        if (check.file_kind in _PIPELINES and unknown) or (
            side.after is not None and side.after.external
        ):
            continue
        if check.file_kind in _TASK_FILES:
            # Only the same file runs its target, script, environment or session.
            if side.after is None or check.container not in side.after.containers:
                continue
            if _adds_unknown([side]):
                continue
            if any(_covers(new, check) for new in side.after.checks) or any(
                _replaces(new, check) for new in loose_new if new.path == side.file.path
            ):
                continue
        elif (
            any(_covers(new, check) for side_ in sides for new in _checks(side_.after))
            or any(_replaces(new, check) for new in loose_new)
            or any(_covers(new, check) for new in untouched())
        ):
            continue
        subject, _ignores, runs = _SUBJECTS[check.kind]
        what, after = f"{subject} no longer {runs} ({check.place})", side.gone
        # Still written there, after an `exit` that ends its script first.
        late = [
            (new, line, text)
            for new, line, text in (side.after.unreached if side.after is not None else ())
            if new.container == check.container and _match(check, new)
        ]
        # The same tool still runs there, in another folder or on other paths: say where.
        moved = added.get((side.file.path, check.container, check.family), [])
        if late:
            new, line, text = late[0]
            after = f"{new.text} (line {new.line}, after {text} at line {line})"
        elif moved and moved[0].directory != check.directory:
            what = f"{subject} no longer {runs} in {check.directory or '.'} ({check.place})"
            after = f"{moved[0].text} (in {moved[0].directory or '.'})"
        elif moved:
            where = ", ".join(check.scope or ())
            what = f"{subject} no longer {runs} on {where} ({check.place})"
            after = moved[0].text
        out.append(
            _Evidence(CHECK_REMOVED, check.path, check.line, what, check.text, after, check.line)
        )
    return out


def _opaque(model: _Model | None) -> list[str]:
    return list(model.opaque) if model is not None else []


def _adds_unknown(sides: Sequence[_Side]) -> bool:
    """Whether these files gain a command of unknown content, which may run any check."""

    before = Counter(mark for side in sides for mark in _opaque(side.before))
    after = Counter(mark for side in sides for mark in _opaque(side.after))
    return bool(after - before)


# --- when a workflow runs ---------------------------------------------------------------

_PULL_REQUESTS = ("pull_request", "pull_request_target")
# Filters that run the workflow only for what they name, and filters that leave out what
# they name.
_INCLUDING = ("branches", "paths", "tags")
_EXCLUDING = ("branches-ignore", "paths-ignore", "tags-ignore")
# The pull request activity a workflow runs on without `types`.
_DEFAULT_TYPES = frozenset({"opened", "synchronize", "reopened"})


def _events(on: _Node | None) -> dict[str, _Node | None]:
    if isinstance(on, _Map):
        return {name: value for name, _line, value in on.items}
    return dict.fromkeys(_texts(on))


def _filters(node: _Node | None) -> dict[str, tuple[int, list[str]]]:
    if not isinstance(node, _Map):
        return {}
    return {name: (line, _texts(value)) for name, line, value in node.items}


def _limits(event: str, old: _Node | None, new: _Node | None) -> list[tuple[int, str]]:
    """The filters by which `event` now starts the workflow for less than before: their lines
    and names."""

    before, after = _filters(old), _filters(new)
    out: list[tuple[int, str]] = []
    for name in _INCLUDING:
        if name == "tags" and "branches" in after:
            continue  # tags run as well as the branches
        if name in after and (name not in before or set(before[name][1]) - set(after[name][1])):
            out.append((after[name][0], name))
    for name in _EXCLUDING:
        if name in after and set(after[name][1]) - set(before.get(name, (0, []))[1]):
            out.append((after[name][0], name))
    if event in _PULL_REQUESTS and "types" in after:
        types = set(before["types"][1]) if "types" in before else set(_DEFAULT_TYPES)
        if types - set(after["types"][1]):
            out.append((after["types"][0], "types"))
    return out


def _trigger_limits(path: str, before: _Model, after: _Model) -> list[_Evidence]:
    """How the change narrows when a workflow that runs checks starts: on pull requests, or
    on pushes for a workflow that does not run on pull requests."""

    old, new = _events(before.on), _events(after.on)
    watched = [event for event in _PULL_REQUESTS if event in old] or (
        ["push"] if "push" in old else []
    )
    if not watched:
        return []
    if not any(event in new for event in (*watched, *_PULL_REQUESTS)):
        gone = sorted(e for e in (*_PULL_REQUESTS, "push") if e in old and e not in new)
        return [
            _Evidence(
                TRIGGER_NARROWED,
                path,
                after.on_line,
                f"the workflow no longer runs on {', '.join(gone)}",
                f"on: {_render(before.on)}".rstrip(),
                f"on: {_render(after.on)}".rstrip(),
            )
        ]
    return [
        _Evidence(
            TRIGGER_NARROWED,
            path,
            line,
            f"{event} runs are now limited by {name}",
            f"{event}: {_render(old[event])}".rstrip(),
            f"{event}: {_render(new[event])}".rstrip(),
        )
        for event in watched
        if event in new
        for line, name in _limits(event, old[event], new[event])
    ]


# --- the findings -----------------------------------------------------------------------

DEFAULT_VERIFY = "python -m sdetkit verify change"


def weakening(
    files: Iterable[ChangedFile],
    *,
    verify: str = DEFAULT_VERIFY,
    others: Callable[[], Iterable[tuple[str, str]]] | None = None,
) -> list[JsonObject]:
    """What `files` (the CI files of a change, before and after it) weaken: one blocking
    finding per code with evidence, in the order of `CODES`. `others` gives the CI files the
    change leaves alone, as they are after it, (path, text): a check gone from one file still
    runs when one of them runs it. They are read only when a removal is in question."""

    evidence: list[_Evidence] = []
    sides = [side for file in files if (side := _side(file, evidence)) is not None]
    pairs: list[tuple[_Check, _Check]] = []
    loose_old: list[_Check] = []
    loose_new: list[_Check] = []
    for side in sides:
        found, old, new = _pair(_checks(side.before), _checks(side.after), by_container=True)
        pairs += found
        loose_old += old
        loose_new += new
    # A check moved to another workflow (not to another package's scripts) is the same check.
    found, moved_old, moved_new = _pair(
        [check for check in loose_old if check.file_kind not in _TASK_FILES],
        [check for check in loose_new if check.file_kind not in _TASK_FILES],
        by_container=False,
    )
    pairs += found
    loose_old = [check for check in loose_old if check.file_kind in _TASK_FILES] + moved_old
    loose_new = [check for check in loose_new if check.file_kind in _TASK_FILES] + moved_new
    for old_check, new_check in pairs:
        evidence += _now_ignored(old_check, new_check)
        evidence += _now_skippable(old_check, new_check)
        evidence += _now_deselected(old_check, new_check)
    evidence += _removed(sides, loose_old, loose_new, others)
    for side in sides:
        if (
            side.old_kind == side.new_kind == "workflow"
            and side.before is not None
            and side.after is not None
            and any(check.kind in _REMOVABLE for check in side.before.checks)
        ):
            evidence += _trigger_limits(side.file.path, side.before, side.after)
    return _findings(evidence, verify)


_SURROGATE = re.compile("[\ud800-\udfff]")


def _utf8(text: str) -> str:
    """`text` as UTF-8 can hold it: git's text keeps a byte that is not UTF-8 as a lone
    surrogate, which the report, written as UTF-8, would refuse."""

    return _SURROGATE.sub("\ufffd", text)


def _findings(evidence: Iterable[_Evidence], verify: str) -> list[JsonObject]:
    out: list[JsonObject] = []
    for code in CODES:
        # Each item once, in file order: by path, line, then the line of the check it is about.
        first: dict[tuple[str, int, str, str, str], int] = {}
        for item in evidence:
            if item.code == code:
                key = (
                    _utf8(item.path),
                    item.line,
                    _utf8(item.what),
                    _utf8(item.before),
                    _utf8(item.after),
                )
                first[key] = min(first.get(key, item.at), item.at)
        items = [
            _Evidence(code, *key, first[key])
            for key in sorted(first, key=lambda key: (key[0], key[1], first[key], *key[2:]))
        ]
        if not items:
            continue
        out.append(
            {
                "code": code,
                "message": _MESSAGES[code],
                "blocking": True,
                "items": [
                    f"{item.path}:{item.line}: {item.what}; before: {item.before}; "
                    f"after: {item.after}"
                    for item in items
                ],
                "evidence": [
                    {
                        "path": item.path,
                        "line": item.line,
                        "what": item.what,
                        "before": item.before,
                        "after": item.after,
                    }
                    for item in items
                ],
                "fix": _FIX,
                "verify": verify,
            }
        )
    return out


def findings(
    change: Mapping[str, Any],
    read: Callable[[str, str], str | None],
    listing: Callable[[str], Iterable[str]] | None = None,
) -> list[JsonObject]:
    """What a change of `sdetkit verify change` weakens in CI. `change` is the change as
    `build_change` gives it; `read(sha, path)` a file's text at a commit (None where there is
    none); `listing(sha)` the files at a commit, to find the CI files the change leaves alone.
    Only CI files are read, each at the commit where it exists."""

    base, head = str(change["base_sha"]), str(change["head_sha"])
    files: list[ChangedFile] = []
    touched: set[str] = set()
    for entry in change["changed"]:
        status, path, old_path = str(entry["status"]), str(entry["path"]), str(entry["old_path"])
        touched.update((path, old_path))
        was = status not in ("A", "C") and is_ci_file(old_path)
        now = status != "D" and is_ci_file(path)
        if not was and not now:
            continue
        before = read(base, old_path) if was else None
        after = read(head, path) if now else None
        if (was and before is None) or (now and after is None):
            continue  # not there at its commit: nothing to compare
        files.append(ChangedFile(path, old_path, before, after))
    if not files:
        return []

    def untouched() -> list[tuple[str, str]]:
        # Only CI itself can run a check another CI file no longer runs: the task files
        # (Makefile, package.json, tox.ini, noxfile.py) run what CI calls.
        out: list[tuple[str, str]] = []
        for path in listing(head) if listing is not None else ():
            if _kind(path) in _PIPELINES and path not in touched:
                text = read(head, path)
                if text is not None:
                    out.append((path, text))
        return out

    if change.get("head_source") == "patch":
        verify = f"{DEFAULT_VERIFY} --working-tree"  # an uncommitted change, or a patch
    else:
        verify = f"{DEFAULT_VERIFY} --base {base[:12]} --head HEAD"
    return weakening(files, verify=verify, others=untouched if listing is not None else None)
