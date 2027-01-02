from __future__ import annotations

import json
import re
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


def test_candidate_keeps_the_last_verified_publication_separate() -> None:
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    project = pyproject["project"]
    delta = _delta()
    published = delta["published_package_contract"]
    candidate = delta["release_candidate_contract"]

    assert delta["schema_version"] == "sdetkit.current_product_delta.v1"
    assert delta["project_version"] == project["version"] == "2.2.0"
    assert delta["release_candidate_version"] == project["version"]
    assert delta["released_version"] == published["version"] == "2.1.0"
    assert delta["released_on"] == "2027-01-01"
    assert delta["release_status"] == "release_candidate_scope_established_not_qualified"
    assert published["source_sha"] == "bd18153ec06cb766f8df522950719998317b15fb"
    assert published["workflow_run_id"] == 53116597497
    assert published["channel"] == "pypi"
    assert published[DOCUMENTATION_RELEASE_GUARD] is True
    assert candidate["version"] == delta["release_candidate_version"] != published["version"]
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


def test_candidate_scope_and_remaining_checks_are_explicit() -> None:
    delta = _delta()
    groups = delta["main_only_capability_groups"]
    assert len(groups) == 3
    ids = {group["id"] for group in groups}
    assert ids == {"mixed_suites", "cargo_workspaces", "field_qualification"}
    assert ids.isdisjoint(group["id"] for group in delta["released_capability_groups"])
    assert all(group["capabilities"] for group in groups)
    blockers = delta["release_blockers"]
    assert any("15" in item and "scheduled" in item for item in blockers)
    assert any("wheel" in item for item in blockers)
    assert any("Trusted Publisher" in item for item in blockers)


def test_current_product_delta_preserves_released_groups() -> None:
    delta = _delta()
    groups = delta["released_capability_groups"]
    assert isinstance(groups, list)
    by_id = {group["id"]: group for group in groups}
    assert len(groups) == len(by_id)
    assert by_id.keys() == {
        "release_confidence_cli",
        "local_remediation_loop",
        "trajectory_and_memory",
        "first_run_reliability",
        "project_environment_checks",
        "attack",
        "test_order",
        "mcp_attack",
        "cockpit",
        "engineering_review",
    }
    assert all(group["capabilities"] for group in groups)


def test_published_experimental_commands_keep_their_stability_tier() -> None:
    surface = json.loads(
        resources.files("sdetkit")
        .joinpath("public_command_surface.json")
        .read_text(encoding="utf-8")
    )
    commands = {
        "local_remediation_loop": "diagnose",
        "trajectory_and_memory": "diagnose",
        "cockpit": "cockpit",
        "engineering_review": "report",
    }
    assert set(commands.values()) <= set(surface["experimental_commands"])
    groups = _delta()["released_capability_groups"]
    assert {g["id"] for g in groups if g["stability"] == "experimental"} == set(commands)


def test_docs_and_packaged_delta_match_governing_fields() -> None:
    docs = json.loads(DOCS_DELTA_PATH.read_text(encoding="utf-8"))
    packaged = _delta()
    assert docs == packaged
    assert packaged["generated_on"] >= packaged["released_on"]
    assert packaged["canonical_first_path"] == [
        "python -m sdetkit gate fast",
        "python -m sdetkit gate release",
        "python -m sdetkit doctor",
    ]


def test_published_delta_matches_the_tagged_source_and_release_log() -> None:
    delta = _delta()
    published = delta["published_package_contract"]
    assert re.fullmatch("[0-9a-f]{40}", published["source_sha"])
    assert published["workflow_run_id"] > 0
    page = (ROOT / "docs/current-product-delta.md").read_text(encoding="utf-8")
    log = (ROOT / "docs/release-verification.md").read_text(encoding="utf-8")
    tag = f"v{published['version']}"
    status, record, *_ = log.split("\n## v")
    assert f"The current verified public release is `{tag}`." in status
    assert record.startswith(f"{published['version']} — {delta['released_on']}\n")
    for text in (page, record):
        assert f"sdetkit=={published['version']}" in text
        assert f"/releases/tag/{tag}" in text
        assert delta["released_on"] in text
        assert published["source_sha"] in text
        assert f"/actions/runs/{published['workflow_run_id']}" in text
    assert "release-verification.md" in page


