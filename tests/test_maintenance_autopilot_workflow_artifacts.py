from __future__ import annotations

from pathlib import Path


def test_maintenance_autopilot_uploads_investigation_and_safe_fix_artifacts() -> None:
    text = Path(".github/workflows/maintenance-autopilot.yml").read_text(encoding="utf-8")

    expected_paths = [
        "build/maintenance/autopilot/autopilot-report.json",
        "build/maintenance/autopilot/autopilot-report.md",
        "build/maintenance/autopilot/command-center-dry-run-plan.json",
        "build/maintenance/autopilot/command-center-live-plan.json",
        "build/maintenance/autopilot/sdet_check.json",
        "build/maintenance/autopilot/doctor.json",
        "build/maintenance/autopilot/review.json",
        "build/maintenance/autopilot/security-check.json",
        "build/maintenance/autopilot/adaptive-diagnosis.json",
        "build/maintenance/autopilot/adaptive-diagnosis.md",
        "build/maintenance/autopilot/adaptive-diagnosis-error.json",
        "build/maintenance/autopilot/safe-fix-plan.json",
        "build/maintenance/autopilot/adaptive-safe-remediation-result.json",
        "build/maintenance/autopilot/adaptive-safe-remediation-result.md",
        "build/maintenance/autopilot/adaptive-safe-remediation-error.json",
        "build/maintenance/autopilot/adaptive-safe-commit-result.json",
        "build/maintenance/autopilot/adaptive-safe-fix-learning-result.json",
        "build/maintenance/autopilot/adaptive-safe-fix-learning-rollup.json",
        "build/maintenance/autopilot/adaptive-safe-fix-learning-error.json",
        ".sdetkit/maintenance/failure-memory.jsonl",
        ".sdetkit/maintenance/adaptive-safe-fix-memory.jsonl",
    ]

    for artifact_path in expected_paths:
        assert artifact_path in text


def test_the_follow_up_step_closes_its_issue_once_the_scan_finds_nothing() -> None:
    # The step opened the issue and never closed it: 2592 stayed open after a clean run. What
    # the script does with each state of the issue and the scan is run under node in
    # tests/test_maintenance_autopilot_security_follow_up.py; this holds where node is missing.
    import yaml

    workflow = yaml.safe_load(
        Path(".github/workflows/maintenance-autopilot.yml").read_text(encoding="utf-8")
    )
    job = workflow["jobs"]["autopilot"]
    (step,) = (step for step in job["steps"] if step.get("id") == "security_followup")

    assert step["name"] == "Open, update or close the security follow-up issue"
    # A pull request's run never touches the issue.
    assert step["if"] == "github.event_name != 'pull_request'"
    assert step["uses"].startswith("actions/github-script@")
    # The workflow's own token, with the scopes the job already had.
    assert set(step["with"]) == {"script"}
    assert job["permissions"] == {"contents": "read", "issues": "write", "pull-requests": "write"}

    script = step["with"]["script"]
    assert "github.rest.issues.createComment(" in script
    assert "state: 'closed'" in script
    # Zero findings counts only with the scan's own result in hand.
    assert "build/maintenance/autopilot/security-check.json" in script
    # And only for the commit the default branch is at now: a re-run repeats an older one.
    assert "github.rest.git.getRef(" in script
    assert "head !== context.sha" in script
    # Every page of open issues is read before one is opened: never a second follow-up.
    assert "github.paginate(github.rest.issues.listForRepo" in script
    assert "${{" not in script
