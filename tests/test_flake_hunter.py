"""Tests for `sdetkit.flake_hunter` and `sdetkit flake-hunter` CLI."""

from __future__ import annotations

import json
import os
import shlex
from pathlib import Path

import pytest

from sdetkit import flake_hunter, mcp_server
from sdetkit.flake_hunter import hunt
from sdetkit.state_dir import project_state_dir
from tests import flake_plugins


@pytest.fixture(autouse=True)
def _clean_pytest_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("PYTEST_ADDOPTS", raising=False)
    monkeypatch.delenv("PYTEST_PLUGINS", raising=False)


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


# flake-hunter runs the project's tests the way the project, and gate fast, runs them: the
# project's interpreter and pytest options, and the environment its test script exports. It
# leaves out only what would schedule, stop, rerun or reorder the tests behind its back.


def _project(root: Path, files: dict[str, str]) -> Path:
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return root


def _addopts(options: str) -> str:
    return f"[tool.pytest.ini_options]\naddopts = {json.dumps(options)}\n"


_SCRIPT = '#!/usr/bin/env bash\nset -e\n{exports}pytest "$@"\n'
# Passes on the 1st, 3rd, 5th... call: a run that fails it once sees it pass when run again.
_FLIP = (
    "from pathlib import Path\n\n"
    "CALLS = Path(__file__).with_name('calls.txt')\n\n\n"
    "def test_flip():\n"
    "    calls = int(CALLS.read_text()) if CALLS.is_file() else 0\n"
    "    CALLS.write_text(str(calls + 1))\n"
    "    assert calls % 2 == 0\n"
)


def test_the_projects_addopts_keep_its_slow_tests_deselected(tmp_path: Path) -> None:
    # click deselects 52 minutes of stress tests in its addopts; `-o addopts=` brought them
    # back, and every run timed out.
    root = _project(
        tmp_path,
        {
            "pyproject.toml": _addopts("-m 'not stress'") + 'markers = ["stress: slow tests"]\n',
            "tests/test_app.py": "import time\n\nimport pytest\n\n\n"
            "def test_fast():\n    assert True\n\n\n"
            "@pytest.mark.stress\ndef test_stress():\n    time.sleep(30)\n",
        },
    )

    result = flake_hunter.hunt_flakes(root, runs=2, timeout=10)

    assert result["verdict"] == "deterministic", result["reasons"]
    assert [(run["selected"], run["deselected"]) for run in result["runs"]] == [(1, 1), (1, 1)]


def test_a_suite_that_needs_the_projects_import_mode_still_collects(tmp_path: Path) -> None:
    # Two test files with one name, in folders without __init__.py: only importlib imports both.
    same = "def test_same():\n    assert True\n"
    root = _project(
        tmp_path,
        {
            "pyproject.toml": _addopts("--import-mode=importlib"),
            "tests/unit/test_same.py": same,
            "tests/functional/test_same.py": same,
        },
    )

    result = flake_hunter.hunt_flakes(root, runs=2)

    assert result["verdict"] == "deterministic", result["reasons"]
    assert [run["selected"] for run in result["runs"]] == [2, 2]


def test_the_test_scripts_environment_is_applied_to_every_run(tmp_path: Path) -> None:
    # typer's scripts/test.sh exports TERMINAL_WIDTH and _TYPER_FORCE_DISABLE_TERMINAL; without
    # them typer's tests failed in all 5 runs, while gate fast, which applies them, passed.
    root = _project(
        tmp_path,
        {
            "scripts/test.sh": _SCRIPT.format(
                exports="export SYNTH_OUTPUT=plain\nexport PYTHONHASHSEED=0\n"
            ),
            "tests/test_output.py": "import os\nfrom pathlib import Path\n\n\n"
            "def test_plain_output():\n"
            "    seeds = Path(__file__).with_name('seeds.txt')\n"
            "    with seeds.open('a', encoding='utf-8') as log:\n"
            "        log.write(os.environ['PYTHONHASHSEED'] + '\\n')\n"
            "    assert os.environ.get('SYNTH_OUTPUT') == 'plain'\n",
        },
    )

    result = flake_hunter.hunt_flakes(root, runs=2)

    assert result["verdict"] == "deterministic", result["reasons"]
    assert result["pytest"]["env_from"] == "scripts/test.sh"
    assert result["pytest"]["env"] == ["PYTHONHASHSEED", "SYNTH_OUTPUT"]
    # Each run keeps its own hash seed: the script's PYTHONHASHSEED=0 does not replace it.
    seeds = (root / "tests" / "seeds.txt").read_text(encoding="utf-8").split()
    assert seeds == [str(run["seed"]) for run in result["runs"]]


