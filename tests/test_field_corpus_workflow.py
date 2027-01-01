"""The field corpus workflow: when it runs, its one check, and the issue a red weekly run opens.

.github/workflows/field-corpus.yml runs scripts/field_corpus.py on real repositories;
tests/test_field_corpus.py holds the script and its records. These tests hold the workflow
around it:

- it runs weekly, by hand, and on a pull request that changes what decides a verdict;
- the job "Field corpus" is the one check for a whole run, and fails unless every corpus job
  succeeded;
- only the weekly issue job may write, and only issues: a red weekly run opens one issue or
  comments on the open one, and a green one closes it.

The two scripts run here as GitHub runs them, with bash. `gh` is a stand-in that keeps the
issues and the run's jobs in a file and applies each `--jq` filter with the real jq, so the
filters are tested as well as the calls.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github" / "workflows" / "field-corpus.yml"
REQUIRED_CHECKS = ROOT / "docs" / "contracts" / "required-checks.v1.json"

# What decides a corpus verdict: the three commands the corpus measures, the modules they
# share to reach a verdict, and the corpus itself.
PATHS = [
    "src/sdetkit/gates/**",
    "src/sdetkit/front_door/**",
    "src/sdetkit/doctor*",
    "src/sdetkit/verdict.py",
    "src/sdetkit/lanes.py",
    "src/sdetkit/findings.py",
    "src/sdetkit/repo_model.py",
    "src/sdetkit/rust_ci.py",
    "src/sdetkit/rust_tests.py",
    "src/sdetkit/adoption_surface/**",
    "src/sdetkit/suite_readers.py",
    "src/sdetkit/java_tests.py",
    "src/sdetkit/go_tests.py",
    "src/sdetkit/tool_readers.py",
    "src/sdetkit/pytest_subtests/**",
    "src/sdetkit/junit.py",
    "src/sdetkit/lockfiles.py",
    "pyproject.toml",
    "locks/cmake.txt",
    "locks/runtime.txt",
    "scripts/check_corpus_install.py",
    "scripts/field_corpus.py",
    "tests/field_corpus/**",
    ".github/workflows/field-corpus.yml",
]
ISSUE_TITLE = "Field corpus is red on main"
RUN_ID = "4242"
RUN_URL = f"https://github.com/owner/repo/actions/runs/{RUN_ID}"


def _workflow() -> dict[Any, Any]:
    payload = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    assert isinstance(payload, dict)
    return payload


def _jobs() -> dict[str, dict[str, Any]]:
    jobs = _workflow()["jobs"]
    assert isinstance(jobs, dict)
    return jobs


def _triggers() -> dict[str, Any]:
    triggers = _workflow()[True]  # YAML 1.1 reads the `on` key as True
    assert isinstance(triggers, dict)
    return triggers


# --- when it runs ------------------------------------------------------------------------------


def test_the_corpus_runs_weekly_by_hand_and_on_pull_requests_that_can_change_a_verdict() -> None:
    triggers = _triggers()

    assert set(triggers) == {"pull_request", "schedule", "workflow_dispatch"}
    assert triggers["schedule"] == [{"cron": "23 5 * * 1"}]
    # The paths and nothing else: no branch or activity filter narrows it further.
    assert triggers["pull_request"] == {"paths": PATHS}


def test_a_pull_request_never_runs_with_the_base_repositorys_token() -> None:
    # pull_request_target would run a fork's change, and the corpus projects' own tests, with a
    # token of this repository.
    assert "pull_request_target" not in WORKFLOW.read_text(encoding="utf-8")


def _matches(pattern: str, path: str) -> bool:
    """GitHub's filter patterns as this workflow uses them: `**` crosses folders, `*` does not."""

    regex = "".join(
        ".*" if part == "**" else "[^/]*" if part == "*" else re.escape(part)
        for part in re.split(r"(\*\*|\*)", pattern)
    )
    return re.fullmatch(regex, path) is not None


def _runs_the_corpus(path: str) -> bool:
    return any(_matches(pattern, path) for pattern in _triggers()["pull_request"]["paths"])


