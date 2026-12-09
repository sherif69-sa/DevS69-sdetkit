"""cockpit, radar, scan and release-room never print SHIP when the project's own checks fail.

Phase 0.1 (cockpit, radar, scan) and 0.2 (release-room).

They run the real `gate fast` on a planted project with one failing test, so the verdict
they print is the verdict of checks that ran, not of an environment checkup alone.
"""

import json
import subprocess
import sys
from pathlib import Path

import pytest

# No [project] table: the planted project needs no install, so gate fast can run its tests.
PYPROJECT = '[tool.pytest.ini_options]\ntestpaths = ["tests"]\n'
FAILING_TEST = "def test_planted_failure():\n    assert 2 + 2 == 5\n"


def _sdetkit(args: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "sdetkit", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        timeout=600,
    )


def _decision(stdout: str) -> str:
    # gate fast prints the shared verdict object; cockpit prints a plain string.
    verdict = json.loads(stdout)["verdict"]
    return verdict["decision"] if isinstance(verdict, dict) else verdict


@pytest.fixture
def planted_repo(tmp_path: Path) -> Path:
    (tmp_path / "pyproject.toml").write_text(PYPROJECT)
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_planted.py").write_text(FAILING_TEST)
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run(["git", "add", "."], cwd=tmp_path, check=True)
    subprocess.run(
        ["git", "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "init"],
        cwd=tmp_path,
        check=True,
    )
    return tmp_path


@pytest.mark.parametrize("command", [["cockpit"], ["radar"], ["scan"], ["release-room"]])
def test_no_ship_when_gate_fast_fails(planted_repo: Path, command: list[str]) -> None:
    gate_verdict = _decision(_sdetkit(["gate", "fast", "--format", "json"], planted_repo).stdout)
    assert gate_verdict == "NO_SHIP"

    result = _sdetkit([*command, "--format", "json"], planted_repo)
    payload = json.loads(result.stdout)
    verdict = _decision(result.stdout)
    assert verdict != "SHIP", f"{command[0]} printed SHIP while gate fast read {gate_verdict}"
    assert verdict == gate_verdict
    assert result.returncode != 0
    # No score above the verdict: a failing project never reads 100/100.
    assert payload["score_value"] < 100


def test_cockpit_mutation_panel_is_not_fixed(planted_repo: Path) -> None:
    payload = json.loads(_sdetkit(["cockpit", "--format", "json"], planted_repo).stdout)
    mutation = payload.get("mutation", {})
    assert mutation.get("status") in {"not_run", "passed", "failed", "review"}
    if mutation.get("status") == "not_run":
        assert mutation.get("not_run_reason")
