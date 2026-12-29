"""Keep the release boundary visible even in source archives without Git tags."""

import re
from pathlib import Path

_CHANGELOG = Path(__file__).resolve().parents[1] / "CHANGELOG.md"


def _section(heading: str) -> str:
    text = _CHANGELOG.read_text(encoding="utf-8")
    sections = re.split(r"^## (.+)$", text, flags=re.MULTILINE)
    assert sections[1::2].count(heading) == 1, f"Expected one ## {heading}"
    return sections[sections.index(heading) + 1]


def test_release_notes_separate_the_front_door_from_the_original_verifier() -> None:
    before, after = _section("[2.0.0]"), _section("[2.1.0]")
    for feature in ("sdetkit verify change", "sdetkit mcp", "verify change --working-tree"):
        assert f"`{feature}`" in before
    # v2.0.0 already dispatched all six tools, despite its shorter CLI help.
    for tool in (
        "verify_change",
        "gate_fast",
        "doctor",
        "diagnose_failure",
        "run_mutation",
        "auto_fix",
    ):
        assert f"`{tool}`" in before
    for feature in ("sdetkit attack", "sdetkit cockpit", "sdetkit radar", "sdetkit scan"):
        assert f"`{feature}`" in after
        assert f"`{feature}`" not in before
    assert "`sdetkit attack --profile release`" in after
    assert "`attack`" in after


def test_original_change_verifier_notes_appear_once_under_the_tag_that_shipped_them() -> None:
    before = _section("[2.0.0]")
    for note in (
        "`verify change` verifies every project a change touches",
        "`verify change` measures Java coverage when the pom sets its own",
        "Concurrent runs no longer break the evidence workspace",
    ):
        assert note in before
        assert _CHANGELOG.read_text(encoding="utf-8").count(note) == 1


def test_release_notes_point_to_the_resolved_corpus_results() -> None:
    notes = _section("[2.1.0]")
    assert "docs/field-corpus.md#the-corpus-today" in notes
    assert "docs/planted-defect-proof.md" in notes
    for obsolete in (
        "The release profile matches none",
        "Both profiles still give attrs a false NO_SHIP",
        "An npm package is not tested yet",
        "It is not a required check yet",
    ):
        assert obsolete not in notes