def test_verified_210_record_preserves_the_published_distribution_digests() -> None:
    log = (ROOT / "docs/release-verification.md").read_text(encoding="utf-8")
    [record] = [part for part in log.split("\n## ") if part.startswith("v2.1.0 — 2027-01-01\n")]
    assert "bd18153ec06cb766f8df522950719998317b15fb" in record
    assert "/actions/runs/53116597497" in record
    # Match each digest to its own download row, even once newer records precede this one.
    expected = {
        "sdetkit-2.1.0-py3-none-any.whl": "299e248d874085fecf9c1f92ab31d2e3aea6c5d906720bdc96907ec50332bb3b",
        "sdetkit-2.1.0.tar.gz": "7458da9d6823631d34867bfc249947429c7f356babd8fc90f9101ac83ac5857f",
    }
    for filename, digest in expected.items():
        [row] = [line for line in record.splitlines() if f"[{filename}]" in line]
        assert f"/releases/download/v2.1.0/{filename})" in row
        assert f"`{digest}`" in row


def test_readme_pins_verified_release_and_distinguishes_main() -> None:
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    published = _delta()["published_package_contract"]
    assert "docs/current-product-delta.md" in readme
    assert "docs/release-verification.md" in readme
    assert "`@main` tracks development" in readme
    assert f"sdetkit=={published['version']}" in readme
    assert "sdetkit==2.0.0" not in readme
    assert "sdetkit==1.2.0" not in readme
    assert published["source_sha"] in readme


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
        pins = re.findall(r"sdetkit==([\w.+-]+)", text)
        assert set(pins) == {released}, name
    extras = (ROOT / "docs/plugins-and-fix.md").read_text(encoding="utf-8")
    for extra in ("telegram", "whatsapp"):
        assert f"sdetkit[{extra}]=={released}" in extras
    install = (ROOT / "docs/install.md").read_text(encoding="utf-8")
    assert f'--no-index --no-deps --find-links dist "sdetkit=={released}"' in install
    qualification = (ROOT / "docs/project/release-candidate-qualification.md").read_text(
        encoding="utf-8"
    )
    assert "Before creating `vX.Y.Z`" in qualification
    assert f"Before creating `v{released}`" not in qualification
    corpus = (ROOT / "docs/field-corpus.md").read_text(encoding="utf-8")
    for source_guide in (corpus, qualification):
        build = "pip wheel --no-build-isolation --no-index --no-deps --wheel-dir dist ."
        local_install = f'--no-index --no-deps --find-links dist "sdetkit=={candidate}"'
        assert source_guide.index(build) < source_guide.index(local_install)
        assert f"sdetkit=={released}" not in source_guide
    assert "Trusted Publisher" in qualification
    assert "publish_authorized=false" in qualification


def test_source_and_public_release_notes_do_not_reverse_their_statuses() -> None:
    delta = _delta()
    candidate = delta["release_candidate_version"]
    released = delta["released_version"]
    page = (ROOT / "docs/current-product-delta.md").read_text(encoding="utf-8")
    assert f"| Repository package metadata | `{candidate}` |" in page
    assert f"## {candidate} candidate (unpublished)" in page
    notes = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    pending, previous = notes.split(f"## [{candidate}]\n", 1)[1].split(f"## [{released}]\n", 1)
    assert "unpublished" in pending
    public_notes = previous.split("\n## ", 1)[0]
    assert "Publication is pending" not in public_notes
    assert "docs/release-verification.md" in public_notes
