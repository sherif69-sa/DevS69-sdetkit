"""Evidence for reviewing Python code generation and serialization fixtures.

The scanner still reports and counts each error. Only the front door uses this
extra context. Never execute project code to establish where a value came from.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Iterator
from pathlib import Path

from . import python_records

GENERATION = "Review the generated code and its namespace."
IMPORTS = "Review the test's imports of fixed modules."
SERIALIZATION = "Review the test's locally serialized data or byte fixture."
METHODS = "Method templates and their namespaces come from paired local builders."
EXPORTS = "All import choices resolve to modules in this project."
ROUND_TRIP = "This test loads bytes from its own local round trip."
ARCHIVE = "The fixed byte records describe the project type under test."
MINOR = {
    ("SEC_DANGEROUS_EVAL", "error"): (METHODS, EXPORTS),
    ("SEC_INSECURE_DESERIALIZATION", "error"): (ROUND_TRIP, ARCHIVE),
}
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


def _round_trip(fn: ast.FunctionDef, call: ast.Call, dump: ast.Call, classes: set[str]) -> bool:
    if len(dump.args) != 1 or dump.keywords or not isinstance(dump.args[0], ast.Name):
        return False
    name = dump.args[0].id
    # A two-statement helper makes the bytes and immediately returns the loaded copy.
    if (
        fn.name.startswith("_")
        and len(fn.body) == 2
        and isinstance(fn.body[1], ast.Return)
        and fn.body[1].value is call
        and _argument(fn, name)
    ):
        return True
    source = _binding(fn.body, name, dump.lineno)
    return (
        fn.name.startswith("test_")
        and isinstance(source, ast.Call)
        and _name(source.func) in classes
        and not source.keywords
        and all(isinstance(arg, ast.Constant) for arg in source.args)
    )


def _expected_type(tree: ast.Module, fn: ast.FunctionDef, call: ast.Call) -> tuple[str, str] | None:
    """The other side of a direct equality assertion constructs the expected type."""
    for stmt in fn.body:
        match stmt:
            case ast.Assert(
                test=ast.Compare(
                    left=ast.Call(func=ast.Name(id=name)), ops=[ast.Eq()], comparators=[other]
                )
            ) if other is call:
                modules = [
                    imp.module
                    for imp in tree.body
                    if isinstance(imp, ast.ImportFrom)
                    and imp.module
                    and not imp.level
                    and any(a.name == name and not a.asname for a in imp.names)
                ]
                if (
                    len(modules) == 1
                    and not _writes(tree.body, name)
                    and not _writes(fn.body, name)
                ):
                    return modules[0], name
    return None


def _table_matches(root: Path, expected: tuple[str, str], records: list[bytes]) -> bool:
    module, name = expected
    path = python_records.project_module(root, module)
    enums = python_records.enums_for(path, name) if path else None
    return enums is not None and all(
        python_records.object_record(data, module, name, enums) for data in records
    )


def _pickle_reason(
    tree: ast.Module,
    fn: ast.FunctionDef,
    body: list[ast.stmt],
    call: ast.Call,
    classes: set[str],
    root: Path | None,
    rel: str,
) -> str | None:
    arg = call.args[0]
    if not isinstance(arg, ast.Name):
        return None
    value = _binding(fn.body, arg.id, call.lineno)
    if isinstance(value, ast.Call) and _name(value.func) == "pickle.dumps":
        return ROUND_TRIP if root and _round_trip(fn, call, value, classes) else SERIALIZATION
    match value:
        case ast.Constant(value=bytes()):
            return SERIALIZATION
        case ast.BinOp(
            left=ast.BinOp(
                left=ast.Constant(value=bytes(prefix)),
                op=ast.Add(),
                right=ast.Call(func=method, args=[], keywords=[]),
            ),
            op=ast.Add(),
            right=ast.Constant(value=bytes(suffix)),
        ):
            obj, _, attr = _name(method).partition(".")
            instance = _binding(fn.body, obj, value.lineno)
            if (
                attr != "__module__.encode"
                or not isinstance(instance, ast.Call)
                or _name(instance.func) not in classes
            ):
                return None
            if (
                root
                and fn.name.startswith("test_")
                and not instance.keywords
                and all(isinstance(a, ast.Constant) for a in instance.args)
            ):
                module = Path(rel).with_suffix("")
                for m in {module.name, ".".join(module.parts)}:
                    if python_records.object_record(
                        prefix + m.encode() + suffix, m, _name(instance.func)
                    ):
                        return ARCHIVE
            return SERIALIZATION
    if value is not None:
        return None
    records = []
    for choice in _parameters(fn, arg.id):
        literal = _binding(body, choice.id, fn.lineno) if isinstance(choice, ast.Name) else choice
        if not isinstance(literal, ast.Constant) or not isinstance(literal.value, bytes):
            return None
        records.append(literal.value)
    if not records:
        return None
    if root and len(records) <= 128 and fn.name.startswith("test_"):
        expected = _expected_type(tree, fn, call)
        if expected and _table_matches(root, expected, records):
            return ARCHIVE
    return SERIALIZATION


def _import_reason(
    fn: ast.FunctionDef, arg: ast.expr, modules: dict[str, list[str]], root: Path | None = None
) -> str | None:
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
                return None
            suffixes = set()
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
                    return None
                suffixes.add(option.value)
            if (
                root
                and fn.name.startswith("test_")
                and len(suffixes) * len(modules[mod]) <= 128
                and all(
                    python_records.project_module(root, m + end)
                    for m in modules[mod]
                    for end in suffixes
                )
            ):
                return EXPORTS
            return IMPORTS
    return None


def _module_fixtures(tree: ast.Module) -> dict[str, list[str]]:
    imports = {
        a.asname or a.name: a.name
        for s in tree.body
        if isinstance(s, ast.Import)
        for a in s.names
        if not _writes(tree.body, a.asname or a.name)
    }
    fixtures: dict[str, list[str]] = {}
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
                key = str(name.value) if isinstance(name, ast.Constant) else fn.name
                fixtures[key] = [imports[v.id] for v in values.elts if isinstance(v, ast.Name)]
    return fixtures


def _resolved(fn: ast.FunctionDef, expr: ast.expr) -> ast.expr | None:
    return _binding(fn.body, expr.id, expr.lineno) if isinstance(expr, ast.Name) else expr


def _join(fn: ast.FunctionDef, source: ast.expr) -> ast.expr | None:
    expr = _resolved(fn, source)
    if (
        isinstance(expr, ast.Call)
        and isinstance(expr.func, ast.Attribute)
        and expr.func.attr == "join"
        and isinstance(expr.func.value, ast.Constant)
        and expr.func.value.value == "\n"
        and len(expr.args) == 1
    ):
        return expr.args[0]
    return None


def _joined_lines(fn: ast.FunctionDef, source: ast.expr) -> bool:
    arg = _join(fn, source)
    return arg is not None and isinstance(_resolved(fn, arg), (ast.List, ast.ListComp))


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


def _from_builder(fn: ast.FunctionDef, call: ast.Call | ast.Tuple, builders: set[str]) -> bool:
    """The two variables must come together from the same builder, without rebinding."""
    source, namespace = map(_name, (call.args if isinstance(call, ast.Call) else call.elts)[:2])
    for stmt in fn.body:
        if stmt.lineno >= call.lineno:
            break
        match stmt:
            case ast.Assign(
                targets=[ast.Tuple(elts=[ast.Name() as first, ast.Name() as second, *rest])],
                value=ast.Call(func=builder),
            ) if _name(builder) in builders and (
                not rest or (isinstance(call, ast.Tuple) and len(rest) == 1)
            ):
                if _writes(fn.body, source) == [first] and _writes(fn.body, namespace) == [second]:
                    return True
    return False


def _call_owners(tree: ast.Module) -> dict[ast.Call, ast.FunctionDef]:
    return {
        c: f
        for f in ast.walk(tree)
        if isinstance(f, ast.FunctionDef)
        for c in _scope(f.body)
        if isinstance(c, ast.Call)
    }


def _generated_calls(tree: ast.Module, helper: str) -> bool:
    """Require local generation at every visible call, including one forwarding layer."""
    builders = {f.name for f in tree.body if isinstance(f, ast.FunctionDef) and _builder(f)}
    if not builders:
        return False
    owners = _call_owners(tree)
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


def _private_calls(tree: ast.Module, fn: ast.FunctionDef) -> list[ast.Call]:
    """Every reference must call the one module-level definition directly."""
    if not fn.name.startswith("_") or fn.decorator_list or fn not in tree.body:
        return []
    nodes = list(ast.walk(tree))
    calls = [n for n in nodes if isinstance(n, ast.Call) and _name(n.func) == fn.name]
    if any(
        (
            isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
            and n is not fn
            and n.name == fn.name
        )
        or (isinstance(n, ast.arg) and n.arg == fn.name)
        or (isinstance(n, ast.alias) and (n.asname or n.name) == fn.name)
        for n in nodes
    ):
        return []
    refs = {n for n in nodes if isinstance(n, ast.Name) and n.id == fn.name}
    return calls if refs == {c.func for c in calls} else []


def _template(expr: ast.expr, names: set[str]) -> bool:
    """A literal or a formatted line with actual template text."""
    match expr:
        case ast.Constant(value=str()):
            return True
        case ast.Name(id=name):
            return name in names
        case ast.JoinedStr(values=parts):
            return any(isinstance(p, ast.Constant) and str(p.value).strip() for p in parts)
        case ast.BinOp(left=x, op=ast.Add(), right=y):
            return _template(x, names) and _template(y, names)
        case ast.BinOp(left=x, op=ast.Mult(), right=ast.Constant(value=int())):
            return _template(x, names)
    return False


def _fragments(fn: ast.FunctionDef) -> dict[str, str]:
    """String fragments and arguments to local helpers built from those fragments."""
    values = {}
    for stmt in fn.body:
        match stmt:
            case ast.Assign(
                targets=[ast.Name(id=name)], value=ast.Constant(value=str() as literal)
            ):
                values[name] = literal
    for node in _scope(fn.body):
        match node:
            case (
                ast.Assign(targets=[ast.Name(id=name)], value=value)
                | ast.AugAssign(target=ast.Name(id=name), value=value)
            ):
                if name in values and not _template(value, set(values)):
                    values.pop(name)
    for fn2 in fn.body:
        if isinstance(fn2, ast.FunctionDef):
            calls = [
                c for c in _scope(fn.body) if isinstance(c, ast.Call) and _name(c.func) == fn2.name
            ]
            if calls and all(
                len(c.args) == len(fn2.args.args) and all(_template(v, set(values)) for v in c.args)
                for c in calls
            ):
                values.update({a.arg: "" for a in fn2.args.args if _argument(fn2, a.arg)})
    return values


def _method_lines(fn: ast.FunctionDef, arg: ast.expr, *, fixed: bool) -> bool:
    """Account for every use of the joined list, including later additions."""
    lines = _resolved(fn, arg)
    if not isinstance(lines, ast.List) or not lines.elts:
        return False
    fragments = {} if fixed else _fragments(fn)
    first = lines.elts[0]
    signature = first.value if isinstance(first, ast.Constant) else fragments.get(_name(first))
    if not isinstance(signature, str) or not signature.startswith("def "):
        return False
    additions = lines.elts[1:]
    if isinstance(arg, ast.Name):
        uses = {
            n
            for n in ast.walk(fn)
            if isinstance(n, ast.Name) and n.id == arg.id and isinstance(n.ctx, ast.Load)
        }
        for node in ast.walk(fn):
            match node:
                case ast.Call(
                    func=ast.Attribute(value=obj, attr="append"), args=[value], keywords=[]
                ) if obj in uses:
                    additions.append(value)
                    uses.remove(obj)
                case ast.Call(
                    func=ast.Attribute(value=obj, attr="extend"),
                    args=[ast.List(elts=more)],
                    keywords=[],
                ) if obj in uses:
                    additions.extend(more)
                    uses.remove(obj)
                case ast.Assign(
                    targets=[ast.Subscript(value=obj)], value=ast.JoinedStr() as value
                ) if not fixed and obj in uses:
                    additions.append(value)
                    uses.remove(obj)
                    uses.difference_update(ast.walk(value))
        if uses != {arg}:
            return False
    if fixed:
        return all(isinstance(n, ast.Constant) and isinstance(n.value, str) for n in additions)
    return all(_template(n, set(fragments)) for n in additions)


def _body_updates(tree: ast.Module, fn: ast.FunctionDef, lines: ast.Name, test: ast.expr) -> bool:
    """Reject aliases and unaccounted inserts into an annotated method's body."""
    local = {f.name for f in tree.body if isinstance(f, ast.FunctionDef) and f.name.startswith("_")}
    helpers = {
        n.id
        for s in fn.body
        if isinstance(s, ast.Assign)
        and isinstance(s.value, ast.Call)
        and _name(s.value.func) in local
        and len(s.targets) == 1
        and isinstance(s.targets[0], ast.Tuple)
        for n in s.targets[0].elts
        if isinstance(n, ast.Name) and _writes(fn.body, n.id) == [n]
    }

    def formatted(v: ast.expr) -> bool:
        if isinstance(v, ast.Name):
            assigned = [
                s
                for s in _scope(fn.body)
                if isinstance(s, ast.Assign) and len(s.targets) == 1 and _name(s.targets[0]) == v.id
            ]
            return (
                bool(assigned)
                and len(assigned) == len(_writes(fn.body, v.id))
                and all(_template(s.value, set()) for s in assigned)
            )
        if isinstance(v, ast.BinOp) and isinstance(v.op, ast.Add) and _template(v.left, set()):
            v = v.right
        return _template(v, set()) or isinstance(v, ast.Call) and _name(v.func) in helpers

    uses = {
        n
        for n in ast.walk(fn)
        if isinstance(n, ast.Name) and n.id == lines.id and isinstance(n.ctx, ast.Load)
    }
    for stmt in _scope(fn.body):
        match stmt:
            case ast.Call(
                func=ast.Attribute(value=obj, attr="append"), args=[arg], keywords=[]
            ) if obj in uses and formatted(arg):
                uses.remove(obj)
            case ast.Call(
                func=ast.Attribute(value=obj, attr="extend"), args=[arg], keywords=[]
            ) if obj in uses and _name(arg) in helpers:
                uses.remove(obj)
            case ast.Assign(targets=[ast.Subscript(value=obj)], value=arg) if (
                obj in uses and formatted(arg)
            ):
                uses.remove(obj)
    return uses == {lines, test}


