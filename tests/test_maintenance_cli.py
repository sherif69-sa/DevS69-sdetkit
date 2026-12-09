from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from sdetkit.maintenance import cli
from sdetkit.maintenance.checks import (
    clean_tree_check,
    custom_example_check,
    deps_check,
    doctor_check,
    lint_check,
    security_check,
    tests_check,
)
from sdetkit.maintenance.types import MaintenanceContext
from sdetkit.security import SecurityError


def test_quick_mode_returns_stable_schema() -> None:
    proc = subprocess.run(
        [sys.executable, "-m", "sdetkit.maintenance", "--mode", "quick", "--format", "json"],
        capture_output=True,
        text=True,
    )
    assert proc.returncode in {0, 1}
    payload = json.loads(proc.stdout)
    assert set(payload) == {"ok", "score", "checks", "recommendations", "meta"}
    assert payload["meta"]["schema_version"] == "1.0"
    assert set(payload["meta"]) >= {
        "schema_version",
        "generated_at",
        "mode",
        "fix",
        "python",
        "duration_seconds",
        "had_crash",
    }
    for value in payload["checks"].values():
        assert set(value) >= {"ok", "summary", "details", "actions"}


def test_json_output_contains_only_json_stdout() -> None:
    proc = subprocess.run(
        [sys.executable, "-m", "sdetkit.maintenance", "--format", "json", "--mode", "quick"],
        capture_output=True,
        text=True,
    )
    json.loads(proc.stdout)


def test_deterministic_mode_is_byte_identical_across_runs(tmp_path: Path) -> None:
    # Run against a private project: the live checkout changes while other
    # tests run in parallel, which is not what determinism is about.
    (tmp_path / "pyproject.toml").write_text('[project]\nname="m"\nversion="0.1.0"\n')
    (tmp_path / "a.py").write_text("x = 1\n", encoding="utf-8")
    cmd = [
        sys.executable,
        "-m",
        "sdetkit.maintenance",
        "--format",
        "json",
        "--mode",
        "quick",
        "--deterministic",
    ]
    proc_a = subprocess.run(cmd, cwd=tmp_path, capture_output=True, text=True)
    proc_b = subprocess.run(cmd, cwd=tmp_path, capture_output=True, text=True)

    assert proc_a.returncode in {0, 1}
    assert proc_b.returncode in {0, 1}
    assert proc_a.stdout == proc_b.stdout


def test_missing_tool_is_graceful(monkeypatch) -> None:
    monkeypatch.setattr(lint_check.shutil, "which", lambda _name: None)
    ctx = MaintenanceContext(
        repo_root=cli.Path.cwd(),
        python_exe=sys.executable,
        mode="quick",
        fix=False,
        env={},
        logger=object(),
    )
    result = lint_check.run(ctx)
    assert result.ok is False
    assert "not available" in result.summary
    assert result.details["missing_tool"] == "ruff"


def test_fix_mode_records_actions(tmp_path: Path) -> None:
    # --fix rewrites files, so it must never run against this repository.
    (tmp_path / "pyproject.toml").write_text('[project]\nname="m"\nversion="0.1.0"\n')
    (tmp_path / "a.py").write_text("x=1\n", encoding="utf-8")
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "sdetkit.maintenance",
            "--mode",
            "quick",
            "--fix",
            "--format",
            "json",
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
    )
    assert proc.returncode in {0, 1}
    payload = json.loads(proc.stdout)
    lint_actions = {action["id"]: action for action in payload["checks"]["lint_check"]["actions"]}
    assert lint_actions["ruff-format"]["applied"] is True
    assert (tmp_path / "a.py").read_text(encoding="utf-8") == "x = 1\n"


