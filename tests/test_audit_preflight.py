"""Check the plan independently of the captured outcomes."""

import json
from pathlib import Path

import pytest

from tests._cli_inprocess import run_cli
from tests.test_engineering_audit import CLI, REV, _copy, _json, _write


def _plan(root: Path, *args: str):
    return run_cli(
        *CLI, "--manifest", "draft.json", "--revision", REV, "--format", "json", *args, cwd=root
    )


def test_preflight_requires_no_results_and_detects_review_drift(tmp_path: Path) -> None:
    root = _copy(tmp_path)
    for name in (
        "base.xml",
        "head.xml",
        "defective.xml",
        "observations.json",
        "mutants.json",
        "runtime.json",
        "current.json",
        "coverage.json",
    ):
        (root / name).unlink()
    result = _plan(root, "--preflight")
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)
    assert report["status"] == "READY_TO_TEST" and not report["release_authorized"]
    assert report["checks"]["scenarios"]["cells"] == 18
    assert report["checks"]["mutations"]["planned"] == 1
    assert report["checks"]["scenarios"]["tests"] == ["cart::discount", "cart::rounding"]
    assert not report["results_evaluated"]


def test_bind_preflight_to_record(tmp_path: Path) -> None:
    root = _copy(tmp_path)
    original = _plan(root, "--preflight")
    assert original.returncode == 0
    sha = json.loads(original.stdout)["plan_sha256"]
    assert _plan(root, "--record", "--expect-plan", sha).returncode == 0
    contract = _json(root / "requirements.json")
    contract["requirements"][0]["expected"][0]["output"]["amount"] = 600
    _write(root / "requirements.json", contract)
    changed = _plan(root, "--record", "--expect-plan", sha)
    assert changed.returncode == 2 and "fingerprints" not in json.loads(changed.stdout)


@pytest.mark.parametrize(
    "fault", ["missing_cell", "mutant", "source", "snapshot", "patch", "wrong_commit", "no_inputs"]
)
def test_preflight_stops_bad_plans_before_execution(tmp_path: Path, fault: str) -> None:
    root = _copy(tmp_path)
    draft = _json(root / "draft.json")
    checks = draft["checks"]
    if fault == "missing_cell":
        contract = _json(root / "requirements.json")
        contract["requirements"][0]["expected"].pop()
        _write(root / "requirements.json", contract)
    if fault == "mutant":
        _write(root / "planned.json", {"mutants": [{"id": "m", "tests": ["lost::case"]}]})
    if fault == "source":
        for folder in ("base", "copy"):
            (root / folder / "tests/test_cart.py").write_text("def test_price(): pass")
    if fault == "snapshot":
        (root / "copy/tests/test_cart.py").unlink()
    if fault == "patch":
        checks["branches"]["diff"] = "selection.txt"
    if fault == "wrong_commit":
        checks["replay"]["attempts"][0]["revision"] = "c" * 40
    if fault == "no_inputs":
        (root / "runner-info.txt").unlink()
    _write(root / "draft.json", draft)
    outcome = _plan(root, "--preflight")
    assert outcome.returncode > 0
    assert json.loads(outcome.stdout)["reasons"]


@pytest.mark.parametrize(
    "fault", ["missing_coverage", "path_escape", "bad_runtime", "same_xml", "overwrite_input"]
)
def test_preflight_rejects_unusable_collection_plan(tmp_path: Path, fault: str) -> None:
    root = _copy(tmp_path)
    draft = _json(root / "draft.json")
    plan = draft["checks"]
    first = plan["replay"]["attempts"][0]
    if fault == "missing_coverage":
        del plan["branches"]["coverage"]
    if fault == "path_escape":
        plan["runtime"]["observations"] = "../other-job.json"
    if fault == "bad_runtime":
        limits = _json(root / "limits.json")
        limits["min_parallel"] = False
        _write(root / "limits.json", limits)
    if fault == "same_xml":
        first["xml"] = plan["replay"]["baseline"]["xml"]
    if fault == "overwrite_input":
        first["xml"] = plan["scenarios"]["contract"]
    _write(root / "draft.json", draft)
    result = _plan(root, "--preflight")
    assert result.returncode == 2
    report = json.loads(result.stdout)
    assert report["status"] == "INCOMPLETE" and report["reasons"]
    assert report["release_authorized"] is False
    if fault == "bad_runtime":
        assert "nonnegative integer" in str(report["reasons"])


@pytest.mark.parametrize("reverse", [True, False])
def test_output_file_cannot_double_as_a_directory(tmp_path: Path, reverse: bool) -> None:
    root = _copy(tmp_path)
    draft = _json(root / "draft.json")
    replay = draft["checks"]["replay"]
    paths = ["future.xml", "future.xml/head.xml"]
    if reverse:
        paths.reverse()
    replay["baseline"]["xml"], replay["attempts"][0]["xml"] = paths
    _write(root / "draft.json", draft)
    result = _plan(root, "--preflight")
    assert result.returncode == 2
    assert "directory" in str(json.loads(result.stdout)["reasons"])


def test_declared_retry_must_have_its_own_destination(tmp_path: Path) -> None:
    root = _copy(tmp_path)
    draft = _json(root / "draft.json")
    attempts = draft["checks"]["replay"]["attempts"]
    attempts.append({**attempts[0], "role": "retry", "id": "retry"})
    _write(root / "draft.json", draft)
    result = _plan(root, "--preflight")
    assert result.returncode == 2
    assert "separate output paths" in str(json.loads(result.stdout)["reasons"])


@pytest.mark.parametrize("destination", ["copy", "selection.txt/new.xml"])
def test_preflight_rejects_incompatible_existing_paths(tmp_path: Path, destination: str) -> None:
    root = _copy(tmp_path)
    draft = _json(root / "draft.json")
    draft["checks"]["replay"]["attempts"][0]["xml"] = destination
    _write(root / "draft.json", draft)
    result = _plan(root, "--preflight")
    assert result.returncode == 2
    assert "parent directories" in str(json.loads(result.stdout)["reasons"])


def test_preflight_rejects_hard_link_to_input(tmp_path: Path) -> None:
    root = _copy(tmp_path)
    draft = _json(root / "draft.json")
    draft["checks"]["replay"]["attempts"][0]["xml"] = "alias.xml"
    (root / "alias.xml").hardlink_to(root / "selection.txt")
    _write(root / "draft.json", draft)
    result = _plan(root, "--preflight")
    assert result.returncode == 2
    assert "separate files" in str(json.loads(result.stdout)["reasons"])
