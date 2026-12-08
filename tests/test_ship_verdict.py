"""`sdetkit ship` runs real commands and reads each one's verdict, not only its exit code."""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path
from typing import Any

import pytest

from sdetkit import cli, safety_gate
from sdetkit.verdict import build_verdict

ALL_CHECKS = safety_gate.ship_checks(3, max_bloat=50.0, min_mock_purity=80.0)


def _command_words(check: safety_gate.ShipCheck) -> list[str]:
    """The subcommand path of a check: every word before its first option."""
    words: list[str] = []
    for arg in check.args:
        if arg.startswith("-"):
            break
        words.append(arg)
    return words


@pytest.mark.parametrize("check", ALL_CHECKS, ids=lambda check: check.name)
def test_every_ship_option_exists_on_its_command(
    check: safety_gate.ShipCheck, capsys: pytest.CaptureFixture[str]
) -> None:
    # Tier 2 and 3 used to pass options no command has (genome --summary-only,
    # perf --benchmarks, provenance --verify-hashes, release-room --format), and
    # verify change got none of the options it requires, so every run of every
    # tier failed on a usage error.
    with pytest.raises(SystemExit) as excinfo:
        cli.main([*_command_words(check), "--help"])
    assert excinfo.value.code == 0
    help_text = capsys.readouterr().out
    command = f"sdetkit {' '.join(_command_words(check))}"
    for flag in (arg for arg in check.args if arg.startswith("--")):
        assert re.search(rf"(?<![\w-]){re.escape(flag)}(?![\w-])", help_text), (
            f"{check.name}: {flag} is not an option of `{command}`"
        )
    # A required group shows in the usage line as "(--a A | --b B)": one must be given.
    usage = help_text.split("\n\n", 1)[0]
    for group in re.findall(r"\(([^()]*\|[^()]*)\)", usage):
        choices = re.findall(r"--[\w-]+", group)
        assert any(choice in check.args for choice in choices), (
            f"{check.name}: `{command}` requires one of {choices}"
        )


def test_tiers_add_checks_in_order() -> None:
    assert [check.name for check in safety_gate.ship_checks(1)] == [
        "doctor",
        "gate_fast",
        "test_integrity",
    ]
    assert [check.name for check in safety_gate.ship_checks(1, verify_change=False)] == [
        "doctor",
        "gate_fast",
    ]
    assert [check.name for check in safety_gate.ship_checks(3)][3:] == [
        "flake_risk",
        "perf_profile",
        "provenance_audit",
        "release_dossier",
    ]


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("src/sdetkit/decision.py", []),
        ("src/cipher.py", []),
        ("docs/keyboard.md", []),
        ("src/sdetkit/precision.py", []),
        (".github/workflows/release.yml", ["ci"]),
        (".github/workflows/ci.yml", ["ci"]),
        ("Jenkinsfile", ["ci"]),
        ("scripts/ci/run.sh", ["ci"]),
        ("src/auth/login.py", ["auth"]),
        ("src/authentication.py", ["auth"]),
        ("db/migrations/0001_init.sql", ["migration"]),
        ("config/keys.json", ["keys"]),
        ("src/api_key.py", ["keys"]),
        ("deploy/infrastructure/main.tf", ["infra"]),
        ("src/security_gate.py", ["security"]),
        ("ops/secrets.env", ["secrets"]),
        ("SRC\\Billing\\Invoice.py", ["billing"]),
    ],
)
def test_critical_paths_match_whole_words(path: str, expected: list[str]) -> None:
    # "ci" used to match inside words, so decision.py and precision.py were CI changes.
    assert safety_gate.critical_path_matches(path) == expected


def test_porcelain_rename_reads_the_new_path() -> None:
    assert safety_gate._porcelain_path("R  old.py -> src/billing/new.py") == "src/billing/new.py"
    assert safety_gate._porcelain_path('?? "docs/a b.md"') == "docs/a b.md"


def _measured(repo: Path) -> float:
    """The blast radius the import graph gives the working tree's change."""
    return float(safety_gate.evaluate_blast_radius(repo)["blast_radius_index"])


