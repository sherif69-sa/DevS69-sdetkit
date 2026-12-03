"""What a failing test's line compared, and the project code that line calls.

Both are read from what is there: the statement as the test file writes it, the values pytest
printed for it, and the definitions the test file's imports lead to. What this cannot settle
from those (a method on an object whose class the test does not show, a name bound at run time,
a module installed outside the project) is left out rather than guessed.
"""

from __future__ import annotations

import ast
import os
import re
import tomllib
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path

from .findings import CalledFunction, Comparison, parse_python

# `+  where 99.0 = total([100.0], discount=0.1)`: the value a call returned, as pytest's
# assertion rewriting prints it.
_WHERE = re.compile(r"^\+\s+where (?P<value>.+?) = (?P<expr>.+)$")
# Names a test gives the value it expects.
_EXPECTED_NAMES = ("expected", "expect", "want")
_MAX_CALLED = 5
# Folders that hold installed or generated code, not the project's own.
_NOT_PROJECT = {
    ".git",
    ".nox",
    ".tox",
    ".venv",
    "build",
    "dist",
    "env",
    "node_modules",
    "site-packages",
    "venv",
}
_FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)
_DEFINITIONS = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)


def _statement_at(tree: ast.Module, line: int) -> ast.stmt | None:
    """The innermost statement that spans the line."""

    best: ast.stmt | None = None
    best_span = 0
    for node in ast.walk(tree):
        if not isinstance(node, ast.stmt):
            continue
        end = node.end_lineno or node.lineno
        if node.lineno <= line <= end and (best is None or end - node.lineno <= best_span):
            best, best_span = node, end - node.lineno
    return best


def _own_expressions(statement: ast.stmt) -> Iterator[ast.AST]:
    """The statement's own expressions: a `with` or `for` line without the block below it."""

    stack = [child for child in ast.iter_child_nodes(statement) if not isinstance(child, ast.stmt)]
    while stack:
        node = stack.pop()
        yield node
        stack.extend(
            child for child in ast.iter_child_nodes(node) if not isinstance(child, ast.stmt)
        )


# --- expected and got --------------------------------------------------------------------------


def _is_literal(node: ast.expr) -> bool:
    if isinstance(node, ast.Constant):
        return True
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub | ast.UAdd):
        return _is_literal(node.operand)
    if isinstance(node, ast.List | ast.Tuple | ast.Set):
        return all(_is_literal(item) for item in node.elts)
    if isinstance(node, ast.Dict):
        return all(key is not None and _is_literal(key) for key in node.keys) and all(
            _is_literal(value) for value in node.values
        )
    return False


def _last_name(node: ast.expr) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return ""


def _is_expected(node: ast.expr) -> bool:
    """The side of a comparison the test wrote as the value it expects."""

    if _is_literal(node):
        return True
    if isinstance(node, ast.Call):
        return _last_name(node.func) == "approx"
    return _last_name(node).lower().startswith(_EXPECTED_NAMES)


def _printed_sides(
    e_lines: Sequence[str], op: ast.cmpop, op_text: str
) -> tuple[str, str, str] | None:
    """pytest's `assert <left> <op> <right>` line and the two values it printed."""

    line = next(
        (text for text in e_lines if text.removeprefix("AssertionError: ").startswith("assert ")),
        None,
    )
    if line is None:
        return None
    body = line.removeprefix("AssertionError: ").removeprefix("assert ")
    try:
        node: ast.expr | None = ast.parse(body, mode="eval").body
    except SyntaxError:
        node = None
    if isinstance(node, ast.Compare) and len(node.ops) == 1 and type(node.ops[0]) is type(op):
        left = ast.get_source_segment(body, node.left)
        right = ast.get_source_segment(body, node.comparators[0])
        if left is not None and right is not None:
            return line, left, right
    # A value pytest prints in a form Python does not read (`90.0 ± 9.0e-05`, `<Cart ...>`).
    separator = f" {op_text} "
    if body.count(separator) == 1:
        left, right = body.split(separator)
        return line, left.strip(), right.strip()
    return None


def _got_from(got_side: ast.expr, where: str | None) -> str:
    """The call that produced the value: pytest's text when it names the same call (it shows the
    arguments' values), the test's own text otherwise."""

    if not isinstance(got_side, ast.Call):
        return ""
    callee = ast.unparse(got_side.func)
    if where is not None and where.startswith(callee + "(") and " at 0x" not in where:
        return where
    return ast.unparse(got_side)


