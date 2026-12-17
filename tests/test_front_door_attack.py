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
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from sdetkit import cli
from sdetkit import lanes as lane
from sdetkit.front_door import attack

ENGINE = {"name": "fake", "version": "1", "installed": True, "install_command": "pip install x"}


def _fake(lane_id: str, status: str, *, severity: str = "blocker") -> lane.Lane:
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
                    fix="do the right thing",
                    verify="python -m pytest -q tests/test_app.py",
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
                setup_command="pip install the-tool",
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