@pytest.mark.parametrize(
    "path",
    [
        "src/sdetkit/gates/gate.py",
        "src/sdetkit/gates/security_gate.py",
        "src/sdetkit/front_door/attack.py",
        "src/sdetkit/front_door/repo_health.py",
        "src/sdetkit/doctor.py",
        "src/sdetkit/doctor_tools.py",
        "src/sdetkit/verdict.py",
        "src/sdetkit/lanes.py",
        "src/sdetkit/findings.py",
        "src/sdetkit/repo_model.py",
        "src/sdetkit/rust_ci.py",
        "src/sdetkit/rust_tests.py",
        "src/sdetkit/adoption_surface/core.py",
        "src/sdetkit/suite_readers.py",
        "src/sdetkit/java_tests.py",
        "src/sdetkit/go_tests.py",
        "src/sdetkit/tool_readers.py",
        "src/sdetkit/pytest_subtests/__init__.py",
        "src/sdetkit/pytest_subtests/_sdetkit_subtests.py",
        "src/sdetkit/junit.py",
        "src/sdetkit/lockfiles.py",
        "pyproject.toml",
        "locks/cmake.txt",
        "locks/runtime.txt",
        "scripts/check_corpus_install.py",
        "scripts/field_corpus.py",
        "tests/field_corpus/corpus.toml",
        "tests/field_corpus/expected/click.json",
        ".github/workflows/field-corpus.yml",
    ],
)
def test_a_change_to_what_decides_a_verdict_runs_the_corpus(path: str) -> None:
    assert (ROOT / path).is_file(), "the case names a file of this repository"
    assert _runs_the_corpus(path)


@pytest.mark.parametrize(
    "path",
    [
        "README.md",
        "docs/field-corpus.md",
        "tests/test_field_corpus.py",
        "scripts/check_workflow_contracts.py",
        ".github/workflows/ci.yml",
        "src/sdetkit/cli/__init__.py",
        "src/sdetkit/kvcli.py",
    ],
)
def test_a_change_elsewhere_does_not_run_the_corpus(path: str) -> None:
    assert (ROOT / path).is_file(), "the case names a file of this repository"
    assert not _runs_the_corpus(path)


def test_the_patterns_are_read_as_github_reads_them() -> None:
    assert _matches("src/sdetkit/gates/**", "src/sdetkit/gates/deeper/still/file.py")
    assert not _matches("src/sdetkit/gates/**", "src/sdetkit/gates.py")
    assert _matches("src/sdetkit/doctor*", "src/sdetkit/doctor_tools.py")
    # `*` stops at a slash: a doctor package would need a pattern of its own.
    assert not _matches("src/sdetkit/doctor*", "src/sdetkit/doctor/tools.py")
    assert not _matches("scripts/field_corpus.py", "scripts/field_corpus_py")
    assert not _matches("scripts/field_corpus.py", "more/scripts/field_corpus.py")


def test_every_path_of_the_filter_names_something_that_exists() -> None:
    # A pattern left behind by a rename matches nothing, and the corpus stops running there.
    folders = ("src/sdetkit", "scripts", "tests/field_corpus", ".github/workflows", "locks")
    files = [
        path.relative_to(ROOT).as_posix()
        for folder in folders
        for path in (ROOT / folder).rglob("*")
        if path.is_file() and "__pycache__" not in path.parts
    ]
    files.extend(path.name for path in ROOT.glob("*.toml") if path.is_file())

    for pattern in _triggers()["pull_request"]["paths"]:
        assert any(_matches(pattern, name) for name in files), pattern


def _group(event: str, ref: str) -> str:
    """The concurrency group of a run, from the workflow's own expression."""

    group = _workflow()["concurrency"]["group"]
    assert isinstance(group, str)
    filled = group.replace("${{ github.event_name }}", event).replace("${{ github.ref }}", ref)
    assert "${{" not in filled, group
    return filled


def test_a_newer_push_cancels_the_older_run_of_its_pull_request_only() -> None:
    first, second = "refs/pull/7/merge", "refs/pull/8/merge"

    assert _group("pull_request", first) == _group("pull_request", first)
    assert _group("pull_request", first) != _group("pull_request", second)


def test_no_other_run_cancels_the_weekly_run() -> None:
    # A newer run cancels the older one of its group, except in the weekly run's group; and no
    # pull request and no run started by hand is in that group, on main or anywhere else.
    main = "refs/heads/main"
    weekly = _group("schedule", main)

    assert _workflow()["concurrency"]["cancel-in-progress"] == (
        "${{ github.event_name != 'schedule' }}"
    )
    assert weekly != _group("workflow_dispatch", main)
    assert weekly != _group("pull_request", main)
    assert weekly != _group("pull_request", "refs/pull/7/merge")


