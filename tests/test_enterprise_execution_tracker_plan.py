from __future__ import annotations

import json
from pathlib import Path

TRACKER = (
    Path(__file__).resolve().parent
    / "fixtures"
    / "plans"
    / "enterprise-reliability-execution-tracker.json"
)


def test_enterprise_execution_tracker_has_required_shape():
    payload = json.loads(TRACKER.read_text(encoding="utf-8"))

    assert payload["schema_version"] == "sdetkit.enterprise.execution-tracker.v1"
    assert isinstance(payload.get("phases"), list)
    assert payload["phases"]

    valid_status = {"pending", "in_progress", "completed"}
    for phase in payload["phases"]:
        assert phase["status"] in valid_status
        tasks = phase.get("tasks", [])
        assert isinstance(tasks, list) and tasks
        for task in tasks:
            assert task["status"] in valid_status
            assert task.get("owner")
            assert task.get("deliverable")