def comparison(
    root: Path, file: str, line: int | None, e_lines: Sequence[str]
) -> Comparison | None:
    """What the failing `assert got == expected` (or `is`) on the line compared.

    None unless the line is an assertion of one `==` or `is`, exactly one side reads as the
    expected value (a literal, `approx(...)`, or a name such as `expected`), and pytest printed
    both values.
    """

    if not file.endswith(".py") or not line:
        return None
    tree = parse_python(root / file)
    statement = _statement_at(tree, line) if tree is not None else None
    if not isinstance(statement, ast.Assert):
        return None
    test = statement.test
    if not (
        isinstance(test, ast.Compare)
        and len(test.ops) == 1
        and isinstance(test.ops[0], ast.Eq | ast.Is)
    ):
        return None
    sides = (test.left, test.comparators[0])
    marked = [_is_expected(side) for side in sides]
    if marked.count(True) != 1:
        return None
    op_text = "==" if isinstance(test.ops[0], ast.Eq) else "is"
    printed = _printed_sides(e_lines, test.ops[0], op_text)
    if printed is None:
        return None
    assert_line, *values = printed
    expected_at = marked.index(True)
    expected, got = values[expected_at], values[1 - expected_at]
    where_line, where_expr = next(
        (
            (text, match["expr"])
            for text in e_lines
            if (match := _WHERE.match(text)) and match["value"] == got
        ),
        (None, None),
    )
    # The lines the summary says again: pytest's assert line, the line naming the call behind
    # `got`, lines that only name a function or object by its memory address, and approx's
    # own obtained-and-expected block.
    restated = {assert_line, f"Obtained: {got}", f"Expected: {expected}"}
    if where_line is not None:
        restated.add(where_line)
    if {f"Obtained: {got}", f"Expected: {expected}"} <= set(e_lines):
        restated.add("comparison failed")
    restates = tuple(
        text for text in e_lines if text in restated or (_WHERE.match(text) and " at 0x" in text)
    )
    return Comparison(
        expected=expected,
        got=got,
        got_from=_got_from(sides[1 - expected_at], where_expr),
        restates=restates,
    )


# --- the project code the line calls ------------------------------------------------------------


@dataclass(frozen=True)
class _Module:
    """A module named by an import: absolute, or relative to a package folder."""

    name: str
    folder: Path | None = None

    def child(self, part: str) -> _Module:
        return _Module(f"{self.name}.{part}" if self.name else part, self.folder)


@dataclass(frozen=True)
class _Symbol:
    """A name `from module import name` binds: a function, a class, or a submodule."""

    module: _Module
    name: str


@dataclass(frozen=True)
class _Local:
    """A function or class the test file defines itself."""

    node: ast.stmt


_Binding = _Module | _Symbol | _Local
# A definition the resolver found: the file and the def or class statement.
_Definition = tuple[Path, ast.stmt]


def _relative(folder: Path, module: str | None, level: int) -> _Module:
    if level == 0:
        return _Module(module or "")
    for _ in range(level - 1):
        folder = folder.parent
    return _Module(module or "", folder)


def _pytest_pythonpath(root: Path) -> list[Path]:
    try:
        data = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError, UnicodeDecodeError):
        return []
    options = data.get("tool", {}).get("pytest", {}).get("ini_options", {})
    entries = options.get("pythonpath", []) if isinstance(options, dict) else []
    if isinstance(entries, str):
        entries = entries.split()
    return [root / entry for entry in entries if isinstance(entry, str)]


def _member(found: _Definition, rest: Sequence[str]) -> _Definition | None:
    """A method of the class found (``rest`` is the method's name), or the definition itself."""

    path, node = found
    if not rest:
        return found
    if isinstance(node, ast.ClassDef) and len(rest) == 1:
        for item in node.body:
            if isinstance(item, _FUNCTIONS) and item.name == rest[0]:
                return path, item
    return None