# --- what it may do ----------------------------------------------------------------------------


def test_the_workflow_only_reads_and_only_the_issue_job_may_write_issues() -> None:
    workflow = _workflow()

    assert workflow["permissions"] == {"contents": "read"}
    own_permissions = {
        name: job["permissions"] for name, job in workflow["jobs"].items() if "permissions" in job
    }
    assert own_permissions == {"issue": {"actions": "read", "issues": "write"}}


def test_the_issue_job_runs_only_on_the_weekly_schedule_and_runs_no_code_but_its_own_script() -> (
    None
):
    job = _jobs()["issue"]

    assert job["if"] == "always() && github.event_name == 'schedule'"
    assert job["needs"] == ["plan", "corpus", "check"]
    # The one job with a write token checks nothing out and uses no action: gh, with the
    # workflow's own token, is all it runs.
    assert [step for step in job["steps"] if "uses" in step] == []
    assert job["env"]["GH_TOKEN"] == "${{ github.token }}"
    assert job["env"]["GH_REPO"] == "${{ github.repository }}"
    assert job["env"]["ISSUE_TITLE"] == ISSUE_TITLE


def test_every_action_is_pinned_by_a_full_commit_sha() -> None:
    uses = [step["uses"] for job in _jobs().values() for step in job["steps"] if "uses" in step]

    assert any(spec.startswith("actions/checkout@") for spec in uses)
    for spec in uses:
        assert re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_./-]+@[0-9a-f]{40}", spec), spec


def test_no_script_holds_an_expression() -> None:
    # A value an expression writes into a script is run as code; every value comes through env.
    for name, job in _jobs().items():
        for step in job["steps"]:
            assert "${{" not in step.get("run", ""), (name, step.get("name"))


def test_each_corpus_job_runs_the_script_on_its_entry() -> None:
    steps = {step.get("name"): step for step in _jobs()["corpus"]["steps"]}

    step = steps["Run sdetkit on ${{ matrix.name }}"]
    assert step["env"] == {"NAME": "${{ matrix.name }}"}
    assert 'python scripts/field_corpus.py --only "$NAME"' in step["run"]


# --- the one check -----------------------------------------------------------------------------


def test_one_check_named_field_corpus_stands_for_the_whole_run() -> None:
    jobs = _jobs()
    check = jobs["check"]

    assert check["name"] == "Field corpus"
    assert check["needs"] == ["plan", "corpus"]
    assert check["if"] == "always()"
    assert _script_step(check)["env"] == {
        "PLAN_RESULT": "${{ needs.plan.result }}",
        "CORPUS_RESULT": "${{ needs.corpus.result }}",
    }
    # No other job reports under that name, and only the matrix jobs are "Field corpus <entry>":
    # the issue job tells the entries from the other jobs by that prefix.
    prefix = jobs["issue"]["env"]["ENTRY_JOB_PREFIX"]
    assert prefix == "Field corpus "
    assert jobs["corpus"]["name"] == prefix + "${{ matrix.name }}"
    assert [name for name, job in jobs.items() if job.get("name") == "Field corpus"] == ["check"]
    assert [name for name, job in jobs.items() if job.get("name", "").startswith(prefix)] == [
        "corpus"
    ]


def test_the_check_is_not_required_while_the_workflow_has_a_paths_filter() -> None:
    # A pull request outside the paths skips the whole workflow, a skipped workflow reports no
    # check, and a required check that never reports blocks the merge. Requiring "Field corpus"
    # means moving the filter into a job first; until then it stays out of the contract.
    required = json.loads(REQUIRED_CHECKS.read_text(encoding="utf-8"))["contexts"]

    assert "paths" in _triggers()["pull_request"]
    assert "Field corpus" not in required


def _script_step(job: Mapping[str, Any]) -> dict[str, Any]:
    """The single step of a job that only runs a script."""

    (step,) = job["steps"]
    assert isinstance(step, dict) and "run" in step and "uses" not in step
    return step


