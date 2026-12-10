"""docs/planted-defect-proof.md is what the planted-defect matrices prove, no more.

The page is generated from the matrices the tests run; this test fails when the committed page
and the matrices disagree (regenerate with `python scripts/render_planted_proof.py`).
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_SPEC = importlib.util.spec_from_file_location(
    "render_planted_proof", ROOT / "scripts" / "render_planted_proof.py"
)
assert _SPEC and _SPEC.loader
render_planted_proof = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(render_planted_proof)


def test_the_committed_page_matches_the_matrices() -> None:
    assert render_planted_proof.main(["--check"]) == 0, (
        "docs/planted-defect-proof.md is out of date: run python scripts/render_planted_proof.py"
    )


def test_every_planted_problem_is_described_and_every_miss_says_why() -> None:
    page = render_planted_proof.render()
    for language in ("Python", "JavaScript", "Go", "Rust", "Java"):
        assert f"## {language}" in page
    assert "| missed:  |" not in page and "missed: |" not in page
    for problem in render_planted_proof.PROBLEMS.values():
        assert problem in page
