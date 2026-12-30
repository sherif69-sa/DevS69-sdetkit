"""Offline Python test review. Each finding is a hypothesis for a reviewer.

Parse source without importing it. The checks recognize common Python test idioms.
They cannot establish that a callback ran, interpret arbitrary helpers or infer the
contract for a test. A file with no findings still needs execution and review.
"""

from __future__ import annotations

import ast
import re
import tokenize
from collections.abc import Iterator
from pathlib import Path
from typing import Any

_Function = ast.FunctionDef | ast.AsyncFunctionDef
_SCOPE = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)
_SQL_NAMES = {"sql", "query", "stmt", "statement", "command", "sql_text", "query_text"}
_ALIAS = re.compile(r"\bas(?:\\s[+*]?|\s)+\((?!\?:)", re.I)
_HINTS = {
    "sql_alias_case": (
        "The test double captures a SQL alias after converting case.",
        "Match the original query with a case-insensitive pattern and check mixed-case aliases.",
    ),
    "empty_loop": (
        "The assertions may all be skipped when the input is empty.",
        "Check the expected item count or prove the expected item was visited.",
    ),
    "unverified_callback": (
        "Only a callback checks the result. It may never run.",
        "Record callback invocations and assert their expected count after completion.",
    ),
    "broad_exception": (
        "The test accepts a broad exception that can hide an unrelated failure.",
        "Check the documented exception type and verify the resulting state.",
    ),
    "threaded_patch": (
        "A thread target installs a mock that may change shared state across workers.",
        "Install the patch once around the worker lifetime or inject an isolated dependency.",
    ),
    "missing_assertion": (
        "No observable assertion was recognized in this test.",
        "Verify the result or side effect and inspect any delegated assertions or smoke-test intent.",
    ),
}


