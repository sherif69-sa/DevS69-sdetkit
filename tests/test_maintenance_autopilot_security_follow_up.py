"""The autopilot's security follow-up issue: opened once, kept up to date, closed when clean.

The scheduled run opened the issue when the security check found something and never closed
it: issue 2592 stayed open after run 49860100975 found nothing. The step of
maintenance-autopilot.yml that owns the issue is JavaScript for actions/github-script. These
tests run that script under node the way the action calls it (the same parameter names), with
a stand-in for the GitHub API that filters as the API does and records every call.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github" / "workflows" / "maintenance-autopilot.yml"
# The title of the issue that is open today: a changed title would orphan it.
TITLE = "\U0001f6a8 Maintenance security follow-up (autopilot)"
LABELS = ("maintenance", "security")
RUN_URL = "https://github.com/owner/repo/actions/runs/77"
# Two commits: the one the default branch is at now, and one it has moved on from.
NOW = "a" * 40
OLDER = "b" * 40

pytestmark = pytest.mark.skipif(
    shutil.which("node") is None, reason="runs the step's script with node"
)

# actions/github-script v9 calls the script as the body of an async function with these
# parameters, so a name the script declares again fails here as it would there.
WRAPPER_HEAD = (
    "module.exports = async function (\n"
    "  require, __original_require__, github, octokit, getOctokit, context, core, exec, glob, io\n"
    ") {\n"
)
WRAPPER_TAIL = "\n};\n"

HARNESS = r"""'use strict';
const fs = require('fs');
const path = require('path');

const scenario = JSON.parse(fs.readFileSync(process.argv[2], 'utf8'));
const step = require(path.resolve(process.argv[3]));
const calls = [];
const outputs = {};
const messages = [];
let nextNumber = 9000;

