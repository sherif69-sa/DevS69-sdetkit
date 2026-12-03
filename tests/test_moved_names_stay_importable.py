"""Names that moved out of sdetkit.doctor and sdetkit.repo stay importable from them.

When the two modules were split up, every name that moved stayed importable from the
module it came from through a `from .doctor_base import NAME as NAME` import. CodeQL's
py/unused-import flagged those 73 imports, since neither module uses them. A module
`__getattr__` now loads each one from its new module the first time it is asked for.
"""

from __future__ import annotations

import ast
import importlib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
MODULES = ("doctor", "repo")


@pytest.mark.parametrize("label", MODULES)
def test_every_moved_name_is_the_object_in_its_new_module(label: str) -> None:
    module = importlib.import_module(f"sdetkit.{label}")
    moved = module._MOVED
    moved_modules = getattr(module, "_MOVED_MODULES", frozenset())

    assert moved
    for name, home in moved.items():
        assert getattr(module, name) is getattr(importlib.import_module(f"sdetkit.{home}"), name)
    for name in moved_modules:
        assert getattr(module, name) is importlib.import_module(f"sdetkit.{name}")


def test_a_moved_name_imports_with_from_import() -> None:
    from sdetkit.doctor import ENTERPRISE_RERUN_FAILED_COMMAND, upgrade_audit
    from sdetkit.doctor_base import ENTERPRISE_RERUN_FAILED_COMMAND as in_doctor_base
    from sdetkit.repo import Finding
    from sdetkit.repo_base import Finding as in_repo_base

    assert ENTERPRISE_RERUN_FAILED_COMMAND == in_doctor_base
    assert Finding is in_repo_base
    assert upgrade_audit.__name__ == "sdetkit.upgrade_audit"


@pytest.mark.parametrize("label", MODULES)
def test_an_unknown_name_still_raises_attribute_error(label: str) -> None:
    module = importlib.import_module(f"sdetkit.{label}")

    with pytest.raises(AttributeError, match="no_such_name"):
        _ = module.no_such_name


@pytest.mark.parametrize("label", MODULES)
def test_no_re_export_import_is_left_unused(label: str) -> None:
    tree = ast.parse((ROOT / "src" / "sdetkit" / f"{label}.py").read_text(encoding="utf-8"))
    used = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
    re_exports = [
        alias.name
        for node in tree.body
        if isinstance(node, ast.ImportFrom)
        for alias in node.names
        if alias.asname == alias.name
    ]

    assert [name for name in re_exports if name not in used] == []
