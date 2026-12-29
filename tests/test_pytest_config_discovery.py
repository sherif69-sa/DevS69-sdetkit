"""The same pytest suite must be checked no matter where pytest is configured."""

from pathlib import Path

import pytest

from sdetkit.front_door import attack
from sdetkit.repo_model import build_repo_model


@pytest.mark.parametrize(
    ("filename", "text"),
    [
        ("pytest.ini", "[pytest]\ntestpaths = tests\n"),
        (".pytest.ini", ""),
        ("pytest.toml", "[pytest]\ntestpaths = ['tests']\n"),
        (".pytest.toml", ""),
        ("setup.cfg", "[metadata]\nname = sample\n[tool:pytest]\ntestpaths = tests\n"),
        ("tox.ini", "[tox]\n[pytest]\ntestpaths = tests\n"),
        ("pyproject.toml", "[tool.pytest.ini_options]\ntestpaths = ['tests']\n"),
    ],
)
def test_pytest_config_proves_a_root_test_command(tmp_path: Path, filename: str, text: str) -> None:
    (tmp_path / filename).write_text(text, encoding="utf-8")
    suites = build_repo_model(tmp_path).test_suites
    commands = [
        command
        for suite in suites
        if suite.ecosystem == "python" and suite.working_directory == "."
        for command in suite.commands
        if command.startswith("python -m pytest ")
    ]
    assert len(commands) == 1


@pytest.mark.parametrize(
    ("filename", "text"),
    [
        ("setup.cfg", "[metadata]\nname = pytest-helper\n# [tool:pytest]\n"),
        ("tox.ini", "[tox]\n# [pytest]\n[testenv]\ncommands = python smoke.py\n"),
    ],
)
def test_unrelated_config_is_not_a_pytest_suite(tmp_path: Path, filename: str, text: str) -> None:
    (tmp_path / filename).write_text(text, encoding="utf-8")
    model = build_repo_model(tmp_path)
    assert not any("pytest" in command for suite in model.test_suites for command in suite.commands)


@pytest.mark.parametrize("profile", ["default", "release"])
def test_pytest_ini_order_failure_is_reviewed(
    tmp_path: Path, profile: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    # This project passes as collected in one process. Inheriting CI's -n auto
    # would split its shared state across workers before the order check.
    monkeypatch.delenv("PYTEST_ADDOPTS", raising=False)
    root = tmp_path / "project"
    tests = root / "tests"
    tests.mkdir(parents=True)
    (root / "pytest.ini").write_text("[pytest]\ntestpaths = tests\n", encoding="utf-8")
    (tests / "test_order.py").write_text(
        "state = []\n\n"
        "def test_first():\n    state.append(1)\n\n"
        "def test_second():\n    assert state == [1]\n",
        encoding="utf-8",
    )

    report = attack.build_report(
        root,
        only=["project_checks", "flakiness"],
        profile=profile,
        evidence_dir=tmp_path / "evidence",
    )

    assert report["decision"] == "REVIEW", report["reasons"]
    lanes = {lane["lane"]: lane["status"] for lane in report["lanes"]}
    assert lanes == {"project_checks": "passed", "flakiness": "review"}


@pytest.mark.parametrize(
    ("body", "decision", "status"),
    [
        ("assert False", "NO_SHIP", "failed"),
        ("import pytest; pytest.skip('unavailable')", "NOT_RUN", "not_run"),
    ],
)
def test_the_lane_uses_the_configured_test_layout(
    tmp_path: Path, body: str, decision: str, status: str
) -> None:
    root = tmp_path / "project"
    checks = root / "checks"
    checks.mkdir(parents=True)
    (root / "setup.cfg").write_text(
        "[tool:pytest]\ntestpaths = checks\npython_files = check_*.py\n", encoding="utf-8"
    )
    (checks / "check_math.py").write_text(f"def test_math():\n    {body}\n", encoding="utf-8")
    report = attack.build_report(root, only=["flakiness"], evidence_dir=tmp_path / "evidence")
    assert report["decision"] == decision
    assert [lane["status"] for lane in report["lanes"]] == [status]
