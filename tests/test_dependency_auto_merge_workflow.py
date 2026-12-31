import fnmatch
import json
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


def _covers(pattern: str, folder: str) -> bool:
    """Whether a Dependabot `directories` pattern names this folder (`*` is one path segment)."""
    want, have = pattern.strip("/").split("/"), folder.strip("/").split("/")
    return len(want) == len(have) and all(
        fnmatch.fnmatchcase(part, glob) for part, glob in zip(have, want, strict=True)
    )


def test_dependabot_updates_the_actions_the_composite_actions_pin() -> None:
    import yaml

    config = yaml.safe_load((ROOT / ".github/dependabot.yml").read_text(encoding="utf-8"))
    (actions,) = (u for u in config["updates"] if u["package-ecosystem"] == "github-actions")

    # `/` alone is .github/workflows and the root action.yml: the composite actions' own pins
    # fell behind (upload-sarif in repo-audit stayed five releases back).
    assert "directory" not in actions
    assert actions["directories"] == ["/", "/.github/actions/*", "/verify-change"]

    # Every action file in the repository sits in a folder Dependabot is told to read.
    found = sorted(
        path.relative_to(ROOT).as_posix()
        for pattern in ("action.y*ml", "*/action.y*ml", ".github/actions/*/action.y*ml")
        for path in ROOT.glob(pattern)
    )
    assert {".github/actions/repo-audit/action.yml", "action.yml", "verify-change/action.yml"} <= (
        set(found)
    )
    for action_file in found:
        folder = "/" + action_file.rpartition("/")[0]
        assert any(_covers(pattern, folder) for pattern in actions["directories"]), action_file


def test_a_directories_pattern_covers_one_folder_level_only() -> None:
    assert _covers("/", "/")
    assert _covers("/.github/actions/*", "/.github/actions/repo-audit")
    assert _covers("/verify-change", "/verify-change")
    assert not _covers("/", "/verify-change")
    assert not _covers("/.github/actions/*", "/.github/actions")
    assert not _covers("/.github/actions/*", "/.github/actions/repo-audit/nested")
    assert not _covers("/.github/actions/*", "/.github/workflows")
    assert not _covers("/verify-change", "/verify-change-old")


def _workflow() -> dict:
    import yaml

    return yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))


def test_runs_for_one_pull_request_wait_for_each_other() -> None:
    # When Dependabot opened a pull request, `opened` and six `labeled` events (its three
    # labels, set twice) started seven runs within two seconds. Each refreshed the lock and
    # pushed; every push but the first was rejected. One group per pull request makes the runs
    # take turns.
    workflow = _workflow()

    assert workflow["concurrency"] == {
        "group": "dependency-auto-merge-${{ github.event.pull_request.number || 'update-behind' }}",
        # A run that is pushing the lock or merging main is never cut off half-way.
        "cancel-in-progress": False,
    }


def test_a_label_starts_no_run_and_no_job_reads_one() -> None:
    workflow = _workflow()

    assert workflow[True]["pull_request"] == {"types": ["opened", "synchronize", "reopened"]}
    # No job names a label. One that comes to read a label needs the `labeled` event back.
    assert "label" not in json.dumps(workflow["jobs"])


def test_no_script_holds_an_expression() -> None:
    # A value from the event reaches a script through `env`, never as text of the script.
    for name, job in _workflow()["jobs"].items():
        for step in job["steps"]:
            script = step.get("run", "") + (step.get("with") or {}).get("script", "")
            assert "${{" not in script, f"{name}: {step.get('name', step.get('uses'))}"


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


def test_auto_merge_waits_for_the_exact_validated_head() -> None:
    jobs = _workflow()["jobs"]
    auto = jobs["auto-merge"]
    assert auto["needs"] == "refresh-lock"
    assert (
        "needs.refresh-lock.outputs.checked_head == github.event.pull_request.head.sha"
        in auto["if"]
    )
    job = jobs["refresh-lock"]
    assert job["steps"][0]["with"]["ref"] == "${{ github.event.pull_request.head.sha }}"
    assert job["outputs"]["checked_head"] == "${{ steps.lock.outputs.checked_head }}"
    steps = {s.get("name"): s for s in job["steps"]}
    script = steps["Refresh uv.lock"]["run"]
    assert script.index("--classify") < script.index("bash scripts/refresh_uv_lock.sh")
    assert script.index("scripts/export_locked_requirements.py") < script.rindex(
        "scripts/check_dependency_refresh.py"
    )
    assert script.rindex("scripts/check_dependency_refresh.py") < script.index("git diff --quiet")
    assert "steps.lock.outputs.changed == 'true'" in steps["Push the refreshed lock"]["if"]


@pytest.mark.skipif(os.name == "nt" or not shutil.which("bash"), reason="requires a POSIX runner")
@pytest.mark.parametrize(
    "state", ["open current base", "open moved base", "open current stale", "closed current base"]
)
def test_stale_event_never_reaches_the_merge_helper(tmp_path: Path, state: str) -> None:
    steps = _workflow()["jobs"]["auto-merge"]["steps"]
    check, other, python = steps[-3:]
    assert "kind == 'other'" in other["if"]
    assert "kind == 'python'" in python["if"]
    assert "semver-minor" in python["if"] and "semver-patch" in python["if"]
    assert "semver-major" not in python["if"]
    assert '--match-head-commit "$HEAD_SHA"' in python["run"]
    fake = tmp_path / "gh"
    fake.write_text('#!/bin/sh\ntest "$1" = api || exit 1\necho "$RESPONSE"\n')
    fake.chmod(0o755)
    env = dict(
        os.environ,
        PATH=f"{tmp_path}:{os.environ['PATH']}",
        RESPONSE=state,
        HEAD_SHA="current",
        BASE_SHA="base",
        GITHUB_REPOSITORY="owner/project",
        PR_NUMBER="42",
    )
    proc = subprocess.run(["bash", "-ec", check["run"]], env=env, capture_output=True)
    assert (proc.returncode == 0) == (state == "open current base")
