"""`sdetkit attack`: the front door (PRODUCT_PLAN.md 2.3, 3.6, 3.7).

It runs every registered lane that applies, merges their records by the rule of plan 3.3 into
one `sdetkit.verdict.v1` verdict, and writes one report: the verdict, the problems ranked by
risk with their evidence, fix and verify command, what could not be tested and how to set it
up, and the bugs the tests would not catch. Exit codes are `verify change`'s: 0 SHIP, 1 REVIEW,
2 NO_SHIP or NOT_RUN.
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
import subprocess
import sys
from dataclasses import asdict
from pathlib import Path
from typing import Any

import pytest

from sdetkit import cli
from sdetkit import lanes as lane
from sdetkit.front_door import attack, code_security
from sdetkit.gates import security_gate
from sdetkit.verdict import SHIP, build_verdict

ENGINE = {"name": "fake", "version": "1", "installed": True, "install_command": "pip install x"}


def _fake(
    lane_id: str,
    status: str,
    *,
    severity: str = "blocker",
    fix: str = "do the right thing",
    verify: str = "python -m pytest -q tests/test_app.py",
    setup: str = "pip install the-tool",
) -> lane.Lane:
    def run(_model: Any, ctx: lane.LaneContext) -> dict[str, Any]:
        tool = lane.run_tool(
            ["git", "--version"], cwd=ctx.root, evidence_dir=ctx.evidence_dir, name="git"
        )
        findings = []
        if status in (lane.FAILED, lane.LANE_REVIEW):
            findings = [
                lane.build_finding(
                    severity=severity,
                    location={"file": "src/app.py", "line": 7},
                    message=f"{lane_id} found a problem",
                    evidence="line 7 does the wrong thing",
                    fix=fix,
                    verify=verify,
                    rule_id=f"{lane_id}.rule",
                )
            ]
        if status == lane.LANE_NOT_RUN:
            return lane.build_lane(
                lane=lane_id,
                status=status,
                engine=ENGINE,
                evidence_dir=ctx.evidence_dir,
                not_run_reason="its tool is not installed",
                setup_command=setup,
            )
        return lane.build_lane(
            lane=lane_id,
            status=status,
            engine=ENGINE,
            evidence_dir=ctx.evidence_dir,
            tool_runs=[tool],
            findings=findings,
        )

    return lane.Lane(id=lane_id, applies=lambda _m: True, run=run)


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("SDETKIT_CACHE_DIR", str(tmp_path / "cache"))
    root = tmp_path / "project"
    (root / "src").mkdir(parents=True)
    (root / "src" / "app.py").write_text("x = 1\n", encoding="utf-8")
    return root


def _with(monkeypatch: pytest.MonkeyPatch, *lanes_: lane.Lane) -> None:
    monkeypatch.setattr(lane, "LANES", {item.id: item for item in lanes_})


def _attack(project: Path, *args: str) -> tuple[int, str]:
    out = project.parent / "out.txt"
    rc = attack.main(["--root", str(project), *args, "--out", str(out)])
    return rc, out.read_text(encoding="utf-8")


def test_a_failed_lane_reads_no_ship_and_lists_every_lane(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _with(
        monkeypatch,
        _fake("project_checks", lane.FAILED),
        _fake("dependencies", lane.LANE_NOT_RUN),
        _fake("repo_health", lane.PASSED),
    )

    rc, out = _attack(project, "--format", "json")

    payload = json.loads(out)
    assert rc == 2
    assert payload["schema_version"] == "sdetkit.verdict.v1"
    assert payload["decision"] == "NO_SHIP"
    assert [item["lane"] for item in payload["lanes"]] == [
        "project_checks",
        "dependencies",
        "repo_health",
    ]
    assert payload["not_tested"] == [
        {
            "lane": "dependencies",
            "reason": "its tool is not installed",
            "setup_command": "pip install the-tool",
        }
    ]
    assert payload["surviving_mutants"] == []


@pytest.mark.parametrize(
    ("statuses", "decision", "rc"),
    [
        ([lane.PASSED, lane.PASSED], "SHIP", 0),
        ([lane.PASSED, lane.LANE_REVIEW], "REVIEW", 1),
        ([lane.PASSED, lane.LANE_NOT_RUN], "NOT_RUN", 2),
        ([lane.LANE_NOT_RUN, lane.FAILED], "NO_SHIP", 2),
    ],
)
def test_the_plan_s_rule_decides_and_sets_the_exit_code(
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
    statuses: list[str],
    decision: str,
    rc: int,
) -> None:
    _with(
        monkeypatch,
        _fake("project_checks", statuses[0], severity="major"),
        _fake("code_security", statuses[1], severity="major"),
    )

    code, out = _attack(project, "--format", "json")

    assert (json.loads(out)["decision"], code) == (decision, rc)


def test_the_report_has_the_plan_s_four_parts_in_order(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _with(
        monkeypatch,
        _fake("project_checks", lane.FAILED),
        _fake("dependencies", lane.LANE_NOT_RUN),
    )

    _rc, out = _attack(project, "--format", "md")

    parts = ["NO_SHIP", "## Problems", "## Not tested", "## Bugs your tests would not catch"]
    positions = [out.index(part) for part in parts]
    assert positions == sorted(positions)
    assert "project_checks found a problem" in out
    assert "src/app.py:7" in out
    assert "`python -m pytest -q tests/test_app.py`" in out
    assert "pip install the-tool" in out


def _code_spans(text: str) -> list[str]:
    """The code spans a Markdown reader finds in ``text`` (CommonMark 6.1).

    A run of backticks opens a span, and only the next run of the same length closes it. One
    space on each side is dropped when both are there.
    """

    runs = list(re.finditer("`+", text))
    spans = []
    index = 0
    while index < len(runs):
        length = len(runs[index].group())
        close = next(
            (at for at in range(index + 1, len(runs)) if len(runs[at].group()) == length), None
        )
        if close is None:
            index += 1
            continue
        inside = text[runs[index].end() : runs[close].start()]
        if inside[:1] == inside[-1:] == " " and inside.strip(" "):
            inside = inside[1:-1]
        spans.append(inside)
        index = close + 1
    return spans


def _shown(report: str, label: str) -> str:
    """What the report says after its one ``- <label>:``."""

    [line] = [line.strip() for line in report.splitlines() if line.strip().startswith(label)]
    return line.removeprefix(label).strip()


def _report(*, next_action: str = "", verify: str = "", setup: str = "") -> str:
    """The Markdown report of a verdict that carries these three texts."""

    finding = lane.build_finding(
        severity="blocker",
        location={"file": "src/app.py", "line": 7},
        message="line 7 is wrong",
        evidence="line 7 does the wrong thing",
        fix="Do the right thing.",
        verify=verify,
        rule_id="project_checks.rule",
    )
    return attack.render_markdown(
        {
            "decision": "NO_SHIP",
            "reasons": ["project_checks: line 7 is wrong"],
            "next_action": next_action,
            "lanes": [{"lane": "project_checks", "status": lane.FAILED, "findings": [finding]}],
            "not_tested": [{"lane": "install", "reason": "no npm", "setup_command": setup}],
        }
    )


_SLOTS = [("next_action", "- next:"), ("verify", "- verify:"), ("setup", "- set it up:")]
_COMMANDS = [
    "python -m pytest -q tests/test_app.py",
    "npm ci",
    "python -m pip install --upgrade sdetkit",
    # A command may end in a dot, begin with a variable or a path, or chain two commands.
    "pip install .",
    "go test ./...",
    "PYTHONPATH=src python -m pytest -q",
    "C:\\venv\\Scripts\\python.exe -m pytest -q tests/test_app.py",
    "/usr/bin/python3 -m pytest -q",
    "cd packages/api && npm test",
    # The code span shows a placeholder as it is written.
    "python -m pytest -q <first-failing-test> -vv",
]
_SENTENCES = [
    "Run it where npm can reach the registry.",
    "Install Node.js, which brings npm: https://nodejs.org",
    "Install the missing tools and re-run: python -m sdetkit gate fast",
    # A sentence may begin with a command's name.
    "npm login, or set the registry token, then run it again.",
    "npm run build, then run the lane again.",
    # And end in a bracket or a quote before its full stop.
    "cargo build failed (see its output).",
    "pytest found one failure [tests/test_app.py].",
    "npm ci needs the token in 'NPM_TOKEN'.",
    'npm ci needs the token in "NPM_TOKEN".',
]
_SENTENCES_WITH_CODE = [
    # The fix of a license finding, and the text the gate lane's fix had.
    ("Replace the package, or rerun with `--policy allow-copyleft`.", ["--policy allow-copyleft"]),
    ("Fix what `ruff` reports, then run the verify command.", ["ruff"]),
    ("Pin it (`==` in a requirements file, a `rev` on a git dependency).", ["==", "rev"]),
    ("cargo build, then run `cargo test`.", ["cargo test"]),
]
# Outside a code span, `<` before a letter, `/`, `!` or `?` opens an HTML tag to a Markdown reader,
# and GitHub drops the tag: the fix `security scan` gives for a network call without a timeout
# read "Add timeout= argument.". A backslash keeps the `<` as it is written.
_SENTENCES_WITH_A_TAG = [
    ("Add timeout=<seconds> argument.", "Add timeout=\\<seconds> argument."),
    (
        "Approve it with --reviewer <you>, then rerun.",
        "Approve it with --reviewer \\<you>, then rerun.",
    ),
    ("Close the </details> it opens.", "Close the \\</details> it opens."),
    (
        "Keep `<seconds>` in the span, not <seconds>.",
        "Keep `<seconds>` in the span, not \\<seconds>.",
    ),
    # A backtick that no run of its length closes opens no span.
    ("A lone ` does not hide <b>.", "A lone ` does not hide \\<b>."),
]
# No tag: a comparison, and a placeholder in the sentence's own code span, which runs to the next
# run of as many backticks.
_SENTENCES_WITHOUT_A_TAG = [
    "Keep each file under 500 lines (< 500).",
    "Pin it (`<version>` in pom.xml).",
    "Quote it as ``a`<b>`` in Markdown.",
]
_COMMANDS_WITH_A_BACKTICK = [
    "python -m pytest -q 'tests/test_md.py::test_span[`x`]'",
    "echo `date`",
    "`which python` -m pytest -q",
    "grep -c '``' README.md",
]


@pytest.mark.parametrize(("slot", "label"), _SLOTS)
@pytest.mark.parametrize("command", _COMMANDS)
def test_the_report_shows_a_command_in_one_code_span(slot: str, label: str, command: str) -> None:
    shown = _shown(_report(**{slot: command}), label)

    assert shown == f"`{command}`"
    assert _code_spans(shown) == [command]


@pytest.mark.parametrize(("slot", "label"), _SLOTS)
@pytest.mark.parametrize("sentence", _SENTENCES)
def test_the_report_shows_a_sentence_as_it_is_written(slot: str, label: str, sentence: str) -> None:
    shown = _shown(_report(**{slot: sentence}), label)

    assert shown == sentence
    assert _code_spans(shown) == []


@pytest.mark.parametrize(("slot", "label"), _SLOTS)
@pytest.mark.parametrize(("sentence", "its_code"), _SENTENCES_WITH_CODE)
def test_the_report_keeps_the_code_spans_a_sentence_has(
    slot: str, label: str, sentence: str, its_code: list[str]
) -> None:
    shown = _shown(_report(**{slot: sentence}), label)

    # No span around it: a backtick inside would close that span and turn the code into prose.
    assert shown == sentence
    assert _code_spans(shown) == its_code


@pytest.mark.parametrize(("slot", "label"), _SLOTS)
@pytest.mark.parametrize(("sentence", "markdown"), _SENTENCES_WITH_A_TAG)
def test_a_sentence_keeps_what_a_reader_would_take_for_a_tag(
    slot: str, label: str, sentence: str, markdown: str
) -> None:
    assert _shown(_report(**{slot: sentence}), label) == markdown


@pytest.mark.parametrize(("slot", "label"), _SLOTS)
@pytest.mark.parametrize("sentence", _SENTENCES_WITHOUT_A_TAG)
def test_a_sentence_with_no_tag_in_it_is_not_escaped(slot: str, label: str, sentence: str) -> None:
    assert _shown(_report(**{slot: sentence}), label) == sentence


def test_the_fix_for_a_network_call_without_a_timeout_reads_as_written(tmp_path: Path) -> None:
    # What the code security lane reads from `security scan` for `requests.get(url)`.
    (tmp_path / "client.py").write_text(
        "import requests\n\n\ndef fetch(url):\n    return requests.get(url)\n", encoding="utf-8"
    )
    items = [asdict(item) for item in security_gate.scan_repo(tmp_path)]
    record = {
        "lane": "code_security",
        "status": lane.LANE_REVIEW,
        "findings": code_security._findings(items),
    }
    base = build_verdict(source="attack", decision=SHIP, reasons=[], next_action="")

    report = attack.render_markdown(lane.extend_verdict(base, [record]))

    assert [item["suggestion"] for item in items] == ["Add timeout=<seconds> argument."]
    assert _shown(report, "- next:") == "Add timeout=\\<seconds> argument."
    assert _shown(report, "- fix:") == "Add timeout=\\<seconds> argument."


@pytest.mark.parametrize(("slot", "label"), _SLOTS)
@pytest.mark.parametrize("command", _COMMANDS_WITH_A_BACKTICK)
def test_a_backtick_in_a_command_does_not_end_its_code_span(
    slot: str, label: str, command: str
) -> None:
    shown = _shown(_report(**{slot: command}), label)

    # One span, the whole command in it: the fence is longer than any run of backticks inside.
    assert _code_spans(shown) == [command]
    assert shown.startswith("`") and shown.endswith("`")


def test_the_report_shows_a_finding_s_command_in_one_code_span() -> None:
    def where(command: str) -> str:
        finding = lane.build_finding(
            severity="blocker",
            location={"command": command},
            message="the step failed",
            evidence="exit code 1",
            rule_id="project_checks.rule",
        )
        record = {"lane": "project_checks", "status": lane.FAILED, "findings": [finding]}
        report = attack.render_markdown({"decision": "NO_SHIP", "lanes": [record]})
        return _shown(report, "- **project_checks**: the step failed")

    assert where("python -m pytest -q") == "(`python -m pytest -q`)"
    assert _code_spans(where("echo `date`")) == ["echo `date`"]


def test_what_a_lane_says_reaches_the_report_through_the_verdict(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The verdict's next action is the first finding's fix: a sentence, here with code in it.
    fix = "Replace the package, or rerun with `--policy allow-copyleft`."
    _with(
        monkeypatch,
        _fake("project_checks", lane.FAILED, fix=fix, verify="python -m sdetkit attack"),
        _fake("install", lane.LANE_NOT_RUN, setup="Run it where npm can reach the registry."),
    )

    _rc, out = _attack(project, "--format", "md")

    assert _shown(out, "- next:") == fix
    assert _shown(out, "- fix:") == fix
    assert _shown(out, "- verify:") == "`python -m sdetkit attack`"
    assert _shown(out, "- set it up:") == "Run it where npm can reach the registry."


def test_a_lane_that_only_needs_a_command_to_run_shows_it_as_code(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _with(monkeypatch, _fake("install", lane.LANE_NOT_RUN, setup="npm ci"))

    _rc, out = _attack(project, "--format", "md")

    assert _shown(out, "- next:") == "`npm ci`"
    assert _shown(out, "- set it up:") == "`npm ci`"


def test_lane_picks_the_lanes_to_run(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _with(monkeypatch, _fake("project_checks", lane.FAILED), _fake("repo_health", lane.PASSED))

    rc, out = _attack(project, "--format", "json", "--lane", "repo_health")

    assert rc == 0
    assert [item["lane"] for item in json.loads(out)["lanes"]] == ["repo_health"]


def _not_applying(lane_id: str) -> lane.Lane:
    return lane.Lane(id=lane_id, applies=lambda _m: False, run=_fake(lane_id, lane.PASSED).run)


@pytest.mark.parametrize("profile", ["default", "release"])
def test_a_lane_that_is_not_built_is_not_tested_never_ship(
    project: Path, monkeypatch: pytest.MonkeyPatch, profile: str
) -> None:
    # ci_failure is a lane id --lane accepts, and no lane is registered under it yet.
    _with(monkeypatch, _fake("repo_health", lane.PASSED))

    rc, out = _attack(project, "--format", "json", "--lane", "ci_failure", "--profile", profile)

    payload = json.loads(out)
    assert (rc, payload["decision"]) == (2, "NOT_RUN")
    assert payload["not_tested"] == [
        {
            "lane": "ci_failure",
            "reason": "--lane asked for this lane, and it is not built yet",
            "setup_command": "python -m pip install --upgrade sdetkit",
        }
    ]


def test_a_lane_that_does_not_apply_is_no_ship_or_ship_but_not_run(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # test_integrity reads an uncommitted change; on a clean tree it does not apply.
    _with(monkeypatch, _not_applying("test_integrity"), _fake("repo_health", lane.PASSED))

    rc, out = _attack(project, "--format", "json", "--lane", "test_integrity")

    payload = json.loads(out)
    assert (rc, payload["decision"]) == (2, "NOT_RUN")
    assert payload["lanes"] == []
    assert payload["reasons"] == ["no lane ran: test_integrity did not apply to this project"]
    assert payload["next_action"] == "python -m sdetkit attack"


def test_a_project_no_lane_applies_to_is_not_run(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _with(monkeypatch, _not_applying("project_checks"), _not_applying("repo_health"))

    rc, out = _attack(project, "--format", "json")

    payload = json.loads(out)
    assert (rc, payload["decision"]) == (2, "NOT_RUN")
    assert payload["reasons"] == [
        "no lane ran: project_checks, repo_health did not apply to this project"
    ]
    assert payload["next_action"] == ""


def test_an_empty_repository_is_not_run_with_the_real_lanes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SDETKIT_CACHE_DIR", str(tmp_path / "cache"))
    root = tmp_path / "empty"
    root.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)

    rc, out = _attack(root, "--format", "json", "--lane", "test_integrity")

    assert (rc, json.loads(out)["decision"]) == (2, "NOT_RUN")


def test_an_unknown_lane_is_refused(project: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert attack.main(["--root", str(project), "--lane", "teleport"]) == 2
    assert "unknown lane" in capsys.readouterr().err


def test_attack_is_in_the_main_help_and_runs_through_the_cli(project: Path) -> None:
    text = cli._build_root_parser().format_help()
    assert any(line.split()[:1] == ["attack"] for line in text.splitlines())

    proc = subprocess.run(
        [sys.executable, "-m", "sdetkit", "attack", "--help"],
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert proc.returncode == 0
    assert "usage: sdetkit attack" in proc.stdout
    assert proc.stderr == ""


def test_the_real_lanes_find_a_planted_failing_test(tmp_path: Path) -> None:
    root = tmp_path / "project"
    (root / "tests").mkdir(parents=True)
    (root / "tests" / "test_math.py").write_text(
        "def test_add():\n    assert 2 + 2 == 5\n", encoding="utf-8"
    )
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)

    proc = subprocess.run(
        [sys.executable, "-m", "sdetkit", "attack", "--root", str(root), "--format", "json"],
        capture_output=True,
        text=True,
        timeout=600,
        env={**__import__("os").environ, "SDETKIT_CACHE_DIR": str(tmp_path / "cache")},
    )

    payload = json.loads(proc.stdout)
    assert proc.returncode == 2
    assert payload["decision"] == "NO_SHIP"
    checks = next(item for item in payload["lanes"] if item["lane"] == "project_checks")
    assert checks["status"] == "failed"
    status = subprocess.run(
        ["git", "status", "--porcelain", "--ignored"], cwd=root, capture_output=True, text=True
    ).stdout
    # Only the project's own tool caches may appear, as when a person runs its tests (plan 1.6).
    tool_caches = ("__pycache__", ".pytest_cache", ".ruff_cache", ".mypy_cache")
    left = [line for line in status.splitlines() if not any(c in line for c in tool_caches)]
    assert left == ["?? tests/"]


def test_a_healthy_project_whose_ci_only_runs_its_tests_reads_ship(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Q5: click, google/uuid and commander read NO_SHIP. Their CI runs their tests and no
    # linter or scanner doctor knows, some governance files are missing, the code has an empty
    # `except` or two, and commander's package-lock.json holds an `integrity` hash per package.
    monkeypatch.setenv("SDETKIT_CACHE_DIR", str(tmp_path / "cache"))
    root = tmp_path / "project"
    integrity = "sha512-" + base64.b64encode(hashlib.sha512(b"dep").digest()).decode()
    files = {
        ".github/workflows/ci.yml": (
            "on: [push]\njobs:\n  t:\n    runs-on: ubuntu-latest\n    steps:\n"
            "      - run: python -m pytest -q\n"
        ),
        "LICENSE": "MIT\n",
        "lib/tool.py": "def quiet(g):\n    try:\n        g()\n    except Exception:\n        pass\n",
        "tests/test_tool.py": "def test_add():\n    assert 1 + 1 == 2\n",
        "package-lock.json": (
            '{\n  "packages": {\n    "node_modules/dep": {\n'
            f'      "integrity": "{integrity}"\n    }}\n  }}\n}}\n'
        ),
    }
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    git = ["git", "-c", "user.email=t@example.invalid", "-c", "user.name=t"]
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    subprocess.run([*git, "add", "-A"], cwd=root, check=True)
    subprocess.run([*git, "commit", "-qm", "base"], cwd=root, check=True)

    rc, out = _attack(root, "--format", "json", "--lane", "repo_health", "--lane", "code_security")

    payload = json.loads(out)
    statuses = {item["lane"]: item["status"] for item in payload["lanes"]}
    assert statuses == {"repo_health": "passed", "code_security": "passed"}, payload["reasons"]
    assert payload["decision"] == "SHIP"
    assert rc == 0
