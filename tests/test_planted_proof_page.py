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


def test_an_online_row_names_the_service_its_lane_asks() -> None:
    # With `sdetkit attack --online` the code security lane asks OSV about each pinned version,
    # and the dependencies lane asks deps.dev for the licenses a lockfile leaves out.
    rows = [row for row in render_planted_proof.render().splitlines() if "`--online`" in row]
    licenses = [row for row in rows if "`provenance.LICENSE_RISK`" in row]
    vulnerable = [row for row in rows if "`security.SEC_DEP_VULN`" in row]

    assert licenses and vulnerable
    assert len(licenses) + len(vulnerable) == len(rows)
    for row in licenses:
        assert "| dependencies |" in row
        assert "asks deps.dev)" in row and "OSV" not in row
    for row in vulnerable:
        assert "| code security |" in row
        assert "asks OSV)" in row and "deps.dev" not in row


def test_categories_separate_lookup_results_from_build_setup_and_gaps() -> None:
    rows = render_planted_proof.render().splitlines()
    # Total, default, Maven, without lookups, OSV, deps.dev, with lookups, gaps.
    assert "| dependencies | 20 | 11 | 0 | 11 | 4 | 3 | 18 | 2 |" in rows
    assert "| project checks | 21 | 15 | 3 | 18 | 0 | 0 | 18 | 3 |" in rows
    assert "| Java | 21 | 6 | 9 | 15 | 1 | 1 | 17 | 4 |" in rows
    assert "| All | 105 | 74 | 9 | 83 | 4 | 3 | 90 | 15 |" in rows
    assert "Every pull request" not in "\n".join(rows)
    assert sum("| missed:" in row for row in rows) == 15
    assert sum("(with `--online`" in row for row in rows) == 7
    assert sum("(Maven)" in row for row in rows) == 9
