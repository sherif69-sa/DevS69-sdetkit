"""Call-specific HTTP evidence for the front door. Standalone warnings are unchanged."""

from __future__ import annotations

import ast
from collections.abc import Iterator

from .python_review import _name, _scope, _writes

TEST_CALL = "The call is in a test body. Keep the test bounded even when the server stalls."
STATUS = "This looks up a status code in requests.codes."
NONCE = "HTTP Digest client nonce with fresh random input."
PROTOCOL = "Legacy algorithm selected for HTTP Digest compatibility. Prefer a modern challenge."
MINOR = {
    ("SEC_NETWORK_TIMEOUT", "warn"): (TEST_CALL, STATUS),
    ("SEC_WEAK_HASH", "warn"): (NONCE, PROTOCOL),
}


_CALLS = {
    f"requests.{verb}" for verb in ("request", "get", "post", "put", "patch", "delete", "head")
}


def _test_calls(fn: ast.FunctionDef) -> dict[tuple[int, int], str]:
    """Require a test function in a test module and an assertion or fixture-driven request."""
    if not fn.name.startswith("test_"):
        return {}
    checks: set[ast.AST] = set()
    for stmt in _scope(fn.body):
        if (
            isinstance(stmt, ast.Call)
            and isinstance(stmt.func, ast.Attribute)
            and stmt.func.attr == "raise_for_status"
            and isinstance(stmt.func.value, ast.Call)
        ):
            checks.add(stmt.func.value)
        if isinstance(stmt, ast.Assert):
            checks.update(ast.walk(stmt.test))
        if isinstance(stmt, ast.With) and any(
            isinstance(i.context_expr, ast.Call)
            and _name(i.context_expr.func) in {"pytest.raises", "pytest.warns"}
            for i in stmt.items
        ):
            checks.update(_scope(stmt.body))
    params = {a.arg for a in fn.args.args}
    for stmt in _scope(fn.body):
        if (
            isinstance(stmt, ast.Assign)
            and len(stmt.targets) == 1
            and isinstance(stmt.targets[0], ast.Name)
        ):
            var = stmt.targets[0].id
            if any(
                isinstance(n, ast.Name) and n.id == var and n.lineno > stmt.lineno for n in checks
            ):
                checks.update(ast.walk(stmt.value))
    result = {}
    for node in _scope(fn.body):
        if not isinstance(node, ast.Call):
            continue
        name = _name(node.func)
        if name == "requests.codes.get":
            result[node.lineno, node.col_offset] = STATUS
        elif name in _CALLS and (
            node in checks
            or node.args
            and isinstance(node.args[0], ast.Call)
            and _name(node.args[0].func) in params
        ):
            result[node.lineno, node.col_offset] = TEST_CALL
    return result


def _nonce(body: list[ast.stmt], index: int, value: ast.expr) -> ast.Call | None:
    """The client nonce is a short hex string made immediately after adding random bytes."""
    if index == 0:
        return None
    match value:
        case ast.Call(func=ast.Attribute(value=encoded, attr="encode"), args=[], keywords=[]):
            value = encoded
    match value:
        case ast.Subscript(
            value=ast.Call(
                func=ast.Attribute(
                    value=ast.Call(args=[ast.Name(id=material)]) as call, attr="hexdigest"
                ),
                args=[],
                keywords=[],
            ),
            slice=ast.Slice(lower=None, upper=ast.Constant(value=16), step=None),
        ) if _name(call.func) == "hashlib.sha1":
            match body[index - 1]:
                case ast.AugAssign(
                    target=ast.Name(id=target),
                    op=ast.Add(),
                    value=ast.Call(func=random, args=[ast.Constant(value=int(size))], keywords=[]),
                ) if target == material and _name(random) == "os.urandom" and size >= 8:
                    return call
    return None


def _selection(condition: ast.expr) -> tuple[str, set[str]]:
    terms = (
        condition.values
        if isinstance(condition, ast.BoolOp) and isinstance(condition.op, ast.Or)
        else [condition]
    )
    names, options = set(), set()
    for term in terms:
        match term:
            case ast.Compare(
                left=ast.Name(id=name),
                ops=[ast.Eq()],
                comparators=[ast.Constant(value=str(option))],
            ):
                names.add(name)
                options.add(option)
            case _:
                return "", set()
    return (names.pop(), options) if len(names) == 1 else ("", set())


def _chain(start: ast.If) -> Iterator[ast.If]:
    current = start
    while True:
        yield current
        if len(current.orelse) != 1 or not isinstance(current.orelse[0], ast.If):
            return
        current = current.orelse[0]


