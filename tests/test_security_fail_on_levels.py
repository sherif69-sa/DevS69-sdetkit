"""Each `security --fail-on` threshold fails on the finding levels it names."""

from __future__ import annotations

from pathlib import Path

import pytest

import sdetkit.cli as cli


def _scan(root: Path, fail_on: str) -> int:
    return cli.main(
        ["security", "scan", "--root", str(root), "--format", "json", "--fail-on", fail_on]
    )


@pytest.fixture
def repo_with_an_error(tmp_path: Path) -> Path:
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "app.py").write_text('value = eval("1+1")\n', encoding="utf-8")
    return tmp_path


@pytest.fixture
def repo_with_a_warning(tmp_path: Path) -> Path:
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "app.py").write_text(
        'import hashlib\n\ndigest = hashlib.md5(b"x").hexdigest()\n', encoding="utf-8"
    )
    return tmp_path


@pytest.mark.parametrize("fail_on", ["low", "medium", "high", "critical", "warn", "error"])
def test_an_error_finding_fails_every_threshold(
    repo_with_an_error: Path, capsys: pytest.CaptureFixture[str], fail_on: str
) -> None:
    assert _scan(repo_with_an_error, fail_on) == 1
    capsys.readouterr()


def test_none_never_fails(repo_with_an_error: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert _scan(repo_with_an_error, "none") == 0
    capsys.readouterr()


@pytest.mark.parametrize(
    ("fail_on", "rc"),
    [("low", 1), ("medium", 1), ("warn", 1), ("high", 0), ("error", 0), ("critical", 0)],
)
def test_a_warning_fails_only_the_lower_thresholds(
    repo_with_a_warning: Path, capsys: pytest.CaptureFixture[str], fail_on: str, rc: int
) -> None:
    assert _scan(repo_with_a_warning, fail_on) == rc
    capsys.readouterr()