def _git_repo(tmp_path: Path) -> Path:
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    return tmp_path


def test_word_inside_a_file_name_no_longer_forces_tier_3(tmp_path: Path) -> None:
    repo = _git_repo(tmp_path)
    (repo / "decision.py").write_text("x = 1\n", encoding="utf-8")

    tier, _, radius, reasons = safety_gate.determine_risk_tier(repo, "auto")

    assert tier < 3
    assert radius == _measured(repo)
    assert not any("Critical path" in reason for reason in reasons)


def test_critical_path_keeps_the_measured_blast_radius(tmp_path: Path) -> None:
    repo = _git_repo(tmp_path)
    (repo / "auth").mkdir()
    (repo / "auth" / "token.py").write_text("x = 1\n", encoding="utf-8")

    tier, _, radius, reasons = safety_gate.determine_risk_tier(repo, "auto")

    assert tier == 3
    assert radius == _measured(repo)  # the measured reach, not an invented 85%
    assert reasons[0].startswith("Critical path touched (1 files): auth/")


def test_explicit_tier_keeps_the_measured_blast_radius(tmp_path: Path) -> None:
    repo = _git_repo(tmp_path)
    for name in ("a.py", "b.py"):
        (repo / name).write_text("x = 1\n", encoding="utf-8")

    measured = _measured(repo)
    assert measured > 0.0  # two touched files, not 0.0
    assert safety_gate.determine_risk_tier(repo, "2") == (
        2,
        "Elevated Path",
        measured,
        ["Explicitly requested Tier 2"],
    )
    assert safety_gate.determine_risk_tier(repo, "2", blast_radius=40.0)[2] == 40.0


def _check(name: str, *, reads_verdict: bool = False) -> safety_gate.ShipCheck:
    return safety_gate.ShipCheck(name, (name,), name, reads_verdict=reads_verdict)


def _verdict_json(decision: str, reason: str = "because") -> str:
    return json.dumps({"verdict": build_verdict(source="x", decision=decision, reasons=[reason])})


@pytest.mark.parametrize(
    ("reads_verdict", "returncode", "stdout", "stderr", "expected"),
    [
        # A command rejecting its own options did not run.
        (
            False,
            2,
            "",
            "usage: sdetkit genome [-h]\nsdetkit genome: error: unrecognized arguments: --x\n",
            "NOT_RUN",
        ),
        # gate fast exits 0 with NOT_RUN when there is nothing to check.
        (True, 0, _verdict_json("NOT_RUN"), "", "NOT_RUN"),
        (True, 0, _verdict_json("SHIP"), "", "SHIP"),
        # verify change exits 1 for REVIEW and 2 for FAILED or NOT_RUN.
        (True, 1, _verdict_json("REVIEW"), "", "REVIEW"),
        (True, 2, _verdict_json("NO_SHIP"), "", "NO_SHIP"),
        (True, 2, _verdict_json("NOT_RUN"), "", "NOT_RUN"),
        # A verdict command that crashed before its report printed nothing to read.
        (True, 2, "", "verify change error: boom\n", "NOT_RUN"),
        (True, 0, "SHIP: looks fine\n", "", "NOT_RUN"),
        # The release dossier states its verdict as a word.
        (True, 1, json.dumps({"verdict": "REVIEW"}), "", "REVIEW"),
        (False, 0, "all good\n", "", "SHIP"),
        (False, 1, "", "3 findings\n", "NO_SHIP"),
    ],
)
def test_check_outcome(
    reads_verdict: bool, returncode: int, stdout: str, stderr: str, expected: str
) -> None:
    decision, summary = safety_gate._check_outcome(
        _check("c", reads_verdict=reads_verdict), returncode, stdout, stderr
    )
    assert decision == expected
    assert summary


def test_summary_of_a_json_report_is_not_its_closing_brace() -> None:
    report = json.dumps({"max_risk": 72, "files": []}, indent=2)
    assert safety_gate._check_outcome(_check("genome"), 1, report, "") == (
        "NO_SHIP",
        "Exited with code 1",
    )
    assert safety_gate._check_outcome(_check("genome"), 0, report, "") == ("SHIP", "Passed")