def _annotated_template(tree: ast.Module, fn: ast.FunctionDef, text: ast.JoinedStr) -> bool:
    """The formatted method definition must insert locally assembled body lines."""
    match text.values:
        case [
            ast.Constant(value="def "),
            *_,
            ast.FormattedValue(value=ast.IfExp() as body),
            ast.Constant(value="\n"),
        ]:
            pass
        case _:
            return False
    match body.body:
        case ast.Call(func=ast.Attribute(value=sep, attr="join"), args=[ast.Name() as name]):
            lines = _resolved(fn, name)
            choices = [lines.body, lines.orelse] if isinstance(lines, ast.IfExp) else [lines]
            return (
                _name(body.test) == name.id
                and _body_updates(tree, fn, name, body.test)
                and isinstance(body.orelse, ast.Constant)
                and body.orelse.value == "pass"
                and isinstance(_resolved(fn, sep), ast.Constant)
                and all(
                    isinstance(group, ast.List)
                    and all(_template(item, set()) for item in group.elts)
                    for group in choices
                )
            )
    return False


def _method_builders(tree: ast.Module) -> set[str]:
    """A method factory can also return annotations, with one forwarding layer."""
    builders = set()
    forwarded = []
    for fn in tree.body:
        if not isinstance(fn, ast.FunctionDef) or not fn.name.startswith("_"):
            continue
        last = fn.body[-1]
        if not isinstance(last, ast.Return) or not isinstance(last.value, ast.Tuple):
            continue
        parts = last.value.elts
        if len(parts) == 2 and _builder(fn):
            arg = _join(fn, parts[0])
            if arg and _method_lines(fn, arg, fixed=False) and _private_calls(tree, fn):
                builders.add(fn.name)
        if len(parts) == 3 and sum(isinstance(n, ast.Return) for n in _scope(fn.body)) == 1:
            if not _private_calls(tree, fn):
                continue
            if isinstance(parts[0], ast.JoinedStr):
                if _annotated_template(tree, fn, parts[0]) and isinstance(
                    _resolved(fn, parts[1]), ast.Dict
                ):
                    builders.add(fn.name)
            else:
                forwarded.append((fn, last.value))
    return builders | {fn.name for fn, values in forwarded if _from_builder(fn, values, builders)}