def _declared_env(job_id: str, context: Mapping[str, str]) -> dict[str, str]:
    """The `env` of the job and of its step, each expression read from `context`.

    An expression `context` does not hold fails the test, so the scripts get every value they
    use from what the workflow declares.
    """

    job = _jobs()[job_id]
    declared = {**job.get("env", {}), **_script_step(job).get("env", {})}
    return {
        key: re.sub(r"\$\{\{\s*(.+?)\s*\}\}", lambda match: context[match.group(1)], str(value))
        for key, value in declared.items()
    }


def _need(*tools: str) -> None:
    """Skip where a step cannot run as GitHub runs it; on a GitHub runner, fail instead."""

    if os.name == "nt":
        pytest.skip("runs the step with a POSIX bash")
    missing = [tool for tool in tools if shutil.which(tool) is None]
    if missing and os.environ.get("GITHUB_ACTIONS") == "true":
        pytest.fail(f"{', '.join(missing)} not found: on a GitHub runner this test runs")
    if missing:
        pytest.skip(f"needs {', '.join(missing)}")


def _run_step(
    folder: Path, job_id: str, env: Mapping[str, str]
) -> subprocess.CompletedProcess[str]:
    folder.mkdir(parents=True, exist_ok=True)
    script = folder / "step.sh"
    script.write_text(_script_step(_jobs()[job_id])["run"], encoding="utf-8")
    # GitHub runs a `run:` step with `bash -e`.
    return subprocess.run(
        ["bash", "-e", str(script)], env=dict(env), capture_output=True, text=True, check=False
    )


@pytest.mark.parametrize(
    ("plan", "corpus", "code"),
    [
        ("success", "success", 0),
        ("success", "failure", 1),
        ("success", "cancelled", 1),
        # The job that lists the corpus failed, so no corpus job ran: not a pass.
        ("failure", "skipped", 1),
        ("success", "skipped", 1),
        ("success", "", 1),
        # Both results are read: neither one alone is a pass.
        ("failure", "success", 1),
        ("", "success", 1),
    ],
)
def test_the_check_fails_unless_every_corpus_job_succeeded(
    tmp_path: Path, plan: str, corpus: str, code: int
) -> None:
    _need("bash")
    env = _declared_env("check", {"needs.plan.result": plan, "needs.corpus.result": corpus})

    done = _run_step(tmp_path, "check", {"PATH": os.environ["PATH"], **env})

    assert done.returncode == code, done.stdout + done.stderr
    assert ("::error::" in done.stdout) is (code == 1)


# --- the weekly issue --------------------------------------------------------------------------

# Stands in for gh. The issues and the run's jobs live in a JSON file, each call is recorded
# there, and `--jq` runs the real jq on what gh would have fetched (gh's jq reads the
# environment too). Like gh, `issue list` gives the newest 30 issues unless `--limit` says more.
# A command named in "refused" fails, as gh does when the token may not or the API is down.
FAKE_GH = r"""
import json
import os
import subprocess
import sys

path = os.environ["FAKE_GH_STATE"]
with open(path, encoding="utf-8") as handle:
    state = json.load(handle)
args = sys.argv[1:]
state["calls"].append(args)


def option(name, default=None):
    return args[args.index(name) + 1] if name in args else default


def filtered(payload):
    done = subprocess.run(
        ["jq", "-r", option("--jq")], input=json.dumps(payload), capture_output=True, text=True
    )
    sys.stdout.write(done.stdout)
    sys.stderr.write(done.stderr)
    return done.returncode


def issue(number):
    return next(item for item in state["issues"] if item["number"] == int(number))


code = 0
if os.environ.get("GH_REPO") != "owner/repo" or os.environ.get("GH_TOKEN") != "token":
    sys.stderr.write("gh: no repository or no token in the environment\n")
    code = 4
elif " ".join(args[:2]) in state["refused"]:
    sys.stderr.write("gh: Resource not accessible by integration\n")
    code = 1
elif args[:2] == ["issue", "list"] and option("--state") == "open" and option("--json"):
    listed = sorted(
        (item for item in state["issues"] if item["state"] == "OPEN"),
        key=lambda item: -item["number"],
    )
    fields = option("--json").split(",")
    listed = listed[: int(option("--limit", "30"))]
    code = filtered([{field: item[field] for field in fields} for item in listed])
elif args[:2] == ["run", "view"] and option("--json") == "jobs":
    if args[2] != state["run_id"] or state["jobs"] is None:
        sys.stderr.write("gh: could not read the run\n")
        code = 1
    else:
        code = filtered({"jobs": state["jobs"]})
elif args[:2] == ["issue", "create"]:
    number = max((item["number"] for item in state["issues"]), default=0) + 1
    state["issues"].append(
        {
            "number": number,
            "title": option("--title"),
            "state": "OPEN",
            "body": option("--body"),
            "comments": [],
        }
    )
    print(f"https://github.com/owner/repo/issues/{number}")
elif args[:2] == ["issue", "comment"]:
    issue(args[2])["comments"].append(option("--body"))
elif args[:2] == ["issue", "close"]:
    closed = issue(args[2])
    if option("--comment") is not None:
        closed["comments"].append(option("--comment"))
    closed["state"] = "CLOSED"
else:
    sys.stderr.write(f"fake gh: unexpected call {args}\n")
    code = 2
with open(path, "w", encoding="utf-8") as handle:
    json.dump(state, handle)
sys.exit(code)
"""


