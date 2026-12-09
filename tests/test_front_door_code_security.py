"""The `code_security` lane: `sdetkit security scan` wrapped as a lane (PRODUCT_PLAN.md 2.2).

It runs the scan on the project and reads its findings: an error is a blocker, a warning major,
and info-level findings (debug prints and the like) one minor finding per rule, with a count.
By plan 3.3 a blocker fails the lane and a major finding makes it `review`.

The planted credential is assembled at run time, so this file holds none.
"""

from __future__ import annotations

from pathlib import Path

import pytest

import sdetkit.front_door  # noqa: F401  (registers the built-in lanes)
from sdetkit import lanes as lane
from sdetkit.front_door import code_security
from sdetkit.repo_model import build_repo_model

AWS_KEY = "".join(("AKIA", "Q7XK2MPL", "4ZRW9TBN"))


def _project(root: Path, files: dict[str, str]) -> Path:
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return root.resolve()


def _run(root: Path, tmp_path: Path) -> dict:
    evidence = tmp_path / "evidence"
    evidence.mkdir()
    ctx = lane.LaneContext(root=root, evidence_dir=evidence)
    return dict(code_security.LANE.run(build_repo_model(root), ctx))


@pytest.fixture(autouse=True)
def own_cache(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("SDETKIT_CACHE_DIR", str(tmp_path / "cache"))


def test_it_is_registered_as_code_security() -> None:
    assert lane.LANES["code_security"] is code_security.LANE


def test_a_clean_project_reads_passed(tmp_path: Path) -> None:
    root = _project(tmp_path / "p", {"src/calc.py": "def add(a, b):\n    return a + b\n"})

    record = _run(root, tmp_path)

    assert lane.validate_lane(record, project_root=root) == []
    assert record["status"] == lane.PASSED
    assert record["findings"] == []


def test_a_committed_key_in_any_language_fails_the_lane_at_its_line(tmp_path: Path) -> None:
    root = _project(tmp_path / "p", {"web/config.js": f"// cfg\nconst key = '{AWS_KEY}';\n"})

    record = _run(root, tmp_path)

    assert lane.validate_lane(record, project_root=root) == []
    assert record["status"] == lane.FAILED
    [finding] = record["findings"]
    assert finding["severity"] == "blocker"
    assert finding["location"] == {"file": "web/config.js", "line": 2}
    assert finding["rule_id"] == "security.SEC_SECRET_PATTERN"
    assert "AWS access key" in finding["message"]


def test_a_dangerous_call_is_a_blocker_with_the_scan_s_suggestion(tmp_path: Path) -> None:
    root = _project(
        tmp_path / "p",
        {"app.py": "import subprocess\n\n\ndef run(cmd):\n    subprocess.call(cmd, shell=True)\n"},
    )

    record = _run(root, tmp_path)

    finding = next(f for f in record["findings"] if "SUBPROCESS_SHELL" in f["rule_id"])
    assert finding["severity"] == "blocker"
    assert finding["location"] == {"file": "app.py", "line": 5}
    assert "shell=False" in finding["fix"]
    assert record["status"] == lane.FAILED


def test_info_findings_are_one_minor_finding_per_rule(tmp_path: Path) -> None:
    body = "".join(f"def f{i}():\n    print({i})\n\n\n" for i in range(5))
    root = _project(tmp_path / "p", {"src/pkg/mod.py": body})

    record = _run(root, tmp_path)

    [info] = record["findings"]
    assert info["severity"] == "minor"
    assert info["rule_id"] == "security.SEC_DEBUG_PRINT"
    assert info["message"].startswith("5 info-level findings")
    assert info["evidence"].count("src/pkg/mod.py:") == 5
    assert record["status"] == lane.PASSED


def test_a_scan_that_writes_no_report_reads_not_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _project(tmp_path / "p", {"a.py": "x = 1\n"})
    real = lane.run_tool
    monkeypatch.setattr(
        lane, "run_tool", lambda command, **kwargs: real(["git", "--version"], **kwargs)
    )

    record = _run(root, tmp_path)

    assert record["status"] == lane.LANE_NOT_RUN
    assert "no report" in record["not_run_reason"]
    assert lane.validate_lane(record, project_root=root) == []