def _protocol(fn: ast.FunctionDef, start: ast.If, required: set[str]) -> dict[tuple[int, int], str]:
    """Require a shared algorithm switch with an alternative SHA-256 implementation."""
    branches: list[tuple[str, set[str], str, ast.Call]] = []
    for node in _chain(start):
        match node:
            case ast.If(
                test=test,
                body=[
                    ast.FunctionDef() as helper,
                    ast.Assign(targets=[ast.Name(id=slot)], value=ast.Name(id=used) as ref),
                ],
            ):
                if slot not in required or helper.name != used or len(helper.args.args) != 1:
                    continue
                if [n for n in ast.walk(fn) if isinstance(n, ast.Name) and n.id == used] != [ref]:
                    continue
                match helper.body[-1]:
                    case ast.Return(
                        value=ast.Call(
                            func=ast.Attribute(
                                value=ast.Call(args=[ast.Name(id=data)]) as call, attr="hexdigest"
                            ),
                            args=[],
                            keywords=[],
                        )
                    ) if data == helper.args.args[0].arg:
                        selector, choices = _selection(test)
                        if selector:
                            branches.append((selector, choices, slot, call))
    modern = {
        (name, slot)
        for name, options, slot, call in branches
        if options == {"SHA-256"} and _name(call.func) == "hashlib.sha256"
    }
    result = {}
    for name, options, slot, call in branches:
        if (name, slot) not in modern:
            continue
        allowed = {"hashlib.md5": {"MD5", "MD5-SESS"}, "hashlib.sha1": {"SHA", "SHA-SESS"}}
        if not options or not options <= allowed.get(_name(call.func), set()):
            continue
        match call.keywords:
            case [ast.keyword(arg="usedforsecurity", value=ast.Constant(value=False))]:
                result[call.lineno, call.col_offset] = PROTOCOL
    return result


def _digest_header(fn: ast.FunctionDef) -> bool:
    match fn.body[-1]:
        case ast.Return(
            value=ast.JoinedStr(values=[ast.Constant(value=str(prefix)), *_])
            | ast.BinOp(left=ast.Constant(value=str(prefix)), op=ast.Add())
        ):
            return prefix.startswith("Digest ")
    return False


def _header_inputs(fn: ast.FunctionDef) -> set[str]:
    """Follow local values contributing to the returned header, including field assignments."""

    def reads(expr: ast.AST) -> set[str]:
        return {
            n.id for n in ast.walk(expr) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)
        }

    required = reads(fn.body[-1])
    for stmt in sorted(_scope(fn.body[:-1]), key=lambda n: -getattr(n, "lineno", 0)):
        if isinstance(stmt, ast.FunctionDef) and stmt.name in required:
            required.update(reads(stmt))
        if isinstance(stmt, (ast.Assign, ast.AugAssign)):
            targets = stmt.targets if isinstance(stmt, ast.Assign) else [stmt.target]
            if any(
                _name(t.value if isinstance(t, ast.Subscript) else t) in required for t in targets
            ):
                required.update(reads(stmt.value))
    return required


def _client_nonce(cls: ast.ClassDef, header: ast.FunctionDef) -> ast.Call | None:
    for index, stmt in enumerate(header.body):
        if (
            not isinstance(stmt, ast.Assign)
            or len(stmt.targets) != 1
            or _name(stmt.targets[0]) != "cnonce"
        ):
            continue
        if _writes(header.body, "cnonce") != stmt.targets:
            continue
        match stmt.value:
            case ast.Call(func=ast.Attribute(value=ast.Name(id="self"), attr=helper) as method) if (
                helper.startswith("_")
            ):
                uses = [
                    n for n in ast.walk(cls) if isinstance(n, ast.Attribute) and n.attr == helper
                ]
                defs = [n for n in cls.body if isinstance(n, ast.FunctionDef) and n.name == helper]
                if uses == [method] and len(defs) == 1:
                    body = defs[0].body
                    if isinstance(body[-1], ast.Return) and body[-1].value:
                        return _nonce(body, len(body) - 1, body[-1].value)
            case _:
                return _nonce(header.body, index, stmt.value)
    return None


def contexts(tree: ast.Module, *, tests: bool) -> dict[tuple[int, int], str]:
    result = {}
    owners: list[ast.Module | ast.ClassDef] = [
        tree,
        *(c for c in tree.body if isinstance(c, ast.ClassDef)),
    ]
    for owner in owners:
        for fn in owner.body:
            if not isinstance(fn, ast.FunctionDef):
                continue
            if tests and (isinstance(owner, ast.Module) or owner.name.startswith("Test")):
                result.update(_test_calls(fn))
            if isinstance(owner, ast.ClassDef) and _digest_header(fn):
                required = _header_inputs(fn)
                for stmt in fn.body:
                    if isinstance(stmt, ast.If):
                        result.update(_protocol(fn, stmt, required))
                if "cnonce" not in required:
                    continue
                call = _client_nonce(owner, fn)
                if call:
                    result[call.lineno, call.col_offset] = NONCE
    return result
