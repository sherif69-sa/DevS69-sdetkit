"""A language whose test tool is missing did not run; it never lets the matrix PASS (Phase 0.5).

`polyglot` printed PASS when the Python suite passed and Go's tool was not installed.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from sdetkit import test_bootstrap


def _python_and_go(root: Path, *, python_test: str = "def test_ok():\n    assert True is True\n"):
    py = root / "py"
    (py / "tests").mkdir(parents=True)
    (py / "pyproject.toml").write_text(
        '[tool.pytest.ini_options]\ntestpaths = ["tests"]\n', encoding="utf-8"
    )
    (py / "tests" / "test_ok.py").write_text(python_test, encoding="utf-8")
    go = root / "go"
    go.mkdir()
    (go / "go.mod").write_text("module example.com/app\n\ngo 1.21\n", encoding="utf-8")
    (go / "app_test.go").write_text(
        'package app\n\nimport "testing"\n\nfunc TestOk(t *testing.T) {}\n', encoding="utf-8"
    )
    return root


def test_a_python_only_toolchain_on_python_and_go_reads_not_run(tmp_path: Path) -> None:
    root = _python_and_go(tmp_path)
    env = dict(os.environ)
    # Only this interpreter's folder: no go on PATH, whatever the machine has installed.
    env["PATH"] = str(Path(sys.executable).parent)
    out = tmp_path / "matrix.json"
    result = subprocess.run(
        [sys.executable, "-m", "sdetkit", "polyglot", "--root", str(root), "--format", "json"]
        + ["--out", str(out)],
        env=env,
        capture_output=True,
        text=True,
        timeout=600,
    )
    report = json.loads(out.read_text(encoding="utf-8"))
    by_language = {item["language"]: item for item in report["matrix"]}

    assert by_language["python"]["status"] == "PASSED", by_language["python"]["output_tail"]
    assert by_language["go"]["status"] == "NOT_RUN"
    assert by_language["go"]["not_run_reason"]
    assert report["verdict"] == "NOT_RUN"
    assert report["shared_verdict"]["decision"] == "NOT_RUN"
    assert result.returncode != 0


def _run(status: str) -> dict[str, Any]:
    failed = 1 if status == "failed" else 0
    return {
        "exit_code": 1 if failed else 0,
        "duration_seconds": 0.1,
        "counts": {"passed": 1 - failed, "failed": failed, "skipped": 0, "total": 1},
        "output_tail": "",
        "runner_missing": False,
        "timed_out": False,
    }


MISSING_GO = {
    "exit_code": 127,
    "duration_seconds": 0.0,
    "counts": {"passed": 0, "failed": 0, "skipped": 0, "total": 0},
    "output_tail": "go was not found on PATH",
    "runner_missing": True,
    "timed_out": False,
}


@pytest.mark.parametrize(("python", "verdict"), [("passed", "NOT_RUN"), ("failed", "FAIL")])
def test_a_failure_still_wins_over_a_missing_tool(
    tmp_path: Path, python: str, verdict: str
) -> None:
    root = _python_and_go(tmp_path)
    with (
        patch("sdetkit.test_bootstrap._run_python_project", return_value=_run(python)),
        patch("sdetkit.test_bootstrap._run_go_project", return_value=MISSING_GO),
    ):
        report = test_bootstrap.run_polyglot_matrix(root)
        code = test_bootstrap.polyglot_main(["--root", str(root), "--format", "json"])

    assert report["verdict"] == verdict
    assert code == 1
    go = next(item for item in report["matrix"] if item["language"] == "go")
    assert go["status"] == "NOT_RUN"
    assert go["not_run_reason"] == "go was not found on PATH"
    md = test_bootstrap.render_polyglot_markdown(report)
    assert "NOT_RUN" in md