// GET /repos/{owner}/{repo}/issues: `state` (open unless asked), every label of `labels`,
// newest first, pull requests included, one page of `per_page` (30 unless asked).
const pageOf = (params) => {
  const wanted = params.labels ? params.labels.split(',') : [];
  const size = params.per_page || 30;
  const page = params.page || 1;
  return scenario.issues
    .filter((issue) => params.state === 'all' || issue.state === (params.state || 'open'))
    .filter((issue) => wanted.every((name) => issue.labels.some((label) => label.name === name)))
    .sort((a, b) => b.number - a.number)
    .slice((page - 1) * size, page * size);
};
const listForRepo = async (params) => {
  calls.push({ call: 'list', params });
  return { data: pageOf(params) };
};
const write = (call, result) => async (params) => {
  calls.push({ call, params });
  return { data: result ? result() : {} };
};
const github = {
  // Octokit's paginate: every page of a list method, joined.
  paginate: async (method, params) => {
    if (method !== listForRepo) throw new Error('github.paginate was given another method');
    calls.push({ call: 'list', params });
    const all = [];
    for (let page = 1; ; page += 1) {
      const items = pageOf({ ...params, page });
      all.push(...items);
      if (items.length < (params.per_page || 30)) return all;
    }
  },
  rest: {
    git: {
      // GET /repos/{owner}/{repo}/git/ref/{ref}: the commit a branch points at now.
      getRef: async (params) => {
        calls.push({ call: 'ref', params });
        return { data: { ref: `refs/${params.ref}`, object: { sha: scenario.head, type: 'commit' } } };
      },
    },
    issues: {
      listForRepo,
      create: write('create', () => ({ number: nextNumber++ })),
      update: write('update'),
      createComment: write('comment'),
    },
  },
};
const say = (level) => (message) => messages.push([level, String(message)]);
const core = {
  setOutput: (name, value) => {
    outputs[name] = value;
  },
  info: say('info'),
  notice: say('notice'),
  warning: say('warning'),
};
const done = (error) => {
  const failure = error ? String(error.stack || error) : null;
  process.stdout.write(JSON.stringify({ calls, outputs, messages, error: failure }));
};
step(require, require, github, github, null, scenario.context, core, null, null, null).then(
  () => done(null),
  done
);
"""


@dataclass(frozen=True)
class Outcome:
    calls: list[dict[str, Any]]
    outputs: dict[str, str]
    messages: list[list[str]]

    @property
    def writes(self) -> list[dict[str, Any]]:
        return [call for call in self.calls if call["call"] not in ("list", "ref")]

    @property
    def heads_read(self) -> list[str]:
        return [call["params"]["ref"] for call in self.calls if call["call"] == "ref"]

    def said(self, level: str) -> str:
        return "\n".join(text for kind, text in self.messages if kind == level)


def _script() -> str:
    workflow = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    (step,) = (
        step
        for step in workflow["jobs"]["autopilot"]["steps"]
        if step.get("id") == "security_followup"
    )
    script = step["with"]["script"]
    assert isinstance(script, str)
    return script


def _issue(
    number: int,
    *,
    title: str = TITLE,
    labels: tuple[str, ...] = LABELS,
    state: str = "open",
    pull_request: bool = False,
) -> dict[str, Any]:
    issue: dict[str, Any] = {
        "number": number,
        "title": title,
        "state": state,
        "labels": [{"name": name} for name in labels],
    }
    if pull_request:
        issue["pull_request"] = {"url": f"https://api.github.com/repos/owner/repo/pulls/{number}"}
    return issue


CLEAN = {"info": 3, "warn": 0, "error": 0}


def _run_step(
    folder: Path,
    *,
    issues: list[dict[str, Any]],
    scan: dict[str, Any] | str | None = None,
    reported: int | None = None,
    event: str = "schedule",
    ref: str = "refs/heads/main",
    default_branch: str | None = "main",
    sha: str = NOW,
) -> Outcome:
    """Run the step in `folder`.

    `scan` is what the security check left in security-check.json: a dict is its counts, a
    string is the file's raw text, None is no file. The report's numbers are the ones
    tools/maintenance_autopilot.py derives from that file, 0 when it holds no counts, unless
    `reported` gives another count of actionable findings. `sha` is the commit the run checked
    out and scanned; every branch points at NOW.
    """
    out_dir = folder / "build" / "maintenance" / "autopilot"
    out_dir.mkdir(parents=True)
    counts = scan if isinstance(scan, dict) else {}
    warn, error = int(counts.get("warn", 0) or 0), int(counts.get("error", 0) or 0)
    actionable = warn + error if reported is None else reported
    report = {
        "security": {
            "warn": warn,
            "error": error,
            "actionable_findings": actionable,
            "follow_up_required": actionable > 0,
        }
    }
    (out_dir / "autopilot-report.json").write_text(json.dumps(report), encoding="utf-8")
    if isinstance(scan, dict):
        scan = json.dumps({"version": 1, "counts": scan, "findings": [], "new_findings": []})
    if scan is not None:
        (out_dir / "security-check.json").write_text(scan, encoding="utf-8")

    payload: dict[str, Any] = {}
    if default_branch is not None:
        payload["repository"] = {"default_branch": default_branch}
    context = {
        "repo": {"owner": "owner", "repo": "repo"},
        "runId": 77,
        "eventName": event,
        "ref": ref,
        "sha": sha,
        "payload": payload,
    }
    (folder / "scenario.json").write_text(
        json.dumps({"issues": issues, "context": context, "head": NOW}), encoding="utf-8"
    )
    (folder / "step.js").write_text(WRAPPER_HEAD + _script() + WRAPPER_TAIL, encoding="utf-8")
    (folder / "harness.js").write_text(HARNESS, encoding="utf-8")
    done = subprocess.run(
        ["node", "harness.js", "scenario.json", "step.js"],
        cwd=folder,
        env={
            **os.environ,
            "GITHUB_SERVER_URL": "https://github.com",
            "GITHUB_REPOSITORY": "owner/repo",
        },
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert done.returncode == 0, done.stderr
    result = json.loads(done.stdout)
    assert result["error"] is None, result["error"]
    return Outcome(calls=result["calls"], outputs=result["outputs"], messages=result["messages"])


def test_no_finding_left_on_the_default_branch_closes_the_follow_up_with_a_comment(
    tmp_path: Path,
) -> None:
    outcome = _run_step(tmp_path, issues=[_issue(2592)], scan=CLEAN)

    comment, close = outcome.writes
    assert comment["call"] == "comment"
    assert comment["params"]["issue_number"] == 2592
    body = comment["params"]["body"]
    assert "found no actionable security finding (warn: 0, error: 0)" in body
    assert body.endswith(f"\n\n- workflow run: {RUN_URL}")
    # The comment comes first: a closed issue is never left without its reason.
    assert close == {
        "call": "update",
        "params": {
            "owner": "owner",
            "repo": "repo",
            "issue_number": 2592,
            "state": "closed",
            "state_reason": "completed",
        },
    }
    assert outcome.outputs == {"actionable": "0", "issue_number": ""}
    assert "#2592" in outcome.said("notice")


def test_the_issue_is_looked_up_open_with_both_labels_on_every_page(tmp_path: Path) -> None:
    outcome = _run_step(tmp_path, issues=[], scan=CLEAN)

    assert outcome.calls == [
        {
            "call": "list",
            "params": {
                "owner": "owner",
                "repo": "repo",
                "state": "open",
                "labels": "maintenance,security",
                "per_page": 100,
            },
        }
    ]
    assert outcome.outputs == {"actionable": "0", "issue_number": ""}


def test_findings_update_the_open_follow_up_and_open_no_second_one(tmp_path: Path) -> None:
    outcome = _run_step(tmp_path, issues=[_issue(2592)], scan={"info": 0, "warn": 2, "error": 1})

    (update,) = outcome.writes
    assert update["call"] == "update"
    assert update["params"]["issue_number"] == 2592
    assert "state" not in update["params"]
    body = update["params"]["body"]
    assert "- warn: 2\n- error: 1\n- actionable findings: 3\n" in body
    assert f"- workflow run: {RUN_URL}" in body
    assert outcome.outputs == {"actionable": "3", "issue_number": "2592"}


def test_findings_open_a_follow_up_when_none_is_open(tmp_path: Path) -> None:
    # The last one was closed: it stays closed, and the new findings get a new issue.
    outcome = _run_step(
        tmp_path,
        issues=[_issue(2505, state="closed")],
        scan={"info": 0, "warn": 1, "error": 0},
    )

    (create,) = outcome.writes
    assert create["call"] == "create"
    assert create["params"]["title"] == TITLE
    assert create["params"]["labels"] == list(LABELS)
    assert "- actionable findings: 1\n" in create["params"]["body"]
    assert outcome.outputs == {"actionable": "1", "issue_number": "9000"}


def test_a_second_open_follow_up_is_closed_in_favour_of_the_oldest(tmp_path: Path) -> None:
    outcome = _run_step(
        tmp_path,
        issues=[_issue(2600), _issue(2592)],
        scan={"info": 0, "warn": 1, "error": 0},
    )

    update, comment, close = outcome.writes
    assert (update["call"], update["params"]["issue_number"]) == ("update", 2592)
    assert "- actionable findings: 1\n" in update["params"]["body"]
    assert (comment["call"], comment["params"]["issue_number"]) == ("comment", 2600)
    assert "Duplicate of #2592" in comment["params"]["body"]
    assert close["call"] == "update"
    assert close["params"]["issue_number"] == 2600
    assert (close["params"]["state"], close["params"]["state_reason"]) == ("closed", "not_planned")
    assert outcome.outputs == {"actionable": "1", "issue_number": "2592"}


def test_no_finding_left_closes_every_open_follow_up(tmp_path: Path) -> None:
    outcome = _run_step(tmp_path, issues=[_issue(2600), _issue(2592)], scan=CLEAN)

    assert [(call["call"], call["params"]["issue_number"]) for call in outcome.writes] == [
        ("comment", 2592),
        ("update", 2592),
        ("comment", 2600),
        ("update", 2600),
    ]


LOOK_ALIKES = {
    "a longer title": _issue(31, title=TITLE + " for the API module"),
    "the title without its sign": _issue(32, title="Maintenance security follow-up (autopilot)"),
    "the title in another case": _issue(33, title=TITLE.upper()),
    "one label of the two": _issue(34, labels=("security",)),
    "no label": _issue(35, labels=()),
    "a pull request": _issue(36, pull_request=True),
    "a follow-up closed earlier": _issue(37, state="closed"),
}


@pytest.mark.parametrize("look_alike", sorted(LOOK_ALIKES))
def test_an_issue_that_only_looks_like_the_follow_up_is_left_alone(
    tmp_path: Path, look_alike: str
) -> None:
    clean = _run_step(tmp_path / "clean", issues=[LOOK_ALIKES[look_alike]], scan=CLEAN)

    assert clean.writes == []

    # With findings it is not taken for the follow-up either: a new one is opened.
    found = _run_step(
        tmp_path / "found",
        issues=[LOOK_ALIKES[look_alike]],
        scan={"info": 0, "warn": 1, "error": 0},
    )

    assert [call["call"] for call in found.writes] == ["create"]


def test_only_the_follow_up_is_closed_among_its_look_alikes(tmp_path: Path) -> None:
    outcome = _run_step(tmp_path, issues=[*LOOK_ALIKES.values(), _issue(2592)], scan=CLEAN)

    assert {call["params"]["issue_number"] for call in outcome.writes} == {2592}


NOT_A_RESULT = {
    "no file": None,
    "an empty file": "",
    "half a file": '{"version": 1, "counts": {"info": 0, "warn"',
    "no counts": '{"version": 1, "findings": []}',
    "a warn count that is not a number": '{"version": 1, "counts": {"warn": "0", "error": 0}}',
    "an error count that is not a number": '{"version": 1, "counts": {"warn": 0, "error": "0"}}',
    "a warn count left out": '{"version": 1, "counts": {"info": 0, "error": 0}}',
    "an error count left out": '{"version": 1, "counts": {"info": 0, "warn": 0}}',
    "not an object": "null",
}


@pytest.mark.parametrize("left_behind", sorted(NOT_A_RESULT))
def test_a_scan_that_left_no_result_closes_nothing(tmp_path: Path, left_behind: str) -> None:
    # The report reads 0 findings here too: the autopilot counts a missing result as none.
    outcome = _run_step(tmp_path, issues=[_issue(2592)], scan=NOT_A_RESULT[left_behind])

    assert outcome.outputs["actionable"] == "0"
    assert outcome.writes == []
    assert "Still open: #2592." in outcome.said("warning")


def test_a_report_and_a_scan_that_disagree_close_nothing(tmp_path: Path) -> None:
    outcome = _run_step(
        tmp_path, issues=[_issue(2592)], scan={"info": 0, "warn": 1, "error": 0}, reported=0
    )

    assert outcome.writes == []
    assert "Still open: #2592." in outcome.said("warning")


def test_a_scan_of_another_branch_closes_nothing(tmp_path: Path) -> None:
    outcome = _run_step(
        tmp_path,
        issues=[_issue(2592)],
        scan=CLEAN,
        event="workflow_dispatch",
        ref="refs/heads/fix/the-findings",
    )

    assert outcome.writes == []
    assert "refs/heads/fix/the-findings" in outcome.said("notice")
    assert "Still open: #2592." in outcome.said("notice")


def test_a_run_started_by_hand_on_the_default_branch_closes_the_follow_up(tmp_path: Path) -> None:
    outcome = _run_step(
        tmp_path,
        issues=[_issue(2592)],
        scan=CLEAN,
        event="workflow_dispatch",
        ref="refs/heads/main",
    )

    assert [call["call"] for call in outcome.writes] == ["comment", "update"]


def test_the_default_branch_is_the_repositorys_own_whatever_its_name(tmp_path: Path) -> None:
    on_main = _run_step(
        tmp_path / "main",
        issues=[_issue(2592)],
        scan=CLEAN,
        event="workflow_dispatch",
        ref="refs/heads/main",
        default_branch="trunk",
    )

    assert on_main.writes == []

    on_trunk = _run_step(
        tmp_path / "trunk",
        issues=[_issue(2592)],
        scan=CLEAN,
        event="workflow_dispatch",
        ref="refs/heads/trunk",
        default_branch="trunk",
    )

    assert [call["call"] for call in on_trunk.writes] == ["comment", "update"]
    # The scan is held against where that branch is now.
    assert on_trunk.heads_read == ["heads/trunk"]


@pytest.mark.parametrize("event", ["schedule", "workflow_dispatch"])
def test_a_re_run_of_a_commit_the_default_branch_has_left_closes_nothing(
    tmp_path: Path, event: str
) -> None:
    # A re-run checks out and scans the commit of the run it repeats. That commit reads clean,
    # but the branch has moved on since, and the open issue can be about what came after it.
    stale = _run_step(tmp_path / "stale", issues=[_issue(2592)], scan=CLEAN, event=event, sha=OLDER)

    assert stale.writes == []
    assert f"This run scanned {OLDER} on refs/heads/main" in stale.said("notice")
    assert "Still open: #2592." in stale.said("notice")

    # The same run on the commit the branch is at now closes the issue.
    current = _run_step(tmp_path / "now", issues=[_issue(2592)], scan=CLEAN, event=event, sha=NOW)

    assert [call["call"] for call in current.writes] == ["comment", "update"]


def test_a_run_by_hand_that_cannot_tell_the_default_branch_closes_nothing(tmp_path: Path) -> None:
    outcome = _run_step(
        tmp_path,
        issues=[_issue(2592)],
        scan=CLEAN,
        event="workflow_dispatch",
        default_branch=None,
    )

    assert outcome.writes == []


def test_a_scheduled_run_is_on_the_default_branch_whatever_the_event_says(tmp_path: Path) -> None:
    outcome = _run_step(tmp_path, issues=[_issue(2592)], scan=CLEAN, default_branch=None)

    assert [call["call"] for call in outcome.writes] == ["comment", "update"]
    assert outcome.heads_read == ["heads/main"]


def test_a_follow_up_beyond_the_first_page_is_found(tmp_path: Path) -> None:
    others = [_issue(number, title=f"Security review {number}") for number in range(3000, 3150)]

    outcome = _run_step(
        tmp_path, issues=[*others, _issue(2592)], scan={"info": 0, "warn": 1, "error": 0}
    )

    # Read one page only, the newest hundred, and this would open a second follow-up.
    (update,) = outcome.writes
    assert (update["call"], update["params"].get("issue_number")) == ("update", 2592)
