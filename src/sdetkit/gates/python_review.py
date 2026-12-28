"""Evidence for reviewing Python code generation and serialization fixtures.

The scanner still reports and counts each error. Only the front door uses this
extra context, and a review still prevents SHIP. Never execute project code to
establish where a value came from.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Iterator

GENERATION = "Review the generated code and its namespace."
IMPORTS = "Review the test's imports of fixed modules."
SERIALIZATION = "Review the test's locally serialized data or byte fixture."
REASONS = {
    "SEC_DANGEROUS_EVAL": (GENERATION, IMPORTS),
    "SEC_INSECURE_DESERIALIZATION": (SERIALIZATION,),
}


def _name(expr: ast.expr | None) -> str:
    if isinstance(expr, ast.Name):
        return expr.id
    if isinstance(expr, ast.Attribute):
        return f"{_name(expr.value)}.{expr.attr}"
    return ""


def _scope(body: list[ast.stmt]) -> Iterator[ast.AST]:
    """Do not carry a binding into another function, class or comprehension."""
    pending: list[ast.AST] = list(body)
    while pending:
        node = pending.pop()
        yield node
        if not isinstance(
            node,
            (
                ast.FunctionDef,
                ast.AsyncFunctionDef,
                ast.Lambda,
                ast.ClassDef,
                ast.ListComp,
                ast.SetComp,
                ast.DictComp,
                ast.GeneratorExp,
            ),
        ):
            pending.extend(ast.iter_child_nodes(node))


def _writes(body: list[ast.stmt], name: str) -> list[ast.Name]:
    return [
        n
        for n in _scope(body)
        if isinstance(n, ast.Name) and n.id == name and not isinstance(n.ctx, ast.Load)
    ]


def _binding(body: list[ast.stmt], name: str, before: int) -> ast.expr | None:
    """A single direct assignment. Reject conditional writes and later rebindings."""
    writes = _writes(body, name)
    if len(writes) == 1:
        for stmt in body:
            if isinstance(stmt, ast.Assign) and stmt.targets == writes and stmt.lineno < before:
                return stmt.value
    return None


def _argument(fn: ast.FunctionDef, name: str) -> bool:
    return name in {a.arg for a in fn.args.args} and not _writes(fn.body, name)


def _parameters(fn: ast.FunctionDef, name: str) -> list[ast.expr]:
    """All alternatives of a literal pytest parameter table, including tuple rows."""
    if not _argument(fn, name):
        return []
    tables = [
        d
        for d in fn.decorator_list
        if isinstance(d, ast.Call) and _name(d.func) == "pytest.mark.parametrize"
    ]
    if len(tables) != 1 or len(tables[0].args) != 2 or tables[0].keywords:
        return []
    keys, rows = tables[0].args
    if not isinstance(rows, (ast.List, ast.Tuple)):
        return []
    if isinstance(keys, ast.Constant) and keys.value == name:
        return rows.elts
    if isinstance(keys, (ast.List, ast.Tuple)):
        for i, key in enumerate(keys.elts):
            if isinstance(key, ast.Constant) and key.value == name:
                if all(
                    isinstance(r, ast.Tuple) and len(r.elts) == len(keys.elts) for r in rows.elts
                ):
                    return [r.elts[i] for r in rows.elts if isinstance(r, ast.Tuple)]
    return []


def _fixture_bytes(fn: ast.FunctionDef, expr: ast.expr, classes: set[str]) -> bool:
    """Literal bytes, possibly surrounding the module name of a local class."""
    match expr:
        case ast.Constant(value=bytes()):
            return True
        case ast.BinOp(
            left=ast.BinOp(
                left=ast.Constant(value=bytes()),
                op=ast.Add(),
                right=ast.Call(func=method, args=[], keywords=[]),
            ),
            op=ast.Add(),
            right=ast.Constant(value=bytes()),
        ):
            obj, _, attr = _name(method).partition(".")
            instance = _binding(fn.body, obj, expr.lineno)
            return (
                attr == "__module__.encode"
                and isinstance(instance, ast.Call)
                and _name(instance.func) in classes
            )
    return False


def _local_pickle(
    fn: ast.FunctionDef, body: list[ast.stmt], arg: ast.expr, classes: set[str]
) -> bool:
    if not isinstance(arg, ast.Name):
        return False
    value = _binding(fn.body, arg.id, arg.lineno)
    if isinstance(value, ast.Call) and _name(value.func) == "pickle.dumps":
        return True
    if value is not None:
        return _fixture_bytes(fn, value, classes)
    choices = _parameters(fn, arg.id)
    if not choices:
        return False
    for choice in choices:
        literal = _binding(body, choice.id, fn.lineno) if isinstance(choice, ast.Name) else choice
        if not isinstance(literal, ast.Constant) or not isinstance(literal.value, bytes):
            return False
    return True


def _import_test(fn: ast.FunctionDef, arg: ast.expr, modules: set[str]) -> bool:
    """A star-import test across a fixed set of modules and literal submodules."""
    match arg:
        case ast.JoinedStr(
            values=[
                ast.Constant(value="from "),
                ast.FormattedValue(
                    value=ast.Attribute(value=ast.Name(id=mod), attr="__name__"),
                    conversion=-1,
                    format_spec=None,
                ),
                ast.FormattedValue(value=ast.Name(id=suffix), conversion=-1, format_spec=None),
                ast.Constant(value=" import *"),
            ]
        ):
            options = _parameters(fn, suffix)
            if not options or mod not in modules or not _argument(fn, mod) or _parameters(fn, mod):
                return False
            for option in options:
                if (
                    isinstance(option, ast.Call)
                    and _name(option.func) == "pytest.param"
                    and len(option.args) == 1
                ):
                    option = option.args[0]
                if not (
                    isinstance(option, ast.Constant)
                    and isinstance(option.value, str)
                    and re.fullmatch(r"(?:\.[A-Za-z_]\w*)*", option.value)
                ):
                    return False
            return True
    return False


def _module_fixtures(tree: ast.Module) -> set[str]:
    imports = {a.asname or a.name for s in tree.body if isinstance(s, ast.Import) for a in s.names}
    fixtures = set()
    for fn in tree.body:
        if not isinstance(fn, ast.FunctionDef) or len(fn.body) != 1:
            continue
        if (
            not isinstance(fn.body[0], ast.Return)
            or _name(fn.body[0].value) != "request.param"
            or not _argument(fn, "request")
        ):
            continue
        for dec in fn.decorator_list:
            if not isinstance(dec, ast.Call) or _name(dec.func) != "pytest.fixture":
                continue
            args = {k.arg: k.value for k in dec.keywords}
            name, values = args.get("name"), args.get("params")
            if (
                isinstance(values, (ast.List, ast.Tuple))
                and values.elts
                and all(isinstance(v, ast.Name) and v.id in imports for v in values.elts)
            ):
                fixtures.add(str(name.value) if isinstance(name, ast.Constant) else fn.name)
    return fixtures


def _resolved(fn: ast.FunctionDef, expr: ast.expr) -> ast.expr | None:
    return _binding(fn.body, expr.id, expr.lineno) if isinstance(expr, ast.Name) else expr


def _joined_lines(fn: ast.FunctionDef, source: ast.expr) -> bool:
    expr = _resolved(fn, source)
    return (
        isinstance(expr, ast.Call)
        and isinstance(expr.func, ast.Attribute)
        and expr.func.attr == "join"
        and isinstance(expr.func.value, ast.Constant)
        and expr.func.value.value == "\n"
        and len(expr.args) == 1
        and isinstance(_resolved(fn, expr.args[0]), (ast.List, ast.ListComp))
    )


def _builder(fn: ast.FunctionDef) -> bool:
    """A local builder returning generated lines alongside their namespace."""
    last = fn.body[-1]
    if (
        not isinstance(last, ast.Return)
        or not isinstance(last.value, ast.Tuple)
        or len(last.value.elts) != 2
    ):
        return False
    source, namespace = last.value.elts
    # A string join by itself could just be concatenating arbitrary input.
    # Look for the method definition in the builder and no alternative return.
    return (
        _joined_lines(fn, source)
        and isinstance(_resolved(fn, namespace), (ast.Dict, ast.DictComp))
        and sum(isinstance(n, ast.Return) for n in _scope(fn.body)) == 1
        and any(
            isinstance(n, ast.Constant)
            and isinstance(n.value, str)
            and n.value.lstrip().startswith("def ")
            for n in _scope(fn.body)
        )
    )


def _from_builder(fn: ast.FunctionDef, call: ast.Call, builders: set[str]) -> bool:
    """The two variables must come together from the same builder, without rebinding."""
    source, namespace = map(_name, call.args[:2])
    for stmt in fn.body:
        if stmt.lineno >= call.lineno:
            break
        match stmt:
            case ast.Assign(
                targets=[ast.Tuple(elts=[ast.Name() as first, ast.Name() as second])],
                value=ast.Call(func=builder),
            ) if _name(builder) in builders:
                if _writes(fn.body, source) == [first] and _writes(fn.body, namespace) == [second]:
                    return True
    return False


def _generated_calls(tree: ast.Module, helper: str) -> bool:
    """Require local generation at every visible call, including one forwarding layer."""
    builders = {f.name for f in tree.body if isinstance(f, ast.FunctionDef) and _builder(f)}
    if not builders:
        return False
    owners = {
        c: f
        for f in ast.walk(tree)
        if isinstance(f, ast.FunctionDef)
        for c in _scope(f.body)
        if isinstance(c, ast.Call)
    }
    calls = [c for c in ast.walk(tree) if isinstance(c, ast.Call)]
    if sum(isinstance(n, ast.Name) and n.id == helper for n in ast.walk(tree)) != sum(
        _name(c.func) == helper for c in calls
    ):
        return False  # a reference other than a direct call
    generated = False
    for call in calls:
        if _name(call.func) != helper:
            continue
        fn = owners.get(call)
        if fn is None or len(call.args) < 2:
            return False
        if _from_builder(fn, call, builders):
            generated = True
            continue
        # A wrapper may forward a script assembled by its own callers.
        source = _name(call.args[0])
        if not (
            fn.name.startswith("_") and _argument(fn, source) and fn.args.args[0].arg == source
        ):
            return False
        forwarded = [c for c in calls if _name(c.func) == fn.name]
        if not forwarded or not all(
            c.args and c in owners and _joined_lines(owners[c], c.args[0]) for c in forwarded
        ):
            return False
    return generated


def _compiler(fn: ast.FunctionDef, tree: ast.Module) -> ast.Call | None:
    if not fn.name.startswith("_") or len(fn.body) < 2:
        return None
    match fn.body[-2:]:
        case [
            ast.Assign(
                targets=[ast.Name(id=code)],
                value=ast.Call(
                    func=ast.Name(id="compile"),
                    args=[ast.Name(id=source), _, ast.Constant(value="exec")],
                ),
            ),
            ast.Expr(
                value=ast.Call(
                    func=ast.Name(id="eval"),
                    args=[ast.Name(id=used), ast.Name(id=scope), ast.Name()],
                ) as call
            ),
        ] if code == used and [arg.arg for arg in fn.args.args[:2]] == [source, scope]:
            if _argument(fn, source) and _generated_calls(tree, fn.name):
                return call
    return None


def contexts(tree: ast.Module, *, tests: bool) -> dict[tuple[int, int], str]:
    """The reason for review at a specific call, never a file-wide exemption."""
    result: dict[tuple[int, int], str] = {}
    classes = {s.name for s in tree.body if isinstance(s, ast.ClassDef)}
    modules = _module_fixtures(tree) if tests else set()
    for body in [tree.body, *(c.body for c in tree.body if isinstance(c, ast.ClassDef))]:
        for fn in body:
            if not isinstance(fn, ast.FunctionDef):
                continue
            compiler = _compiler(fn, tree) if body is tree.body else None
            if compiler:
                result[compiler.lineno, compiler.col_offset] = GENERATION
            if not tests:
                continue
            for call in _scope(fn.body):
                if not isinstance(call, ast.Call) or len(call.args) != 1 or call.keywords:
                    continue
                if _name(call.func) == "pickle.loads" and _local_pickle(
                    fn, body, call.args[0], classes
                ):
                    result[call.lineno, call.col_offset] = SERIALIZATION
                if _name(call.func) == "exec" and _import_test(fn, call.args[0], modules):
                    result[call.lineno, call.col_offset] = IMPORTS
    return result
