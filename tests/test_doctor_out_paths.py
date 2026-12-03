"""`doctor --out` creates the folders it writes into and reports a file it cannot write."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from sdetkit import doctor


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    (root / "pyproject.toml").write_text("[project]\nname='x'\nversion='0.1.0'\n", encoding="utf-8")
    # No subprocess and no network: treatments and the upgrade audit are stubbed.
    monkeypatch.setattr(doctor, "_run", lambda cmd, cwd=None: (0, "", ""))
    monkeypatch.setattr(
        doctor,
        "_check_upgrade_audit",
        lambda _root, **_kwargs: (
            True,
            "ok",
            [],
            [],
            {"packages_audited": 0, "actionable_packages": 0},
        ),
    )
    monkeypatch.chdir(root)
    return root


@pytest.mark.parametrize(
    "args",
    [
        ["--format", "json"],
        ["--format", "md"],
        ["--plan"],
        ["--treat-only"],
        ["--apply-plan", "not-the-plan-id"],
        ["--enterprise-next-pass-only"],
    ],
    ids=["report-json", "report-md", "plan", "treat-only", "apply-plan-mismatch", "next-pass"],
)
def test_out_creates_missing_parent_folders(
    repo: Path, capsys: pytest.CaptureFixture[str], args: list[str]
) -> None:
    doctor.main([*args, "--out", "reports/doctor/out.txt", "--no-workspace"])

    out = repo / "reports" / "doctor" / "out.txt"
    assert out.is_file(), capsys.readouterr().err
    assert out.read_text(encoding="utf-8").strip()


def test_report_written_to_a_new_folder_matches_stdout(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    rc = doctor.main(["--format", "json", "--out", "build/doctor.json", "--no-workspace"])

    captured = capsys.readouterr()
    assert rc == 0, captured.err
    written = json.loads((repo / "build" / "doctor.json").read_text(encoding="utf-8"))
    assert written["score"] == json.loads(captured.out)["score"]


@pytest.mark.parametrize("args", [["--format", "json"], ["--plan"]], ids=["report", "plan"])
def test_out_that_cannot_be_written_is_an_error(
    repo: Path, capsys: pytest.CaptureFixture[str], args: list[str]
) -> None:
    (repo / "taken").mkdir()

    rc = doctor.main([*args, "--out", "taken", "--no-workspace"])

    assert rc == 2
    assert "doctor: cannot write --out:" in capsys.readouterr().err
    assert (repo / "taken").is_dir()
