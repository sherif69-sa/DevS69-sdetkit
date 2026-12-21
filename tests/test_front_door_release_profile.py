"""`sdetkit attack --profile release` (PRODUCT_PLAN.md 3.9, rule 2): no SHIP unless every lane a
release needs ran.

The release profile needs every repository-level lane: project checks, test strength, test
integrity, flakiness, code security, dependencies, install and repository health. A lane that is
not built yet is "not tested" with its reason, so the verdict reads NOT_RUN, never SHIP. A lane
that is built but does not apply here (test integrity on a clean tree) is not missing. The
default profile is unchanged: it reads what the built lanes found.

Each lane is told the profile: code security on a shallow clone scans the files but cannot read
the git history, so the release profile reads it as not tested, and the default profile passes
with the unread history listed.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from sdetkit import lanes as lane
from sdetkit.front_door import attack, code_security

ENGINE = {"name": "fake", "version": "1", "installed": True, "install_command": "pip install x"}


def _passing(lane_id: str, *, applies: bool = True) -> lane.Lane:
    def run(_model: Any, ctx: lane.LaneContext) -> dict[str, Any]:
        tool = lane.run_tool(
            ["git", "--version"], cwd=ctx.root, evidence_dir=ctx.evidence_dir, name="git"
        )
        return lane.build_lane(
            lane=lane_id,
            status=lane.PASSED,
            engine=ENGINE,
            evidence_dir=ctx.evidence_dir,
            tool_runs=[tool],
        )

    return lane.Lane(id=lane_id, applies=lambda _m: applies, run=run)


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("SDETKIT_CACHE_DIR", str(tmp_path / "cache"))
    root = tmp_path / "project"
    (root / "src").mkdir(parents=True)
    (root / "src" / "app.py").write_text("x = 1\n", encoding="utf-8")
    return root


def _registry(monkeypatch: pytest.MonkeyPatch, *items: lane.Lane) -> None:
    monkeypatch.setattr(lane, "LANES", {item.id: item for item in items})
    # Keep importing the package from registering the real lanes over the fakes.
    monkeypatch.setattr(attack, "_register_builtin_lanes", lambda: None)


def _attack(project: Path, *args: str) -> tuple[int, dict[str, Any]]:
    out = project.parent / "out.json"
    rc = attack.main(["--root", str(project), "--format", "json", "--out", str(out), *args])
    return rc, json.loads(out.read_text(encoding="utf-8"))


def test_release_reads_not_run_while_a_needed_lane_is_not_built(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _registry(monkeypatch, _passing("project_checks"), _passing("code_security"))

    rc, verdict = _attack(project, "--profile", "release")

    assert rc == 2
    assert verdict["decision"] == "NOT_RUN"
    assert verdict["profile"] == "release"
    missing = {item["lane"] for item in verdict["not_tested"]}
    assert missing == set(attack.RELEASE_LANES) - {"project_checks", "code_security"}
    for item in verdict["not_tested"]:
        assert "not built yet" in item["reason"]
        assert item["setup_command"]


def test_release_reads_ship_when_every_needed_lane_ran(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _registry(monkeypatch, *(_passing(lane_id) for lane_id in attack.RELEASE_LANES))

    rc, verdict = _attack(project, "--profile", "release")

    assert (rc, verdict["decision"]) == (0, "SHIP")
    assert verdict["not_tested"] == []


def test_a_built_lane_that_does_not_apply_is_not_missing(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    others = [_passing(lane_id) for lane_id in attack.RELEASE_LANES if lane_id != "test_integrity"]
    _registry(monkeypatch, *others, _passing("test_integrity", applies=False))

    rc, verdict = _attack(project, "--profile", "release")

    assert (rc, verdict["decision"]) == (0, "SHIP")
    assert "test_integrity" in verdict["not_applicable"]


def test_the_default_profile_reads_what_the_built_lanes_found(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _registry(monkeypatch, _passing("project_checks"))

    rc, verdict = _attack(project)

    assert (rc, verdict["decision"]) == (0, "SHIP")
    assert verdict["profile"] == "default"
    assert verdict["not_tested"] == []


def test_the_markdown_says_the_lane_is_not_built_yet(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _registry(monkeypatch, _passing("project_checks"))
    out = project.parent / "out.md"

    attack.main(
        ["--root", str(project), "--profile", "release", "--format", "md", "--out", str(out)]
    )

    text = out.read_text(encoding="utf-8")
    assert "# SDETKit attack: NOT_RUN" in text
    assert "**flakiness**" in text and "not built yet" in text


def test_a_skipped_lane_is_listed_and_the_default_verdict_stands(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _registry(monkeypatch, _passing("project_checks"), _passing("test_strength"))

    rc, verdict = _attack(project, "--skip-lane", "test_strength")

    assert (rc, verdict["decision"]) == (0, "SHIP")
    assert verdict["skipped"] == ["test_strength"]
    assert [record["lane"] for record in verdict["lanes"]] == ["project_checks"]


def test_release_reads_a_skipped_lane_it_needs_as_not_tested(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _registry(monkeypatch, *(_passing(lane_id) for lane_id in attack.RELEASE_LANES))

    rc, verdict = _attack(project, "--profile", "release", "--skip-lane", "test_strength")

    assert (rc, verdict["decision"]) == (2, "NOT_RUN")
    assert [(item["lane"], item["setup_command"]) for item in verdict["not_tested"]] == [
        ("test_strength", "sdetkit attack --lane test_strength")
    ]
    assert "--skip-lane left it out" in verdict["not_tested"][0]["reason"]


def test_an_unknown_skipped_lane_is_refused(
    project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _registry(monkeypatch, _passing("project_checks"))

    assert attack.main(["--root", str(project), "--skip-lane", "speed"]) == 2
    assert "unknown lane(s) speed" in capsys.readouterr().err


def test_each_lane_is_told_the_profile(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str] = []
    passing = _passing("project_checks")

    def run(model: Any, ctx: lane.LaneContext) -> Any:
        seen.append(ctx.profile)
        return passing.run(model, ctx)

    _registry(monkeypatch, lane.Lane(id="project_checks", applies=lambda _m: True, run=run))

    _attack(project, "--lane", "project_checks")
    _attack(project, "--lane", "project_checks", "--profile", "release")

    assert seen == ["default", "release"]


_GIT = ["git", "-c", "user.email=t@example.com", "-c", "user.name=t", "-c", "commit.gpgsign=false"]


def _shallow_clone(project: Path) -> Path:
    """The project committed twice, then cloned the way actions/checkout does by default."""

    subprocess.run([*_GIT, "init", "-q", "-b", "main"], cwd=project, check=True)
    for message in ("start", "more"):
        (project / "src" / "app.py").write_text(f"x = {message!r}\n", encoding="utf-8")
        subprocess.run([*_GIT, "add", "-A"], cwd=project, check=True)
        subprocess.run([*_GIT, "commit", "-qm", message], cwd=project, check=True)
    shallow = project.parent / "shallow"
    subprocess.run(["git", "clone", "-q", "--depth", "1", project.as_uri(), str(shallow)],
                   check=True, capture_output=True)  # fmt: skip
    return shallow.resolve()


def test_release_reads_not_run_on_a_shallow_clone(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _registry(monkeypatch, code_security.LANE)
    shallow = _shallow_clone(project)

    rc, verdict = _attack(shallow, "--lane", "code_security", "--profile", "release")

    assert (rc, verdict["decision"]) == (2, "NOT_RUN")
    [item] = verdict["not_tested"]
    assert item["lane"] == "code_security"
    assert item["reason"].startswith("history not read: shallow clone")
    assert item["setup_command"] == "git fetch --unshallow"


def test_the_default_profile_passes_a_shallow_clone_with_the_note(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _registry(monkeypatch, code_security.LANE)
    shallow = _shallow_clone(project)
    out = project.parent / "out.md"

    rc, verdict = _attack(shallow, "--lane", "code_security")
    attack.main(["--root", str(shallow), "--lane", "code_security", "--format", "md",
                 "--out", str(out)])  # fmt: skip

    assert (rc, verdict["decision"]) == (0, "SHIP")
    assert verdict["not_tested"] == []
    [record] = verdict["lanes"]
    assert [(f["rule_id"], f["severity"]) for f in record["findings"]] == [
        ("security.history_not_read", "minor")
    ]
    text = out.read_text(encoding="utf-8")
    assert "**code_security**: history not read: shallow clone" in text
    assert "fix: git fetch --unshallow" in text
