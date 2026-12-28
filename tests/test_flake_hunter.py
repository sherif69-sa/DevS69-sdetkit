"""Tests for `sdetkit.flake_hunter` and `sdetkit flake-hunter` CLI."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from sdetkit import flake_hunter, mcp_server


@pytest.fixture(autouse=True)
def _clean_pytest_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("PYTEST_ADDOPTS", raising=False)


def test_compute_stats_handles_empty_and_populated() -> None:
    empty = flake_hunter._compute_stats([])
    assert empty == {"min": 0.0, "max": 0.0, "mean": 0.0, "stddev": 0.0}

    single = flake_hunter._compute_stats([1.5])
    assert single == {"min": 1.5, "max": 1.5, "mean": 1.5, "stddev": 0.0}

    multi = flake_hunter._compute_stats([1.0, 2.0, 3.0])
    assert multi["min"] == 1.0
    assert multi["max"] == 3.0
    assert multi["mean"] == 2.0
    assert multi["stddev"] > 0.0


def test_classify_cause_detects_patterns() -> None:
    assert flake_hunter._classify_cause("Connection timed out after 5000ms") == "TIMING_RACE"
    assert flake_hunter._classify_cause("asyncio.exceptions.TimeoutError") == "TIMING_RACE"
    assert flake_hunter._classify_cause("FileExistsError: already exists") == "STATE_POLLUTION"
    assert flake_hunter._classify_cause("AssertionError: 1 != 2") == "UNKNOWN"


def test_extract_failures_from_pytest_output() -> None:
    stdout = (
        "FAILED tests/test_api.py::test_connection - AssertionError\n"
        "ERROR tests/test_db.py::test_init - OperationalError\n"
    )
    found = flake_hunter._extract_failures(stdout, "")
    assert found == [
        "tests/test_api.py::test_connection",
        "tests/test_db.py::test_init",
    ]


def test_render_markdown_verdicts() -> None:
    det_md = flake_hunter.render_markdown(
        {
            "verdict": "deterministic",
            "target": "tests/test_calc.py",
            "runs_completed": 5,
            "passed_runs": 5,
            "failed_runs": 0,
            "flake_rate": 0.0,
            "duration_stats": {"min": 0.1, "max": 0.2, "mean": 0.15, "stddev": 0.03},
        }
    )
    assert "DETERMINISTIC PASS" in det_md
    assert "0.0%" in det_md

    flaky_md = flake_hunter.render_markdown(
        {
            "verdict": "flaky",
            "target": "tests/test_calc.py",
            "runs_completed": 5,
            "passed_runs": 3,
            "failed_runs": 2,
            "flake_rate": 40.0,
            "duration_stats": {"min": 0.1, "max": 0.5, "mean": 0.25, "stddev": 0.1},
            "flaky_tests": ["tests/test_calc.py::test_race"],
            "failures": [
                {
                    "run": 2,
                    "cause": "TIMING_RACE",
                    "error_snippet": "Timed out waiting for response",
                }
            ],
        }
    )
    assert "FLAKY (PROVEN NON-DETERMINISTIC)" in flaky_md
    assert "40.0%" in flaky_md
    assert "tests/test_calc.py::test_race" in flaky_md
    assert "TIMING_RACE" in flaky_md


def test_hunt_flakes_deterministic(tmp_path: Path) -> None:
    test_file = tmp_path / "test_ok.py"
    test_file.write_text("def test_pure(): assert 2 + 2 == 4\n", encoding="utf-8")

    result = flake_hunter.hunt_flakes(
        root=tmp_path,
        target=test_file,
        runs=3,
        shuffle=True,
    )
    assert result["ok"] is True
    assert result["verdict"] == "deterministic"
    assert result["runs_completed"] == 3
    assert result["passed_runs"] == 3
    assert result["failed_runs"] == 0
    assert result["flake_rate"] == 0.0


def test_hunt_flakes_proven_flaky(tmp_path: Path) -> None:
    # A test that toggles state in a temporary counter file to simulate a flaky test
    counter_file = tmp_path / "counter.txt"
    test_code = (
        "from pathlib import Path\n"
        f"p = Path({repr(str(counter_file))})\n"
        "def test_flaky():\n"
        "    count = int(p.read_text()) if p.is_file() else 0\n"
        "    p.write_text(str(count + 1))\n"
        "    # Fails on even iterations, passes on odd iterations\n"
        "    assert count % 2 == 0\n"
    )
    test_file = tmp_path / "test_flaky.py"
    test_file.write_text(test_code, encoding="utf-8")

    result = flake_hunter.hunt_flakes(
        root=tmp_path,
        target=test_file,
        runs=4,
        shuffle=False,
    )
    assert result["ok"] is False
    assert result["verdict"] == "flaky"
    assert result["passed_runs"] > 0
    assert result["failed_runs"] > 0
    assert 0.0 < result["flake_rate"] < 100.0
    assert len(result["flaky_tests"]) > 0


def test_hunt_flakes_consistently_broken(tmp_path: Path) -> None:
    test_file = tmp_path / "test_broken.py"
    test_file.write_text("def test_fail(): assert False\n", encoding="utf-8")

    result = flake_hunter.hunt_flakes(
        root=tmp_path,
        target=test_file,
        runs=3,
    )
    assert result["ok"] is False
    assert result["verdict"] == "broken"
    assert result["passed_runs"] == 0
    assert result["failed_runs"] == 3
    assert result["flake_rate"] == 100.0


def test_cli_main_with_json_and_out(tmp_path: Path) -> None:
    test_file = tmp_path / "test_sample.py"
    test_file.write_text("def test_ok(): pass\n", encoding="utf-8")
    out_file = tmp_path / "flake_report.json"

    rc = flake_hunter.main(
        [
            str(test_file),
            "--repo-root",
            str(tmp_path),
            "--runs",
            "2",
            "--format",
            "json",
            "--out",
            str(out_file),
        ]
    )
    assert rc == 0
    assert out_file.is_file()
    data = json.loads(out_file.read_text(encoding="utf-8"))
    assert data["verdict"] == "deterministic"
    assert data["runs_completed"] == 2


def test_mcp_hunt_flakes_tool(tmp_path: Path) -> None:
    test_file = tmp_path / "test_simple.py"
    test_file.write_text("def test_add(): assert 1 + 1 == 2\n", encoding="utf-8")

    tool_res = mcp_server.hunt_flakes_tool(
        {"repo_root": str(tmp_path), "target": str(test_file), "runs": 2},
        cwd=tmp_path,
        timeout=30,
    )
    assert tool_res["error"] is False
    assert tool_res["structured"]["verdict"] == "deterministic"
    assert "DETERMINISTIC PASS" in tool_res["text"]


def test_mcp_hunt_flakes_tool_invalid_runs(tmp_path: Path) -> None:
    with pytest.raises(mcp_server.ToolError, match="runs must be an integer between 2 and 100"):
        mcp_server.hunt_flakes_tool(
            {"repo_root": str(tmp_path), "runs": 1},
            cwd=tmp_path,
            timeout=30,
        )


def test_flake_hunter_mock_purity_integration(tmp_path: Path) -> None:
    from sdetkit.flake_hunter import audit_mock_purity, verify_mocks_main

    test_file = tmp_path / "test_sample.py"
    test_file.write_text(
        "from unittest.mock import Mock\n\ndef test_fn():\n    m = Mock(spec=list)\n    m.append(1)\n    m.append.assert_called_once_with(1)\n",
        encoding="utf-8",
    )
    report = audit_mock_purity(tmp_path, targets=[str(test_file)])
    assert report["ok"] is True
    assert report["verdict"] == "PASS"

    rc = verify_mocks_main(["--repo-root", str(tmp_path), "--format", "json"])
    assert rc == 0


_ORDER_DEPENDENT = (
    "STATE = {'ready': False}\n\n\n"
    "def test_setup():\n    STATE['ready'] = True\n\n\n"
    "def test_uses_setup():\n    assert STATE['ready']\n"
)


def test_shuffling_reorders_the_tests_so_an_order_dependent_test_is_flaky(
    tmp_path: Path,
) -> None:
    # `test_uses_setup` passes only after `test_setup`: varying the hash seed alone never finds it.
    test_file = tmp_path / "test_order.py"
    test_file.write_text(_ORDER_DEPENDENT, encoding="utf-8")

    result = flake_hunter.hunt_flakes(root=tmp_path, target=test_file, runs=8, seed=7)

    assert result["verdict"] == "flaky", result["reasons"]
    assert result["flaky_tests"] == ["test_order.py::test_uses_setup"]
    orders = [run["order"] for run in result["runs"]]
    assert orders[:2] == [None, "reversed"]
    assert all(order.startswith("shuffled:") for order in orders[2:])
    # As collected it passes; reversed puts `test_uses_setup` first, and it fails.
    assert [run["passed"] for run in result["runs"][:2]] == [True, False]


def test_without_shuffling_the_order_dependent_test_passes(tmp_path: Path) -> None:
    test_file = tmp_path / "test_order.py"
    test_file.write_text(_ORDER_DEPENDENT, encoding="utf-8")

    result = flake_hunter.hunt_flakes(root=tmp_path, target=test_file, runs=3, shuffle=False)

    assert result["verdict"] == "deterministic"
    assert all(run["order"] is None for run in result["runs"])


def test_a_run_that_times_out_is_neither_a_pass_nor_a_failure(tmp_path: Path) -> None:
    # Before, a timeout counted as a failure: a slow suite read as flaky or broken. Run 1, as
    # collected, is what every other order is compared with: when it does not finish, the hunt
    # stops there instead of waiting out every other run too.
    test_file = tmp_path / "test_slow.py"
    test_file.write_text(
        "import time\n\n\ndef test_slow():\n    time.sleep(30)\n", encoding="utf-8"
    )

    result = flake_hunter.hunt_flakes(root=tmp_path, target=test_file, runs=3, timeout=1)

    assert result["verdict"] == "not_run"
    assert [run["run"] for run in result["runs"]] == [1]
    assert result["runs"][0]["timed_out"] is True
    assert result["timed_out_runs"] == 1
    assert result["reason"].startswith("run 1 (as collected) did not finish within 1 s")
    assert result["failures"] == []


# Waits for an event only the other test sets: as collected it finishes at once; reversed, the
# waiting test runs first and blocks until the run is stopped.
_HANGS_REVERSED = (
    "import threading\n\nREADY = threading.Event()\n\n\n"
    "def test_sets_up():\n    READY.set()\n\n\n"
    "def test_waits_for_it():\n    assert READY.wait(timeout=300)\n"
)
# Run 1 must finish well inside it, on a slow machine too; the reversed run waits it out.
_HANG_TIMEOUT = 10


def test_a_suite_that_hangs_in_another_order_is_a_finding_never_deterministic(
    tmp_path: Path,
) -> None:
    # Before, the reversed run that did not finish was "not counted" and the hunt read
    # deterministic, ok, exit 0.
    test_file = tmp_path / "test_wait.py"
    test_file.write_text(_HANGS_REVERSED, encoding="utf-8")

    result = flake_hunter.hunt_flakes(
        root=tmp_path, target=test_file, runs=2, timeout=_HANG_TIMEOUT
    )

    assert result["verdict"] == "flaky", result["reasons"]
    assert (result["ok"], result["flaky_tests"], result["flake_rate"]) == (False, [], 50.0)
    first, second = result["runs"]
    assert first["passed"] is True and "timed_out" not in first
    assert (second["order"], second["timed_out"]) == ("reversed", True)
    assert result["reasons"][-1].startswith(
        f"run 2 (reversed) did not finish within {_HANG_TIMEOUT} s, while run 1 (as collected) "
        "finished in "
    )
    assert not any("not counted" in reason for reason in result["reasons"])
    rendered = flake_hunter.render_markdown(result)
    assert "FLAKY" in rendered and "- **Run #2** (reversed): stopped after " in rendered


def test_a_hunt_whose_budget_ran_out_is_not_deterministic(tmp_path: Path) -> None:
    # Every run that ran passed, but the budget ended the hunt before its planned orders.
    test_file = tmp_path / "test_slow.py"
    test_file.write_text("import time\n\n\ndef test_slow():\n    time.sleep(1)\n", encoding="utf-8")

    result = flake_hunter.hunt_flakes(
        root=tmp_path, target=test_file, runs=3, timeout=60, max_seconds=0.5
    )

    assert result["verdict"] == "not_run"
    assert (result["passed_runs"], result["runs_planned"]) == (1, 3)
    assert result["reason"] == (
        "the 0.5-s budget ran out after 1 of 3 runs: every run that ran passed, the other "
        "orders were not run"
    )
