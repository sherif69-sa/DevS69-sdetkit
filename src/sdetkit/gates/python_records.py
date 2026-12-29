"""Check the shape of a test's archived object record without loading it."""

from __future__ import annotations

import ast
import pickletools
from pathlib import Path


def project_module(root: Path, name: str) -> Path | None:
    parts = name.split(".")
    if len(name) > 256 or not all(p.isidentifier() for p in parts):
        return None
    for base in (root, root / "src"):
        path = base.joinpath(*parts)
        for candidate in (path.with_suffix(".py"), path / "__init__.py"):
            try:
                if candidate.is_file() and candidate.resolve() == candidate:
                    return candidate
            except (OSError, RuntimeError):
                return None
    return None


def enums_for(path: Path, name: str) -> frozenset[str] | None:
    """Read the tested type and its module's enum names once per parameter table."""
    try:
        if path.stat().st_size > 1_000_000:
            return None
        nodes = ast.parse(path.read_bytes()).body
    except (OSError, ValueError, SyntaxError, RecursionError, OverflowError):
        return None
    classes = {n.name for n in nodes if isinstance(n, ast.ClassDef)}
    enums = {
        n.name
        for n in nodes
        if isinstance(n, ast.ClassDef)
        and any(
            isinstance(b, ast.Attribute)
            and isinstance(b.value, ast.Name)
            and b.value.id == "enum"
            and b.attr == "Enum"
            for b in n.bases
        )
    }
    return frozenset(enums) if name in classes else None


# Protocol 4/5 object state made of literal data, references and enum values.
_DATA = frozenset(
    {
        "SHORT_BINUNICODE",
        "BININT1",
        "BININT2",
        "BININT",
        "NEWTRUE",
        "NEWFALSE",
        "NONE",
        "MARK",
        "TUPLE",
        "TUPLE1",
        "TUPLE2",
        "TUPLE3",
        "EMPTY_DICT",
        "BINGET",
    }
)


def object_record(data: bytes, module: str, name: str, enums: frozenset[str] = frozenset()) -> bool:
    """Require the class under test, a single object and no unrelated global references."""
    if len(data) > 16384 or not data.startswith((b"\x80\x04\x95", b"\x80\x05\x95")):
        return False
    if int.from_bytes(data[3:11], "little") != len(data) - 11:
        return False
    try:
        # genops disassembles. It never imports the recorded modules or constructs objects.
        raw = list(pickletools.genops(data))
        if (
            len(raw) < 4
            or raw[2][0].name != "SHORT_BINUNICODE"
            or raw[3][0].name != "MEMOIZE"
            or raw[-1][2] != len(data) - 1
        ):
            return False
        ops = [(op.name, arg) for op, arg, _ in raw if op.name != "MEMOIZE"]
    except (OSError, ValueError, OverflowError, SyntaxError, RecursionError):
        return False
    if ops[2:7] != [
        ("SHORT_BINUNICODE", module),
        ("SHORT_BINUNICODE", name),
        ("STACK_GLOBAL", None),
        ("EMPTY_TUPLE", None),
        ("NEWOBJ", None),
    ] or ops[-2:] != [("BUILD", None), ("STOP", None)]:
        return False
    i = 7
    while i < len(ops) - 2:
        if ops[i : i + 3] == [
            ("SHORT_BINUNICODE", "builtins"),
            ("SHORT_BINUNICODE", "int"),
            ("STACK_GLOBAL", None),
        ]:
            i += 3
        elif (
            ops[i] == ("BINGET", 0)
            and ops[i + 1][0] == "SHORT_BINUNICODE"
            and ops[i + 1][1] in enums
            and [op for op, _ in ops[i + 2 : i + 6]]
            == ["STACK_GLOBAL", "BININT1", "TUPLE1", "REDUCE"]
        ):
            i += 6
        elif ops[i][0] in _DATA:
            i += 1
        else:
            return False
    return True
