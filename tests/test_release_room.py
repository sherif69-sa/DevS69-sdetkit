"""Tests for the release room evidence dossier and its renderers."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from sdetkit import cockpit, lockfiles, release_room
from sdetkit.verdict import build_verdict

REPO_ROOT = Path(__file__).resolve().parents[1]

# Claims the dossier used to print without evidence. None may appear in any format.
FABRICATED_MARKERS = (
    "SOC2",
    "SOC 2",
    "ISO 27001",
    "FedRAMP",
    "CERTIFIED",
    "APPROVED",
    "98.4%",
    "89.2%",
    "92.4",
    "+14.2%",
    "OPTIMAL",
)


@pytest.fixture(autouse=True)
def gate_fast_stub(monkeypatch: pytest.MonkeyPatch) -> None:
    # The real gate fast on this repository would run its whole test suite from inside it,
    # and that suite runs these tests again.
    monkeypatch.setattr(
        cockpit,
        "_run_gate_fast",
        lambda _root: {"schema_version": "sdetkit.verdict.v1", "decision": "SHIP", "reasons": []},
    )


def test_build_release_dossier_structure() -> None:
    dossier = release_room.build_release_dossier(REPO_ROOT, title="Enterprise Release Dossier")
    assert dossier["schema_version"] == "sdetkit.release_dossier.v1"
    assert dossier["title"] == "Enterprise Release Dossier"
    assert dossier["verdict"] in ("SHIP", "REVIEW", "NO_SHIP", "NOT_RUN")
    assert "readiness_score" in dossier
    assert "score_value" in dossier
    assert "compliance" in dossier
    assert dossier["compliance"]["status"] == "NOT_ASSESSED"
    assert dossier["compliance"]["standard"] is None
    assert "digest" in dossier["compliance"]
    assert dossier["audit_sign_offs"] == []
    assert dossier["sign_off"]["status"] == "PENDING_HUMAN_REVIEW"
    assert "dimensions" in dossier

    dims = dossier["dimensions"]
    assert "doctor" in dims
    assert "security" in dims
    assert "remediation" in dims
    assert "mutation" in dims
    assert "reliability_trend" in dims
    assert "quarantine" in dims
    assert "blast_radius" in dims
    assert "sharding" in dims
    assert "polyglot" in dims
    assert "provenance" in dims


def test_render_release_dossier_markdown() -> None:
    dossier = release_room.build_release_dossier(REPO_ROOT)
    md = release_room.render_release_dossier_markdown(dossier)
    assert "# SDETKit Executive Release Dossier" in md
    assert "Quality Radar Dimension Summary" in md
    assert "Compliance and Sign-Off" in md
    assert "Doctor Health" in md
    assert "Readiness Score:" in md


def test_render_release_dossier_html() -> None:
    dossier = release_room.build_release_dossier(REPO_ROOT)
    html = release_room.render_release_dossier_html(dossier)
    assert "<!DOCTYPE html>" in html
    assert '<html lang="en">' in html
    assert "Executive Release Dossier" in html
    assert "Quality Radar Subsystems" in html
    assert "Compliance and Sign-Off" in html
    assert "@media print" in html
    assert 'class="card"' in html


def _stub_radar(verdict: str = "SHIP", gate: str | None = "SHIP") -> dict[str, Any]:
    radar: dict[str, Any] = {
        "verdict": verdict,
        "score": "100/100",
        "score_value": 100,
        "recommendation": "Every check that ran passed.",
        "workspace": {"repo_name": "demo", "branch": "main", "commit": "abc1234", "surfaces": []},
        "doctor": {"score": "100%", "status": "pass"},
        "security": {"scanned": False, "clean": None, "findings_count": None},
        "remediation": {"clean_tree": True, "safe_to_auto_fix": False, "classification": "CLEAN"},
        "mutation": {"status": "active", "operators": ["comparison_inversion"]},
        "trend": {"rvi_score": 77.5, "direction": "IMPROVING", "snapshots_count": 3},
    }
    if gate is not None:
        radar["gate_fast"] = {
            "decision": gate,
            "reasons": [] if gate == "SHIP" else ["pytest failed"],
            "next_action": "" if gate == "SHIP" else "fix the failing test",
        }
        radar["verdict_record"] = build_verdict(
            source="cockpit",
            decision=verdict,
            reasons=[f"gate fast: {gate}"],
            next_action=radar["recommendation"],
        )
    return radar


@pytest.fixture
def stubbed_dossier_inputs(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cockpit, "run_radar_checks", lambda *_a, **_k: _stub_radar())
    monkeypatch.setattr(
        lockfiles,
        "audit_provenance",
        lambda *_a, **_k: {"verdict": "PASS", "total_packages": 2, "dependency_tree_digest": ""},
    )


@pytest.mark.usefixtures("stubbed_dossier_inputs")
def test_a_ship_dossier_certifies_nothing_and_fills_no_gaps(tmp_path: Path) -> None:
    dossier = release_room.build_release_dossier(tmp_path)
    dims = dossier["dimensions"]

    assert dossier["verdict"] == "SHIP"
    assert dossier["compliance"]["status"] == "NOT_ASSESSED"
    assert dossier["compliance"]["digest"] is None
    assert dossier["audit_sign_offs"] == []
    assert dims["mutation"] == {"status": "not_measured", "score": None, "mutants_tested": None}
    assert dims["blast_radius"]["status"] == "not_measured"
    assert dims["blast_radius"]["risk_tier"] is None
    assert dims["sharding"]["status"] == "not_measured"
    assert dims["sharding"]["sharding_efficiency"] is None
    assert dims["security"] == {"scanned": False, "clean": None, "findings_count": None}
    assert "ascii_purity" not in dims["doctor"]

    rendered = (
        json.dumps(dossier),
        release_room.render_release_dossier_markdown(dossier),
        release_room.render_release_dossier_html(dossier),
    )
    for text in rendered:
        for marker in FABRICATED_MARKERS:
            assert marker not in text, marker
    md = rendered[1]
    assert "not scanned" in md
    assert "not measured" in md
    assert "PENDING_HUMAN_REVIEW" in md


@pytest.mark.usefixtures("stubbed_dossier_inputs")
def test_dossier_reads_the_trend_keys_the_radar_emits(tmp_path: Path) -> None:
    trend = release_room.build_release_dossier(tmp_path)["dimensions"]["reliability_trend"]
    assert trend == {"rvi": 77.5, "trajectory": "IMPROVING", "snapshots_evaluated": 3}


@pytest.mark.usefixtures("stubbed_dossier_inputs")
def test_dossier_quarantine_counts_come_from_the_manifest(tmp_path: Path) -> None:
    manifest = tmp_path / ".sdetkit" / "quarantine.json"
    manifest.parent.mkdir()
    manifest.write_text(
        json.dumps(
            {
                "records": {
                    "tests/test_a.py::test_one": {"status": "active", "expires_at": ""},
                    "tests/test_a.py::test_two": {"status": "graduated"},
                }
            }
        ),
        encoding="utf-8",
    )
    quarantine = release_room.build_release_dossier(tmp_path)["dimensions"]["quarantine"]
    assert quarantine == {"active_flakes": 1, "expired_flakes": 0, "graduated_flakes": 1}


def test_dossier_main_formats(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # 1. Format JSON
    json_file = tmp_path / "out.json"
    rc = release_room.dossier_main([str(REPO_ROOT), "--format", "json", "--out", str(json_file)])
    assert rc in (0, 1)
    captured = capsys.readouterr()
    assert json_file.is_file()
    payload = json.loads(json_file.read_text(encoding="utf-8"))
    assert payload["schema_version"] == "sdetkit.release_dossier.v1"
    assert json.loads(captured.out)["schema_version"] == "sdetkit.release_dossier.v1"

    # 2. Format HTML
    html_file = tmp_path / "out.html"
    rc_html = release_room.dossier_main(
        [str(REPO_ROOT), "--format", "html", "--html-out", str(html_file)]
    )
    assert rc_html in (0, 1)
    captured_html = capsys.readouterr()
    assert "<!DOCTYPE html>" in captured_html.out
    assert html_file.is_file()
    assert "<!DOCTYPE html>" in html_file.read_text(encoding="utf-8")

    # 3. Format MD & Step Summary
    summary_file = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary_file))
    rc_md = release_room.dossier_main([str(REPO_ROOT), "--format", "md", "--step-summary"])
    assert rc_md in (0, 1)
    captured_md = capsys.readouterr()
    assert "Executive Release Dossier" in captured_md.out
    assert summary_file.is_file()
    assert "Executive Release Dossier" in summary_file.read_text(encoding="utf-8")


def test_release_room_dispatch_plan_and_dossier(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # Dispatching without plan defaults to dossier_main
    rc = release_room.main(["--format", "json", str(tmp_path)])
    assert rc in (0, 1)
    captured = capsys.readouterr()
    data = json.loads(captured.out)
    assert data["schema_version"] == "sdetkit.release_dossier.v1"

    # Dispatching with plan invokes legacy _plan_main
    db_file = tmp_path / "adaptive.db"
    rc_plan = release_room.main(
        ["plan", str(tmp_path), "--db", str(db_file), "--format", "operator-json"]
    )
    assert rc_plan == 0
    captured_plan = capsys.readouterr()
    assert "signals" in captured_plan.out

    # Dispatching with dossier subcommand
    rc_dossier = release_room.main(["dossier", "--format", "json", str(tmp_path)])
    assert rc_dossier in (0, 1)
    captured_dossier = capsys.readouterr()
    data_dossier = json.loads(captured_dossier.out)
    assert data_dossier["schema_version"] == "sdetkit.release_dossier.v1"

    # Dispatching with --help exits cleanly with usage containing subparsers
    with pytest.raises(SystemExit):
        release_room.main(["--help"])
    help_out = capsys.readouterr().out
    assert "{plan,dossier}" in help_out


def _stub_inputs(monkeypatch: pytest.MonkeyPatch, radar: dict[str, Any]) -> None:
    monkeypatch.setattr(cockpit, "run_radar_checks", lambda *_a, **_k: radar)
    monkeypatch.setattr(
        lockfiles,
        "audit_provenance",
        lambda *_a, **_k: {"verdict": "PASS", "total_packages": 2, "dependency_tree_digest": ""},
    )


def test_the_dossier_reads_the_radar_verdict_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _stub_inputs(monkeypatch, _stub_radar("NO_SHIP", gate="NO_SHIP"))
    dossier = release_room.build_release_dossier(tmp_path)

    assert dossier["verdict"] == "NO_SHIP"
    assert dossier["verdict_record"]["decision"] == "NO_SHIP"
    assert dossier["verdict_record"]["schema_version"] == "sdetkit.verdict.v1"
    assert dossier["dimensions"]["project_checks"]["decision"] == "NO_SHIP"
    md = release_room.render_release_dossier_markdown(dossier)
    html = release_room.render_release_dossier_html(dossier)
    assert "| **Project Checks** | gate fast | `NO_SHIP` | pytest failed |" in md
    assert "<td><strong>Project Checks</strong></td>" in html
    assert "pytest failed" in html

    assert release_room.dossier_main([str(tmp_path), "--format", "json"]) == 1
    assert json.loads(capsys.readouterr().out)["verdict"] == "NO_SHIP"


def test_a_failing_gate_wins_over_a_milder_radar_verdict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _stub_inputs(monkeypatch, _stub_radar("SHIP", gate="NO_SHIP"))
    dossier = release_room.build_release_dossier(tmp_path)

    assert dossier["verdict"] == "NO_SHIP"
    assert "gate fast: NO_SHIP" in dossier["verdict_record"]["reasons"]
    assert dossier["recommendation"] == "fix the failing test"


def test_a_radar_without_project_checks_never_reads_ship(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _stub_inputs(monkeypatch, _stub_radar("SHIP", gate=None))
    dossier = release_room.build_release_dossier(tmp_path)

    assert dossier["verdict"] == "NOT_RUN"
    assert dossier["dimensions"]["project_checks"]["decision"] == "NOT_RUN"
    assert dossier["recommendation"] == "sdetkit gate fast"
