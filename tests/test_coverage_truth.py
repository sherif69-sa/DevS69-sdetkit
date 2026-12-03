from __future__ import annotations

import importlib.util
import json
import re
import subprocess
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
SCRIPT_PATH = ROOT / "scripts" / "check_coverage_truth.py"
CONTRACT_PATH = ROOT / "docs/contracts/quality-truth-baseline.v1.json"


def _module():
    spec = importlib.util.spec_from_file_location("check_coverage_truth", SCRIPT_PATH)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _coverage(
    path: Path,
    *,
    critical_missing: int = 0,
    whole_percent: float = 87.89,
) -> None:
    contract = json.loads(CONTRACT_PATH.read_text(encoding="utf-8"))
    files = {}
    for critical_path in contract["coverage"]["critical_spine"]["files"]:
        statements = 20
        files[critical_path] = {
            "summary": {
                "covered_lines": statements - critical_missing,
                "num_statements": statements,
            }
        }
    path.write_text(
        json.dumps(
            {
                "files": files,
                "totals": {
                    "covered_lines": 8789,
                    "num_statements": 10000,
                    "percent_covered": whole_percent,
                },
            }
        ),
        encoding="utf-8",
    )


def test_coverage_truth_preserves_critical_and_whole_package_baselines(
    tmp_path: Path,
) -> None:
    coverage_path = tmp_path / "coverage.json"
    _coverage(coverage_path)

    payload = _module().evaluate_coverage_truth(coverage_path, CONTRACT_PATH)

    assert payload["ok"] is True
    assert payload["critical_spine"]["percent"] == 100.0
    assert payload["critical_spine"]["minimum_percent"] == 95.0
    assert payload["whole_package"]["percent"] == 87.89
    assert payload["whole_package"]["baseline_enforced"] is True
    assert payload["whole_package"]["reviewed_baseline_percent"] == 87.89


def test_coverage_truth_rejects_critical_spine_regression(tmp_path: Path) -> None:
    coverage_path = tmp_path / "coverage.json"
    _coverage(coverage_path, critical_missing=2)

    payload = _module().evaluate_coverage_truth(coverage_path, CONTRACT_PATH)

    assert payload["ok"] is False
    assert payload["critical_spine"]["percent"] == 90.0
    assert payload["checks"]["critical_spine_meets_minimum"] is False


def test_coverage_truth_rejects_whole_package_regression(tmp_path: Path) -> None:
    coverage_path = tmp_path / "coverage.json"
    _coverage(coverage_path, whole_percent=87.88)

    payload = _module().evaluate_coverage_truth(coverage_path, CONTRACT_PATH)

    assert payload["ok"] is False
    assert payload["checks"]["whole_package_non_regression"] is False


def test_coverage_truth_rejects_missing_critical_file(tmp_path: Path) -> None:
    coverage_path = tmp_path / "coverage.json"
    _coverage(coverage_path)
    coverage = json.loads(coverage_path.read_text(encoding="utf-8"))
    removed = next(iter(coverage["files"]))
    coverage["files"].pop(removed)
    coverage_path.write_text(json.dumps(coverage), encoding="utf-8")

    payload = _module().evaluate_coverage_truth(coverage_path, CONTRACT_PATH)

    assert payload["ok"] is False
    assert payload["critical_spine"]["missing_files"] == [removed]
    assert payload["checks"]["critical_files_present"] is False


def test_coverage_truth_reads_windows_style_paths(tmp_path: Path) -> None:
    coverage_path = tmp_path / "coverage.json"
    _coverage(coverage_path)
    coverage = json.loads(coverage_path.read_text(encoding="utf-8"))
    coverage["files"] = {
        path.replace("/", "\\"): entry for path, entry in coverage["files"].items()
    }
    coverage_path.write_text(json.dumps(coverage), encoding="utf-8")

    payload = _module().evaluate_coverage_truth(coverage_path, CONTRACT_PATH)

    assert payload["ok"] is True
    assert payload["critical_spine"]["missing_files"] == []
    assert payload["critical_spine"]["percent"] == 100.0


def test_coverage_truth_applies_critical_minimum_override(tmp_path: Path) -> None:
    coverage_path = tmp_path / "coverage.json"
    _coverage(coverage_path, critical_missing=2)

    payload = _module().evaluate_coverage_truth(coverage_path, CONTRACT_PATH, 90.0)

    assert payload["ok"] is True
    assert payload["critical_spine"]["minimum_percent"] == 90.0

    payload = _module().evaluate_coverage_truth(coverage_path, CONTRACT_PATH, 90.01)

    assert payload["ok"] is False
    assert payload["checks"]["critical_spine_meets_minimum"] is False


def test_coverage_truth_cli_exit_code_follows_the_checks(tmp_path: Path) -> None:
    coverage_path = tmp_path / "coverage.json"
    out_path = tmp_path / "check.json"
    _coverage(coverage_path, critical_missing=2)
    base = [
        sys.executable,
        str(SCRIPT_PATH),
        "--coverage",
        str(coverage_path),
        "--contract",
        str(CONTRACT_PATH),
        "--out",
        str(out_path),
    ]

    failed = subprocess.run(base, capture_output=True, text=True, check=False)
    passed = subprocess.run(
        [*base, "--critical-minimum", "90"], capture_output=True, text=True, check=False
    )

    assert failed.returncode == 1
    assert passed.returncode == 0
    assert json.loads(out_path.read_text(encoding="utf-8"))["ok"] is True


def test_ci_full_lane_gates_the_whole_package() -> None:
    contract = json.loads(CONTRACT_PATH.read_text(encoding="utf-8"))
    workflow = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))
    steps = [
        step
        for job in workflow["jobs"].values()
        for step in job.get("steps", [])
        if step.get("id") == "coverage"
    ]

    assert len(steps) == 1
    step = steps[0]
    assert step["run"] == "bash quality.sh cov"
    assert step["env"]["COV_SCOPE"] == "full"
    assert step["env"]["COV_FAIL_UNDER"] == str(
        contract["coverage"]["critical_spine"]["minimum_percent"]
    )

    quality = (ROOT / "quality.sh").read_text(encoding="utf-8")
    full_scope = quality.split('if [[ "$cov_scope" == "full" ]]; then', 1)[1].split("elif", 1)[0]
    assert re.search(r"--cov=sdetkit\s", full_scope)
    assert '--cov-report=json:"$cov_json"' in full_scope
    assert "scripts/check_coverage_truth.py" in full_scope
    assert '--critical-minimum "$cov_fail_under"' in full_scope
    assert contract["coverage"]["whole_package"]["artifact_path"] in full_scope
    assert contract["coverage"]["whole_package"]["check_artifact_path"] in full_scope
