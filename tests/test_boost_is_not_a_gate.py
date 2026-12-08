"""`sdetkit boost` ranks risk; it is not a gate (Phase 0.4).

It printed SHIP at a score of 85 or more without running the tests, and its security
check returned no findings whatever the repository held.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

from sdetkit import boost

VERDICT_WORDS = re.compile(r"\b(?:NO-SHIP|NO_SHIP|SHIP)\b")
# Built at run time so this file holds no token the repository's own scan would flag.
PLANTED_KEY = "AKIA" + "ABCDEFGHIJKLMNOP"
FAILING_TEST = "def test_planted_failure():\n    assert 2 + 2 == 5\n"


def _boost(root: Path, fmt: str) -> str:
    result = subprocess.run(
        [sys.executable, "-m", "sdetkit", "boost", "scan", str(root), "--format", fmt],
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout


@pytest.fixture
def secret_repo(tmp_path: Path) -> Path:
    (tmp_path / "settings.py").write_text(f'AWS_KEY = "{PLANTED_KEY}"\n', encoding="utf-8")
    return tmp_path


@pytest.fixture
def failing_test_repo(tmp_path: Path) -> Path:
    (tmp_path / "pyproject.toml").write_text('[tool.pytest.ini_options]\ntestpaths = ["tests"]\n')
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_planted.py").write_text(FAILING_TEST, encoding="utf-8")
    return tmp_path


@pytest.mark.parametrize("fmt", ["text", "operator-json"])
@pytest.mark.parametrize("planted", ["secret_repo", "failing_test_repo"])
def test_boost_prints_no_verdict(planted: str, fmt: str, request: pytest.FixtureRequest) -> None:
    root: Path = request.getfixturevalue(planted)
    out = _boost(root, fmt)
    assert not VERDICT_WORDS.search(out), out


def test_boost_finds_a_planted_secret(secret_repo: Path) -> None:
    payload = json.loads(_boost(secret_repo, "operator-json"))

    assert payload["signals"]["security_scan"] == "ran"
    assert payload["signals"]["security_finding_count"] >= 1
    assert payload["risk_level"] == "HIGH"
    assert any(risk["signal"] == "SEC_SECRET_PATTERN" for risk in payload["top_risks"])
    assert "settings.py" in payload["high_signal_files"]


def test_a_clean_repo_reads_low_risk_not_ship(tmp_path: Path) -> None:
    (tmp_path / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    (tmp_path / ".github" / "workflows").mkdir(parents=True)
    (tmp_path / ".github" / "workflows" / "ci.yml").write_text("on: push\n", encoding="utf-8")
    (tmp_path / "tests").mkdir()
    for name in ("a", "b", "c"):
        (tmp_path / "tests" / f"test_{name}.py").write_text("", encoding="utf-8")
    payload = boost.build_scan(tmp_path, minutes=1, max_lines=50)

    assert payload["risk_level"] == "LOW"
    assert "decision" not in payload
    assert "not a gate" in payload["note"]


def test_a_security_scan_that_cannot_run_is_a_risk(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sdetkit.gates import security_gate

    def broken(_argv: list[str]) -> int:
        raise RuntimeError("scanner failed")

    monkeypatch.setattr(security_gate, "main", broken)
    payload = boost.build_scan(tmp_path, minutes=1, max_lines=50)

    assert payload["signals"]["security_scan"] == "not_run"
    assert payload["risk_level"] != "LOW"
    assert any("did not run" in risk["title"] for risk in payload["top_risks"])
