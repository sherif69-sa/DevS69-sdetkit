"""The compatibility jobs run the full default suite alongside the 3.12 coverage gate."""

import shlex
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from tests.installed_project import installed_project_env

CI = Path(__file__).resolve().parents[1] / ".github/workflows/ci.yml"
JOBS = yaml.safe_load(CI.read_text(encoding="utf-8"))["jobs"]


def test_full_pytest_matrix_covers_both_other_interpreters() -> None:
    job = JOBS["full-pytest"]
    assert job["strategy"]["matrix"] == {"python-version": ["3.11", "3.13"]}
    assert job["strategy"]["fail-fast"] is False
    assert "${{ matrix.python-version }}" in job["name"]
    assert "if" not in job and not job.get("continue-on-error")
    steps = job["steps"]
    assert not any(step.get("continue-on-error") for step in steps)
    python = next(s for s in steps if s.get("uses", "").startswith("actions/setup-python@"))
    assert python["with"]["python-version"] == "${{ matrix.python-version }}"
    node = next(s for s in steps if s.get("uses", "").startswith("actions/setup-node@"))
    assert node["with"]["node-version"] == "26"


def test_matrix_runs_unfiltered_pytest_and_keeps_each_result() -> None:
    steps = JOBS["full-pytest"]["steps"]
    tests = next(s for s in steps if s.get("id") == "pytest")
    assert "if" not in tests
    commands = [line for s in steps[: steps.index(tests)] for line in s.get("run", "").splitlines()]
    assert "python -m pip install --require-hashes -r locks/dev-test-docs.txt" in commands
    assert "python -m pip install --no-deps --no-build-isolation -e ." in commands
    assert tests["run"] == (
        'python -m pytest -q -rs -n auto --dist loadfile --junitxml="${RUNNER_TEMP}/pytest.xml"'
    )
    report = next(s for s in steps if s.get("uses", "").startswith("actions/upload-artifact@"))
    assert steps.index(report) > steps.index(tests)
    assert "always()" in report["if"]
    assert "${{ matrix.python-version }}" in report["with"]["name"]
    assert report["with"]["path"] == "${{ runner.temp }}/pytest.xml"
    assert report["with"]["if-no-files-found"] == "error"


def test_full_ci_still_measures_coverage_once_on_python_312() -> None:
    full = JOBS["full-ci"]
    assert full["name"] == "Full CI lane"
    python = next(s for s in full["steps"] if s.get("uses", "").startswith("actions/setup-python@"))
    assert python["with"]["python-version"] == "3.12"
    coverage = next(s for s in full["steps"] if s.get("id") == "coverage")
    assert coverage["run"] == "bash quality.sh cov"
    assert coverage["env"]["COV_SCOPE"] == "full"
    assert coverage["env"]["COV_FAIL_UNDER"] == "95"


def _required_cases(job: dict, step_id: str, filename: str) -> list[str]:
    assert "if" not in job and not job.get("continue-on-error")
    steps = job["steps"]
    (run,) = (s for s in steps if s.get("id") == step_id)
    assert "if" not in run and not run.get("continue-on-error")
    command = shlex.split(run["run"])
    path = "${{ runner.temp }}/" + filename
    assert command[:4] == [
        "python",
        "-I",
        "tests/contract/check_required_pytest.py",
        f"--junitxml={path}",
    ]
    (upload,) = (s for s in steps if s.get("with", {}).get("path") == path)
    assert steps.index(upload) > steps.index(run)
    assert upload["uses"].startswith("actions/upload-artifact@")
    assert "always()" in upload["if"]
    assert upload["with"]["if-no-files-found"] == "error"
    return command[4:]


