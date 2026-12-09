"""`security scan --history`: a credential deleted from the files is still in every clone.

The scan reads the git history for fixed-shape credentials that a commit added and the working
tree no longer holds, and reports each once, at the commit that added it, without printing it.
The `code_security` lane runs the scan with `--history` (PRODUCT_PLAN.md 3.8).
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

import sdetkit.cli as cli
from sdetkit import lanes as lane
from sdetkit.front_door import code_security

_GIT = ["git", "-c", "user.email=t@example.com", "-c", "user.name=t", "-c", "commit.gpgsign=false"]
# Built from pieces so this file holds no credential of its own.
KEY = "AKIA" + "Q7ZL4M2XW9" + "PN3RKT"
SETTINGS = f'REGION = "eu-west-1"\nACCESS_KEY = "{KEY}"\n'


def _git(root: Path, *args: str) -> str:
    done = subprocess.run([*_GIT, *args], cwd=root, check=True, capture_output=True, text=True)
    return done.stdout.strip()


def _repo(tmp_path: Path, *, delete: bool = True) -> tuple[Path, str]:
    root = tmp_path / "project"
    (root / "src").mkdir(parents=True)
    (root / "src" / "app.py").write_text("x = 1\n", encoding="utf-8")
    _git(root, "init", "-q", "-b", "main")
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "start")
    (root / "src" / "settings.py").write_text(SETTINGS, encoding="utf-8")
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "settings")
    added = _git(root, "rev-parse", "HEAD")
    if delete:
        (root / "src" / "settings.py").write_text('REGION = "eu-west-1"\n', encoding="utf-8")
        _git(root, "commit", "-qam", "drop the key")
    return root, added


def _scan(root: Path, capsys: pytest.CaptureFixture[str], *extra: str) -> list[dict[str, Any]]:
    cli.main(["security", "scan", "--root", str(root), "--format", "json", "--fail-on", "none",
              *extra])  # fmt: skip
    out = capsys.readouterr().out
    assert KEY not in out, "the scan must never print the credential"
    return [f for f in json.loads(out)["findings"] if "SECRET" in f["rule_id"]]


def test_a_deleted_key_is_found_at_the_commit_that_added_it(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root, added = _repo(tmp_path)

    findings = _scan(root, capsys, "--history")

    assert [(f["rule_id"], f["path"], f["line"], f["severity"]) for f in findings] == [
        ("SEC_SECRET_IN_HISTORY", "src/settings.py", 2, "error")
    ]
    assert added[:12] in findings[0]["message"]
    assert "Rotate this credential" in findings[0]["suggestion"]


def test_without_history_the_deleted_key_is_not_read(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root, _ = _repo(tmp_path)

    assert _scan(root, capsys) == []


def test_a_key_still_in_the_file_is_reported_once_by_the_file_scan(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root, _ = _repo(tmp_path, delete=False)

    findings = _scan(root, capsys, "--history")

    assert [(f["rule_id"], f["path"], f["line"]) for f in findings] == [
        ("SEC_SECRET_PATTERN", "src/settings.py", 2)
    ]


def test_a_rotated_key_can_be_allowlisted(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root, _ = _repo(tmp_path)
    allowlist = tmp_path / "allow.json"
    allowlist.write_text(
        json.dumps({"entries": [{"rule_id": "SEC_SECRET_IN_HISTORY", "path": "src/settings.py"}]}),
        encoding="utf-8",
    )

    assert _scan(root, capsys, "--history", "--allowlist", str(allowlist)) == []


def test_outside_a_repository_there_is_no_history_to_read(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / "plain"
    root.mkdir()
    (root / "app.py").write_text("x = 1\n", encoding="utf-8")

    assert _scan(root, capsys, "--history") == []


def test_the_code_security_lane_fails_on_a_key_in_history(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SDETKIT_CACHE_DIR", str(tmp_path / "cache"))
    root, _ = _repo(tmp_path)
    monkeypatch.setattr(lane, "LANES", {code_security.LANE_ID: code_security.LANE})

    record = lane.run_lanes(root).records[0]

    assert record["status"] == "failed"
    rules = [f["rule_id"] for f in record["findings"]]
    assert "security.SEC_SECRET_IN_HISTORY" in rules
    blocker = next(
        f for f in record["findings"] if f["rule_id"] == "security.SEC_SECRET_IN_HISTORY"
    )
    assert blocker["severity"] == "blocker"
    assert "--history" in blocker["verify"]