def _registry(
    tree: ast.Module, fn: ast.FunctionDef, lines: ast.ListComp, scope: ast.expr, builders: set[str]
) -> bool:
    """The same list supplies both the generated text and its globals."""
    owner = next((n for n in tree.body if isinstance(n, ast.ClassDef) and fn in n.body), None)
    if not owner or len(lines.generators) != 1 or not isinstance(_resolved(fn, scope), ast.Dict):
        return False
    loop = lines.generators[0]
    collection = _name(loop.iter)
    if not (
        isinstance(loop.iter, ast.Attribute)
        and isinstance(lines.elt, ast.Subscript)
        and _name(lines.elt.value) == _name(loop.target)
        and not loop.ifs
        and isinstance(lines.elt.slice, ast.Constant)
        and lines.elt.slice.value == 0
    ):
        return False
    uses = {n for n in ast.walk(owner) if isinstance(n, ast.Attribute) and _name(n) == collection}
    uses.discard(loop.iter)
    globals_uses = {
        n
        for n in ast.walk(fn)
        if isinstance(n, ast.Name) and _name(n) == _name(scope) and isinstance(n.ctx, ast.Load)
    }
    initialized = appended = merged = False
    for method in owner.body:
        if not isinstance(method, ast.FunctionDef):
            continue
        for node in method.body:
            match node:
                case (
                    ast.Assign(targets=[target], value=value)
                    | ast.AnnAssign(target=target, value=value)
                ) if target in uses:
                    if (
                        initialized
                        or method.name != "__init__"
                        or not isinstance(value, ast.List)
                        or value.elts
                    ):
                        return False
                    initialized = True
                    uses.remove(target)
                case ast.Expr(
                    value=ast.Call(
                        func=ast.Attribute(value=seq, attr="append"),
                        args=[ast.Tuple() as data],
                        keywords=[],
                    )
                ) if seq in uses:
                    if len(data.elts) != 3 or not _from_builder(method, data, builders):
                        return False
                    appended = True
                    uses.remove(seq)
                case ast.For(target=ast.Tuple(elts=[_, ast.Name(id=item), _]), iter=seq) if (
                    seq in uses and method is fn
                ):
                    uses.remove(seq)
                    if node.lineno > scope.lineno:  # post-compilation hooks
                        continue
                    match node.body:
                        case [
                            ast.Expr(
                                value=ast.Call(
                                    func=ast.Attribute(value=obj, attr="update"),
                                    args=[ast.Name(id=part)],
                                    keywords=[],
                                )
                            )
                        ] if obj in globals_uses and part == item:
                            globals_uses.remove(obj)
                            merged = True
    return initialized and appended and merged and not uses and globals_uses == {scope}


