import json
from pathlib import Path

import pytest

from sdetkit import cli, mission_control
from sdetkit.state_dir import project_state_dir
from sdetkit.verdict import build_verdict


def _gate_stdout(decision: str = "SHIP") -> str:
    """What `gate fast --format json` and `gate release --format json` print."""
    verdict = build_verdict(source="gate fast", decision=decision, reasons=[f"gate {decision}"])
    return json.dumps({"ok": decision != "NO_SHIP", "verdict": verdict}, sort_keys=True) + "\n"


def _jsonl_records(path: Path):
    return [
        json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()
    ]


def test_mission_control_run_writes_json_markdown_and_ledger(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    out_dir = tmp_path / "out"

    rc = mission_control.main(["run", "--repo", str(repo), "--out-dir", str(out_dir)])

    assert rc == 0

    bundle_path = out_dir / "mission-control.json"
    brief_path = out_dir / "mission-control.md"
    ledger_path = project_state_dir(repo) / "runs" / "mission-control-runs.jsonl"

    assert bundle_path.exists()
    assert brief_path.exists()
    assert ledger_path.exists()
    assert not (repo / ".sdetkit").exists()

    bundle = json.loads(bundle_path.read_text(encoding="utf-8"))
    records = _jsonl_records(ledger_path)

    assert bundle["schema_version"] == "1"
    assert bundle["run_id"].startswith("mc-")
    assert bundle["ok"] is True
    assert bundle["mode"] == "plan"
    assert bundle["decision"] == "NOT_RUN"
    assert bundle["risk_band"] == "unknown"
    assert bundle["next_actions"][0]["id"] == "execute_plan"
    assert bundle["repo"]["path"] == repo.resolve().as_posix()
    assert bundle["repo"]["branch"] == "unknown"
    assert bundle["repo"]["commit"] == "unknown"
    assert bundle["repo"]["dirty"] is False
    assert bundle["executed_step_count"] == 0
    assert [step["id"] for step in bundle["steps"]] == [
        "gate_fast",
        "gate_release",
        "doctor",
        "review",
        "readiness",
        "release_room",
    ]
    assert bundle["steps"][-1]["status"] == "planned"
    assert bundle["findings"] == []
    assert [artifact["kind"] for artifact in bundle["artifacts"]] == ["json", "markdown", "jsonl"]

    assert len(records) == 1
    assert records[0]["run_id"] == bundle["run_id"]
    assert records[0]["mode"] == "plan"
    assert records[0]["decision"] == "NOT_RUN"
    assert records[0]["artifact_dir"] == out_dir.resolve().as_posix()

    brief = brief_path.read_text(encoding="utf-8")
    assert "# Mission Control" in brief
    assert f"Run ID: {bundle['run_id']}" in brief
    assert "Mode: plan" in brief
    assert "Decision: NOT_RUN" in brief
    assert "gate_fast" in brief
    assert "release_room" in brief


def test_mission_control_no_ledger_suppresses_ledger_artifact(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    out_dir = tmp_path / "out"

    rc = mission_control.main(
        ["run", "--repo", str(repo), "--out-dir", str(out_dir), "--no-ledger"]
    )

    assert rc == 0

    bundle = json.loads((out_dir / "mission-control.json").read_text(encoding="utf-8"))

    assert not (repo / ".sdetkit").exists()
    assert [artifact["kind"] for artifact in bundle["artifacts"]] == ["json", "markdown"]


def test_mission_control_custom_ledger_path_appends_runs(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    out_dir_1 = tmp_path / "out1"
    out_dir_2 = tmp_path / "out2"
    ledger_path = tmp_path / "runs" / "mission-control.jsonl"

    assert (
        mission_control.main(
            [
                "run",
                "--repo",
                str(repo),
                "--out-dir",
                str(out_dir_1),
                "--ledger-path",
                str(ledger_path),
            ]
        )
        == 0
    )
    assert (
        mission_control.main(
            [
                "run",
                "--repo",
                str(repo),
                "--out-dir",
                str(out_dir_2),
                "--ledger-path",
                str(ledger_path),
            ]
        )
        == 0
    )

    records = _jsonl_records(ledger_path)

    assert len(records) == 2
    assert records[0]["run_id"] != records[1]["run_id"]
    assert records[0]["artifact_dir"] == out_dir_1.resolve().as_posix()
    assert records[1]["artifact_dir"] == out_dir_2.resolve().as_posix()


def test_mission_control_execute_writes_step_outputs(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    repo.mkdir()
    out_dir = tmp_path / "out"
    calls = []

    outputs = {}

    def fake_run_step_process(args, *, cwd, timeout_seconds):
        calls.append((list(args), cwd, timeout_seconds))
        stdout = _gate_stdout() if "gate" in args else "step stdout\n"
        outputs[args[3]] = stdout
        return 0, stdout, "", 17

    monkeypatch.setattr(mission_control, "_run_step_process", fake_run_step_process)

    rc = mission_control.main(
        [
            "run",
            "--repo",
            str(repo),
            "--out-dir",
            str(out_dir),
            "--execute",
            "--no-ledger",
        ]
    )

    assert rc == 0

    bundle = json.loads((out_dir / "mission-control.json").read_text(encoding="utf-8"))
    executed = [step for step in bundle["steps"] if step["executed"] is True]

    assert bundle["mode"] == "execute"
    assert bundle["ok"] is True
    assert bundle["decision"] == "SHIP"
    assert bundle["executed_step_count"] == 3
    assert bundle["passed_step_count"] == 3
    assert bundle["failed_step_count"] == 0
    assert [step["id"] for step in executed] == ["gate_fast", "doctor", "readiness"]
    assert all(step["status"] == "passed" for step in executed)
    assert all(step["rc"] == 0 for step in executed)
    assert len(calls) == 3
    assert calls[0][0][3:] == ["gate", "fast", "--format", "json"]
    assert executed[0]["decision"] == "SHIP"

    for step in executed:
        stdout_path = Path(step["stdout_path"])
        stderr_path = Path(step["stderr_path"])
        assert stdout_path.read_text(encoding="utf-8") == outputs[step["id"].split("_")[0]]
        assert stderr_path.read_text(encoding="utf-8") == ""


def test_mission_control_execute_include_release_adds_release_gate(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    repo.mkdir()
    out_dir = tmp_path / "out"

    def fake_run_step_process(args, *, cwd, timeout_seconds):
        return 0, _gate_stdout() if "gate" in args else "ok\n", "", 5

    monkeypatch.setattr(mission_control, "_run_step_process", fake_run_step_process)

    rc = mission_control.main(
        [
            "run",
            "--repo",
            str(repo),
            "--out-dir",
            str(out_dir),
            "--execute",
            "--include-release",
            "--no-ledger",
        ]
    )

    assert rc == 0

    bundle = json.loads((out_dir / "mission-control.json").read_text(encoding="utf-8"))
    executed_ids = [step["id"] for step in bundle["steps"] if step["executed"] is True]

    assert executed_ids == ["gate_fast", "gate_release", "doctor", "readiness"]
    assert bundle["executed_step_count"] == 4


def test_mission_control_execute_failed_step_sets_no_ship(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    repo.mkdir()
    out_dir = tmp_path / "out"

    def fake_run_step_process(args, *, cwd, timeout_seconds):
        if "doctor" in args:
            return 1, "", "doctor failed\n", 9
        return 0, _gate_stdout() if "gate" in args else "ok\n", "", 5

    monkeypatch.setattr(mission_control, "_run_step_process", fake_run_step_process)

    rc = mission_control.main(
        [
            "run",
            "--repo",
            str(repo),
            "--out-dir",
            str(out_dir),
            "--execute",
            "--no-ledger",
        ]
    )

    assert rc == 2

    bundle = json.loads((out_dir / "mission-control.json").read_text(encoding="utf-8"))

    assert bundle["ok"] is False
    assert bundle["decision"] == "NO_SHIP"
    assert bundle["risk_band"] == "high"
    assert bundle["failed_step_count"] == 1
    assert bundle["findings"][0]["code"] == "STEP_FAILED"


def _run_execute(tmp_path, monkeypatch, fake):
    repo = tmp_path / "repo"
    repo.mkdir()
    out_dir = tmp_path / "out"
    monkeypatch.setattr(mission_control, "_run_step_process", fake)
    rc = mission_control.main(
        ["run", "--repo", str(repo), "--out-dir", str(out_dir), "--execute", "--no-ledger"]
    )
    bundle = json.loads((out_dir / "mission-control.json").read_text(encoding="utf-8"))
    return rc, bundle


def test_gate_not_run_with_exit_zero_is_not_a_pass(tmp_path, monkeypatch):
    # gate fast exits 0 with NOT_RUN when there is nothing to check; that proves nothing.
    def fake(args, *, cwd, timeout_seconds):
        return 0, _gate_stdout("NOT_RUN") if "gate" in args else "ok\n", "", 5

    rc, bundle = _run_execute(tmp_path, monkeypatch, fake)

    gate = bundle["steps"][0]
    assert gate["id"] == "gate_fast"
    assert gate["rc"] == 0
    assert gate["status"] == "not_run"
    assert gate["decision"] == "NOT_RUN"
    assert rc == 2
    assert bundle["ok"] is False
    assert bundle["decision"] == "NOT_RUN"
    assert bundle["verdict"]["decision"] == "NOT_RUN"
    assert bundle["not_run_step_count"] == 1
    assert bundle["passed_step_count"] == 2
    assert bundle["findings"][0]["code"] == "STEP_NOT_RUN"
    assert bundle["next_actions"][0]["id"] == "rerun_not_run_step"
    assert bundle["next_actions"][0]["command"] == "python -m sdetkit gate fast --format json"


def test_gate_without_a_verdict_is_not_run(tmp_path, monkeypatch):
    def fake(args, *, cwd, timeout_seconds):
        return 0, "Traceback (most recent call last):\n" if "gate" in args else "ok\n", "", 5

    rc, bundle = _run_execute(tmp_path, monkeypatch, fake)

    assert bundle["steps"][0]["status"] == "not_run"
    assert "decision" not in bundle["steps"][0]
    assert bundle["decision"] == "NOT_RUN"
    assert rc == 2


def test_timed_out_step_is_not_run_not_no_ship(tmp_path, monkeypatch):
    def fake(args, *, cwd, timeout_seconds):
        if "doctor" in args:
            return 124, "", "timed out after 60s", 60000
        return 0, _gate_stdout() if "gate" in args else "ok\n", "", 5

    rc, bundle = _run_execute(tmp_path, monkeypatch, fake)

    doctor = next(step for step in bundle["steps"] if step["id"] == "doctor")
    assert doctor["status"] == "not_run"
    assert bundle["failed_step_count"] == 0
    assert bundle["decision"] == "NOT_RUN"
    assert rc == 2


def test_gate_review_reads_as_ship_with_findings(tmp_path, monkeypatch):
    def fake(args, *, cwd, timeout_seconds):
        return 0, _gate_stdout("REVIEW") if "gate" in args else "ok\n", "", 5

    rc, bundle = _run_execute(tmp_path, monkeypatch, fake)

    assert bundle["steps"][0]["status"] == "review"
    assert bundle["review_step_count"] == 1
    assert bundle["decision"] == "SHIP_WITH_FINDINGS"
    assert bundle["verdict"]["decision"] == "REVIEW"
    assert bundle["findings"][0]["code"] == "STEP_REVIEW"
    assert rc == 0


def test_gate_no_ship_verdict_fails_the_step(tmp_path, monkeypatch):
    def fake(args, *, cwd, timeout_seconds):
        return (
            (2, _gate_stdout("NO_SHIP"), "gate: problems found\n", 5)
            if "gate" in args
            else (
                0,
                "ok\n",
                "",
                5,
            )
        )

    rc, bundle = _run_execute(tmp_path, monkeypatch, fake)

    assert bundle["steps"][0]["status"] == "failed"
    assert bundle["decision"] == "NO_SHIP"
    assert rc == 2


def test_a_failure_outranks_a_step_that_did_not_run(tmp_path, monkeypatch):
    def fake(args, *, cwd, timeout_seconds):
        if "doctor" in args:
            return 1, "", "doctor failed\n", 9
        return 0, _gate_stdout("NOT_RUN") if "gate" in args else "ok\n", "", 5

    rc, bundle = _run_execute(tmp_path, monkeypatch, fake)

    assert bundle["decision"] == "NO_SHIP"
    assert bundle["failed_step_count"] == 1
    assert bundle["not_run_step_count"] == 1
    assert rc == 2


def test_mission_control_summarize_prints_stable_counts(tmp_path, capsys):
    repo = tmp_path / "repo"
    repo.mkdir()
    out_dir = tmp_path / "out"

    assert (
        mission_control.main(["run", "--repo", str(repo), "--out-dir", str(out_dir), "--no-ledger"])
        == 0
    )

    capsys.readouterr()

    rc = mission_control.main(["summarize", "--bundle", str(out_dir / "mission-control.json")])

    assert rc == 0

    output = capsys.readouterr().out
    assert "run_id=mc-" in output
    assert "decision=NOT_RUN" in output
    assert "risk_band=unknown" in output
    assert "mode=plan" in output
    assert "steps=6" in output
    assert "executed_steps=0" in output
    assert "failed_steps=0" in output
    assert "findings=0" in output


def test_mission_control_schema_lists_required_top_level_and_ledger_keys(capsys):
    rc = mission_control.main(["schema"])

    assert rc == 0

    payload = json.loads(capsys.readouterr().out)
    assert payload["schema_version"] == "1"
    assert "run_id" in payload["required_top_level_keys"]
    assert "decision" in payload["required_top_level_keys"]
    assert "mode" in payload["required_top_level_keys"]
    assert "executed_step_count" in payload["required_top_level_keys"]
    assert "next_actions" in payload["required_top_level_keys"]
    assert "artifact_dir" in payload["ledger_record_keys"]
    assert "failure_rate" in payload["history_summary_keys"]
    assert "Executive summary" in payload["report_sections"]


def test_root_cli_dispatches_mission_control(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    out_dir = tmp_path / "out"

    rc = cli.main(
        [
            "mission-control",
            "run",
            "--repo",
            str(repo),
            "--out-dir",
            str(out_dir),
            "--no-ledger",
        ]
    )

    assert rc == 0
    assert (out_dir / "mission-control.json").exists()
    assert (out_dir / "mission-control.md").exists()


def test_root_cli_forwards_mission_control_help(capsys):
    with pytest.raises(SystemExit) as exc:
        cli.main(["mission-control", "--help"])

    assert exc.value.code == 0

    output = capsys.readouterr().out
    assert "sdetkit mission-control" in output
    assert "run" in output
    assert "summarize" in output
    assert "schema" in output
    assert "history" in output
    assert "report" in output


def test_mission_control_history_summarizes_text_ledger(tmp_path, capsys):
    repo = tmp_path / "repo"
    repo.mkdir()
    ledger_path = tmp_path / "runs" / "mission-control.jsonl"

    assert (
        mission_control.main(
            [
                "run",
                "--repo",
                str(repo),
                "--out-dir",
                str(tmp_path / "one"),
                "--ledger-path",
                str(ledger_path),
            ]
        )
        == 0
    )
    assert (
        mission_control.main(
            [
                "run",
                "--repo",
                str(repo),
                "--out-dir",
                str(tmp_path / "two"),
                "--ledger-path",
                str(ledger_path),
            ]
        )
        == 0
    )

    capsys.readouterr()

    rc = mission_control.main(["history", "--ledger", str(ledger_path)])

    assert rc == 0

    output = capsys.readouterr().out
    assert "runs=2" in output
    assert "ship=0" in output
    assert "not_run=2" in output
    assert "ship_with_findings=0" in output
    assert "no_ship=0" in output
    assert "latest_decision=NOT_RUN" in output
    assert "latest_risk_band=unknown" in output
    assert "failure_rate=0.0" in output
    assert "most_common_failed_step=none" in output


def test_mission_control_history_json_reports_failed_step(tmp_path, monkeypatch, capsys):
    repo = tmp_path / "repo"
    repo.mkdir()
    out_dir = tmp_path / "failed"
    ledger_path = tmp_path / "runs" / "mission-control.jsonl"

    def fake_run_step_process(args, *, cwd, timeout_seconds):
        if "doctor" in args:
            return 1, "", "doctor failed\n", 9
        return 0, "ok\n", "", 5

    monkeypatch.setattr(mission_control, "_run_step_process", fake_run_step_process)

    assert (
        mission_control.main(
            [
                "run",
                "--repo",
                str(repo),
                "--out-dir",
                str(out_dir),
                "--execute",
                "--ledger-path",
                str(ledger_path),
            ]
        )
        == 2
    )

    capsys.readouterr()

    rc = mission_control.main(["history", "--ledger", str(ledger_path), "--format", "json"])

    assert rc == 0

    summary = json.loads(capsys.readouterr().out)

    assert summary["runs"] == 1
    assert summary["no_ship"] == 1
    assert summary["failed_runs"] == 1
    assert summary["failure_rate"] == 1.0
    assert summary["latest_decision"] == "NO_SHIP"
    assert summary["most_common_failed_step"] == "doctor"


def test_mission_control_history_missing_ledger_is_empty(tmp_path, capsys):
    ledger_path = tmp_path / "missing.jsonl"

    rc = mission_control.main(["history", "--ledger", str(ledger_path)])

    assert rc == 0

    output = capsys.readouterr().out
    assert "runs=0" in output
    assert "latest_decision=none" in output
    assert "failure_rate=0.0" in output


def test_mission_control_report_writes_markdown_without_history(tmp_path, capsys):
    repo = tmp_path / "repo"
    repo.mkdir()
    out_dir = tmp_path / "bundle"
    report_path = tmp_path / "report.md"

    assert (
        mission_control.main(["run", "--repo", str(repo), "--out-dir", str(out_dir), "--no-ledger"])
        == 0
    )

    capsys.readouterr()

    rc = mission_control.main(
        [
            "report",
            "--bundle",
            str(out_dir / "mission-control.json"),
            "--out",
            str(report_path),
        ]
    )

    assert rc == 0

    output = capsys.readouterr().out
    report = report_path.read_text(encoding="utf-8")

    assert "wrote " in output
    assert "decision=NOT_RUN" in output
    assert "# Mission Control Report" in report
    assert "## Executive summary" in report
    assert "- Decision: NOT_RUN" in report
    assert "- Risk band: unknown" in report
    assert "## History summary" in report
    assert "- not provided" in report
    assert "## Artifacts" in report


def test_mission_control_report_includes_history_summary(tmp_path, capsys):
    repo = tmp_path / "repo"
    repo.mkdir()
    ledger_path = tmp_path / "runs" / "mission-control.jsonl"
    out_dir_1 = tmp_path / "one"
    out_dir_2 = tmp_path / "two"
    report_path = tmp_path / "report.md"

    assert (
        mission_control.main(
            [
                "run",
                "--repo",
                str(repo),
                "--out-dir",
                str(out_dir_1),
                "--ledger-path",
                str(ledger_path),
            ]
        )
        == 0
    )
    assert (
        mission_control.main(
            [
                "run",
                "--repo",
                str(repo),
                "--out-dir",
                str(out_dir_2),
                "--ledger-path",
                str(ledger_path),
            ]
        )
        == 0
    )

    capsys.readouterr()

    rc = mission_control.main(
        [
            "report",
            "--bundle",
            str(out_dir_2 / "mission-control.json"),
            "--history",
            str(ledger_path),
            "--out",
            str(report_path),
        ]
    )

    assert rc == 0

    output = capsys.readouterr().out
    report = report_path.read_text(encoding="utf-8")

    assert "history_runs=2" in output
    assert "- Runs: 2" in report
    assert "- Ship: 0" in report
    assert "- Not run: 2" in report
    assert "- Latest decision: NOT_RUN" in report
    assert "- Latest risk band: unknown" in report
    assert "- Failure rate: 0.0" in report
    assert "- Most common failed step: none" in report
