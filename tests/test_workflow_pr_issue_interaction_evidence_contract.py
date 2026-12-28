from __future__ import annotations

import json
from pathlib import Path

# A frozen workflow-governance-report run (June 2026) and the permission evidence built from it.
EVIDENCE = Path(__file__).resolve().parent / "fixtures" / "workflow_permission_evidence"


def test_pr_issue_interaction_permission_evidence_matches_governance_summary() -> None:
    report = json.loads((EVIDENCE / "workflow-governance-report.json").read_text(encoding="utf-8"))
    evidence = json.loads(
        (EVIDENCE / "workflow-permission-pr-issue-interaction-evidence.json").read_text(
            encoding="utf-8"
        )
    )

    groups = {group["kind"]: group for group in report["permission_review_summary"]["groups"]}
    target_group = groups["pr_issue_interaction"]

    assert evidence["schema_version"] == 1
    assert evidence["report_status"] == "review_required"
    assert evidence["evidence_type"] == "permission_group_evidence"
    assert evidence["permission_group"] == "pr_issue_interaction"
    assert evidence["workflow_count"] == target_group["workflow_count"] == 4
    assert evidence["workflows"] == target_group["workflows"]
    assert evidence["granted_write_scopes"] == target_group["granted_write_scopes"]
    assert evidence["requires_human_review"] is True
    assert evidence["safe_to_patch"] is False
    assert evidence["review_first"] is True
    assert evidence["workflow_mutation"] is False
    assert evidence["automatic_permission_reduction_allowed"] is False
    assert evidence["next_allowed_action"] == "collect_human_review_evidence"


def test_pr_issue_interaction_permission_evidence_keeps_other_groups_separate() -> None:
    evidence = json.loads(
        (EVIDENCE / "workflow-permission-pr-issue-interaction-evidence.json").read_text(
            encoding="utf-8"
        )
    )

    assert ".github/workflows/release.yml" not in evidence["workflows"]
    assert ".github/workflows/security.yml" not in evidence["workflows"]
    assert ".github/workflows/dependency-auto-merge.yml" not in evidence["workflows"]
    assert evidence["workflows"] == [
        ".github/workflows/contributor-onboarding-bot.yml",
        ".github/workflows/maintenance-autopilot.yml",
        ".github/workflows/pr-helper-bot.yml",
        ".github/workflows/pr-quality-publisher.yml",
    ]

    assert evidence["authority_boundary"] == {
        "automation_allowed": False,
        "patch_application_allowed": False,
        "merge_authorized": False,
        "semantic_equivalence_proven": False,
    }
    assert evidence["automation_allowed"] is False
    assert evidence["patch_application_allowed"] is False
    assert evidence["merge_authorized"] is False
    assert evidence["semantic_equivalence_proven"] is False
