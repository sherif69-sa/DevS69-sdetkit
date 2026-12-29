"""Use synthetic source only. No generated code is run."""

import ast

import pytest

from sdetkit.gates import python_review

_METHODS = r"""
def _render():
    lines = ["def method(self):", "    return 1"]
    return "\n".join(lines), {}

def _install(text, symbols, target=None, label=""):
    code = compile(text, label, "exec")
    eval(code, symbols, target)

def add_method(cls):
    text, symbols = _render()
    _install(text, symbols, label=cls.__name__)
    cls.method = symbols["method"]

def _cache(text, label, symbols, target=None):
    output = {} if target is None else target
    _install(text, symbols, output, label)
    return output

def extra(cls):
    lines = ["def extra(self):"]
    lines.append("    return 2")
    return _cache("\n".join(lines), cls.__name__, {}, target={"cls": cls})["extra"]
"""

_REGISTRY = r"""
class Factory:
    def __init__(self):
        self.pieces = []

    def register(self):
        text, context = _render()
        self.pieces.append((text, context, self.attach))

    def methods(self):
        source = "\n".join([piece[0] for piece in self.pieces])
        namespace = {}
        for _, context, _ in self.pieces:
            namespace.update(context)
        return _cache(source, "methods", namespace)
"""


def _verified(source: str) -> bool:
    tree = ast.parse(source)
    helper = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "_install")
    # Unproven contexts still follow the original review or blocker path.
    if not python_review._compiler(helper, tree):
        return False
    return python_review.method_generation(tree, helper.name)


@pytest.mark.parametrize("source", [_METHODS, _METHODS + _REGISTRY])
def test_paired_builders_and_local_wrapper(source: str) -> None:
    assert _verified(source)


@pytest.mark.parametrize(
    ("before", "after"),
    [
        ("compile(text, label", 'compile(text, "<generated>"'),
        ('"    return 1"', "other"),
        ('"    return 1"', "other + suffix"),
        ('"    return 1"', 'f"{other}"'),
        ('lines.append("    return 2")', "alias = lines"),
        ('lines.append("    return 2")', "lines.append(other)"),
        ("_install(text, symbols, output", "_install(text, external, output"),
        ('_cache(source, "methods", namespace)', '_cache(source, "methods", {})'),
        ("namespace.update(context)", "namespace.update(other)"),
        ("namespace = {}", "namespace = {}\n        namespace.update(other)"),
        ("_install(text, symbols, output", "_install(text, symbols, other"),
        ("piece[0]", "piece[1]"),
        ("(text, context, self.attach)", "(text, other, self.attach)"),
        ("self.pieces = []", "self.pieces = provided"),
        ("self.pieces = []", "self.pieces = []\n        alias = self.pieces"),
        ("self.pieces = []", "self.pieces = []\n        self.pieces[0] = other"),
        ("class Factory:", "alias = _cache\nclass Factory:"),
        ("class Factory:", "alias = _render\nclass Factory:"),
        (
            "class Factory:",
            'def another(data):\n    _cache("\\n".join([data]), "x", {})\nclass Factory:',
        ),
    ],
)
def test_unproven_method_source_or_namespace(before: str, after: str) -> None:
    source = _METHODS + _REGISTRY
    assert before in source
    assert not _verified(source.replace(before, after))


def test_registered_annotated_method_uses_local_template_and_namespace() -> None:
    source = (
        _METHODS
        + r"""
def _signature(name):
    lines = ["return self"]
    newline = "\n    "
    return f'def {name}(self):\n    {newline.join(lines) if lines else "pass"}\n', {}, {}

def _annotated():
    text, scope, hints = _signature("make")
    return text, scope, hints
"""
        + _REGISTRY.replace("text, context = _render()", "text, context, hints = _annotated()")
    )
    assert _verified(source)
    assert not _verified(source.replace("text, scope, hints\n", "text, other, hints\n"))
    assert not _verified(source.replace('newline.join(lines) if lines else "pass"', "other"))
    assert not _verified(source.replace('lines = ["return self"]', "lines = other"))
    for expr in (
        "lines.append(unknown)",
        "lines.extend(unknown)",
        "other = lines",
        "lines[0] = unknown",
    ):
        assert not _verified(source.replace("    newline =", f"    {expr}\n    newline ="))