@dataclass
class Weekly:
    """What one run of the issue job did: its exit code and output, the issues, and gh's calls."""

    code: int
    out: str
    issues: list[dict[str, Any]]
    calls: list[list[str]]

    def titled(self, title: str = ISSUE_TITLE) -> list[dict[str, Any]]:
        return [item for item in self.issues if item["title"] == title]

    def made(self, *command: str) -> list[list[str]]:
        return [call for call in self.calls if call[: len(command)] == list(command)]

    @property
    def writes(self) -> list[list[str]]:
        return [call for call in self.calls if call[:2] not in (["issue", "list"], ["run", "view"])]


def _issue(number: int, title: str = ISSUE_TITLE, state: str = "OPEN") -> dict[str, Any]:
    return {"number": number, "title": title, "state": state, "body": "", "comments": []}


def _job(name: str, conclusion: str, status: str = "completed") -> dict[str, Any]:
    """One job as `gh run view --json jobs` gives it."""

    return {
        "completedAt": "2026-12-14T23:00:00Z",
        "conclusion": conclusion,
        "databaseId": 1,
        "name": name,
        "startedAt": "2026-12-14T22:50:00Z",
        "status": status,
        "steps": [],
        "url": "https://github.com/owner/repo/actions/runs/4242/job/1",
    }


def _run_jobs(entries: Mapping[str, str], *, plan: str = "success") -> list[dict[str, Any]]:
    """The jobs of a run when the issue job reads them, under the names the workflow gives."""

    jobs = _jobs()
    entry_name = jobs["corpus"]["name"]
    listed = [_job(jobs["plan"]["name"], plan)]
    listed += [
        _job(entry_name.replace("${{ matrix.name }}", entry), conclusion)
        for entry, conclusion in entries.items()
    ]
    if not entries:
        # The matrix never expanded: GitHub lists the job once, skipped, under its raw name.
        listed.append(_job(entry_name, "skipped"))
    green = plan == "success" and set(entries.values()) == {"success"}
    listed.append(_job(jobs["check"]["name"], "success" if green else "failure"))
    listed.append(_job(jobs["issue"]["name"], "", status="in_progress"))
    return listed


# The weekly run of 2026-12-14 on main, with one of its two red entries cancelled instead.
RED = {
    "attrs": "success",
    "click": "success",
    "requests": "failure",
    "semver": "cancelled",
    "uuid": "success",
}
GREEN = {"attrs": "success", "click": "success", "requests": "success"}


