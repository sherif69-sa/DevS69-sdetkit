from __future__ import annotations

import importlib.util
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
TOOLS_FILE = ROOT / "tools" / "enforce_branch_protection.py"
ENFORCE_WORKFLOW = ROOT / ".github" / "workflows" / "enforce-branch-protection.yml"
LEGACY_BRIDGE_WORKFLOW = ROOT / ".github" / "workflows" / "legacy-required-status-bridge.yml"
AUTOPILOT_WORKFLOW = ROOT / ".github" / "workflows" / "maintenance-autopilot.yml"

_SPEC = importlib.util.spec_from_file_location("enforce_branch_protection", TOOLS_FILE)
assert _SPEC and _SPEC.loader
_MOD = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(_MOD)


def test_default_required_checks_match_workflow_contracts() -> None:
    bridge_text = LEGACY_BRIDGE_WORKFLOW.read_text(encoding="utf-8")
    assert "context: 'ci'" in bridge_text
    # Every required context must be produced by real work, never a bridge.
    assert "context: 'maintenance-autopilot'" not in bridge_text
    autopilot = yaml.safe_load(AUTOPILOT_WORKFLOW.read_text(encoding="utf-8"))
    assert autopilot["jobs"]["autopilot"]["name"] == "maintenance-autopilot"

    assert tuple(_MOD.DEFAULT_REQUIRED_CHECKS) == (
        "ci",
        "maintenance-autopilot",
    )


def test_enforcement_workflow_uses_default_required_checks() -> None:
    text = ENFORCE_WORKFLOW.read_text(encoding="utf-8")
    workflow = yaml.safe_load(text)
    events = workflow.get("on", workflow.get(True))
    # The job holds an admin token, so it must never run pull-request code.
    assert set(events) == {"push", "schedule", "workflow_dispatch"}
    assert events["push"] == {"branches": ["main"]}
    assert "pull_request_target:" not in text
    assert "--enforce-admins" in text
    assert "--disable-pr-reviews" in text
    for context in _MOD.DEFAULT_REQUIRED_CHECKS:
        assert f'--required-check "{context}"' in text


def _required_contexts() -> list[str]:
    import json

    contract = ROOT / "docs" / "contracts" / "required-checks.v1.json"
    return list(json.loads(contract.read_text(encoding="utf-8"))["contexts"])


def test_the_contract_and_the_enforcement_workflow_list_the_same_checks() -> None:
    import re

    text = ENFORCE_WORKFLOW.read_text(encoding="utf-8")
    enforced = re.findall(r'--required-check "([^"]+)"', text)
    assert sorted(enforced) == sorted(_required_contexts())


def test_every_required_job_runs_on_every_pull_request() -> None:
    # A required check whose job is renamed, or skipped by a path filter, blocks every merge.
    produced: dict[str, dict[str, object]] = {}
    for path in sorted((ROOT / ".github" / "workflows").glob("*.yml")):
        workflow = yaml.safe_load(path.read_text(encoding="utf-8"))
        events = workflow.get("on", workflow.get(True)) or {}
        for job in (workflow.get("jobs") or {}).values():
            if isinstance(job, dict) and isinstance(job.get("name"), str):
                produced.setdefault(job["name"], events if isinstance(events, dict) else {})
    # `ci` is published as a status by the legacy bridge, not by a job of that name.
    for context in [c for c in _required_contexts() if c != "ci"]:
        assert context in produced, f"no job is named {context!r}"
        events = produced[context]
        assert "pull_request" in events, context
        trigger = events["pull_request"] or {}
        assert not {"paths", "paths-ignore", "branches", "branches-ignore"} & set(trigger), context
    assert "sdetkit attack" in _required_contexts()