def test_an_export_the_shell_would_compute_is_not_applied(tmp_path: Path) -> None:
    root = _project(
        tmp_path,
        {
            "scripts/test.sh": _SCRIPT.format(exports="export SYNTH_OUTPUT=$PLAIN\n"),
            "tests/test_output.py": "import os\n\n\n"
            "def test_plain_output():\n    assert os.environ.get('SYNTH_OUTPUT') == 'plain'\n",
        },
    )

    result = flake_hunter.hunt_flakes(root, runs=2)

    assert result["pytest"]["env"] == []
    assert result["verdict"] != "deterministic"
    assert result["failed_runs"] == 2


def test_a_test_that_fails_with_the_scripts_environment_still_fails(tmp_path: Path) -> None:
    root = _project(
        tmp_path,
        {
            "scripts/test.sh": _SCRIPT.format(exports="export SYNTH_OUTPUT=plain\n"),
            "tests/test_output.py": "import os\n\n\n"
            "def test_rich_output():\n    assert os.environ.get('SYNTH_OUTPUT') == 'rich'\n",
        },
    )

    result = flake_hunter.hunt_flakes(root, runs=2)

    assert result["verdict"] != "deterministic"
    assert result["failed_runs"] == 2
    assert result["flaky_tests"] == []


def test_options_that_select_no_test_read_not_run(tmp_path: Path) -> None:
    # Before, pytest's exit code 5 (no test collected) counted as a failed run.
    root = _project(
        tmp_path,
        {
            "pyproject.toml": _addopts("-m slow") + 'markers = ["slow: slow tests"]\n',
            "tests/test_app.py": "def test_fast():\n    assert True\n",
        },
    )

    result = flake_hunter.hunt_flakes(root, runs=2)

    assert result["verdict"] == "not_run"
    assert result["reason"] == "no test ran: the pytest options deselected 1 test and selected none"


def test_a_suite_whose_tests_all_skip_is_not_a_pass(tmp_path: Path) -> None:
    # pytest exits 0 when every test skips: before, every run counted as a pass.
    root = _project(
        tmp_path,
        {
            "tests/test_app.py": "import pytest\n\n\n"
            "@pytest.mark.skip(reason='not on this platform')\n"
            "def test_fast():\n    assert True\n",
        },
    )

    result = flake_hunter.hunt_flakes(root, runs=2)

    assert result["verdict"] == "not_run"
    assert result["reason"] == "no test ran: pytest selected 1 test and none passed or failed"


# The guards: options and plugins that would run the tests in other orders than flake-hunter
# claims, or rerun a failing test until it passes, never turn a flaky test into a pass.


def test_xdist_in_the_projects_addopts_does_not_hide_an_order_dependent_test(
    tmp_path: Path,
) -> None:
    root = _project(
        tmp_path,
        {"pyproject.toml": _addopts("-n 2 --dist load"), "test_order.py": _ORDER_DEPENDENT},
    )

    result = flake_hunter.hunt_flakes(root, runs=2)

    assert result["verdict"] == "flaky", result["reasons"]
    assert result["flaky_tests"] == ["test_order.py::test_uses_setup"]
    assert [run["passed"] for run in result["runs"]] == [True, False]
    assert result["runs"][0]["removed_options"] == ["-n", "2", "--dist", "load"]


