"""Collect real pytest reports, pricing observations and branch data in isolated folders.

The example supplies a simulated worker timeline and a prior finding. The pricing
contract is fixed independently of the implementation and its recorded results.
"""

from __future__ import annotations

import difflib
import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from sdetkit.junit import read_report
from tests._cli_inprocess import run_cli

_EXAMPLE = Path(__file__).parents[1] / "examples/release-review/audit"
_HEAD = """\
def price(channel, amount):
    if amount >= 100:
        return {"active": True, "amount": round(amount * 0.9)}
    return {"active": False, "amount": amount}
"""
_BASE = _HEAD.replace(">=", ">")
_TESTS = """\
import json

import pytest

from cart import price


@pytest.mark.parametrize("channel", ["web", "app"])
@pytest.mark.parametrize("amount, expected", [(99, 99), (100, 90), (101, 91), (150, 135), (0, 0)])
def test_price(request, channel, amount, expected):
    output = price(channel, amount)
    observation = {
        "name": request.node.name,
        "when": {"channel": channel, "amount": amount},
        "output": output,
    }
    with open("observed.jsonl", "a", encoding="utf-8") as stream:
        print(json.dumps(observation), file=stream)
    assert output == {"active": amount >= 100, "amount": expected}
"""


def _python(cwd: Path, *args: str, expected: int = 0) -> int:
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("COVERAGE_", "COV_CORE_", "PYTEST_", "PYTHON"))
    }
    env["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"
    process = subprocess.run(
        [sys.executable, "-B", "-m", *args],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert process.returncode == expected, (process.stdout, process.stderr)
    return process.returncode


def _save(file: Path, data: dict[str, Any]) -> None:
    file.write_text(json.dumps(data), encoding="utf-8")


def _audit(root: Path, revision: str, expected: int) -> dict[str, Any]:
    # Record afresh for each control so a stale fingerprint cannot explain rejection.
    args = ("experimental", "report", "audit", "--revision", revision, "--manifest")
    record = run_cli(*args, "draft.json", "--record", cwd=root)
    assert record.returncode == 0, (record.stdout, record.stderr)
    (root / "audit.json").write_text(record.stdout, encoding="utf-8")
    result = run_cli(*args, "audit.json", "--format", "json", cwd=root)
    assert result.returncode == expected, (result.stdout, result.stderr)
    report: dict[str, Any] = json.loads(result.stdout)
    return report


def _record_grid(root: Path, observations: Path) -> dict[tuple[str, int], str]:
    # Resolve the actual pytest case IDs instead of assuming its classname convention.
    cases = read_report(root / "head.xml").outcomes
    assert len(cases) == 10 and set(cases.values()) == {"passed"}
    names = {key.rsplit("::", 1)[1]: key for key in cases}
    ids = {}
    rows = []
    for line in observations.read_text(encoding="utf-8").splitlines():
        row = json.loads(line)
        when = row["when"]
        ids[when["channel"], when["amount"]] = names[row.pop("name")]
        rows.append({"requirement": "price", **row})
    assert len(rows) == len(set(ids.values())) == 10
    contract = json.loads((root / "requirements.json").read_bytes())
    price = next(rule for rule in contract["requirements"] if rule["id"] == "price")
    for cell in price["expected"]:
        when = cell["when"]
        cell["test"] = ids[when["channel"], when["amount"]]
    _save(root / "requirements.json", {"requirements": [price]})
    _save(root / "observations.json", {"rows": rows})
    return ids


def test_audit_collected_from_live_pytest_and_coverage(tmp_path: Path) -> None:
    coverage = pytest.importorskip("coverage")
    root = tmp_path / "audit"
    shutil.copytree(_EXAMPLE, root)
    for folder in ("base", "copy"):
        (root / folder / "tests/test_cart.py").write_text(_TESTS, encoding="utf-8")
    (root / "runner-info.txt").write_text(
        f"{sys.version} {sys.platform} pytest {pytest.__version__} coverage {coverage.__version__}",
        encoding="utf-8",
    )
    diff = difflib.unified_diff(
        _BASE.splitlines(keepends=True), _HEAD.splitlines(keepends=True), "a/cart.py", "b/cart.py"
    )
    (root / "change.diff").write_text("".join(diff), encoding="utf-8")
    selection = (root / "selection.txt").read_text(encoding="utf-8").strip()
    exits = {}
    for label, source, expected in (
        ("base", _BASE, 1),
        ("head", _HEAD, 0),
        ("defective", _HEAD.replace(">= 100", ">= 100 and amount != 150"), 1),
        ("survivor", _HEAD.replace(">= 100", ">= 100 and amount != 151"), 0),
    ):
        work = tmp_path / label
        shutil.copytree(root / "base", work)
        (work / "cart.py").write_text(source, encoding="utf-8")
        # Write into a new directory so stale demo reports can never be consumed.
        exits[label] = _python(
            work,
            "coverage",
            "run",
            "--branch",
            "--source=cart",
            "-m",
            "pytest",
            "-q",
            "-p",
            "no:cacheprovider",
            "--junitxml=run.xml",
            selection,
            expected=expected,
        )
        shutil.copyfile(work / "run.xml", root / f"{label}.xml")
    _python(tmp_path / "head", "coverage", "json", "-o", "measured.json")
    shutil.copyfile(tmp_path / "head/measured.json", root / "coverage.json")
    ids = _record_grid(root, tmp_path / "head/observed.jsonl")
    fixed = sorted(ids[channel, 100] for channel in ("web", "app"))
    targets = sorted(ids[channel, 150] for channel in ("web", "app"))
    revision = hashlib.sha256((tmp_path / "head/cart.py").read_bytes()).hexdigest()
    draft = json.loads((root / "draft.json").read_bytes())
    draft["revision"] = revision
    replay = draft["checks"]["replay"]
    replay["baseline"]["exit"] = exits["base"]
    replay["attempts"][0].update(revision=revision, exit=exits["head"])
    _save(root / "draft.json", draft)
    current = json.loads((root / "current.json").read_bytes())
    current["findings"][0].update(test=fixed[0], evidence="head.xml")
    _save(root / "current.json", current)
    _save(root / "planned.json", {"mutants": [{"id": "drop-discount", "tests": targets}]})

    def check(label: str, code: int) -> dict[str, Any]:
        run = {"id": "drop-discount", "xml": f"{label}.xml", "exit": exits[label]}
        _save(root / "mutants.json", {"runs": [run]})
        return _audit(root, revision, code)

    clean = check("defective", 0)
    assert clean["status"] == "VERIFIED" and clean["release_authorized"] is False
    checks = clean["checks"]
    assert checks["replay"]["attempts"][0]["gains"] == fixed
    assert checks["branches"]["files"][0]["executed_branches"] == [[2, 3], [2, 4]]
    assert checks["scenarios"]["checked"] == 10
    assert checks["mutations"]["dispositions"][0]["detected_by"] == targets
    survived = check("survivor", 2)
    assert survived["status"] == "BLOCKED"
    assert survived["checks"]["mutations"]["dispositions"][0]["disposition"] == "survived"
    wrong = check("base", 2)
    assert wrong["status"] == "INCOMPLETE"
    assert wrong["checks"]["mutations"]["caught"] == 0
    assert wrong["checks"]["mutations"]["dispositions"][0]["unrelated_failures"] == fixed
