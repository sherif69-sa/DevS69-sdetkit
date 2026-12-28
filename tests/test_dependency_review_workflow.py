"""Dependency review blocks a risky dependency and asks for no write access.

It was told to post its summary as a pull-request comment with a token that can only read,
so every run ended with "Unable to write summary to pull-request". The fix is not to try:
the summary is on the run page either way, a job that runs on every pull request keeps a
token that can only read, and a pull request from a fork would get no other.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

WORKFLOW = Path(__file__).resolve().parents[1] / ".github" / "workflows" / "dependency-review.yml"


def _workflow() -> dict[Any, Any]:
    loaded = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    assert isinstance(loaded, dict)
    return loaded


def _review_step() -> dict[str, Any]:
    (job,) = _workflow()["jobs"].values()
    (step,) = (
        step
        for step in job["steps"]
        if str(step.get("uses", "")).startswith("actions/dependency-review-action@")
    )
    assert isinstance(step, dict)
    return step


def test_the_review_does_not_try_to_comment_on_the_pull_request() -> None:
    assert _review_step()["with"]["comment-summary-in-pr"] == "never"


def test_no_job_is_given_write_access() -> None:
    workflow = _workflow()

    assert workflow["permissions"] == {"contents": "read"}
    for name, job in workflow["jobs"].items():
        assert "write" not in str(job.get("permissions", {})), name


def test_a_risky_dependency_still_fails_the_check() -> None:
    settings = _review_step()["with"]

    assert settings["fail-on-severity"] == "high"
    denied = [name.strip() for name in settings["deny-licenses"].split(",")]
    assert denied == ["GPL-2.0-only", "GPL-3.0-only", "AGPL-3.0-only"]
    # Turning the failure into a warning would make the check pass on what it found.
    assert "warn-only" not in settings


def test_every_pull_request_to_main_is_reviewed() -> None:
    # PyYAML reads the `on` key as True. No path filter: a change is never left unreviewed.
    assert _workflow()[True] == {"pull_request": {"branches": ["main"]}}
