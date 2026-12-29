from __future__ import annotations

import json
import tomllib
from importlib import resources
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DOCS_DELTA_PATH = ROOT / "docs" / "contracts" / "current-product-delta.v1.json"
DOCUMENTATION_RELEASE_GUARD = (
    "documentation_must_not_imply_release_candidate_capabilities_are_published"
)


def _delta_text() -> str:
    return (
        resources.files("sdetkit")
        .joinpath("data/current_product_delta.v1.json")
        .read_text(encoding="utf-8")
    )


def _delta() -> dict[str, object]:
    payload = json.loads(_delta_text())
    assert isinstance(payload, dict)
    return payload


def test_candidate_version_and_published_version_are_independent() -> None:
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    project = pyproject["project"]
    delta = _delta()
    published = delta["published_package_contract"]
    candidate = delta["release_candidate_contract"]

    assert delta["project_version"] == project["version"] == "2.1.0"
    assert delta["release_candidate_version"] == project["version"]
    assert delta["released_version"] == published["version"] == "2.0.0"
    assert delta["released_on"] == "2026-11-16"
    assert delta["release_status"] == "release_candidate_scope_established_not_qualified"
    assert published[DOCUMENTATION_RELEASE_GUARD] is True
    assert candidate["version"] == delta["release_candidate_version"]
    assert candidate["version"] != published["version"]
    assert candidate["publication_claimed"] is False
    assert candidate["tag_created"] is False
    assert candidate["public_install_verified"] is False


def test_current_product_delta_preserves_review_first_authority() -> None:
    assert _delta()["authority_boundary"] == {
        "automation_allowed": False,
        "patch_application_allowed": False,
        "merge_authorized": False,
        "semantic_equivalence_proven": False,
    }


def test_current_product_delta_separates_candidate_capabilities_and_publication_steps() -> None:
    delta = _delta()
    groups = delta["released_capability_groups"]
    features = delta["main_only_capability_groups"]
    assert {group["id"] for group in features} == {"attack", "test_order", "mcp_attack", "cockpit"}
    assert all(group["capabilities"] for group in features)
    blockers = delta["release_blockers"]

    assert isinstance(groups, list)
    assert {group["id"] for group in groups} == {
        "release_confidence_cli",
        "local_remediation_loop",
        "trajectory_and_memory",
        "first_run_reliability",
        "project_environment_checks",
    }
    assert all(group["capabilities"] for group in groups)
    assert isinstance(blockers, list)
    assert any("signed v2.1.0 tag" in b for b in blockers)
    assert any("Trusted Publisher" in b for b in blockers)
    assert any("public" in b and "install" in b for b in blockers)


def test_docs_and_packaged_delta_match_governing_fields() -> None:
    docs = json.loads(DOCS_DELTA_PATH.read_text(encoding="utf-8"))
    packaged = _delta()

    for field in (
        "schema_version",
        "generated_on",
        "released_version",
        "released_on",
        "project_version",
        "release_candidate_version",
        "release_status",
        "canonical_first_path",
        "published_package_contract",
        "release_candidate_contract",
        "main_only_capability_groups",
        "released_capability_groups",
        "release_blockers",
        "authority_boundary",
    ):
        assert docs[field] == packaged[field]


def test_readme_pins_verified_release_and_distinguishes_main() -> None:
    readme = (ROOT / "README.md").read_text(encoding="utf-8")

    assert "docs/current-product-delta.md" in readme
    assert "docs/release-verification.md" in readme
    assert "changes made after 2.0.0" in readme
    assert "sdetkit==2.0.0" in readme
    assert "sdetkit==1.2.0" not in readme
    assert "5b2b409910406cb7e637b7116436552824107e38" in readme


def test_install_commands_pin_the_right_channel_and_lock() -> None:
    delta = _delta()
    released = delta["released_version"]
    candidate = delta["release_candidate_version"]
    lock = tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))
    [project] = [pkg for pkg in lock["package"] if pkg["name"] == "sdetkit"]
    assert project["version"] == candidate
    for name in (
        "README.md",
        "docs/index.md",
        "docs/install.md",
        "docs/n8n.md",
        "docs/remediation-loop.md",
    ):
        text = (ROOT / name).read_text(encoding="utf-8")
        assert f"pip install sdetkit=={released}" in text, name
        assert f"pip install sdetkit=={candidate}" not in text, name
    extras = (ROOT / "docs/plugins-and-fix.md").read_text(encoding="utf-8")
    for extra in ("telegram", "whatsapp"):
        assert f"sdetkit[{extra}]=={released}" in extras
    install = (ROOT / "docs/install.md").read_text(encoding="utf-8")
    assert f'--no-index --no-deps --find-links dist "sdetkit=={candidate}"' in install
    qualification = (ROOT / "docs/project/release-candidate-qualification.md").read_text(
        encoding="utf-8"
    )
    assert f"Before creating `v{candidate}`" in qualification
    assert f"Before creating `v{released}`" not in qualification
