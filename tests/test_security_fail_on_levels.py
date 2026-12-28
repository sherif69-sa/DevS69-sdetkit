"""Each `security --fail-on` threshold fails on the counted findings of the levels it names; a
finding the scan lists and does not count (`counted: false`) fails none of them."""

from __future__ import annotations

import json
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


# --- listed, not counted ------------------------------------------------------------------------


def _check(root: Path, findings: list[dict[str, object]]) -> int:
    """`security check --fail-on low` on a scan JSON holding `findings`, info included."""

    scan = root / "scan.json"
    scan.write_text(json.dumps({"findings": findings}), encoding="utf-8")
    return cli.main(["security", "check", "--root", str(root), "--scan-json", str(scan),
                     "--baseline", str(root / "none.json"), "--include-info",
                     "--fail-on", "low", "--format", "json"])  # fmt: skip


def test_a_counted_info_finding_fails_low_and_a_listed_one_fails_no_threshold(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    printed = tmp_path / "printed"
    (printed / "src").mkdir(parents=True)
    (printed / "src" / "app.py").write_text("def f() -> None:\n    print(1)\n", encoding="utf-8")
    listed = tmp_path / "listed"
    (listed / "src").mkdir(parents=True)
    (listed / "src" / "app.py").write_text("def (:\n", encoding="utf-8")  # does not parse

    assert _scan(printed, "low") == 1
    for fail_on in ("low", "medium", "high", "critical", "warn", "error"):
        assert _scan(listed, fail_on) == 0
    capsys.readouterr()


def test_the_flag_decides_what_is_listed_not_the_rule(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    an_error = {"rule_id": "SEC_DANGEROUS_EVAL", "severity": "error", "path": "src/gen.py",
                "line": 3, "message": "Avoid eval()"}  # fmt: skip
    a_fixture_key = {"rule_id": "SEC_TEST_FIXTURE_KEY", "severity": "info",
                     "path": "tests/certs/server.key", "line": 1, "message": "key"}  # fmt: skip

    # An error the scan marked not counted fails nothing.
    assert _check(tmp_path, [{**an_error, "counted": False}]) == 0
    assert _check(tmp_path, [an_error]) == 1
    # A fixture key from a scan written before the flag existed is counted, as it was then.
    assert _check(tmp_path, [a_fixture_key]) == 1
    assert _check(tmp_path, [{**a_fixture_key, "counted": False}]) == 0
    capsys.readouterr()
