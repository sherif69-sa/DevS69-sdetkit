"""Tests for sdetkit cockpit, radar, and scan 360-degree quality intelligence."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from sdetkit import cli, cockpit, mcp_server
from sdetkit.verdict import build_verdict

REPO_ROOT = Path(__file__).resolve().parents[1]
_REAL_RUN_GATE_FAST = cockpit._run_gate_fast


@pytest.fixture(autouse=True)
def gate_fast_stub(monkeypatch: pytest.MonkeyPatch) -> dict[str, object]:
    """Stand in for gate fast, whose verdict each test can set.

    The real gate on this repository would run its whole test suite from inside it.
    tests/test_cockpit_verdict_truth.py runs the real gate on a planted project instead.
    """
    state: dict[str, object] = {"verdict": build_verdict(source="gate fast", decision="SHIP")}
    monkeypatch.setattr(cockpit, "_run_gate_fast", lambda _root: state["verdict"])
    return state


def test_gather_workspace_intel() -> None:
    intel = cockpit.gather_workspace_intel(REPO_ROOT)
    assert intel["repo_name"] == REPO_ROOT.name
    assert "branch" in intel
    assert "commit" in intel
    assert "dirty" in intel
    assert "Python" in intel["surfaces"]
    assert "python_version" in intel


def test_run_radar_checks() -> None:
    res = cockpit.run_radar_checks(REPO_ROOT, scan=False)
    assert res["schema_version"] == "sdetkit.cockpit.v1"
    assert res["workspace"]["repo_name"] == REPO_ROOT.name
    assert res["doctor"]["status"] in ("pass", "needs_attention")
    # Every tool the server serves, and no other.
    served = [tool["name"] for tool in mcp_server.tool_list()]
    assert sorted(res["mcp"]["active_tools"]) == sorted(served)
    assert res["mcp"]["tool_count"] == len(served)
    assert "attack" in res["mcp"]["active_tools"]
    assert "verify_change" in res["mcp"]["active_tools"]
    assert "gate_fast" in res["mcp"]["active_tools"]
    assert "auto_fix" in res["mcp"]["active_tools"]
    assert "run_mutation" in res["mcp"]["active_tools"]
    assert "hunt_flakes" in res["mcp"]["active_tools"]
    assert "select_impacted_tests" in res["mcp"]["active_tools"]
    assert "manage_test_quarantine" in res["mcp"]["active_tools"]
    assert "evaluate_blast_radius" in res["mcp"]["active_tools"]
    assert "heal_workspace" in res["mcp"]["active_tools"]
    assert "inject_chaos" in res["mcp"]["active_tools"]
    assert "shard_test_suite" in res["mcp"]["active_tools"]
    assert "query_reliability_trends" in res["mcp"]["active_tools"]
    assert "classify_flake_risk" in res["mcp"]["active_tools"]
    assert "run_polyglot_tests" in res["mcp"]["active_tools"]
    assert "profile_performance_regression" in res["mcp"]["active_tools"]
    assert "audit_supply_chain_provenance" in res["mcp"]["active_tools"]
    assert "extract_agent_context" in res["mcp"]["active_tools"]
    assert "generate_release_dossier" in res["mcp"]["active_tools"]
    assert "bisect_flaky_test" in res["mcp"]["active_tools"]
    assert "evaluate_reliability_slo" in res["mcp"]["active_tools"]
    assert "cluster_failure_signatures" in res["mcp"]["active_tools"]
    assert "run_shadow_qualification" in res["mcp"]["active_tools"]
    assert "evaluate_release_ship_gate" in res["mcp"]["active_tools"]
    assert "query_ci_cache_and_finops" in res["mcp"]["active_tools"]
    assert "advise_operational_remediation" in res["mcp"]["active_tools"]
    assert "replay_test_capsule" in res["mcp"]["active_tools"]
    assert "trend" in res
    assert res["mutation"] == {
        "status": "not_run",
        "not_run_reason": cockpit.MUTATION_NOT_RUN_REASON,
    }
    assert res["verdict_record"]["schema_version"] == "sdetkit.verdict.v1"
    assert res["verdict_record"]["decision"] == res["verdict"]
    assert "verdict" in res
    assert "recommendation" in res


def test_render_cockpit_view_ascii_discipline() -> None:
    data = cockpit.run_radar_checks(REPO_ROOT, scan=False)
    view = cockpit.render_cockpit_view(data, use_ascii=True)
    assert "DEVS69 SDETKIT 2.0" in view
    assert "QUALITY COCKPIT & TEST RADAR" in view
    assert "[ RADAR DIMENSIONS & QUALITY HEALTH ]" in view
    assert "[ MCP AGENT SUPER-BRIDGE ]" in view
    assert "[ VERDICT & ACTION ]" in view
    # Verify strict ASCII discipline
    assert all(ord(c) < 128 for c in view)


def test_render_cockpit_markdown_ascii_discipline() -> None:
    data = cockpit.run_radar_checks(REPO_ROOT, scan=False)
    md = cockpit.render_cockpit_markdown(data)
    assert "# SDETKit 2.0 Quality Radar" in md
    assert "### Radar Dimensions" in md
    assert "### MCP Agent Super-Bridge" in md
    assert all(ord(c) < 128 for c in md)


def test_render_cockpit_html_ascii_discipline() -> None:
    data = cockpit.run_radar_checks(REPO_ROOT, scan=False)
    html_doc = cockpit.render_cockpit_html(data)
    assert "<!DOCTYPE html>" in html_doc
    assert "SDETKit 2.0" in html_doc
    assert "gauge-circle" in html_doc
    assert "MCP Agent Super-Bridge" in html_doc
    assert all(ord(c) < 128 for c in html_doc)


def test_cockpit_cli_main_text(capsys: pytest.CaptureFixture[str]) -> None:
    rc = cockpit.main(["--repo-root", str(REPO_ROOT), "--format", "text"])
    captured = capsys.readouterr()
    assert rc in (0, 1)
    assert "DEVS69 SDETKIT 2.0" in captured.out
    assert "VERDICT" in captured.out


def test_cockpit_cli_main_json(capsys: pytest.CaptureFixture[str]) -> None:
    rc = cockpit.main(["--repo-root", str(REPO_ROOT), "--format", "json"])
    captured = capsys.readouterr()
    assert rc in (0, 1)
    payload = json.loads(captured.out)
    assert payload["schema_version"] == "sdetkit.cockpit.v1"
    assert payload["mcp"]["tool_count"] == len(mcp_server.tool_list())
    assert "manage_test_quarantine" in payload["mcp"]["active_tools"]
    assert "evaluate_blast_radius" in payload["mcp"]["active_tools"]
    assert "heal_workspace" in payload["mcp"]["active_tools"]
    assert "inject_chaos" in payload["mcp"]["active_tools"]
    assert "shard_test_suite" in payload["mcp"]["active_tools"]
    assert "query_reliability_trends" in payload["mcp"]["active_tools"]
    assert "classify_flake_risk" in payload["mcp"]["active_tools"]
    assert "run_polyglot_tests" in payload["mcp"]["active_tools"]
    assert "profile_performance_regression" in payload["mcp"]["active_tools"]
    assert "audit_supply_chain_provenance" in payload["mcp"]["active_tools"]
    assert "extract_agent_context" in payload["mcp"]["active_tools"]
    assert "generate_release_dossier" in payload["mcp"]["active_tools"]
    assert "bisect_flaky_test" in payload["mcp"]["active_tools"]
    assert "evaluate_reliability_slo" in payload["mcp"]["active_tools"]
    assert "cluster_failure_signatures" in payload["mcp"]["active_tools"]
    assert "run_shadow_qualification" in payload["mcp"]["active_tools"]
    assert "evaluate_release_ship_gate" in payload["mcp"]["active_tools"]
    assert "query_ci_cache_and_finops" in payload["mcp"]["active_tools"]
    assert "advise_operational_remediation" in payload["mcp"]["active_tools"]
    assert "replay_test_capsule" in payload["mcp"]["active_tools"]


def test_cockpit_cli_format_md(capsys: pytest.CaptureFixture[str]) -> None:
    rc = cockpit.main(["--repo-root", str(REPO_ROOT), "--format", "md"])
    captured = capsys.readouterr()
    assert rc in (0, 1)
    assert "# SDETKit 2.0 Quality Radar" in captured.out
    assert "### Radar Dimensions" in captured.out


def test_cockpit_cli_format_html(capsys: pytest.CaptureFixture[str]) -> None:
    rc = cockpit.main(["--repo-root", str(REPO_ROOT), "--format", "html"])
    captured = capsys.readouterr()
    assert rc in (0, 1)
    assert "<!DOCTYPE html>" in captured.out
    assert "Release Confidence Radar" in captured.out


def test_cockpit_cli_html_flag(tmp_path: Path) -> None:
    target_html = tmp_path / "dashboard.html"
    rc = cockpit.main(["--repo-root", str(REPO_ROOT), "--html", str(target_html)])
    assert rc in (0, 1)
    assert target_html.is_file()
    content = target_html.read_text(encoding="utf-8")
    assert "<!DOCTYPE html>" in content
    assert "gauge-circle" in content


def test_cockpit_cli_step_summary(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    summary_file = tmp_path / "step_summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary_file))
    rc = cockpit.main(["--repo-root", str(REPO_ROOT), "--step-summary"])
    assert rc in (0, 1)
    assert summary_file.is_file()
    summary_content = summary_file.read_text(encoding="utf-8")
    assert "# SDETKit 2.0 Quality Radar" in summary_content


def test_cockpit_watch_loop() -> None:
    rc = cockpit.run_watch_loop(REPO_ROOT, poll_interval=0.01, max_iterations=1)
    assert rc == 0


def test_cockpit_cli_agent_config(capsys: pytest.CaptureFixture[str]) -> None:
    rc = cockpit.main(["--agent-config"])
    captured = capsys.readouterr()
    assert rc == 0
    assert ".mcp.json" in captured.out
    assert "CLAUDE.md" in captured.out
    assert "AGENTS.md" in captured.out
    assert "verify_change" in captured.out


def test_cockpit_cli_init_agent(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    rc = cockpit.main(["--repo-root", str(tmp_path), "--init-agent"])
    captured = capsys.readouterr()
    assert rc == 0
    assert "Scaffolded AI agent bridge files" in captured.out
    assert (tmp_path / "CLAUDE.md").is_file()
    assert (tmp_path / "AGENTS.md").is_file()
    assert (tmp_path / ".mcp.json").is_file()

    # Second invocation without --force notes files exist
    rc2 = cockpit.main(["--repo-root", str(tmp_path), "--init-agent"])
    captured2 = capsys.readouterr()
    assert rc2 == 0
    assert "AI agent bridge files already exist" in captured2.out


def test_cockpit_scan_mode(capsys: pytest.CaptureFixture[str]) -> None:
    rc = cockpit.main(["--repo-root", str(REPO_ROOT), "--scan"])
    captured = capsys.readouterr()
    assert rc in (0, 1)
    assert "ZERO-TO-VALUE QUALITY SCAN" in captured.out
    assert "Security & Secrets" in captured.out


@pytest.fixture
def fast_radar(monkeypatch: pytest.MonkeyPatch):
    """Stub the slow radar inputs so each test sets only the signal it is about."""
    state: dict[str, object] = {
        "doctor": {"ok": True, "score": 92, "judgment": {"findings": []}},
        "security": (True, 0),
        "fix": {"clean": True, "safe_to_auto_fix": False, "classification": "CLEAN"},
    }
    monkeypatch.setattr(cockpit, "_run_doctor_payload", lambda _root: state["doctor"])
    monkeypatch.setattr(cockpit, "_run_security_check", lambda _root: state["security"])
    monkeypatch.setattr(cockpit.auto_fix, "diagnose_evidence", lambda **_kwargs: dict(state["fix"]))
    monkeypatch.setattr(
        cockpit,
        "compute_trend_report",
        lambda *_a, **_k: {
            "reliability_velocity_index": 90.0,
            "velocity_direction": "STABLE",
            "snapshots_evaluated": 1,
        },
    )
    return state


def test_radar_uses_doctors_own_score(tmp_path: Path, fast_radar) -> None:
    res = cockpit.run_radar_checks(tmp_path, scan=True)
    assert res["doctor"] == {"score": "92%", "status": "pass"}
    assert res["verdict"] == "SHIP"


def test_a_clean_tree_is_not_reported_as_drift(tmp_path: Path, fast_radar) -> None:
    # auto-fix marks a clean tree safe_to_auto_fix too; that is not drift to fix.
    fast_radar["fix"] = {"clean": True, "safe_to_auto_fix": True, "classification": "CLEAN_TREE"}
    res = cockpit.run_radar_checks(tmp_path, scan=True)
    assert res["verdict"] == "SHIP"
    assert "drift" not in res["recommendation"].lower()


def test_real_drift_still_reads_review(tmp_path: Path, fast_radar) -> None:
    fast_radar["fix"] = {"clean": False, "safe_to_auto_fix": True, "classification": "FORMAT"}
    res = cockpit.run_radar_checks(tmp_path, scan=True)
    assert res["verdict"] == "REVIEW"
    assert "auto-fix --apply" in res["recommendation"]


def test_a_doctor_that_cannot_run_reads_not_run_not_healthy(tmp_path: Path, fast_radar) -> None:
    fast_radar["doctor"] = {"ok": False, "ran": False, "error": "RuntimeError: boom"}
    res = cockpit.run_radar_checks(tmp_path, scan=True)
    assert res["verdict"] == "NOT_RUN"
    assert res["doctor"]["status"] == "not_run"
    assert res["doctor"]["score"] is None
    assert "RuntimeError: boom" in res["recommendation"]
    assert res["score_value"] < 100
    assert "not run" in cockpit.render_cockpit_view(res)


def test_a_security_scan_that_cannot_run_reads_not_run(tmp_path: Path, fast_radar) -> None:
    fast_radar["security"] = (None, None)
    res = cockpit.run_radar_checks(tmp_path, scan=True)
    assert res["verdict"] == "NOT_RUN"
    assert res["security"] == {"scanned": True, "clean": None, "findings_count": None}
    assert "Scan could not run" in cockpit.render_cockpit_view(res)


def test_security_findings_block_even_when_the_tree_is_dirty(tmp_path: Path, fast_radar) -> None:
    fast_radar["security"] = (False, 3)
    fast_radar["fix"] = {"clean": False, "safe_to_auto_fix": True, "classification": "FORMAT"}
    res = cockpit.run_radar_checks(tmp_path, scan=True)
    assert res["verdict"] == "NO_SHIP"
    assert "3 findings" in res["recommendation"]


def test_without_scan_security_is_not_scanned_rather_than_clean(tmp_path: Path, fast_radar) -> None:
    res = cockpit.run_radar_checks(tmp_path, scan=False)
    assert res["security"] == {"scanned": False, "clean": None, "findings_count": None}
    assert res["verdict"] == "SHIP"
    assert "--scan" in res["recommendation"]
    view = cockpit.render_cockpit_view(res)
    assert "Not scanned" in view
    assert "zero unapproved secret leaks" not in view
    assert "Not scanned" in cockpit.render_cockpit_markdown(res)
    assert "Not scanned" in cockpit.render_cockpit_html(res)


def test_a_failing_gate_fast_blocks_whatever_the_other_checks_say(
    tmp_path: Path, fast_radar, gate_fast_stub
) -> None:
    gate_fast_stub["verdict"] = build_verdict(
        source="gate fast",
        decision="NO_SHIP",
        reasons=["step failed: pytest"],
        next_action="python -m pytest -q",
    )
    res = cockpit.run_radar_checks(tmp_path, scan=True)
    assert res["doctor"]["status"] == "pass"
    assert res["verdict"] == "NO_SHIP"
    assert res["verdict_record"]["decision"] == "NO_SHIP"
    assert "gate fast: step failed: pytest" in res["verdict_record"]["reasons"]
    assert res["gate_fast"] == {
        "decision": "NO_SHIP",
        "reasons": ["step failed: pytest"],
        "next_action": "python -m pytest -q",
    }
    assert "gate fast read NO_SHIP (step failed: pytest)" in res["recommendation"]
    assert "python -m pytest -q" in res["recommendation"]
    assert res["score_value"] <= 50
    for rendered in (
        cockpit.render_cockpit_view(res),
        cockpit.render_cockpit_markdown(res),
        cockpit.render_cockpit_html(res),
    ):
        assert "Project Checks" in rendered
        assert "NO_SHIP" in rendered


def test_a_gate_fast_that_could_not_run_reads_not_run(
    tmp_path: Path, fast_radar, gate_fast_stub
) -> None:
    gate_fast_stub["verdict"] = build_verdict(
        source="gate fast", decision="NOT_RUN", reasons=["pytest is not installed"]
    )
    res = cockpit.run_radar_checks(tmp_path, scan=True)
    assert res["verdict"] == "NOT_RUN"
    assert "pytest is not installed" in res["recommendation"]
    assert res["score_value"] < 100


def test_a_review_from_gate_fast_is_not_lost_behind_a_clean_cockpit(
    tmp_path: Path, fast_radar, gate_fast_stub
) -> None:
    gate_fast_stub["verdict"] = build_verdict(
        source="gate fast", decision="REVIEW", reasons=["no tests found"]
    )
    res = cockpit.run_radar_checks(tmp_path, scan=True)
    assert res["verdict"] == "REVIEW"
    assert res["score_value"] < 100


def test_the_mutation_panel_says_it_did_not_run(tmp_path: Path, fast_radar) -> None:
    res = cockpit.run_radar_checks(tmp_path, scan=True)
    assert res["mutation"]["status"] == "not_run"
    assert "verify change --mutate" in res["mutation"]["not_run_reason"]
    for rendered in (
        cockpit.render_cockpit_view(res),
        cockpit.render_cockpit_markdown(res),
        cockpit.render_cockpit_html(res),
    ):
        assert "Not run (mutation runs inside" in rendered
        assert "Active" not in rendered.split("Assertion Mutation", 1)[1][:120]


def test_gate_fast_records_a_crash_as_not_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sdetkit.gates import gate

    def _boom(_argv: list[str]) -> int:
        raise RuntimeError("boom")

    monkeypatch.setattr(gate, "main", _boom)
    verdict = _REAL_RUN_GATE_FAST(tmp_path)
    assert verdict["decision"] == "NOT_RUN"
    assert verdict["reasons"] == ["gate fast did not run: RuntimeError: boom"]
    assert verdict["next_action"] == f"sdetkit gate fast --root {tmp_path}"


def test_gate_fast_that_exits_or_prints_no_verdict_reads_not_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sdetkit.gates import gate

    def _exits(_argv: list[str]) -> int:
        raise SystemExit(2)

    monkeypatch.setattr(gate, "main", _exits)
    assert _REAL_RUN_GATE_FAST(tmp_path)["decision"] == "NOT_RUN"

    def _silent(_argv: list[str]) -> int:
        print("not json")
        return 0

    monkeypatch.setattr(gate, "main", _silent)
    verdict = _REAL_RUN_GATE_FAST(tmp_path)
    assert verdict["decision"] == "NOT_RUN"
    assert verdict["reasons"] == ["gate fast printed no verdict"]


def test_doctor_payload_records_a_crash_as_not_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _boom(_argv: list[str]) -> int:
        raise RuntimeError("doctor exploded")

    monkeypatch.setattr(cockpit.doctor, "main", _boom)
    payload = cockpit._run_doctor_payload(tmp_path)
    assert payload["ran"] is False
    assert payload["ok"] is False
    assert "doctor exploded" in payload["error"]


def test_security_check_crash_is_unknown_not_clean(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sdetkit.gates import security_gate

    def _boom(_argv: list[str]) -> int:
        raise RuntimeError("scanner exploded")

    monkeypatch.setattr(security_gate, "main", _boom)
    assert cockpit._run_security_check(tmp_path) == (None, None)


def test_cli_dispatch_cockpit_and_radar() -> None:
    assert "cockpit" in cli.COMMANDS
    assert "radar" in cli.COMMANDS
    assert "scan" in cli.COMMANDS
    assert cli.COMMANDS["cockpit"].module == "sdetkit.cockpit"
    assert cli.COMMANDS["radar"].module == "sdetkit.cockpit"
    assert cli.COMMANDS["scan"].module == "sdetkit.cockpit"