_LOGGED_ORDER = (
    "from pathlib import Path\n\nimport pytest\n\n"
    "LOG = Path(__file__).with_name('order.log')\n\n\n"
    "@pytest.fixture(autouse=True)\n"
    "def _log_order(request):\n"
    "    with LOG.open('a', encoding='utf-8') as log:\n"
    "        log.write(request.node.name + '\\n')\n"
)
_SIX = (
    "STATE = {'ready': False}\n\n\n"
    "def test_a():\n    pass\n\n\n"
    "def test_b():\n    pass\n\n\n"
    "def test_setup():\n    STATE['ready'] = True\n\n\n"
    "def test_uses_setup():\n    assert STATE['ready']\n\n\n"
    "def test_c():\n    pass\n\n\n"
    "def test_d():\n    pass\n"
)
_SIX_COLLECTED = ["test_a", "test_b", "test_setup", "test_uses_setup", "test_c", "test_d"]


def test_pytest_randomly_installed_does_not_reorder_the_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PYTHONPATH", str(flake_plugins.install_randomly(tmp_path / "site")))
    root = _project(
        tmp_path / "app",
        {
            "pyproject.toml": _addopts("-p randomly --randomly-seed=12345"),
            "conftest.py": _LOGGED_ORDER,
            "test_order.py": _SIX,
        },
    )

    result = flake_hunter.hunt_flakes(root, runs=2)

    assert result["verdict"] == "flaky", result["reasons"]
    assert result["flaky_tests"] == ["test_order.py::test_uses_setup"]
    # Run 1 in the order pytest collected the tests, run 2 reversed, as the report says.
    ran = (root / "order.log").read_text(encoding="utf-8").split()
    assert ran == _SIX_COLLECTED + _SIX_COLLECTED[::-1]
    assert result["runs"][0]["removed_options"] == ["-p", "randomly", "--randomly-seed=12345"]


def test_a_project_that_requires_pytest_randomly_still_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # `required_plugins` lists it: with `-p no:randomly`, pytest stopped every run with "Missing
    # required plugins", and a healthy suite read as failing in every run.
    monkeypatch.setenv("PYTHONPATH", str(flake_plugins.install_randomly(tmp_path / "site")))
    root = _project(
        tmp_path / "app",
        {
            "pyproject.toml": '[tool.pytest.ini_options]\nrequired_plugins = ["fake-randomly"]\n',
            "conftest.py": _LOGGED_ORDER,
            "test_order.py": _SIX,
        },
    )

    result = flake_hunter.hunt_flakes(root, runs=2)

    assert result["verdict"] == "flaky", result["reasons"]
    assert result["flaky_tests"] == ["test_order.py::test_uses_setup"]
    ran = (root / "order.log").read_text(encoding="utf-8").split()
    assert ran == _SIX_COLLECTED + _SIX_COLLECTED[::-1]