def test_workspace_orders_require_real_cargo_and_mixed_suites() -> None:
    job = JOBS["workspace-orders"]
    assert job["runs-on"] == "ubuntu-latest"
    assert not any(step.get("continue-on-error") for step in job["steps"])
    toolchain = job["env"]["SDETKIT_RUST_SHUFFLE_TOOLCHAIN"]
    field = yaml.safe_load((CI.parent / "field-corpus.yml").read_text(encoding="utf-8"))
    assert toolchain == field["env"]["RUST_SHUFFLE_TOOLCHAIN"]
    assert any(
        'rustup toolchain install "$SDETKIT_RUST_SHUFFLE_TOOLCHAIN"' in step.get("run", "")
        for step in job["steps"]
    )
    for action, option, version in (
        ("setup-node", "node-version", "COMMANDER_NODE_VERSION"),
        ("setup-go", "go-version", "GO_VERSION"),
    ):
        [step] = [s for s in job["steps"] if s.get("uses", "").startswith(f"actions/{action}@")]
        assert step["with"][option] == field["env"][version]
    prefix = "tests/test_cargo_workspace_order.py::test_"
    assert _required_cases(job, "orders", "workspace-orders.xml") == [
        "tests/test_mixed_suite_order.py::test_sibling_failure_and_repair_use_all_three_runners",
        "tests/test_mixed_workspace_suites.py::test_passing_go_and_node_do_not_hide_a_nested_pytest_failure",
        "tests/test_mixed_workspace_suites.py::test_co_located_node_pass_cannot_cover_skipped_python_tests",
        "tests/test_mixed_workspace_suites.py::test_zero_exit_environment_prefixed_node_suite_cannot_hide_its_failure",
        prefix + "python_sibling_preserves_the_whole_cargo_selection[False]",
        prefix + "python_sibling_preserves_the_whole_cargo_selection[True]",
        prefix + "manifest_workspaces_without_a_ci_selection_keep_hidden_members[nested]",
        prefix + "manifest_workspaces_without_a_ci_selection_keep_hidden_members[bom]",
        prefix + "virtual_workspace_runs_every_member_from_its_manifest",
        prefix + "plain_and_whole_workspace_runs_cannot_overwrite_each_other",
        *(
            prefix + f"workspace_member_with_same_named_tests_has_independent_orders[{case}]"
            for case in ("clean", "intermittent", "broken")
        ),
    ]


def test_windows_drive_contract_runs_on_windows_and_keeps_its_report() -> None:
    job = JOBS["windows-drive"]
    assert job["runs-on"] == "windows-latest"
    assert not any(s.get("continue-on-error") for s in job["steps"])
    assert any(
        "python -m pip install --require-hashes -r locks/test-requirements.txt"
        in step.get("run", "").splitlines()
        for step in job["steps"]
    )
    assert _required_cases(job, "drive", "windows-drive.xml") == [
        "tests/test_portable_paths_and_patches.py::test_safe_path_accepts_windows_drive_paths"
    ]


def test_network_contract_names_each_required_case_and_checks_the_tools() -> None:
    job = JOBS["verify-change-action"]
    args = _required_cases(job, "online", "network-cases.xml")
    assert args[:2] == ["-m", "network"]
    assert sorted(args[2:]) == sorted(
        [
            "tests/test_front_door_install_cargo.py::test_a_dependency_the_registry_does_not_have_yet_is_not_run",
            "tests/test_front_door_install_npm.py::test_a_dependency_that_does_not_exist_is_a_blocker",
            "tests/test_ops_server.py::test_server_health_actions",
            "tests/test_ops_server.py::test_server_rejects_invalid_run_id",
            "tests/test_ops_server.py::test_server_rejects_run_workflow_path_with_directories",
            "tests/test_provenance_licenses_online.py::test_the_real_deps_dev_knows_go_ethereums_license",
        ]
    )
    steps = job["steps"]
    before = steps[: next(i for i, s in enumerate(steps) if s.get("id") == "online")]
    assert any(s.get("uses", "").startswith("actions/setup-node@") for s in before)
    for tool in ("cargo", "rustc", "npm"):
        assert any(f"{tool} --version" in s.get("run", "") for s in before)