def _weekly(
    folder: Path,
    issues: Sequence[Mapping[str, Any]],
    entries: Mapping[str, str] | None,
    *,
    plan: str = "success",
    check: str | None = None,
    refused: Sequence[str] = (),
) -> Weekly:
    """Run the issue job's script once, after a run whose corpus jobs ended as `entries` say.

    `entries` None is a run whose jobs gh cannot list; the corpus jobs then count as failed.
    `check` is the result of the "Field corpus" job when it is not what those results give.
    `refused` names the gh commands that fail, as "issue list".
    """

    _need("bash", "jq")
    folder.mkdir(parents=True, exist_ok=True)
    bin_dir = folder / "bin"
    bin_dir.mkdir()
    gh = bin_dir / "gh"
    gh.write_text(
        '#!/usr/bin/env bash\nexec "$FAKE_GH_PYTHON" "$FAKE_GH_SCRIPT" "$@"\n', encoding="utf-8"
    )
    gh.chmod(0o755)
    fake = folder / "fake_gh.py"
    fake.write_text(FAKE_GH, encoding="utf-8")
    state = folder / "state.json"
    jobs = None if entries is None else _run_jobs(entries, plan=plan)
    record = {
        "issues": list(issues),
        "jobs": jobs,
        "run_id": RUN_ID,
        "refused": list(refused),
        "calls": [],
    }
    state.write_text(json.dumps(record), encoding="utf-8")
    if entries is None:
        corpus = "failure"
    elif not entries:
        corpus = "skipped"
    else:
        corpus = "success" if set(entries.values()) == {"success"} else "failure"
    green = plan == "success" and corpus == "success"
    declared = _declared_env(
        "issue",
        {
            "github.token": "token",
            "github.repository": "owner/repo",
            "github.server_url": "https://github.com",
            "github.run_id": RUN_ID,
            "needs.plan.result": plan,
            "needs.corpus.result": corpus,
            "needs.check.result": check or ("success" if green else "failure"),
        },
    )
    env = {
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "FAKE_GH_STATE": str(state),
        "FAKE_GH_PYTHON": sys.executable,
        "FAKE_GH_SCRIPT": str(fake),
        **declared,
    }

    done = _run_step(folder, "issue", env)

    after = json.loads(state.read_text(encoding="utf-8"))
    return Weekly(done.returncode, done.stdout + done.stderr, after["issues"], after["calls"])


def test_a_red_weekly_run_opens_one_issue_with_the_run_and_the_failed_entries(
    tmp_path: Path,
) -> None:
    other = _issue(3, "Something else")

    run = _weekly(tmp_path, [other], RED)

    assert run.code == 0, run.out
    (opened,) = run.titled()
    assert opened["state"] == "OPEN"
    assert RUN_URL in opened["body"]
    assert "- `requests`: failure" in opened["body"]
    assert "- `semver`: cancelled" in opened["body"]
    # Only the entries that did not succeed, and no job that is not an entry.
    assert [line for line in opened["body"].splitlines() if line.startswith("- ")] == [
        "- `requests`: failure",
        "- `semver`: cancelled",
    ]
    assert len(run.made("issue", "create")) == 1 and len(run.writes) == 1
    assert [item for item in run.issues if item["number"] == 3] == [other]


def test_the_next_red_weekly_run_comments_on_the_open_issue_and_never_opens_a_second(
    tmp_path: Path,
) -> None:
    first = _weekly(tmp_path / "week-1", [], RED)

    second = _weekly(tmp_path / "week-2", first.issues, {**RED, "semver": "success"})

    assert second.code == 0, second.out
    (issue,) = second.titled()
    assert issue["state"] == "OPEN"
    (comment,) = issue["comments"]
    assert RUN_URL in comment
    assert "- `requests`: failure" in comment and "semver" not in comment
    assert second.made("issue", "create") == []
    assert second.writes == second.made("issue", "comment", str(issue["number"]))
    assert len(second.writes) == 1


def test_a_green_weekly_run_comments_on_the_open_issue_and_closes_it(tmp_path: Path) -> None:
    run = _weekly(tmp_path, [_issue(3, "Something else"), _issue(7)], GREEN)

    assert run.code == 0, run.out
    (issue,) = run.titled()
    assert issue["state"] == "CLOSED"
    (comment,) = issue["comments"]
    assert RUN_URL in comment
    assert len(run.writes) == 1
    assert [item["state"] for item in run.issues if item["number"] == 3] == ["OPEN"]


@pytest.mark.parametrize("check", ["failure", "cancelled", "skipped"])
def test_only_a_check_that_succeeded_closes_the_issue(tmp_path: Path, check: str) -> None:
    # Every corpus job is green, but the "Field corpus" job did not report success (it was
    # cancelled, or never started): that is not a green run, and the issue stays open.
    run = _weekly(tmp_path, [_issue(7)], GREEN, check=check)

    assert run.code == 0, run.out
    (issue,) = run.titled()
    assert issue["state"] == "OPEN"
    (comment,) = issue["comments"]
    assert RUN_URL in comment
    assert f"the check ended `{check}`" in comment
    assert run.made("issue", "close") == []