def test_summary_of_a_verdict_without_reasons_is_the_decision() -> None:
    stdout = json.dumps({"verdict": build_verdict(source="gate fast", decision="SHIP")})
    assert safety_gate._check_outcome(_check("gate", reads_verdict=True), 0, stdout, "") == (
        "SHIP",
        "SHIP",
    )


def test_uncommitted_change_detection(tmp_path: Path) -> None:
    outside = tmp_path / "not-a-repo"
    outside.mkdir()
    assert safety_gate._has_uncommitted_change(outside) is None

    repo = _git_repo(tmp_path / "repo")
    assert safety_gate._has_uncommitted_change(repo) is False
    (repo / ".sdetkit").mkdir()
    (repo / ".sdetkit" / "runs.json").write_text("{}", encoding="utf-8")
    assert safety_gate._has_uncommitted_change(repo) is False  # SDETKit's own output
    (repo / "app.py").write_text("x = 1\n", encoding="utf-8")
    assert safety_gate._has_uncommitted_change(repo) is True


class _FakeRun:
    """Stands in for subprocess.run inside the ship gate."""

    def __init__(self, results: dict[str, Any]) -> None:
        self.results = results
        self.commands: list[list[str]] = []

    def __call__(self, cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if cmd[0] == "git":  # the tier's own look at the working tree: a clean one
            return subprocess.CompletedProcess(cmd, 0, "", "")
        self.commands.append(cmd[3:])
        result = self.results.get(cmd[3], (0, "ok\n", ""))
        if isinstance(result, BaseException):
            raise result
        rc, stdout, stderr = result
        return subprocess.CompletedProcess(cmd, rc, stdout, stderr)


def _ship(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    results: dict[str, Any],
    tier: str = "1",
    *,
    dirty: bool | None = True,
) -> tuple[dict[str, Any], _FakeRun]:
    fake = _FakeRun(
        {
            "gate": (0, _verdict_json("SHIP"), ""),
            "verify": (0, _verdict_json("SHIP"), ""),
            **results,
        }
    )
    monkeypatch.setattr(safety_gate.subprocess, "run", fake)
    monkeypatch.setattr(safety_gate, "_has_uncommitted_change", lambda _root: dirty)
    return safety_gate.evaluate_ship_gate(repo_root=tmp_path, tier=tier), fake


def test_every_check_shipping_ships(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    report, fake = _ship(monkeypatch, tmp_path, {})

    assert report["verdict"] == "SHIP"
    assert report["shared_verdict"]["decision"] == "SHIP"
    assert report["passed_checks_count"] == 3
    assert fake.commands[1] == [
        "gate",
        "fast",
        "--format",
        "json",
    ]
    assert fake.commands[2] == [
        "verify",
        "change",
        "--working-tree",
        "--runner",
        "auto",
        "--format",
        "json",
    ]
    assert report["skipped_checks"] == []


def test_clean_tree_leaves_out_the_change_check(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # verify change --working-tree stops with "there is no uncommitted change to verify".
    report, fake = _ship(monkeypatch, tmp_path, {}, dirty=False)

    assert [command[0] for command in fake.commands] == ["doctor", "gate"]
    assert report["verdict"] == "SHIP"
    assert report["skipped_checks"] == [
        {"name": "test_integrity", "reason": safety_gate.TEST_INTEGRITY_SKIP_REASON}
    ]
    assert "| `test_integrity` | `SKIPPED` | - |" in safety_gate.render_ship_markdown(report)
    assert "[SKIPPED] test_integrity: No uncommitted change" in safety_gate.render_ship_text(report)


def test_change_check_runs_when_git_cannot_say(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _, fake = _ship(monkeypatch, tmp_path, {}, dirty=None)

    assert [command[0] for command in fake.commands] == ["doctor", "gate", "verify"]


def test_gate_not_run_exiting_zero_makes_ship_not_run(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    report, _ = _ship(
        monkeypatch, tmp_path, {"gate": (0, _verdict_json("NOT_RUN", "no tests"), "")}
    )

    assert report["verdict"] == "NOT_RUN"
    gate = report["checks"][1]
    assert gate["decision"] == "NOT_RUN"
    assert gate["passed"] is False
    assert gate["summary"] == "NOT_RUN: no tests"
    assert report["not_run_checks_count"] == 1
    assert report["shared_verdict"]["next_action"] == (
        "Run it directly to see why it did not run: python -m sdetkit gate fast --format json"
    )


def test_verify_change_review_makes_ship_review(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # REVIEW could never happen before: any non-zero exit was NO_SHIP.
    report, _ = _ship(monkeypatch, tmp_path, {"verify": (1, _verdict_json("REVIEW"), "")})

    assert report["verdict"] == "REVIEW"
    assert report["review_checks_count"] == 1


def test_timeout_is_not_run(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    report, _ = _ship(
        monkeypatch, tmp_path, {"doctor": subprocess.TimeoutExpired(cmd="doctor", timeout=10)}
    )

    assert report["verdict"] == "NOT_RUN"
    assert report["checks"][0]["summary"].startswith("Did not finish within")


def test_failure_outranks_not_run(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    report, _ = _ship(
        monkeypatch,
        tmp_path,
        {"doctor": (1, "", "doctor: 2 problems\n"), "gate": (0, _verdict_json("NOT_RUN"), "")},
    )

    assert report["verdict"] == "NO_SHIP"
    assert report["failed_checks_count"] == 1
    assert report["not_run_checks_count"] == 1


def test_tier_3_runs_the_real_commands(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    report, fake = _ship(
        monkeypatch,
        tmp_path,
        {"release-room": (0, json.dumps({"verdict": "SHIP"}), "")},
        tier="3",
    )

    assert fake.commands[3:] == [
        ["genome", "--format", "json"],
        ["perf", "--iterations", "3"],
        ["provenance"],
        ["release-room", "dossier", "--format", "json"],
    ]
    assert report["verdict"] == "SHIP"


@pytest.mark.parametrize(
    ("verdict", "code"), [("SHIP", 0), ("REVIEW", 0), ("NOT_RUN", 1), ("NO_SHIP", 1)]
)
def test_ship_exit_code(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    verdict: str,
    code: int,
) -> None:
    monkeypatch.setattr(
        safety_gate, "evaluate_ship_gate", lambda **_: {"verdict": verdict, "checks": []}
    )
    assert safety_gate.ship_main(["--tier", "1"]) == code
    capsys.readouterr()


def _report(verdict: str, egress: str) -> dict[str, Any]:
    return {
        "verdict": verdict,
        "tier": 1,
        "tier_name": "Fast Path",
        "network_egress": egress,
        "checks": [
            {"name": "gate_fast", "decision": verdict, "passed": verdict == "SHIP", "summary": "s"}
        ],
        "shared_verdict": {"next_action": "Run it: python -m sdetkit gate fast"},
    }


def test_markdown_claims_zero_egress_only_when_audited() -> None:
    unaudited = safety_gate.render_ship_markdown(_report("SHIP", "NOT_AUDITED"))
    assert "zero" not in unaudited.lower()
    assert "Network egress was not audited" in unaudited

    audited = safety_gate.render_ship_markdown(_report("SHIP", "ZERO_BYTES"))
    assert "zero network egress recorded" in audited


def test_renderers_show_not_run() -> None:
    md = safety_gate.render_ship_markdown(_report("NOT_RUN", "NOT_AUDITED"))
    assert "| `gate_fast` | `NOT_RUN` |" in md
    assert "did not run, so this tier proves nothing yet" in md
    assert "Next: `Run it: python -m sdetkit gate fast`" in md

    text = safety_gate.render_ship_text(_report("NOT_RUN", "NOT_AUDITED"))
    assert "[NOT_RUN] gate_fast" in text
    assert "Next: Run it: python -m sdetkit gate fast" in text


def test_older_reports_without_decisions_still_render() -> None:
    report = _report("SHIP", "ZERO_BYTES")
    report["checks"] = [{"name": "doctor", "passed": True}, {"name": "gate_fast", "passed": False}]
    text = safety_gate.render_ship_text(report)
    assert "[PASS] doctor" in text
    assert "[FAIL] gate_fast" in text
