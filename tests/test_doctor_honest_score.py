"""A doctor check that did not run is reported as not run, never as a pass.

The score and the confidence come only from the checks that ran.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from sdetkit import doctor, doctor_diagnosis, mcp_server
from sdetkit.doctor_policy import _calculate_score

NOT_REQUESTED = [
    "ascii",
    "ci_workflows",
    "clean_tree",
    "deps",
    "pre_commit",
    "release_meta",
    "repo_readiness",
    "security_files",
    "upgrade_audit",
]


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "repo"
    (root / "src" / "pkg").mkdir(parents=True)
    (root / "src" / "pkg" / "__init__.py").write_text("", encoding="utf-8")
    monkeypatch.chdir(root)
    return root


def _json(args: list[str], capsys: pytest.CaptureFixture[str]) -> tuple[int, dict[str, Any]]:
    rc = doctor.main([*args, "--format", "json", "--no-workspace"])
    return rc, json.loads(capsys.readouterr().out)


def test_checks_that_did_not_run_read_not_run(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    rc, data = _json([], capsys)

    assert rc == 0
    for check_id in NOT_REQUESTED:
        check = data["checks"][check_id]
        assert check["ok"] is None, check_id
        assert check["status"] == "not_run", check_id
    shadowing = data["checks"]["stdlib_shadowing"]
    assert shadowing["ok"] is True
    assert shadowing["status"] == "pass"
    assert set(NOT_REQUESTED) <= set(data["quality"]["not_run_check_ids"])
    assert data["quality"]["passed_checks"] == 1
    assert data["quality"]["failed_checks"] == 0


def test_the_score_counts_only_checks_that_ran(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(doctor, "_run", lambda cmd, cwd=None: (0, " M README.md\n", ""))

    _rc, data = _json(["--clean-tree"], capsys)

    # stdlib_shadowing passed and clean_tree failed; the eight others did not run.
    assert data["score"] == 50
    assert data["quality"]["pass_rate"] == 50


def test_when_no_check_ran_nothing_is_measured(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _rc, data = _json(["--skip", "stdlib_shadowing"], capsys)

    assert data["score"] is None
    assert data["quality"]["pass_rate"] is None
    assert data["judgment"]["confidence"]["score"] == 0.0

    doctor.main(["--skip", "stdlib_shadowing", "--no-workspace"])
    assert capsys.readouterr().out.startswith("doctor score: not measured (0 of ")


def test_confidence_follows_how_many_checks_ran(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _rc, data = _json([], capsys)

    quality = data["quality"]
    ran = quality["passed_checks"] + quality["failed_checks"]
    expected = round(ran / quality["selected_checks"], 2)
    assert f"completeness={expected}" in data["judgment"]["confidence"]["drivers"]
    assert expected < 0.5


def test_a_check_that_did_not_run_cannot_fail_the_gate(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    rc, data = _json(["--fail-on", "low"], capsys)

    assert rc == 0
    assert data["ok"] is True


def test_the_text_report_says_what_ran(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    doctor.main(["--no-workspace"])
    out = capsys.readouterr().out

    first = out.splitlines()[0]
    assert first.startswith("doctor score: 100% (1 of ")
    assert first.endswith(" checks ran)")
    assert "[NOT RUN] ascii: ASCII scan not requested" in out
    assert "[OK] stdlib_shadowing:" in out
    assert "[OK] ascii" not in out


def test_the_markdown_report_lists_not_run_checks_apart(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    doctor.main(["--format", "md", "--no-workspace"])
    out = capsys.readouterr().out

    assert "| `ascii` | medium | NOT RUN | ASCII scan not requested |" in out
    assert "| `stdlib_shadowing` | high | PASS |" in out
    assert "- not run: `clean_tree`" in out
    # How to turn a check on is not an action item: the check did not fail.
    action_items = out.split("#### Action items", 1)[1].split("####", 1)[0]
    assert "Run doctor with --ascii" not in action_items


def test_not_run_checks_are_never_diagnoses(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _rc, data = _json([], capsys)

    payload = doctor_diagnosis.build_diagnosis_payload(data)

    assert payload["diagnosis_count"] == 0
    assert payload["confidence"] == data["judgment"]["confidence"]["score"]


def test_diagnosis_confidence_is_not_made_up() -> None:
    source = {
        "schema_version": "sdetkit.doctor.v2",
        "ok": False,
        "score": 50,
        "checks": {
            "deps": {"ok": False, "severity": "high", "summary": "pip check failed"},
        },
        "adaptive_failure_bundle": {
            "enabled": True,
            "status": "needs_fix",
            "primary_diagnosis_code": "dep",
            "diagnosis_count": 1,
            "review_first": True,
        },
    }

    payload = doctor_diagnosis.build_diagnosis_payload(source)

    # No judgment in the source: the confidence is unknown, not 0.75 or 0.93.
    assert payload["confidence"] is None
    assert payload["diagnoses"]
    assert all(item["confidence"] is None for item in payload["diagnoses"])


def test_calculate_score_of_nothing_is_none() -> None:
    assert _calculate_score([]) is None
    assert _calculate_score([True, False]) == 50


@pytest.mark.parametrize(
    ("score", "quality", "expected"),
    [
        (
            100,
            {"selected_checks": 13, "passed_checks": 1, "failed_checks": 0},
            "(score: 100%, 1 of 13 checks ran)",
        ),
        (
            None,
            {"selected_checks": 12, "passed_checks": 0, "failed_checks": 0},
            "(score: not measured, 0 of 12 checks ran)",
        ),
    ],
)
def test_the_mcp_doctor_tool_says_what_ran(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    score: int | None,
    quality: dict[str, int],
    expected: str,
) -> None:
    payload = json.dumps({"ok": True, "score": score, "checks": {}, "quality": quality})

    def sdetkit(args: list[str], *, cwd: Path, timeout: int) -> Any:
        return subprocess.CompletedProcess(args, 0, stdout=payload, stderr="")

    monkeypatch.setattr(mcp_server, "_sdetkit", sdetkit)

    result = mcp_server.doctor_tool({}, cwd=tmp_path, timeout=60)

    assert expected in result["text"]