class _Resolver:
    """Follows a test file's imports to the definitions in the project's own files."""

    def __init__(self, root: Path, test_file: Path) -> None:
        self.root = root.resolve()
        self.test_file = test_file
        folders = [test_file.parent, *test_file.parent.parents]
        inside = [folder for folder in folders if self._inside(folder)]
        # Where pytest finds the project's modules: the test's folder and the folders above it
        # (pytest's rootdir insertion), the configured pythonpath, and a src layout.
        self.bases = list(dict.fromkeys([*inside, *_pytest_pythonpath(root), root / "src", root]))
        self._listings: dict[Path, frozenset[str]] = {}

    def _inside(self, path: Path) -> bool:
        try:
            parts = path.resolve().relative_to(self.root).parts
        except (OSError, ValueError):
            return False
        return not _NOT_PROJECT.intersection(parts)

    def _names(self, folder: Path) -> frozenset[str]:
        if folder not in self._listings:
            try:
                self._listings[folder] = frozenset(os.listdir(folder))
            except OSError:
                self._listings[folder] = frozenset()
        return self._listings[folder]

    def _exists(self, base: Path, names: Sequence[str]) -> bool:
        """The file exists with these exact names (an import is case-sensitive even where the
        file system is not)."""

        folder = base
        for name in names:
            if name not in self._names(folder):
                return False
            folder = folder / name
        return folder.is_file()

    def file(self, module: _Module) -> Path | None:
        parts = [part for part in module.name.split(".") if part]
        bases = [module.folder] if module.folder is not None else self.bases
        shapes = ([[*parts[:-1], parts[-1] + ".py"]] if parts else []) + [[*parts, "__init__.py"]]
        for base in bases:
            for names in shapes:
                if self._exists(base, names) and self._inside(base.joinpath(*names)):
                    return base.joinpath(*names)
        return None

    def lookup(self, file: Path, parts: Sequence[str], hops: int = 3) -> _Definition | None:
        """Where ``parts`` (a name, or a class and its method) is defined in the module file."""

        tree = parse_python(file)
        if tree is None or not parts:
            return None
        name = parts[0]
        for node in tree.body:
            if isinstance(node, _DEFINITIONS) and node.name == name:
                return _member((file, node), parts[1:])
        if hops == 0:
            return None
        # A package that re-exports the name: `from .cart import total` in its __init__.py.
        for node in tree.body:
            if not isinstance(node, ast.ImportFrom):
                continue
            source = _relative(file.parent, node.module, node.level)
            for alias in node.names:
                if alias.name != "*" and (alias.asname or alias.name) != name:
                    continue
                target = self.file(source)
                wanted = name if alias.name == "*" else alias.name
                found = self.lookup(target, [wanted, *parts[1:]], hops - 1) if target else None
                if found is not None:
                    return found
        return None

    def resolve(self, binding: _Binding, rest: Sequence[str]) -> _Definition | None:
        if isinstance(binding, _Local):
            return _member((self.test_file, binding.node), rest)
        if isinstance(binding, _Symbol):
            # `from shop import cart` binds a submodule; `from shop.cart import total` a name.
            submodule = binding.module.child(binding.name)
            if self.file(submodule) is not None:
                return self.resolve(submodule, rest)
            module_file = self.file(binding.module)
            return self.lookup(module_file, [binding.name, *rest]) if module_file else None
        module = binding
        for index, part in enumerate(rest):
            deeper = module.child(part)
            if index < len(rest) - 1 and self.file(deeper) is not None:
                module = deeper
                continue
            module_file = self.file(module)
            return self.lookup(module_file, rest[index:]) if module_file else None
        return None


def _bindings(tree: ast.Module, folder: Path) -> dict[str, _Binding]:
    """The names the test file binds to its own definitions and to imports."""

    bindings: dict[str, _Binding] = {}

    def bind_import(node: ast.AST) -> None:
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.asname:
                    bindings.setdefault(alias.asname, _Module(alias.name))
                else:
                    head = alias.name.split(".")[0]
                    bindings.setdefault(head, _Module(head))
        elif isinstance(node, ast.ImportFrom):
            module = _relative(folder, node.module, node.level)
            for alias in node.names:
                if alias.name != "*":
                    bindings.setdefault(alias.asname or alias.name, _Symbol(module, alias.name))

    # Module level first; an import inside a function body fills in a name nothing else binds.
    for node in tree.body:
        if isinstance(node, _DEFINITIONS):
            bindings.setdefault(node.name, _Local(node))
        bind_import(node)
    for inner in ast.walk(tree):
        bind_import(inner)
    return bindings