def _forwards(fn: ast.FunctionDef, call: ast.Call) -> bool:
    """Forward the script, its globals and the optional local namespace together."""
    args = [a.arg for a in fn.args.args]
    if len(call.args) != 4 or len(args) != 4 or call.keywords:
        return False
    script, namespace, local, filename = call.args
    if [_name(script), _name(filename), _name(namespace)] != args[:3] or not _argument(fn, args[2]):
        return False
    match _resolved(fn, local):
        case ast.IfExp(
            test=ast.Compare(
                left=ast.Name(id=name), ops=[ast.Is()], comparators=[ast.Constant(value=None)]
            ),
            body=ast.Dict(keys=[]),
            orelse=ast.Name(id=given),
        ):
            return name == given == args[3] and _argument(fn, given)
    return False


def method_generation(tree: ast.Module, helper: str) -> bool:
    """Require paired builders and prove every route through the private compiler."""
    functions = [f for f in tree.body if isinstance(f, ast.FunctionDef)]
    compiler = next((f for f in functions if f.name == helper), None)
    if not compiler or len(compiler.args.args) != 4:
        return False
    params = [a.arg for a in compiler.args.args]
    match compiler.body[-2:]:
        case [
            ast.Assign(value=ast.Call(args=[_, ast.Name(id=filename), _])),
            ast.Expr(value=ast.Call(args=[_, _, ast.Name(id=target)])),
        ] if params[2:] == [target, filename]:
            if any(_writes(compiler.body, name) for name in params):
                return False
        case _:
            return False
    owners = _call_owners(tree)
    builders = _method_builders(tree)
    direct = False
    for call in _private_calls(tree, compiler):
        fn = owners.get(call)
        if not fn:
            return False
        if (
            len(call.args) == 2
            and [k.arg for k in call.keywords] == [filename]
            and _from_builder(fn, call, builders)
        ):
            direct = True
            continue
        if not _forwards(fn, call):
            return False
        wrapper = [a.arg for a in fn.args.args]
        callers = _private_calls(tree, fn)
        if not callers:
            return False
        for forwarded in callers:
            owner = owners.get(forwarded)
            if (
                not owner
                or len(forwarded.args) != 3
                or any(
                    k.arg != wrapper[3] or not isinstance(k.value, ast.Dict)
                    for k in forwarded.keywords
                )
            ):
                return False
            source, _, scope = forwarded.args
            arg = _join(owner, source)
            if isinstance(arg, ast.ListComp):
                if not _registry(tree, owner, arg, scope, builders):
                    return False
            elif not (
                arg
                and _method_lines(owner, arg, fixed=True)
                and isinstance(_resolved(owner, scope), ast.Dict)
            ):
                return False
    return direct


