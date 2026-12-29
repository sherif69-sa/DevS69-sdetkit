"""The compatibility jobs run the full default suite alongside the 3.12 coverage gate."""

from pathlib import Path

import yaml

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
