from __future__ import annotations

import json
import subprocess

from tests._cli_inprocess import run_cli


def _run(*args: str) -> subprocess.CompletedProcess[str]:
    return run_cli(*args)


def test_the_experimental_help_lists_the_umbrella_kits_commands() -> None:
    # The kits moved under `sdetkit experimental` (plan item 1.8).
    result = _run("experimental", "--help")
    assert result.returncode == 0
    assert "kits" in result.stdout
    assert "release" in result.stdout
    assert "intelligence" in result.stdout
    assert "integration" in result.stdout
    assert "forensics" in result.stdout


def test_kits_list_json_schema_and_order() -> None:
    result = _run("kits", "list", "--format", "json")
    assert result.returncode == 0
    payload = json.loads(result.stdout)
    assert payload["schema_version"] == "sdetkit.kits.catalog.v1"
    ids = [x["id"] for x in payload["kits"]]
    assert ids == sorted(ids)
    assert "release-confidence" in ids
    release = next(x for x in payload["kits"] if x["id"] == "release-confidence")
    assert release["capabilities"]
    assert release["typical_inputs"]
    assert release["key_artifacts"]
    assert release["learning_path"]
    assert release["workflows"][0] == "sdetkit gate fast"
    assert release["composes_with"]


def test_release_alias_routes_to_gate_and_backcompat_gate_still_works() -> None:
    a = _run("release", "gate", "--help")
    b = _run("gate", "--help")
    assert a.returncode == b.returncode == 0
    assert "usage:" in a.stdout
    assert "usage:" in b.stdout


def test_kits_search_ranks_topology_queries_to_integration() -> None:
    result = _run("kits", "search", "topology", "--format", "json")
    assert result.returncode == 0
    payload = json.loads(result.stdout)
    assert payload["matches"]
    top = payload["matches"][0]
    assert top["kit"]["id"] == "integration-assurance"
    assert "topology" in top["matched_terms"]
    assert top["recommended_start"].startswith("sdetkit integration")


def test_kits_search_recognizes_umbrella_upgrade_queries() -> None:
    result = _run("kits", "search", "umbrella architecture agentos quality", "--format", "json")
    assert result.returncode == 0
    payload = json.loads(result.stdout)
    assert payload["matches"]
    matched_ids = {item["kit"]["id"] for item in payload["matches"]}
    assert "integration-assurance" in matched_ids
    assert "release-confidence" in matched_ids or "test-intelligence" in matched_ids


def test_kits_blueprint_connects_the_release_decision_path_and_cross_kit_plan() -> None:
    result = _run(
        "kits",
        "blueprint",
        "agentized release upgrade search",
        "--format",
        "json",
        "--limit",
        "2",
    )
    assert result.returncode == 0
    payload = json.loads(result.stdout)
    selected_ids = [item["id"] for item in payload["selected_kits"]]
    assert "release-confidence" in selected_ids
    assert "test-intelligence" in selected_ids
    assert payload["control_plane"]["name"] == "release-decision-path"
    assert any(
        command.startswith("sdetkit diagnose decide")
        for command in payload["control_plane"]["commands"]
    )
    assert payload["phases"][1]["phase"] == "execute"
    assert payload["phases"][1]["kit_sequence"]


def test_kits_optimize_emits_alignment_plan_json() -> None:
    result = _run(
        "kits",
        "optimize",
        "upgrade umbrella architecture with agentos optimization",
        "--format",
        "json",
        "--limit",
        "2",
    )
    assert result.returncode == 0
    payload = json.loads(result.stdout)
    assert payload["schema_version"] == "sdetkit.kits.catalog.v1"
    assert payload["doctor_lane"]["command"].startswith("sdetkit doctor ")
    assert payload["quality_gate_lane"]["commands"]
    assert payload["auto_fix_lane"]["commands"]
    assert payload["quality_boost_lane"]["command"] == "python -m sdetkit boost scan"
    assert payload["doctor_quality_contract"]["entrypoint"] == payload["doctor_lane"]["command"]
    assert payload["doctor_quality_contract"]["auto_fix_commands"]
    assert payload["operating_sequence"][1]["stage"] == "intelligent-autofix"
    assert payload["operating_sequence"][0]["stage"] == "doctor-first"
    assert payload["search_queries"][0]["topic"] == "doctor-upgrade-lane"
    assert payload["upgrade_inventory"]["status"] in {"ready", "empty"}
    assert payload["upgrade_execution_lane"]["commands"]
    assert payload["innovation_opportunities"]
    assert not any(item["domain"] == "agentos" for item in payload["alignment_matrix"])
    assert payload["next_boosts"][0]["id"] == "quality-boost"
    assert payload["blueprint"]["control_plane"]["name"] == "release-decision-path"


def test_kits_expand_emits_feature_candidates_and_search_missions() -> None:
    result = _run(
        "kits",
        "expand",
        "upgrade umbrella architecture with agentos optimization",
        "--format",
        "json",
        "--limit",
        "2",
    )
    assert result.returncode == 0
    payload = json.loads(result.stdout)
    assert payload["schema_version"] == "sdetkit.kits.catalog.v1"
    assert payload["feature_candidates"]
    assert payload["search_missions"]
    assert payload["rollout_tracks"][0]["track"] == "now"
    candidate_ids = {item["id"] for item in payload["feature_candidates"]}
    assert "dependency-radar-dashboard" in candidate_ids
    assert payload["optimize"]["blueprint"]["control_plane"]["name"] == "release-decision-path"


def test_kits_route_map_emits_searchable_validation_routes() -> None:
    result = _run("kits", "route-map", "httpx", "--repo-usage-tier", "hot-path", "--format", "json")
    assert result.returncode == 0
    payload = json.loads(result.stdout)
    assert payload["schema_version"] == "sdetkit.kits.catalog.v1"
    assert payload["matches"]
    top = payload["matches"][0]
    assert top["package"] == "httpx"
    assert top["primary_validation"]


def test_kits_radar_emits_dependency_dashboard_json() -> None:
    result = _run("kits", "radar", "httpx", "--repo-usage-tier", "hot-path", "--format", "json")
    assert result.returncode == 0
    payload = json.loads(result.stdout)
    assert payload["schema_version"] == "sdetkit.kits.catalog.v1"
    assert payload["headline_metrics"]["packages_audited"] >= 1
    assert payload["dashboard_cards"]
    assert payload["maintenance_lanes"]


def test_top_level_kits_list_returns_catalog(capsys) -> None:
    from sdetkit import cli

    rc = cli.main(["kits", "list"])

    assert rc == 0
    out = capsys.readouterr().out
    assert "sdetkit.kits.catalog.v1" in out
    assert "release-confidence" in out


def test_top_level_kits_list_json_returns_catalog(capsys) -> None:
    from sdetkit import cli

    rc = cli.main(["kits", "list", "--format", "json"])

    assert rc == 0
    out = capsys.readouterr().out
    assert "sdetkit.kits.catalog.v1" in out
    assert "release-confidence" in out
