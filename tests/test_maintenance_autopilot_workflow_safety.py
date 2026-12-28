from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

WORKFLOW = (
    Path(__file__).resolve().parents[1] / ".github" / "workflows" / "maintenance-autopilot.yml"
)


def _workflow_text() -> str:
    return WORKFLOW.read_text(encoding="utf-8")


def _steps() -> dict[str, dict[str, Any]]:
    job = yaml.safe_load(_workflow_text())["jobs"]["autopilot"]
    return {step["name"]: step for step in job["steps"]}


def test_workflow_runs_on_pull_request() -> None:
    text = _workflow_text()

    assert "on:" in text
    assert "pull_request:" in text


def test_workflow_preserves_reporting_permissions_without_repository_write() -> None:
    workflow = yaml.safe_load(_workflow_text())
    job = workflow["jobs"]["autopilot"]

    assert workflow["permissions"] == {"contents": "read"}
    assert job["permissions"] == {
        "contents": "read",
        "issues": "write",
        "pull-requests": "write",
    }


def test_pull_request_branch_cannot_commit_unverified_remediation() -> None:
    script = _steps()["Run maintenance autopilot"]["run"]
    pr_branch = script.split(
        'if [ "$GITHUB_EVENT_NAME" = "pull_request" ]; then',
        1,
    )[1].split("else", 1)[0]

    assert "tools/maintenance_autopilot.py" in pr_branch
    assert "--commit-safe-fixes" not in pr_branch
    assert "--run-live-if-token" not in pr_branch
    assert "--auto-remediate-safe" not in pr_branch


# Stands in for python: writes the arguments it was given, one per line.
FAKE_PYTHON = """#!/usr/bin/env bash
printf '%s\\n' "$@" > "$ARGS_FILE"
"""


def _autopilot_arguments(folder: Path, *, event: str) -> list[str]:
    bin_dir = folder / "bin"
    bin_dir.mkdir(parents=True)
    python = bin_dir / "python"
    python.write_text(FAKE_PYTHON, encoding="utf-8")
    python.chmod(0o755)
    script = folder / "step.sh"
    script.write_text(_steps()["Run maintenance autopilot"]["run"], encoding="utf-8")
    args_file = folder / "args.txt"
    env = {
        **os.environ,
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "ARGS_FILE": str(args_file),
        # The variables the runner sets for every step.
        "GITHUB_EVENT_NAME": event,
        "GITHUB_REPOSITORY_OWNER": "some-owner",
        "GITHUB_REPOSITORY": "some-owner/some.repo-name",
    }
    # GitHub runs a `run:` step with `bash -e`.
    done = subprocess.run(
        ["bash", "-e", str(script)], env=env, capture_output=True, text=True, check=False
    )
    assert done.returncode == 0, done.stderr
    return args_file.read_text(encoding="utf-8").splitlines()


needs_posix_bash = pytest.mark.skipif(
    os.name == "nt" or shutil.which("bash") is None, reason="runs the step with a POSIX bash"
)


@needs_posix_bash
@pytest.mark.parametrize("event", ["schedule", "workflow_dispatch", "pull_request"])
def test_the_autopilot_is_given_the_repository_the_runner_names(tmp_path: Path, event: str) -> None:
    arguments = _autopilot_arguments(tmp_path, event=event)

    assert arguments[0] == "tools/maintenance_autopilot.py"
    assert arguments[arguments.index("--owner") + 1] == "some-owner"
    assert arguments[arguments.index("--repo") + 1] == "some.repo-name"
    assert arguments[arguments.index("--out-dir") + 1] == "build/maintenance/autopilot"
    # The live run acts on the repository's issues with the token: never for a pull request.
    assert ("--run-live-if-token" in arguments) == (event != "pull_request")


def test_no_script_holds_an_expression() -> None:
    # A value from the event reaches a script through the environment, never as its text.
    for name, step in _steps().items():
        script = step.get("run", "") + (step.get("with") or {}).get("script", "")
        assert "${{" not in script, name


def test_non_pr_workflow_does_not_open_unverified_remediation_pull_request() -> None:
    text = _workflow_text()

    assert "--auto-remediate-safe" not in text
    assert "Detect successful auto-remediation changes" not in text
    assert "Create pull request for successful auto-remediation" not in text


def test_security_follow_up_side_effects_remain_non_pr_only() -> None:
    steps = _steps()

    for name in (
        "Open, update or close the security follow-up issue",
        "Send webhook notification for actionable security follow-up",
    ):
        assert "github.event_name != 'pull_request'" in steps[name]["if"], name
