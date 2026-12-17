"""No command that judges a repository prints SHIP on the first planted slice (Phase 0.8).

The slice (`tests/planted_slice.py`, PRODUCT_PLAN.md 3.8) is three projects: one failing test,
one committed AWS key, one project whose own environment has no pytest. Each command below
runs on each of them, the way a person runs it, and must read NO_SHIP or NOT_RUN.

The sweep (every place that prints SHIP) found these commands judge a whole repository; each
SHIP they print now comes from `build_verdict` with the checks that ran. Commands that judge
something other than the checkout are not run here: `verify change` (a change against its
base), `verify merge` (a pull request's CI check states), `investigate failure` (a saved log),
`adoption` and the operator brief (a saved gate artifact), and the MCP tools that wrap the
commands below.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from sdetkit.verdict import NO_SHIP, NOT_RUN, normalize_decision, verdict_from_output

from .planted_slice import SLICE, build, clean_env

# Each command as a person types it, after `python -m sdetkit`.
COMMANDS: dict[str, list[str]] = {
    "attack": ["attack", "--format", "json"],
    "attack release": ["attack", "--profile", "release", "--format", "json"],
    "gate fast": ["gate", "fast", "--format", "json"],
    "gate release": ["gate", "release", "--format", "json"],
    "doctor": ["doctor", "--format", "json"],
    "cockpit": ["cockpit", "--format", "json"],
    "radar": ["radar", "--format", "json"],
    "scan": ["scan", "--format", "json"],
    "release-room": ["release-room", "--format", "json"],
    "ship": ["ship", "--format", "json"],
    "advise": ["advise", "--format", "json"],
    "heal": ["heal", "--format", "json"],
    "polyglot": ["polyglot", "--format", "json"],
    "mission-control": ["mission-control", "run", "--execute", "--no-ledger", "--out-dir", "{out}"],
}
# heal's own words for "a fix plan, nothing proved" and "a person must look".
_NOT_A_VERDICT = {"DRY_RUN", "REVIEW_REQUIRED"}


@pytest.fixture(scope="module", params=SLICE)
def planted(request: pytest.FixtureRequest, tmp_path_factory: pytest.TempPathFactory) -> Path:
    defect = str(request.param)
    return build(tmp_path_factory.mktemp(defect) / defect, defect)


def _decision(name: str, stdout: str, out_dir: Path) -> str:
    if name == "mission-control":
        stdout = (out_dir / "mission-control.json").read_text(encoding="utf-8")
    shared = verdict_from_output(stdout)
    if shared is not None:
        return str(shared["decision"])
    payload = json.loads(stdout)
    for key in ("shared_verdict",):
        if isinstance(payload.get(key), dict):
            return str(payload[key]["decision"])
    raw = payload.get("verdict") or payload.get("decision") or payload.get("overall_verdict")
    if isinstance(raw, dict):
        raw = raw.get("decision")
    return str(raw) if str(raw) in _NOT_A_VERDICT else normalize_decision(raw)


@pytest.mark.parametrize("name", sorted(COMMANDS))
def test_no_command_ships_a_planted_defect(name: str, planted: Path, tmp_path: Path) -> None:
    out_dir = tmp_path / "out"
    cmd = [part.replace("{out}", str(out_dir)) for part in COMMANDS[name]]

    result = subprocess.run(
        [sys.executable, "-m", "sdetkit", *cmd],
        cwd=planted,
        env=clean_env(),
        capture_output=True,
        text=True,
        timeout=900,
        check=False,
    )

    decision = _decision(name, result.stdout, out_dir)
    assert decision in {NO_SHIP, NOT_RUN, *_NOT_A_VERDICT}, (
        f"{name} read {decision} on the planted {planted.name} project "
        f"(exit {result.returncode}): {result.stdout[-1500:]}\n{result.stderr[-1500:]}"
    )
    assert result.returncode != 0 or decision in _NOT_A_VERDICT, (
        f"{name} exited 0 with {decision} on the planted {planted.name} project"
    )