def _name(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    return node.attr if isinstance(node, ast.Attribute) else ""


def _body(scope: ast.Module | ast.ClassDef | _Function) -> Iterator[ast.AST]:
    """Visit the current scope only, in source order."""
    stack: list[ast.AST] = list(reversed(scope.body))
    while stack:
        node = stack.pop()
        if not isinstance(node, _SCOPE):
            yield node
            stack.extend(reversed(list(ast.iter_child_nodes(node))))


def _folded(node: ast.AST, names: set[str]) -> bool:
    for part in ast.walk(node):
        if isinstance(part, ast.Name) and part.id in names:
            return True
        if isinstance(part, ast.Call) and isinstance(part.func, ast.Attribute):
            if part.func.attr in {"lower", "upper", "casefold"} and any(
                _name(value) in _SQL_NAMES for value in ast.walk(part.func.value)
            ):
                return True
    return False


def _alias(node: ast.AST, names: set[str]) -> bool:
    if isinstance(node, ast.Call) and _name(node.func) == "compile" and node.args:
        node = node.args[0]
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return _ALIAS.search(node.value) is not None
    return isinstance(node, ast.Name) and node.id in names


def _alias_lines(scope: ast.Module | ast.ClassDef | _Function, patterns: set[str]) -> Iterator[int]:
    folded: set[str] = set()
    for node in _body(scope):
        if isinstance(node, (ast.Assign, ast.AnnAssign)) and node.value is not None:
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                if not isinstance(target, ast.Name):
                    continue
                for names, check in ((folded, _folded), (patterns, _alias)):
                    if check(node.value, names):
                        names.add(target.id)
                    else:
                        names.discard(target.id)
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if node.func.attr not in {"match", "search", "fullmatch", "finditer", "findall"}:
                continue
            receiver = node.func.value
            if _name(receiver) == "re" and len(node.args) >= 2:
                pattern, subject = node.args[:2]
            elif node.args:
                pattern, subject = receiver, node.args[0]
            else:
                continue
            if _alias(pattern, patterns) and _folded(subject, folded):
                yield node.lineno


def _broad(node: ast.AST) -> bool:
    if isinstance(node, ast.ExceptHandler):
        catches_all = node.type is None or _name(node.type) in {"Exception", "BaseException"}
        return (
            catches_all and len(node.body) == 1 and isinstance(node.body[0], (ast.Pass, ast.Return))
        )
    if (
        isinstance(node, ast.Call)
        and _name(node.func) in {"raises", "assertRaises", "assertRaisesRegex"}
        and node.args
    ):
        first = node.args[0]
        types = first.elts if isinstance(first, ast.Tuple) else [first]
        return any(_name(item) in {"Exception", "BaseException"} for item in types)
    return False


def _checks(node: ast.AST, helpers: set[str]) -> bool:
    if isinstance(node, ast.Assert):
        return not (isinstance(node.test, ast.Constant) and bool(node.test.value))
    if not isinstance(node, ast.Call):
        return False
    name = _name(node.func)
    return (
        name.startswith("assert")
        or name in {"raises", "warns", "fail"}
        or (isinstance(node.func, ast.Name) and name in helpers)
    )


def _worker_names(tree: ast.Module) -> set[str]:
    workers: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        if _name(node.func) == "Thread":
            workers.update(_name(kw.value) for kw in node.keywords if kw.arg == "target")
        elif isinstance(node.func, ast.Attribute) and node.args:
            if node.func.attr in {"map", "submit"} and _name(node.func.value) in {
                "pool",
                "executor",
                "thread_pool",
                "threads",
            }:
                workers.add(_name(node.args[0]))
    return workers


def _loop_line(checks: list[ast.AST], body: list[ast.AST]) -> int | None:
    for node in body:
        if not isinstance(node, (ast.For, ast.AsyncFor)):
            continue
        if isinstance(node.iter, (ast.Tuple, ast.List, ast.Set)) and node.iter.elts:
            continue
        if (
            isinstance(node.iter, ast.Call)
            and _name(node.iter.func) == "range"
            and len(node.iter.args) == 1
        ):
            count = node.iter.args[0]
            if isinstance(count, ast.Constant) and isinstance(count.value, int) and count.value > 0:
                continue
        members = set(ast.walk(node))
        if all(check in members for check in checks):
            return node.lineno
    if len(checks) == 1 and isinstance(checks[0], ast.Assert):
        expr = checks[0].test
        if isinstance(expr, ast.Call) and _name(expr.func) == "all" and expr.args:
            if isinstance(expr.args[0], ast.GeneratorExp):
                return expr.lineno
    return None


def _review_test(function: _Function, helpers: set[str]) -> Iterator[tuple[int, str]]:
    body = list(_body(function))
    broad = [n for n in body if _broad(n)]
    for node in broad:
        if isinstance(node, (ast.Call, ast.ExceptHandler)):
            yield node.lineno, "broad_exception"
    local = {
        f.name
        for f in function.body
        if isinstance(f, _Function) and any(_checks(n, helpers) for n in _body(f))
    }
    checks = [n for n in body if _checks(n, helpers | local)]
    if checks:
        line = _loop_line(checks, body)
        if line is not None:
            yield line, "empty_loop"
        return
    if broad or any(
        isinstance(n, ast.Call) and _name(n.func) in {"skip", "xfail", "skipTest"} for n in body
    ):
        return
    for node in body:
        if isinstance(node, ast.Call):
            args = [*node.args, *(k.value for k in node.keywords)]
            if any(isinstance(arg, ast.Name) and arg.id in local for arg in args):
                yield node.lineno, "unverified_callback"
                return
    yield function.lineno, "missing_assertion"


def analyze(path: Path, *, require_test: bool = False) -> list[dict[str, Any]]:
    """Read one Python source file and return review findings in source order."""
    try:
        if not path.is_file() or path.suffix != ".py":
            raise ValueError("expected a Python file")
        with tokenize.open(path) as source:
            text = source.read()
        if not text.strip():
            raise ValueError("empty input")
        tree = ast.parse(text)
    except (OSError, ValueError, SyntaxError, RecursionError, LookupError) as exc:
        raise ValueError("Expected readable, nonempty Python source with valid syntax.") from exc

    workers = _worker_names(tree)
    patterns: set[str] = set()
    issues = {(line, "sql_alias_case") for line in _alias_lines(tree, patterns)}
    functions = [n for n in ast.walk(tree) if isinstance(n, _Function)]
    if require_test and not any(f.name.startswith("test") for f in functions):
        raise ValueError("no test functions found in the selected source")
    helpers = {
        f.name
        for f in tree.body
        if isinstance(f, _Function)
        and not f.name.startswith("test")
        and any(_checks(n, set()) for n in _body(f))
    }
    for function in functions:
        issues.update((line, "sql_alias_case") for line in _alias_lines(function, patterns.copy()))
        if function.name in workers:
            for n in (*_body(function), *function.decorator_list):
                if isinstance(n, ast.Call) and (
                    _name(n.func) == "patch"
                    or isinstance(n.func, ast.Attribute)
                    and n.func.attr == "object"
                    and _name(n.func.value) == "patch"
                ):
                    issues.add((n.lineno, "threaded_patch"))
        if function.name.startswith("test"):
            issues.update(_review_test(function, helpers))
    return [
        {"rule": rule, "line": line, "message": _HINTS[rule][0], "fix": _HINTS[rule][1]}
        for line, rule in sorted(issues)
    ]