def _dotted(node: ast.expr) -> list[str]:
    """`shop.cart.total` as ["shop", "cart", "total"]; [] for anything but names and attributes."""

    parts: list[str] = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if not isinstance(node, ast.Name):
        return []
    parts.append(node.id)
    return parts[::-1]


def _instances(tree: ast.Module, line: int) -> dict[str, ast.Call]:
    """Local names the test function assigns exactly once, from a call: `cart = Cart([1])`."""

    functions = [
        node
        for node in ast.walk(tree)
        if isinstance(node, _FUNCTIONS) and node.lineno <= line <= (node.end_lineno or node.lineno)
    ]
    if not functions:
        return {}
    function = max(functions, key=lambda node: node.lineno)
    # Every way the function binds a name; a name bound more than once, or as a parameter (a
    # fixture), is left out.
    bound: dict[str, list[ast.expr | None]] = {}

    def bind(target: ast.expr, value: ast.expr | None) -> None:
        if isinstance(target, ast.Name):
            bound.setdefault(target.id, []).append(value)
            return
        for name in ast.walk(target):
            if isinstance(name, ast.Name) and isinstance(name.ctx, ast.Store):
                bound.setdefault(name.id, []).append(None)

    arguments = function.args
    for argument in [
        *arguments.posonlyargs,
        *arguments.args,
        *arguments.kwonlyargs,
        *([arguments.vararg] if arguments.vararg else []),
        *([arguments.kwarg] if arguments.kwarg else []),
    ]:
        bound.setdefault(argument.arg, []).append(None)
    for node in ast.walk(function):
        if isinstance(node, ast.Assign):
            for target in node.targets:
                bind(target, node.value)
        elif isinstance(node, ast.AnnAssign | ast.NamedExpr):
            bind(node.target, node.value)
        elif isinstance(node, ast.AugAssign | ast.For | ast.AsyncFor | ast.comprehension):
            bind(node.target, None)
        elif isinstance(node, ast.With | ast.AsyncWith):
            for item in node.items:
                if item.optional_vars is not None:
                    bind(item.optional_vars, None)
    return {
        name: value
        for name, values in bound.items()
        if len(values) == 1 and isinstance(value := values[0], ast.Call)
    }


def called_functions(root: Path, file: str, line: int | None) -> tuple[CalledFunction, ...]:
    """The project's functions and classes the statement on the line calls, in the order written.

    A call is listed only when the test file's own imports and definitions lead to a definition
    in a file of the project (not an installed package). A method called on a local name is
    listed when the test function assigns that name once, from a class it can resolve.
    """

    if not file.endswith(".py") or not line:
        return ()
    test_file = root / file
    tree = parse_python(test_file)
    statement = _statement_at(tree, line) if tree is not None else None
    if tree is None or statement is None:
        return ()
    calls = sorted(
        (node for node in _own_expressions(statement) if isinstance(node, ast.Call)),
        key=lambda node: (node.lineno, node.col_offset),
    )
    bindings = _bindings(tree, test_file.parent)
    instances = _instances(tree, line)
    resolver = _Resolver(root, test_file)

    def definition(parts: Sequence[str], depth: int = 0) -> _Definition | None:
        binding = bindings.get(parts[0]) if parts else None
        if binding is not None:
            return resolver.resolve(binding, parts[1:])
        # `cart.count()` after `cart = Cart(...)`: the method of the class that made it.
        made = instances.get(parts[0]) if len(parts) == 2 and depth < 3 else None
        made_by = _dotted(made.func) if made is not None else []
        cls = definition(made_by, depth + 1) if made_by else None
        if cls is not None and isinstance(cls[1], ast.ClassDef):
            return _member(cls, parts[1:])
        return None

    found: list[CalledFunction] = []
    for call in calls:
        parts = _dotted(call.func)
        target = definition(parts)
        if target is None:
            continue
        path, node = target
        try:
            shown = path.resolve().relative_to(resolver.root).as_posix()
        except (OSError, ValueError):
            continue
        item = CalledFunction(".".join(parts), shown, node.lineno)
        if item not in found:
            found.append(item)
    return tuple(found[:_MAX_CALLED])