@pytest.mark.parametrize(
    ("second", "exit_code"),
    [
        ("@pytest.mark.network", 0),
        ("@pytest.mark.network\n@pytest.mark.skip(reason='unavailable')", 1),
        ("", 1),  # pytest exits zero with only the first case selected.
        ("@pytest.mark.network", 3),
    ],
    ids=["all-passed", "skipped", "deselected", "failed-process-with-green-xml"],
)
def test_required_cases_check_real_pytest_results(
    tmp_path: Path, second: str, exit_code: int
) -> None:
    source = tmp_path / "test_sample.py"
    source.write_text(
        "import pytest\n@pytest.mark.network\ndef test_one(): assert 2 + 2 == 4\n"
        f"{second}\ndef test_two(): assert 2 + 3 == 5\n",
        encoding="utf-8",
    )
    (tmp_path / "pytest.ini").write_text("[pytest]\nmarkers = network\n", encoding="utf-8")
    if exit_code == 3:
        (tmp_path / "conftest.py").write_text(
            "def pytest_sessionfinish(session): session.exitstatus = 3\n", encoding="utf-8"
        )
    root = CI.parents[2]
    result = subprocess.run(
        [
            sys.executable,
            str(root / "tests/contract/check_required_pytest.py"),
            "--junitxml=cases.xml",
            "-m",
            "network",
            "test_sample.py::test_one",
            "test_sample.py::test_two",
        ],
        cwd=tmp_path,
        env={**installed_project_env(), "PYTHONPATH": str(root / "src")},
        capture_output=True,
        text=True,
        timeout=60,
    )
    report = tmp_path / "cases.xml"
    assert report.is_file(), result.stderr
    assert result.returncode == exit_code, result.stdout + result.stderr
    if exit_code == 1:
        assert "test_sample::test_two" in result.stderr
    if exit_code == 3:
        assert "2 passed" in result.stdout
    if exit_code == 0:
        original = report.read_bytes()
        again = subprocess.run(
            result.args,
            cwd=tmp_path,
            env={**installed_project_env(), "PYTHONPATH": str(root / "src")},
            capture_output=True,
            text=True,
            timeout=60,
        )
        assert again.returncode == 2 and "fresh report" in again.stderr
        assert report.read_bytes() == original


def test_planted_results_are_checked_in_each_selection_and_archived() -> None:
    for job, mode, filename in [
        ("full-pytest", "default", "pytest.xml"),
        ("verify-change-action", "network", "planted-network.xml"),
    ]:
        steps = JOBS[job]["steps"]
        run = next(
            s for s in steps if f'--junitxml="${{RUNNER_TEMP}}/{filename}"' in s.get("run", "")
        )
        verify = next(s for s in steps if "tests.contract.check_planted_proof" in s.get("run", ""))
        upload = next(
            s for s in steps if s.get("with", {}).get("path") == "${{ runner.temp }}/" + filename
        )
        fresh = steps[steps.index(run) - 1]
        assert (
            fresh["run"]
            == f'test ! -e "$RUNNER_TEMP/{filename}" && test ! -L "$RUNNER_TEMP/{filename}"'
        )
        assert steps.index(run) < steps.index(verify) < steps.index(upload)
        assert "always()" in upload["if"] and upload["with"]["if-no-files-found"] == "error"
        for step in (fresh, run, verify):
            assert "if" not in step and not step.get("continue-on-error")
        assert shlex.split(verify["run"]) == [
            "python",
            "-m",
            "tests.contract.check_planted_proof",
            mode,
            "${RUNNER_TEMP}/" + filename,
        ]
        if mode == "network":
            args = shlex.split(run["run"])
            assert args[args.index("-m", 3) + 1] == "network"
            for module in (
                "verify_change_java",
                "osv",
                "planted_matrix_js",
                "planted_matrix_langs",
            ):
                assert "tests/test_" + module + ".py" in args