def test_reruns_in_the_projects_addopts_do_not_hide_a_flaky_test(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PYTHONPATH", str(flake_plugins.install_rerunfailures(tmp_path / "site")))
    root = _project(
        tmp_path / "app",
        {
            "pyproject.toml": _addopts("--reruns 3 --reruns-delay 0"),
            "test_order.py": _ORDER_DEPENDENT,
            "test_flip.py": _FLIP,
        },
    )

    result = flake_hunter.hunt_flakes(root, runs=2)

    assert result["verdict"] == "flaky", result["reasons"]
    assert result["flaky_tests"] == ["test_flip.py::test_flip", "test_order.py::test_uses_setup"]
    assert [run["passed"] for run in result["runs"]] == [True, False]
    assert result["runs"][0]["removed_options"] == ["--reruns", "3", "--reruns-delay", "0"]


def test_options_the_test_script_exports_in_pytest_addopts_are_neutralized(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PYTHONPATH", str(flake_plugins.install_rerunfailures(tmp_path / "site")))
    root = _project(
        tmp_path / "app",
        {
            "scripts/test.sh": _SCRIPT.format(exports='export PYTEST_ADDOPTS="-n 2 --reruns 2"\n'),
            "test_order.py": _ORDER_DEPENDENT,
            "test_flip.py": _FLIP,
        },
    )

    result = flake_hunter.hunt_flakes(root, runs=2)

    assert result["pytest"]["env"] == ["PYTEST_ADDOPTS"]
    assert result["verdict"] == "flaky", result["reasons"]
    assert result["flaky_tests"] == ["test_flip.py::test_flip", "test_order.py::test_uses_setup"]
    assert result["runs"][0]["removed_options"] == ["-n", "2", "--reruns", "2"]


def test_a_flaky_marker_that_reruns_a_failing_test_does_not_hide_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # pytest-rerunfailures honours @pytest.mark.flaky(reruns=N) whenever it is installed: the
    # rerun passed, and the run read as a pass.
    monkeypatch.setenv("PYTHONPATH", str(flake_plugins.install_rerunfailures(tmp_path / "site")))
    root = _project(
        tmp_path / "app",
        {
            "test_flip.py": _FLIP.replace(
                "\n\ndef test_flip",
                "\nimport pytest\n\n\n@pytest.mark.flaky(reruns=3)\ndef test_flip",
            )
        },
    )

    result = flake_hunter.hunt_flakes(root, runs=2)

    assert result["verdict"] == "flaky", result["reasons"]
    assert result["flaky_tests"] == ["test_flip.py::test_flip"]
    assert [run["passed"] for run in result["runs"]] == [True, False]
    assert result["runs"][1]["hidden_by_rerun"] == ["test_flip.py::test_flip"]
    assert "hidden_by_rerun" not in result["runs"][0]


def test_an_expected_failure_is_not_counted_as_a_hidden_failure(tmp_path: Path) -> None:
    # A failed report that pytest then reads as an expected failure is no failure: only a
    # failure a rerun plugin hid is.
    root = _project(
        tmp_path,
        {
            "test_known.py": "import pytest\n\n\n"
            "@pytest.mark.xfail(reason='known')\n"
            "def test_known_bug():\n    raise AssertionError('still broken')\n\n\n"
            "def test_ok():\n    pass\n",
        },
    )

    result = flake_hunter.hunt_flakes(root, runs=2)

    assert result["verdict"] == "deterministic", result["reasons"]
    assert all("hidden_by_rerun" not in run for run in result["runs"])


def test_a_plugin_that_reruns_ahead_of_flake_hunters_does_not_hide_a_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Named with -p in addopts, the plugin loads before flake-hunter's: its makereport wrapper
    # runs inside flake-hunter's and turns the failed report into a pass, logging nothing.
    monkeypatch.setenv("PYTHONPATH", str(flake_plugins.install_retry(tmp_path / "site")))
    root = _project(
        tmp_path / "app",
        {
            "pyproject.toml": _addopts("-p retry"),
            "test_flip.py": _FLIP.replace(
                "\n\ndef test_flip",
                "\nimport pytest\n\n\n@pytest.mark.flaky(retries=3)\ndef test_flip",
            ),
        },
    )

    result = flake_hunter.hunt_flakes(root, runs=2)

    assert result["verdict"] == "flaky", result["reasons"]
    assert result["flaky_tests"] == ["test_flip.py::test_flip"]
    assert [run["passed"] for run in result["runs"]] == [True, False]
    assert result["runs"][1]["hidden_by_rerun"] == ["test_flip.py::test_flip"]


# A hook of the project's that turns a known failure into an expected failure, or a failure it
# cannot help (no network) into a skip: the project's own run reads it so, and nothing hid a
# flaky test. One that turns a failure into a pass hides it.
_REPORT_HOOK = (
    "import pytest\n\n\n"
    "@pytest.hookimpl(hookwrapper=True)\n"
    "def pytest_runtest_makereport(item, call):\n"
    "    outcome = yield\n"
    "    report = outcome.get_result()\n"
    "    if report.when != 'call' or not report.failed:\n"
    "        return\n"
    "{change}"
)
_KNOWN_AND_OFFLINE = (
    "def test_known_bug():\n    raise AssertionError('known')\n\n\n"
    "def test_download():\n    raise ConnectionError('no network here')\n\n\n"
    "def test_ok():\n    pass\n"
)


def test_a_failure_the_projects_hook_reads_as_expected_or_skipped_is_not_hidden(
    tmp_path: Path,
) -> None:
    root = _project(
        tmp_path,
        {
            "conftest.py": _REPORT_HOOK.format(
                change="    if item.name == 'test_known_bug':\n"
                "        report.outcome, report.wasxfail = 'skipped', 'known bug'\n"
                "    elif call.excinfo.errisinstance(ConnectionError):\n"
                "        report.outcome = 'skipped'\n"
                "        report.longrepr = (str(item.path), 1, 'Skipped: no network')\n"
            ),
            "test_app.py": _KNOWN_AND_OFFLINE,
        },
    )

    result = flake_hunter.hunt_flakes(root, runs=2)

    assert result["verdict"] == "deterministic", result["reasons"]
    assert all("hidden_by_rerun" not in run for run in result["runs"])


def test_a_failure_the_projects_hook_reports_as_passed_is_a_failure(tmp_path: Path) -> None:
    root = _project(
        tmp_path,
        {
            "conftest.py": _REPORT_HOOK.format(change="    report.outcome = 'passed'\n"),
            "test_app.py": _KNOWN_AND_OFFLINE,
        },
    )

    result = flake_hunter.hunt_flakes(root, runs=2)

    assert result["verdict"] == "broken", result["reasons"]
    assert result["runs"][0]["hidden_by_rerun"] == [
        "test_app.py::test_download",
        "test_app.py::test_known_bug",
    ]


def test_a_run_whose_tests_failed_is_no_pass_when_pytest_exits_0(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # pytest-custom_exit_code's option in addopts: `-o addopts=` used to drop it.
    monkeypatch.setenv("PYTHONPATH", str(flake_plugins.install_custom_exit_code(tmp_path / "site")))
    root = _project(
        tmp_path / "app",
        {
            "pyproject.toml": _addopts("--suppress-tests-failed-exit-code"),
            "test_order.py": _ORDER_DEPENDENT,
        },
    )

    result = flake_hunter.hunt_flakes(root, runs=2)

    assert result["verdict"] == "flaky", result["reasons"]
    assert result["flaky_tests"] == ["test_order.py::test_uses_setup"]
    assert [run["passed"] for run in result["runs"]] == [True, False]


def test_a_conftest_that_makes_every_run_exit_0_does_not_hide_a_failure(tmp_path: Path) -> None:
    root = _project(
        tmp_path,
        {
            "conftest.py": "def pytest_sessionfinish(session):\n    session.exitstatus = 0\n",
            "test_order.py": _ORDER_DEPENDENT,
        },
    )

    result = flake_hunter.hunt_flakes(root, runs=2)

    assert result["verdict"] == "flaky", result["reasons"]
    assert [run["passed"] for run in result["runs"]] == [True, False]


@pytest.mark.parametrize("options", ["-rxXs", "--color=yes", "--no-summary"])
def test_the_projects_report_options_never_hide_which_test_failed(
    tmp_path: Path, options: str
) -> None:
    # httpx-style `-rxXs` leaves failures out of the short summary, `--color=yes` wraps FAILED
    # in colour codes and `--no-summary` drops the summary: the finding named "test suite".
    root = _project(
        tmp_path, {"pyproject.toml": _addopts(options), "test_order.py": _ORDER_DEPENDENT}
    )

    result = flake_hunter.hunt_flakes(root, runs=2)

    assert result["verdict"] == "flaky", result["reasons"]
    assert result["flaky_tests"] == ["test_order.py::test_uses_setup"]
    assert result["runs"][1]["failed_tests"] == ["test_order.py::test_uses_setup"]


def test_a_test_whose_name_is_not_ascii_is_named_as_it_is(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # On Windows the project's interpreter writes to a pipe in the locale's code page (cp1252),
    # not UTF-8: read as UTF-8, `test_cafe` with an acute e came out with a replacement character.
    monkeypatch.delenv("PYTHONIOENCODING", raising=False)
    monkeypatch.delenv("PYTHONUTF8", raising=False)
    name = "test_caf\u00e9"
    root = _project(tmp_path, {"test_order.py": _ORDER_DEPENDENT.replace("test_uses_setup", name)})

    result = flake_hunter.hunt_flakes(root, runs=2)

    assert result["verdict"] == "flaky", result["reasons"]
    assert result["flaky_tests"] == [f"test_order.py::{name}"]


def test_a_plugin_that_shuffles_the_tests_in_every_run_makes_the_order_unknown(
    tmp_path: Path,
) -> None:
    root = _project(
        tmp_path,
        {
            "conftest.py": "import random\n\n\n"
            "def pytest_collection_modifyitems(items):\n    random.shuffle(items)\n",
            "test_order.py": _SIX + "".join(f"\n\ndef test_e{n}():\n    pass\n" for n in range(4)),
        },
    )

    result = flake_hunter.hunt_flakes(root, runs=3)

    assert result["verdict"] == "not_run"
    assert result["reason"].startswith("the test order could not be controlled: run ")
    assert "in another order than in run 1" in result["reason"]


def test_a_run_that_runs_the_tests_in_another_order_than_planned_is_not_counted(
    tmp_path: Path,
) -> None:
    # As pytest-xdist does: the tests run, but not in the order flake-hunter set.
    root = _project(
        tmp_path,
        {
            "conftest.py": "import pytest\n\n\n"
            "@pytest.hookimpl(tryfirst=True)\n"
            "def pytest_runtestloop(session):\n"
            "    for item in reversed(session.items):\n"
            "        item.config.hook.pytest_runtest_protocol(item=item, nextitem=None)\n"
            "    return True\n",
            "test_order.py": _ORDER_DEPENDENT,
        },
    )

    result = flake_hunter.hunt_flakes(root, runs=2)

    assert result["verdict"] == "not_run"
    assert result["reason"] == (
        "the test order could not be controlled: run 1 (as collected) ran the tests in "
        "another order than flake-hunter set"
    )


def test_a_run_that_passes_without_flake_hunters_record_is_not_a_pass(tmp_path: Path) -> None:
    # Exit code 0, but the order plugin never finished: nothing shows which tests ran, or in
    # which order.
    root = _project(
        tmp_path,
        {
            "conftest.py": "import os\n\nimport pytest\n\n\n"
            "@pytest.hookimpl(tryfirst=True)\n"
            "def pytest_sessionfinish(session):\n"
            "    os._exit(0)\n",
            "test_order.py": _ORDER_DEPENDENT,
        },
    )

    result = flake_hunter.hunt_flakes(root, runs=2)

    assert result["verdict"] == "not_run"
    assert result["reason"] == (
        "the test order could not be controlled: run 1 (as collected) passed without the "
        "order plugin"
    )


def test_the_runs_select_the_tests_gate_fast_runs(tmp_path: Path) -> None:
    # gate fast and the project_checks lane run only the files `[tool.sdetkit.gate] pytest_args`
    # names; flake-hunter runs the same command, with its own options after it.
    root = _project(
        tmp_path,
        {
            "pyproject.toml": '[tool.sdetkit.gate]\npytest_args = ["-q", "tests/test_fast.py"]\n',
            "tests/test_fast.py": "def test_fast():\n    pass\n",
            "tests/test_other.py": "def test_other():\n    raise AssertionError('not selected')\n",
        },
    )

    result = flake_hunter.hunt_flakes(root, runs=2)

    assert result["verdict"] == "deterministic", result["reasons"]
    assert result["pytest"]["command"][1:] == [
        "-m", "pytest", "-q", "tests/test_fast.py",
        "-p", "no:randomly", "-o", "required_plugins=", "-p", "_sdetkit_flake_order",
        "--tb=short", "-rfE", "--color=no",
    ]  # fmt: skip
    assert [run["selected"] for run in result["pytest"]["runs"]] == [1, 1]


def test_flake_hunters_options_go_before_a_double_dash_in_the_gates_selection(
    tmp_path: Path,
) -> None:
    # gate fast runs `pytest -q -- tests`; flake-hunter's options after the `--` read as paths
    # ("file or directory not found: -p"), so every run failed: a test that always fails.
    root = _project(
        tmp_path,
        {
            "pyproject.toml": '[tool.sdetkit.gate]\npytest_args = ["-q", "--", "tests"]\n',
            "tests/test_order.py": _ORDER_DEPENDENT,
        },
    )

    result = flake_hunter.hunt_flakes(root, runs=2)

    assert result["verdict"] == "flaky", result["reasons"]
    assert result["flaky_tests"] == ["tests/test_order.py::test_uses_setup"]
    assert result["pytest"]["command"][-2:] == ["--", "tests"]


def test_a_target_names_the_tests_in_place_of_the_gates_selection(tmp_path: Path) -> None:
    root = _project(
        tmp_path,
        {
            "pyproject.toml": '[tool.sdetkit.gate]\npytest_args = ["-q", "tests/test_fast.py"]\n',
            "tests/test_fast.py": "def test_fast():\n    pass\n",
            "tests/test_other.py": "def test_other():\n    raise AssertionError('selected')\n",
        },
    )

    result = flake_hunter.hunt_flakes(root, target="tests/test_other.py", runs=2)

    assert result["verdict"] == "broken", result["reasons"]
    assert result["pytest"]["command"][1:] == [
        "-m", "pytest", "-q",
        "-p", "no:randomly", "-o", "required_plugins=", "-p", "_sdetkit_flake_order",
        "--tb=short", "-rfE", "--color=no", "tests/test_other.py",
    ]  # fmt: skip
    assert [run["selected"] for run in result["pytest"]["runs"]] == [1, 1]


def test_the_scripts_environment_never_replaces_flake_hunters_own(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The caller's own options (sdetkit's CI sets PYTEST_ADDOPTS="-n auto") are not the project's.
    monkeypatch.setenv("PYTEST_ADDOPTS", "-n auto")
    monkeypatch.setenv("PYTEST_XDIST_WORKER", "gw0")

    env = hunt.run_environment(
        {
            "TERMINAL_WIDTH": "3000",
            "PYTHONHASHSEED": "0",
            "PYTHONPATH": "src",
            "PYTEST_PLUGINS": "pytest_rerunfailures, myproject.plugin,pytest_randomly,xdist",
            hunt.ORDER_ENV: "reversed",
        },
        plugin_dir=tmp_path,
        seed=7,
        order=None,
        record=tmp_path / "run-1.json",
    )

    assert env["TERMINAL_WIDTH"] == "3000"
    assert env["PYTHONHASHSEED"] == "7"
    assert env["PYTHONPATH"].split(os.pathsep)[:2] == [str(tmp_path), "src"]
    assert env["PYTEST_PLUGINS"] == "myproject.plugin"
    assert env[hunt.ORDER_ENV] == ""
    assert env[hunt.RECORD_ENV] == str(tmp_path / "run-1.json")
    assert "PYTEST_ADDOPTS" not in env and "PYTEST_XDIST_WORKER" not in env
    # The script's own PYTEST_ADDOPTS stays: the order plugin removes what hides flaky tests.
    scripted = hunt.run_environment(
        {"PYTEST_ADDOPTS": "-m 'not slow'"},
        plugin_dir=tmp_path,
        seed=7,
        order="reversed",
        record=tmp_path / "run-2.json",
    )
    assert scripted["PYTEST_ADDOPTS"] == "-m 'not slow'"
    assert scripted[hunt.ORDER_ENV] == "reversed"


# Replay capsules: written outside the project, and found again by `sdetkit experimental replay`.


def test_a_failing_run_writes_its_capsule_outside_the_project(tmp_path: Path) -> None:
    root = _project(tmp_path / "app", {"tests/test_add.py": "def test_add():\n    assert 1 == 2\n"})

    result = flake_hunter.hunt_flakes(root, runs=2)

    capsule = Path(result["replay_capsule"])
    assert capsule.is_absolute() and capsule.is_file()
    assert capsule.parent == project_state_dir(root) / "capsules"
    assert result["replay_cmd"] == f"sdetkit experimental replay {shlex.quote(str(capsule))}"
    assert not (root / ".sdetkit").exists()


def test_the_capsule_goes_where_capsule_dir_says(tmp_path: Path) -> None:
    root = _project(tmp_path / "app", {"tests/test_add.py": "def test_add():\n    assert 1 == 2\n"})
    out = tmp_path / "evidence" / "capsules"

    rc = flake_hunter.main(
        ["--repo-root", str(root), "--runs", "2", "--capsule-dir", str(out), "--format", "json",
         "--out", str(tmp_path / "flake.json")]
    )  # fmt: skip

    assert rc == 1
    [capsule] = out.glob("cap_*.json")
    payload = json.loads((tmp_path / "flake.json").read_text(encoding="utf-8"))
    assert payload["replay_capsule"] == str(capsule)
    assert not (root / ".sdetkit").exists()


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