def contexts(
    tree: ast.Module, *, tests: bool, root: Path | None = None, rel: str = ""
) -> dict[tuple[int, int], str]:
    """The reason for review at a specific call, never a file-wide exemption."""
    result: dict[tuple[int, int], str] = {}
    classes = {s.name for s in tree.body if isinstance(s, ast.ClassDef)}
    modules = _module_fixtures(tree) if tests else {}
    test_module = tests and (Path(rel).name.startswith("test_") or rel.endswith("_test.py"))
    for body in [tree.body, *(c.body for c in tree.body if isinstance(c, ast.ClassDef))]:
        for fn in body:
            if not isinstance(fn, ast.FunctionDef):
                continue
            compiler = _compiler(fn, tree) if body is tree.body else None
            if compiler:
                result[compiler.lineno, compiler.col_offset] = (
                    METHODS if method_generation(tree, fn.name) else GENERATION
                )
            if not tests:
                continue
            for call in _scope(fn.body):
                if not isinstance(call, ast.Call) or len(call.args) != 1 or call.keywords:
                    continue
                reason = None
                if _name(call.func) == "pickle.loads":
                    reason = _pickle_reason(
                        tree, fn, body, call, classes, root if test_module else None, rel
                    )
                elif _name(call.func) == "exec":
                    reason = _import_reason(
                        fn, call.args[0], modules, root if test_module else None
                    )
                if reason:
                    result[call.lineno, call.col_offset] = reason
    return result
