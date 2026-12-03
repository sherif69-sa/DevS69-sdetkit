import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github" / "workflows" / "dependency-auto-merge.yml"


def test_dependency_auto_merge_helper_is_best_effort() -> None:
    text = WORKFLOW.read_text(encoding="utf-8")

    action = (
        "uses: peter-evans/enable-pull-request-automerge@a660677d5469627102a1c1e11409dd063606628d"
    )

    assert action in text
    assert "continue-on-error: true" in text
    assert "repository auto-merge may be disabled" in text


def test_auto_merge_is_limited_to_dependabot_and_small_updates() -> None:
    import yaml

    workflow = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    job = workflow["jobs"]["auto-merge"]
    assert "github.event.pull_request.user.login == 'dependabot[bot]'" in job["if"]
    assert "github.actor == github.repository_owner" in job["if"]
    step = next(s for s in job["steps"] if s.get("name") == "Enable auto-merge for safe updates")
    assert "semver-patch" in step["if"] and "semver-minor" in step["if"]
    assert "semver-major" not in step["if"]


def test_dependabot_groups_exclude_major_updates() -> None:
    import yaml

    config = yaml.safe_load((ROOT / ".github/dependabot.yml").read_text(encoding="utf-8"))
    for update in config["updates"]:
        for group in update["groups"].values():
            assert set(group["update-types"]) == {"minor", "patch"}


def _workflow() -> dict:
    import yaml

    return yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))


def test_update_behind_runs_after_pushes_to_main_with_a_token_that_starts_ci() -> None:
    workflow = _workflow()
    # PyYAML reads the `on` key as True.
    triggers = workflow[True]
    assert triggers["push"] == {"branches": ["main"]}
    assert "workflow_dispatch" in triggers
    job = workflow["jobs"]["update-behind"]
    assert "pull_request" not in job["if"]
    assert job["permissions"] == {"contents": "read"}
    # A push made with GITHUB_TOKEN would not start CI, and auto-merge would wait for ever.
    assert job["env"]["GH_TOKEN"] == "${{ secrets.DEPENDENCY_LOCK_TOKEN }}"
    script = job["steps"][0]["run"]
    assert "select(.autoMergeRequest != null)" in script
    assert "--author app/dependabot" in script
    assert 'expected_head_sha="${head}"' in script
    # The pull request jobs still run only for Dependabot's pull requests.
    for name in ("auto-merge", "refresh-lock"):
        assert (
            "github.event.pull_request.user.login == 'dependabot[bot]'"
            in (workflow["jobs"][name]["if"])
        )


# Stands in for gh: records each call, prints the pull requests it is given (already filtered,
# as gh's --jq would), how far behind each head is, and fails the update of pull request 9.
FAKE_GH = """#!/usr/bin/env bash
echo "$*" >> "$GH_LOG"
if [ "$1" = "pr" ]; then
  printf '%s' "$FAKE_PRS"
  exit 0
fi
if [ "$1" = "api" ] && [ "$2" = "--method" ]; then
  case "$4" in *pulls/9/update-branch) exit 1 ;; esac
  exit 0
fi
head="${2##*/compare/}"
head="${head%%...*}"
var="FAKE_BEHIND_${head}"
echo "${!var}"
"""


def _run_update_behind(folder: Path, *, token: str, prs: str) -> tuple[int, str, list[str]]:
    bin_dir = folder / "bin"
    bin_dir.mkdir(parents=True)
    gh = bin_dir / "gh"
    gh.write_text(FAKE_GH, encoding="utf-8")
    gh.chmod(0o755)
    script = folder / "step.sh"
    script.write_text(_workflow()["jobs"]["update-behind"]["steps"][0]["run"], encoding="utf-8")
    log = folder / "gh.log"
    env = {
        **os.environ,
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "GH_TOKEN": token,
        "GH_REPO": "owner/repo",
        "GH_LOG": str(log),
        "FAKE_PRS": prs,
        "FAKE_BEHIND_aaa": "2",
        "FAKE_BEHIND_bbb": "0",
        "FAKE_BEHIND_ccc": "1",
    }
    # GitHub runs a `run:` step with `bash -e`.
    done = subprocess.run(
        ["bash", "-e", str(script)], env=env, capture_output=True, text=True, check=False
    )
    calls = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
    return done.returncode, done.stdout, calls


needs_posix_bash = pytest.mark.skipif(
    os.name == "nt" or shutil.which("bash") is None, reason="runs the step with a POSIX bash"
)


@needs_posix_bash
def test_update_behind_merges_main_into_each_pull_request_behind_it(tmp_path: Path) -> None:
    rc, out, calls = _run_update_behind(
        tmp_path, token="t", prs="7 aaa main\n8 bbb main\n9 ccc main"
    )

    assert rc == 0
    updates = [call for call in calls if call.startswith("api --method PUT")]
    assert updates == [
        "api --method PUT repos/owner/repo/pulls/7/update-branch -f expected_head_sha=aaa",
        "api --method PUT repos/owner/repo/pulls/9/update-branch -f expected_head_sha=ccc",
    ]
    assert "#8 is up to date with main." in out
    assert "#7 is 2 commit(s) behind main; merging main into it." in out
    # A failed update (a conflict) is a warning, and the others still run.
    assert "::warning::Could not merge main into #9." in out


@needs_posix_bash
def test_update_behind_changes_nothing_without_a_token_or_pull_requests(tmp_path: Path) -> None:
    rc, out, calls = _run_update_behind(tmp_path / "no-token", token="", prs="7 aaa main")

    assert (rc, calls) == (0, [])
    assert "::notice::DEPENDENCY_LOCK_TOKEN is not an Actions secret" in out

    rc, out, calls = _run_update_behind(tmp_path / "no-prs", token="t", prs="")

    assert rc == 0
    assert [call.split(" ")[:2] for call in calls] == [["pr", "list"]]
    assert "No open Dependabot pull request has auto-merge on." in out
