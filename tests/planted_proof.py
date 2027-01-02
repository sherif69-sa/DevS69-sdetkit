"""The fixture catalog shared by the proof page and CI. Execution evidence is separate."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import NamedTuple

from tests import planted_matrix, planted_matrix_js, planted_matrix_langs
from tests.planted_matrix import Defect


class Project(NamedTuple):
    name: str
    description: str
    base: Callable[[Path], None]
    defects: tuple[Defect, ...]
    downloads: frozenset[str] = frozenset()

    def source(self, defect: Defect) -> str:
        if not defect.covered:
            return "gap"
        if defect.network:
            return {"code_security": "OSV", "dependencies": "deps.dev"}[defect.lane]
        if defect.lane in self.downloads:
            return "Maven"
        return "default"


_DESCRIPTIONS = {
    "go": ("Go", "A Go module tested with `go test`"),
    "rust": ("Rust", "A Cargo crate tested with `cargo test`"),
    "java": ("Java", "A Maven project tested with JUnit 5"),
}
PROJECTS = (
    Project(
        "Python",
        "A Python package tested with pytest",
        planted_matrix._base,
        planted_matrix.DEFECTS,
    ),
    Project(
        "JavaScript",
        "An npm package tested with `node --test`",
        planted_matrix_js.base,
        planted_matrix_js.DEFECTS,
    ),
    *(
        Project(*_DESCRIPTIONS[m.language], m.base, m.defects, m.network)
        for m in planted_matrix_langs.MATRICES
    ),
)