def test_cli_supports_include_exclude_and_jobs(monkeypatch, capsys) -> None:
    def _ok(_ctx: MaintenanceContext):
        return cli.CheckResult(ok=True, summary="ok", details={}, actions=[])

    monkeypatch.setattr(cli, "checks_for_mode", lambda _mode: [("a", _ok), ("b", _ok)])
    rc = cli.main(
        [
            "--format",
            "json",
            "--include-check",
            "a",
            "--exclude-check",
            "b",
            "--jobs",
            "3",
            "--deterministic",
        ]
    )
    assert rc == 0
    payload = json.loads(capsys.readouterr().out.splitlines()[0])
    assert payload["meta"]["jobs"] == 3
    assert payload["meta"]["selected_checks"] == ["a"]


def test_doctor_check_handles_empty_output(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr(doctor_check.doctor, "main", lambda _args: 2)
    ctx = MaintenanceContext(
        repo_root=tmp_path,
        python_exe=sys.executable,
        mode="quick",
        fix=False,
        env={},
        logger=object(),
    )

    result = doctor_check.run(ctx)
    assert result.ok is False
    assert result.summary == "doctor returned no JSON output"


def test_doctor_check_full_mode_and_bad_json(monkeypatch, tmp_path: Path, capsys) -> None:
    def _fake_main(args: list[str]) -> int:
        print("not-json")
        assert args == ["--checkup", "--format", "json", "--all"]
        return 3

    monkeypatch.setattr(doctor_check.doctor, "main", _fake_main)
    ctx = MaintenanceContext(
        repo_root=tmp_path,
        python_exe=sys.executable,
        mode="full",
        fix=False,
        env={},
        logger=object(),
    )

    result = doctor_check.run(ctx)
    assert result.ok is False
    assert result.summary == "doctor output was not valid JSON"
    capsys.readouterr()


def test_doctor_check_uses_stable_snapshot_in_deterministic_mode(
    monkeypatch, tmp_path: Path
) -> None:
    payloads = [
        {
            "ok": True,
            "score": 90,
            "schema_version": "sdetkit.doctor.v2",
            "quality": {"passed_checks": 3, "failed_checks": 0, "skipped_checks": 1},
            "hints": ["volatile hint"],
            "next_actions": [{"id": "venv", "summary": "volatile action"}],
            "judgment": {
                "confidence": {"score": 35},
                "evidence": {"stability": {"has_previous": True, "score": 0.35}},
            },
            "checks": {
                "venv": {
                    "ok": True,
                    "severity": "low",
                    "summary": "virtual environment is active",
                    "evidence": [{"run_hash": "first"}],
                }
            },
            "workspace": {
                "run_hash": "first-root",
                "record_path": "runs/doctor/scope/first-root/record.json",
            },
        },
        {
            "ok": True,
            "score": 90,
            "schema_version": "sdetkit.doctor.v2",
            "quality": {"passed_checks": 3, "failed_checks": 0, "skipped_checks": 1},
            "hints": [],
            "next_actions": [],
            "judgment": {
                "confidence": {"score": 70},
                "evidence": {"stability": {"has_previous": False, "score": 0.7}},
            },
            "checks": {
                "venv": {
                    "ok": True,
                    "severity": "low",
                    "summary": "virtual environment is active",
                    "evidence": [],
                }
            },
            "workspace": {
                "run_hash": "second-root",
                "record_path": "runs/doctor/scope/second-root/record.json",
            },
        },
    ]

    def _fake_main(_args: list[str]) -> int:
        print(json.dumps(payloads.pop(0)))
        return 0

    monkeypatch.setattr(doctor_check.doctor, "main", _fake_main)
    ctx = MaintenanceContext(
        repo_root=tmp_path,
        python_exe=sys.executable,
        mode="quick",
        fix=False,
        env={"SDETKIT_DETERMINISTIC": "1"},
        logger=object(),
    )

    first = doctor_check.run(ctx).as_dict()
    second = doctor_check.run(ctx).as_dict()

    assert first == second
    doctor_payload = first["details"]["doctor"]
    assert doctor_payload == {
        "ok": True,
        "score": 90,
        "schema_version": "sdetkit.doctor.v2",
        "selected_checks": [],
        "quality": {
            "passed_checks": 3,
            "failed_checks": 0,
            "skipped_checks": 1,
        },
        "checks": {
            "venv": {
                "ok": True,
                "severity": "low",
                "summary": "virtual environment is active",
            }
        },
    }


def test_doctor_check_captures_quality_hints_and_hotspots(monkeypatch, tmp_path: Path) -> None:
    def _fake_main(args: list[str]) -> int:
        print(
            json.dumps(
                {
                    "ok": False,
                    "score": 82,
                    "quality": {
                        "passed_checks": 2,
                        "failed_checks": 1,
                        "skipped_checks": 0,
                        "pass_rate": 67,
                    },
                    "hints": ["impact quality-tooling: 1 actionable package(s)"],
                    "next_actions": [
                        {
                            "id": "upgrade_audit",
                            "summary": "upgrade audit needs follow-up",
                            "severity": "medium",
                            "fix": [
                                "Run `python -m sdetkit intelligence upgrade-audit --format md --top 5`"
                            ],
                        }
                    ],
                    "checks": {
                        "upgrade_audit": {
                            "meta": {
                                "priority_queue": [{"name": "ruff"}],
                                "risk_summary": [{"risk_band": "medium", "count": 1}],
                                "validation_summary": [
                                    {"command": "bash quality.sh ci", "count": 1}
                                ],
                                "hotspots": [{"path": "src/sdetkit/doctor.py"}],
                            }
                        }
                    },
                }
            )
        )
        assert args == ["--checkup", "--format", "json", "--pyproject", "--dev"]
        return 2

    monkeypatch.setattr(doctor_check.doctor, "main", _fake_main)
    ctx = MaintenanceContext(
        repo_root=tmp_path,
        python_exe=sys.executable,
        mode="quick",
        fix=False,
        env={},
        logger=object(),
    )

    result = doctor_check.run(ctx)

    assert result.ok is False
    assert result.summary == "doctor score 82% (1 failed, 1 hint(s))"
    assert result.details["quality"]["failed_checks"] == 1
    assert result.details["hint_samples"] == ["impact quality-tooling: 1 actionable package(s)"]
    assert result.details["risk_summary"][0]["risk_band"] == "medium"
    assert result.details["validation_summary"][0]["command"] == "bash quality.sh ci"
    assert result.details["hotspots"][0]["path"] == "src/sdetkit/doctor.py"
    assert result.actions[1].title.startswith("Run `python -m sdetkit intelligence upgrade-audit")


def test_deps_check_deterministic_and_conflict_paths(monkeypatch, tmp_path: Path) -> None:
    pip_conflict = SimpleNamespace(returncode=1, stdout="", stderr="broken")
    monkeypatch.setattr(deps_check, "run_cmd", lambda _cmd, cwd: pip_conflict)

    deterministic_ctx = MaintenanceContext(
        repo_root=tmp_path,
        python_exe=sys.executable,
        mode="quick",
        fix=False,
        env={"SDETKIT_DETERMINISTIC": "1"},
        logger=object(),
    )
    deterministic = deps_check.run(deterministic_ctx)
    assert deterministic.ok is False
    assert deterministic.details["outdated"]["note"] == "skipped in deterministic mode"

    calls: list[list[str]] = []

    def _run(cmd: list[str], *, cwd: Path):
        calls.append(cmd)
        if cmd[-1] == "check":
            return SimpleNamespace(returncode=0, stdout="ok", stderr="")
        return SimpleNamespace(returncode=1, stdout="fallback", stderr="")

    monkeypatch.setattr(deps_check, "run_cmd", _run)
    ctx = MaintenanceContext(
        repo_root=tmp_path,
        python_exe=sys.executable,
        mode="quick",
        fix=False,
        env={},
        logger=object(),
    )
    nondeterministic = deps_check.run(ctx)
    assert nondeterministic.ok is True
    assert nondeterministic.details["outdated"]["ok"] is False
    assert any("--outdated" in c for cmd in calls for c in cmd)


def test_clean_tree_check_paths(monkeypatch, tmp_path: Path) -> None:
    ctx = MaintenanceContext(
        repo_root=tmp_path,
        python_exe=sys.executable,
        mode="quick",
        fix=False,
        env={},
        logger=object(),
    )

    monkeypatch.setattr(clean_tree_check.shutil, "which", lambda _tool: None)
    missing = clean_tree_check.run(ctx)
    assert missing.summary == "git is not available"

    monkeypatch.setattr(clean_tree_check.shutil, "which", lambda _tool: "/usr/bin/git")
    monkeypatch.setattr(
        clean_tree_check,
        "run_cmd",
        lambda _cmd, cwd: SimpleNamespace(returncode=1, stdout="", stderr="boom"),
    )
    failed = clean_tree_check.run(ctx)
    assert failed.summary == "git status failed"

    monkeypatch.setattr(
        clean_tree_check,
        "run_cmd",
        lambda _cmd, cwd: SimpleNamespace(returncode=0, stdout=" M foo.py\n", stderr=""),
    )
    dirty = clean_tree_check.run(ctx)
    assert dirty.ok is False
    assert dirty.details["count"] == 1

    monkeypatch.setattr(
        clean_tree_check,
        "run_cmd",
        lambda _cmd, cwd: SimpleNamespace(
            returncode=0,
            stdout="?? .sdetkit/out/maintenance.json\n M foo.py\n",
            stderr="",
        ),
    )
    mixed = clean_tree_check.run(ctx)
    assert mixed.ok is False
    assert mixed.details["count"] == 1
    assert mixed.details["ignored_count"] == 1

    monkeypatch.setattr(
        clean_tree_check,
        "run_cmd",
        lambda _cmd, cwd: SimpleNamespace(
            returncode=0,
            stdout="?? .sdetkit/out/maintenance.json\n",
            stderr="",
        ),
    )
    ignored_only = clean_tree_check.run(ctx)
    assert ignored_only.ok is True
    assert ignored_only.details["count"] == 0
    assert ignored_only.details["ignored_count"] == 1


def test_custom_example_and_tests_check(monkeypatch, tmp_path: Path) -> None:
    ctx = MaintenanceContext(
        repo_root=tmp_path,
        python_exe=sys.executable,
        mode="full",
        fix=False,
        env={},
        logger=object(),
    )
    custom = custom_example_check.run(ctx)
    assert custom.ok is True
    assert custom.details["mode"] == "full"

    monkeypatch.setattr(
        tests_check,
        "run_cmd",
        lambda _cmd, cwd: SimpleNamespace(returncode=1, stdout="", stderr="failed"),
    )
    failed = tests_check.run(ctx)
    assert failed.ok is False
    assert failed.summary == "pytest reported failures"


def test_tests_check_retries_once_when_first_run_fails(monkeypatch, tmp_path: Path) -> None:
    ctx = MaintenanceContext(
        repo_root=tmp_path,
        python_exe=sys.executable,
        mode="full",
        fix=False,
        env={},
        logger=object(),
    )

    calls = {"count": 0}

    def _run_cmd(_cmd, cwd):
        calls["count"] += 1
        if calls["count"] == 1:
            return SimpleNamespace(returncode=1, stdout="", stderr="flake")
        return SimpleNamespace(returncode=0, stdout="ok", stderr="")

    monkeypatch.setattr(tests_check, "run_cmd", _run_cmd)

    result = tests_check.run(ctx)

    assert result.ok is True
    assert result.summary == "pytest passed after retry"
    assert result.details["retries"] == 1
    assert result.details["first_attempt"]["returncode"] == 1
    assert calls["count"] == 2


def test_render_markdown_escapes_table_breaking_content() -> None:
    report = {
        "ok": False,
        "score": 0,
        "checks": {
            "lint|check\nname": {
                "ok": False,
                "summary": "summary with | pipe\nand `ticks` <html>",
                "details": {},
                "actions": [],
            }
        },
        "recommendations": ["Fix | this\nnow <soon>"],
        "meta": {"mode": "quick"},
    }

    markdown = cli._render_markdown(report)
    lines = markdown.splitlines()
    check_rows = [
        line for line in lines if line.startswith("| ") and ("PASS" in line or "FAIL" in line)
    ]

    assert len(check_rows) == 1
    assert "lint\\|check name" in check_rows[0]
    assert "summary with \\| pipe and \\`ticks\\` &lt;html&gt;" in check_rows[0]
    assert "\n" not in check_rows[0]
    assert "- Fix \\| this now &lt;soon&gt;" in markdown


def test_render_markdown_escapes_exception_derived_summary(monkeypatch) -> None:
    def _crash(_ctx: MaintenanceContext):
        raise RuntimeError("boom |\n<bad>`")

    monkeypatch.setattr(cli, "checks_for_mode", lambda _mode: [("crash|check", _crash)])

    ctx = MaintenanceContext(
        repo_root=cli.Path.cwd(),
        python_exe=sys.executable,
        mode="quick",
        fix=False,
        env={},
        logger=object(),
    )

    report = cli._build_report(ctx)
    markdown = cli._render_markdown(report)

    check_rows = [
        line for line in markdown.splitlines() if line.startswith("| ") and "FAIL" in line
    ]
    assert len(check_rows) == 1
    assert "crash\\|check" in check_rows[0]
    assert "check crashed: boom \\| &lt;bad&gt;\\`" in check_rows[0]


def test_write_output_blocks_parent_traversal(tmp_path: Path, monkeypatch) -> None:
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.chdir(work)

    with pytest.raises(SecurityError, match="unsafe path rejected"):
        cli._write_output("../escape.json", "content")


def test_security_check_uses_new_findings_when_baseline_exists(tmp_path: Path, monkeypatch) -> None:
    tools = tmp_path / "tools"
    tools.mkdir()
    (tools / "security.baseline.json").write_text('{"findings": []}\n', encoding="utf-8")

    class Result:
        returncode = 0
        stdout = json.dumps(
            {
                "findings": [{"severity": "warn", "rule_id": "SEC_X"}],
                "new_findings": [],
            }
        )
        stderr = ""

    monkeypatch.setattr(security_check, "run_cmd", lambda _cmd, cwd: Result())
    ctx = MaintenanceContext(
        repo_root=tmp_path,
        python_exe=sys.executable,
        mode="full",
        fix=False,
        env={},
        logger=object(),
    )

    out = security_check.run(ctx)
    assert out.ok is True


def test_security_check_requires_repeated_failure(tmp_path: Path, monkeypatch) -> None:
    class Result:
        def __init__(self, returncode: int, stdout: str) -> None:
            self.returncode = returncode
            self.stdout = stdout
            self.stderr = ""

    calls = iter(
        [
            Result(0, json.dumps({"findings": [{"severity": "warn", "rule_id": "SEC_X"}]})),
            Result(0, json.dumps({"findings": [{"severity": "warn", "rule_id": "SEC_X"}]})),
        ]
    )

    monkeypatch.setattr(security_check, "run_cmd", lambda _cmd, cwd: next(calls))
    ctx = MaintenanceContext(
        repo_root=tmp_path,
        python_exe=sys.executable,
        mode="full",
        fix=False,
        env={},
        logger=object(),
    )

    out = security_check.run(ctx)
    assert out.ok is True
    assert (
        out.summary
        == "security check found non-repeated warnings (recorded for next run); top rule: SEC_X"
    )


def test_security_check_fix_mode_applies_fix_before_follow_up(tmp_path: Path, monkeypatch) -> None:
    class Result:
        def __init__(self, returncode: int, stdout: str = "", stderr: str = "") -> None:
            self.returncode = returncode
            self.stdout = stdout
            self.stderr = stderr

    seen: list[list[str]] = []

    def _run(cmd: list[str], *, cwd: Path):
        seen.append(cmd)
        if cmd[-2:] == ["fix", "--apply"]:
            return Result(0, "fixed")
        check_index = sum(1 for item in seen if item[-1] == "none")
        if check_index == 1:
            return Result(0, json.dumps({"findings": [{"severity": "warn", "rule_id": "SEC_X"}]}))
        return Result(0, json.dumps({"findings": []}))

    monkeypatch.setattr(security_check, "run_cmd", _run)
    ctx = MaintenanceContext(
        repo_root=tmp_path,
        python_exe=sys.executable,
        mode="full",
        fix=True,
        env={},
        logger=object(),
    )

    out = security_check.run(ctx)
    assert out.ok is True
    assert any(action.id == "security-fix" and action.applied for action in out.actions)
    assert any(cmd[-2:] == ["fix", "--apply"] for cmd in seen)


def test_security_check_first_occurrence_is_recorded_not_failed(
    tmp_path: Path, monkeypatch
) -> None:
    class Result:
        returncode = 0
        stderr = ""
        stdout = json.dumps(
            {
                "findings": [
                    {"severity": "warn", "fingerprint": "fp-1", "rule_id": "SEC_EMPTY_EXCEPT"}
                ]
            }
        )

    monkeypatch.setattr(security_check, "run_cmd", lambda _cmd, cwd: Result())
    ctx = MaintenanceContext(
        repo_root=tmp_path,
        python_exe=sys.executable,
        mode="full",
        fix=False,
        env={},
        logger=object(),
    )

    out = security_check.run(ctx)
    assert out.ok is True
    assert out.details["repeated"] is False
    assert "non-repeated" in out.summary


def test_security_check_repeated_fingerprint_fails(tmp_path: Path, monkeypatch) -> None:
    state = tmp_path / ".sdetkit" / "out"
    state.mkdir(parents=True)
    (state / "maintenance-security-check.json").write_text(
        json.dumps({"fingerprints": ["fp-1"]}) + "\n", encoding="utf-8"
    )

    class Result:
        returncode = 0
        stderr = ""
        stdout = json.dumps(
            {
                "findings": [
                    {"severity": "warn", "fingerprint": "fp-1", "rule_id": "SEC_EMPTY_EXCEPT"}
                ]
            }
        )

    monkeypatch.setattr(security_check, "run_cmd", lambda _cmd, cwd: Result())
    ctx = MaintenanceContext(
        repo_root=tmp_path,
        python_exe=sys.executable,
        mode="full",
        fix=False,
        env={},
        logger=object(),
    )

    out = security_check.run(ctx)
    assert out.ok is False
    assert out.details["repeated"] is True
    assert "reproduced" in out.summary


def test_security_check_autofix_runs_when_env_enabled(tmp_path: Path, monkeypatch) -> None:
    class Result:
        def __init__(self, returncode: int, stdout: str = "", stderr: str = "") -> None:
            self.returncode = returncode
            self.stdout = stdout
            self.stderr = stderr

    seen: list[list[str]] = []

    def _run(cmd: list[str], *, cwd: Path):
        seen.append(cmd)
        if cmd[-2:] == ["fix", "--apply"]:
            return Result(0, "fixed")
        check_index = sum(1 for item in seen if item[-1] == "none")
        if check_index == 1:
            return Result(
                0, json.dumps({"findings": [{"severity": "warn", "fingerprint": "fp-2"}]})
            )
        return Result(0, json.dumps({"findings": []}))

    monkeypatch.setattr(security_check, "run_cmd", _run)
    ctx = MaintenanceContext(
        repo_root=tmp_path,
        python_exe=sys.executable,
        mode="full",
        fix=False,
        env={"SDETKIT_MAINTENANCE_SECURITY_AUTOFIX": "1"},
        logger=object(),
    )

    out = security_check.run(ctx)
    assert out.ok is True
    assert any(cmd[-2:] == ["fix", "--apply"] for cmd in seen)


def test_security_check_details_include_findings_digest(tmp_path: Path, monkeypatch) -> None:
    class Result:
        returncode = 0
        stderr = ""
        stdout = json.dumps(
            {
                "findings": [
                    {
                        "severity": "warn",
                        "fingerprint": "fp-7",
                        "rule_id": "SEC_EMPTY_EXCEPT",
                        "path": "src/sdetkit/doctor.py",
                        "line": 12,
                        "message": "except block silently swallows errors via pass.",
                    }
                ]
            }
        )

    monkeypatch.setattr(security_check, "run_cmd", lambda _cmd, cwd: Result())
    ctx = MaintenanceContext(
        repo_root=tmp_path,
        python_exe=sys.executable,
        mode="full",
        fix=False,
        env={"SDETKIT_MAINTENANCE_SECURITY_AUTOFIX": "0"},
        logger=object(),
    )

    out = security_check.run(ctx)
    follow_up = out.details["follow_up"]
    assert follow_up["findings_total"] == 1
    assert follow_up["top_rules"][0]["rule_id"] == "SEC_EMPTY_EXCEPT"
    assert follow_up["top_paths"][0]["path"] == "src/sdetkit/doctor.py"
    assert follow_up["sample_findings"][0]["line"] == 12
    assert follow_up["remediation_hints"][0]["rule_id"] == "SEC_EMPTY_EXCEPT"
    assert "except blocks" in follow_up["remediation_hints"][0]["hint"]


def test_security_check_summary_includes_repeated_fingerprint_hint(
    tmp_path: Path, monkeypatch
) -> None:
    state = tmp_path / ".sdetkit" / "out"
    state.mkdir(parents=True)
    (state / "maintenance-security-check.json").write_text(
        json.dumps({"fingerprints": ["fp-r1"]}) + "\n", encoding="utf-8"
    )

    class Result:
        returncode = 0
        stderr = ""
        stdout = json.dumps(
            {
                "findings": [
                    {
                        "severity": "warn",
                        "fingerprint": "fp-r1",
                        "rule_id": "SEC_EMPTY_EXCEPT",
                    }
                ]
            }
        )

    monkeypatch.setattr(security_check, "run_cmd", lambda _cmd, cwd: Result())
    ctx = MaintenanceContext(
        repo_root=tmp_path,
        python_exe=sys.executable,
        mode="full",
        fix=False,
        env={"SDETKIT_MAINTENANCE_SECURITY_AUTOFIX": "0"},
        logger=object(),
    )

    out = security_check.run(ctx)
    assert out.ok is False
    assert "fp-r1" in out.summary
    assert out.details["repeated_fingerprints"] == ["fp-r1"]


def test_github_automation_check_reports_new_ghas_workflows(tmp_path: Path) -> None:
    # The workflow inventory is sdetkit's own (plan 1.9): it runs on sdetkit's repository.
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "sdetkit"\n', encoding="utf-8")
    workflow_dir = tmp_path / ".github" / "workflows"
    workflow_dir.mkdir(parents=True)
    for rel_path in [
        ".github/workflows/security.yml",
        ".github/workflows/osv-scanner.yml",
        ".github/workflows/dependency-audit.yml",
        ".github/workflows/sbom.yml",
        ".github/workflows/dependency-review.yml",
        ".github/workflows/ghas-review-bot.yml",
        ".github/workflows/ghas-campaign-bot.yml",
        ".github/workflows/ghas-alert-sla-bot.yml",
        ".github/workflows/ghas-metrics-export-bot.yml",
        ".github/workflows/ghas-codeql-hotspots-bot.yml",
        ".github/workflows/security-configuration-audit-bot.yml",
        ".github/workflows/secret-protection-review-bot.yml",
        ".github/workflows/security-maintenance-bot.yml",
        ".github/workflows/dependency-radar-bot.yml",
        ".github/workflows/repo-optimization-bot.yml",
        ".github/workflows/workflow-governance-bot.yml",
        ".github/workflows/docs-experience-bot.yml",
        ".github/workflows/integration-topology-radar-bot.yml",
        ".github/workflows/release-readiness-radar-bot.yml",
        ".github/workflows/worker-alignment-bot.yml",
        ".github/workflows/adapter-smoke-bot.yml",
        ".github/workflows/runtime-watchlist-bot.yml",
        ".github/dependabot.yml",
        ".github/codeql-config.yml",
        ".github/pip-audit-baseline.json",
    ]:
        target = tmp_path / rel_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("ok\n", encoding="utf-8")

    from sdetkit.maintenance.checks import github_automation_check

    ctx = MaintenanceContext(
        repo_root=tmp_path,
        python_exe=sys.executable,
        mode="quick",
        fix=False,
        env={},
        logger=object(),
    )

    result = github_automation_check.run(ctx)

    assert result.ok is True
    assert result.details["missing_required_workflows"] == []
    assert result.details["missing_configs"] == []
    tracks = {item["id"]: item for item in result.details["ghas_update_tracks"]}
    assert tracks["copilot_autofix"]["present"] is True
    assert tracks["alert_sla_tracking"]["present"] is True
    assert tracks["metrics_exports"]["present"] is True
    assert tracks["codeql_hotspots"]["present"] is True
    assert tracks["security_configurations"]["present"] is True
    assert tracks["secret_protection_controls"]["present"] is True
    assert tracks["dependency_review"]["present"] is True
    assert tracks["repo_optimization_loop"]["present"] is True
    assert tracks["workflow_governance"]["present"] is True
    expansion_tracks = {item["id"]: item for item in result.details["expansion_update_tracks"]}
    assert expansion_tracks["adapter_smoke"]["present"] is True
    assert expansion_tracks["docs_experience_radar"]["present"] is True
    assert expansion_tracks["release_readiness_radar"]["present"] is True
    assert expansion_tracks["integration_topology_radar"]["present"] is True
    assert expansion_tracks["runtime_watchlist"]["present"] is True
    assert expansion_tracks["worker_alignment"]["present"] is True


def test_github_automation_check_flags_missing_workflows(tmp_path: Path) -> None:
    # The workflow inventory is sdetkit's own (plan 1.9): it runs on sdetkit's repository.
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "sdetkit"\n', encoding="utf-8")
    (tmp_path / ".github" / "workflows").mkdir(parents=True)
    (tmp_path / ".github" / "workflows" / "security.yml").write_text("ok\n", encoding="utf-8")

    from sdetkit.maintenance.checks import github_automation_check

    ctx = MaintenanceContext(
        repo_root=tmp_path,
        python_exe=sys.executable,
        mode="quick",
        fix=False,
        env={},
        logger=object(),
    )

    result = github_automation_check.run(ctx)

    assert result.ok is False
    assert "dependency-review.yml" in result.details["missing_required_workflows"]
    assert ".github/dependabot.yml" in result.details["missing_configs"]
    assert any(action.title.startswith("Add `dependency-review.yml`") for action in result.actions)


def test_security_check_fails_when_the_scan_does_not_complete(tmp_path: Path, monkeypatch) -> None:
    class Result:
        returncode = 2
        stdout = ""
        stderr = "invalid allowlist JSON"

    monkeypatch.setattr(security_check, "run_cmd", lambda _cmd, cwd: Result())
    ctx = MaintenanceContext(
        repo_root=tmp_path,
        python_exe=sys.executable,
        mode="full",
        fix=False,
        env={},
        logger=object(),
    )

    out = security_check.run(ctx)
    assert out.ok is False
    assert out.summary == "security check did not complete (exit 2, no JSON report)"