def test_a_green_weekly_run_with_no_open_issue_changes_nothing(tmp_path: Path) -> None:
    before = [_issue(3, "Something else"), _issue(5, state="CLOSED")]

    run = _weekly(tmp_path, before, GREEN)

    assert run.code == 0, run.out
    assert run.writes == []
    assert run.issues == before


LOOK_ALIKES = [
    _issue(5, state="CLOSED"),
    _issue(6, ISSUE_TITLE + " (old)"),
    _issue(8, ISSUE_TITLE.lower()),
    _issue(9, "Re: " + ISSUE_TITLE),
]


def test_a_closed_issue_or_one_with_another_title_is_not_the_open_issue(tmp_path: Path) -> None:
    red = _weekly(tmp_path / "red", LOOK_ALIKES, RED)

    # A new issue opens; the closed one stays closed and the others get no comment.
    assert red.code == 0, red.out
    assert red.made("issue", "comment") == [] and len(red.made("issue", "create")) == 1
    assert [item for item in red.issues if item["number"] < 10] == LOOK_ALIKES
    assert [item["state"] for item in red.titled()] == ["CLOSED", "OPEN"]

    green = _weekly(tmp_path / "green", LOOK_ALIKES, GREEN)

    assert green.code == 0, green.out
    assert green.writes == [] and green.issues == LOOK_ALIKES


def test_the_open_issue_is_found_behind_many_newer_issues(tmp_path: Path) -> None:
    newer = [_issue(number, f"Report {number}") for number in range(2, 60)]

    run = _weekly(tmp_path, [_issue(1), *newer], RED)

    assert run.code == 0, run.out
    assert run.made("issue", "create") == []
    assert len(run.made("issue", "comment", "1")) == 1


def test_issues_opened_by_hand_under_the_same_title_get_one_comment_and_all_close(
    tmp_path: Path,
) -> None:
    red = _weekly(tmp_path / "red", [_issue(9), _issue(4)], RED)

    # The oldest one is the issue; no third opens.
    assert red.code == 0, red.out
    assert red.writes == red.made("issue", "comment", "4") and len(red.writes) == 1

    green = _weekly(tmp_path / "green", red.issues, GREEN)

    assert green.code == 0, green.out
    assert [item["state"] for item in green.titled()] == ["CLOSED", "CLOSED"]


def test_a_red_run_with_no_failed_entry_says_which_job_did_not_pass(tmp_path: Path) -> None:
    # The job that lists the corpus failed, so the matrix never ran.
    run = _weekly(tmp_path, [], {}, plan="failure")

    assert run.code == 0, run.out
    (opened,) = run.titled()
    assert RUN_URL in opened["body"]
    assert "matrix.name" not in opened["body"]
    assert "listing the corpus ended `failure`" in opened["body"]
    assert "the corpus jobs ended `skipped`" in opened["body"]


def test_a_red_run_whose_jobs_cannot_be_listed_still_opens_the_issue(tmp_path: Path) -> None:
    run = _weekly(tmp_path, [], None)

    assert run.code == 0, run.out
    (opened,) = run.titled()
    assert RUN_URL in opened["body"]
    assert "could not be listed" in opened["body"]


@pytest.mark.parametrize(
    ("issues", "entries", "refused"),
    [
        ([], RED, "issue create"),
        ([_issue(7)], RED, "issue comment"),
        ([_issue(7)], GREEN, "issue close"),
    ],
)
def test_the_issue_job_fails_when_it_cannot_write_the_issue(
    tmp_path: Path, issues: list[dict[str, Any]], entries: dict[str, str], refused: str
) -> None:
    # A red main that nobody is told about is the failure this job exists for: when gh cannot
    # open, comment on or close the issue, the job is red, not quietly green.
    run = _weekly(tmp_path, issues, entries, refused=[refused])

    assert run.code != 0
    assert "Resource not accessible by integration" in run.out
    assert run.issues == issues


@pytest.mark.parametrize("entries", [RED, GREEN])
def test_the_issue_job_fails_and_writes_nothing_when_it_cannot_list_the_issues(
    tmp_path: Path, entries: dict[str, str]
) -> None:
    # Going on with no list would open a second issue beside the open one.
    before = [_issue(7)]

    run = _weekly(tmp_path, before, entries, refused=["issue list"])

    assert run.code != 0
    assert run.writes == [] and run.issues == before
