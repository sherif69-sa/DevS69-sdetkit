"""End-to-end pytest subtest evidence, including runs from a different working directory."""

from __future__ import annotations

import json
import re
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from sdetkit import change_verifier as verifier
from sdetkit import doctor_tools
from sdetkit.junit import ReportError, read_report
from sdetkit.junit_comparison import compare_reports
from tests.installed_project import installed_project_env

_CASES = """\
import unittest
import pytest

class Batch(unittest.TestCase):
    def test_values(self):
        for value in VALUES:
            with self.subTest(value=value, label="private fixture detail"):
                if value == "skip":
                    self.skipTest("unsupported input")
                self.assertNotEqual(value, "bad")
"""


def _write(root: Path, values: list[str]) -> None:
    (root / "test_batch.py").write_text(_CASES.replace("VALUES", repr(values)), encoding="utf-8")


def _verify(root: Path, name: str, *args: str) -> dict:
    return verifier.run_tests(
        workspace=root,
        python=sys.executable,
        junit_path=root / name,
        test_args=args,
        timeout_seconds=60,
    )


def test_serial_and_parallel_reports_preserve_each_case(tmp_path: Path) -> None:
    _write(tmp_path, ["a", "b", "a"])
    base = _verify(tmp_path, "base.xml")
    assert base["counts"] == {"passed": 4, "skipped": 0, "failed": 0}, base
    assert "test_batch.Batch::test_values" in base["outcomes"]
    _write(tmp_path, ["b", "a", "a"])
    head = _verify(tmp_path, "head.xml", "-n", "2")
    assert head["exit_code"] == base["exit_code"] == 0
    assert head["outcomes"] == base["outcomes"]
    for name in ("base.xml", "head.xml"):
        path = tmp_path / name
        assert "private fixture detail" not in path.read_text(encoding="utf-8")
        assert read_report(path).outcomes == head["outcomes"]
        suite = ET.parse(path).find("testsuite")
        assert suite is not None
        assert int(suite.attrib["tests"]) == len(suite.findall("testcase")) == 4
    result = compare_reports([str(tmp_path / "base.xml")], [[str(tmp_path / "head.xml")]])
    assert result["status"] == "VERIFIED"


@pytest.mark.parametrize("remaining", [[], ["a"]])
def test_targeted_verification_detects_removed_subtests(
    tmp_path: Path, remaining: list[str]
) -> None:
    _write(tmp_path, remaining)
    head = _verify(tmp_path, "head.xml")
    _write(tmp_path, ["a", "b"])
    base = verifier.targeted_base_run(
        workspace=tmp_path,
        python=sys.executable,
        junit_path=tmp_path / "base.xml",
        test_args=[],
        head_run=head,
        timeout_seconds=60,
    )
    assert base["counts"]["passed"] == 3
    difference = verifier.compare_runs(base, head)
    assert len(difference["missing"]) == 2 - len(remaining)
    assert not difference["fixed"]
    result = compare_reports([str(tmp_path / "base.xml")], [[str(tmp_path / "head.xml")]])
    assert result["status"] == "REVIEW"


def test_skips_failures_and_parent_rerun_are_distinct(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("PYTEST_ADDOPTS", raising=False)
    _write(tmp_path, ["ok", "bad", "skip"])
    head = _verify(tmp_path, "mixed.xml")
    assert head["exit_code"] == 1
    assert head["counts"] == {"passed": 2, "skipped": 1, "failed": 1}, head
    report = doctor_tools.run_tools(tmp_path)
    findings = [item for item in report.findings if item.tool == "pytest"]
    assert len(findings) == 1
    finding = findings[0]
    assert finding.verify[-1] == "test_batch.py::Batch::test_values"
    assert "[subtest-" in finding.id
    assert "bad" in finding.message


def test_native_pytest_subtests_keep_their_outcomes(tmp_path: Path) -> None:
    (tmp_path / "test_native.py").write_text(
        "import pytest\n"
        "def test_batch(subtests):\n"
        "    for index in range(4):\n"
        "        with subtests.test(i=index):\n"
        "            if index == 2: pytest.skip('unsupported')\n"
        "            assert index < 3\n",
        encoding="utf-8",
    )
    run = _verify(tmp_path, "native.xml")
    assert run["exit_code"] == 1
    parallel = _verify(tmp_path, "parallel.xml", "-n", "2")
    assert parallel["exit_code"] == 1
    assert parallel["outcomes"] == run["outcomes"]
    assert run["outcomes"]["test_native::test_batch"] == "failed"
    children = {k: v for k, v in run["outcomes"].items() if "[subtest-" in k}
    assert sorted(children.values()) == ["failed", "passed", "passed", "skipped"]


def test_inconsistent_xml_still_requires_fresh_evidence(tmp_path: Path) -> None:
    path = tmp_path / "truncated.xml"
    path.write_text(
        '<testsuites><testsuite name="pytest" tests="3" failures="0" errors="0">'
        '<testcase classname="batch" name="test_run"/></testsuite></testsuites>',
        encoding="utf-8",
    )
    with pytest.raises(ReportError, match="inconsistent tests count"):
        read_report(path)
    result = compare_reports([str(path)], [[str(path)]])
    assert result["status"] == "NOT_RUN"
    assert "-p sdetkit.pytest_subtests" in json.dumps(result)


def test_explicit_plugin_only_changes_the_xml_writer(tmp_path: Path) -> None:
    _write(tmp_path, ["a", "b", "c"])
    (tmp_path / "conftest.py").write_text(
        "def pytest_runtest_logreport(report):\n"
        "    assert report.nodeid == 'test_batch.py::Batch::test_values'\n",
        encoding="utf-8",
    )
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "-p", "sdetkit.pytest_subtests", "--junitxml=run.xml"],
        cwd=tmp_path,
        env={
            **installed_project_env(),
            "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src"),
        },
        timeout=60,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert max(map(int, re.findall(r"(\d+)%", result.stdout))) == 100
    outcomes = read_report(tmp_path / "run.xml").outcomes
    assert list(outcomes.values()) == ["passed"] * 4


def test_subtest_context_accepts_non_json_parameters(tmp_path: Path) -> None:
    (tmp_path / "test_context.py").write_text(
        "def test_batch(subtests):\n"
        "    for value in [{1: 'one', 'two': 2}, [1], (1,)]:\n"
        "        with subtests.test(param=value):\n"
        "            assert value\n",
        encoding="utf-8",
    )
    run = _verify(tmp_path, "contexts.xml")
    assert run["exit_code"] == 0, run
    children = [test for test in run["outcomes"] if "[subtest-" in test]
    assert len(children) == 3
    assert all(test.endswith("-1]") for test in children)


def test_dynamic_subtests_are_not_lost_in_targeted_mode(tmp_path: Path) -> None:
    path = tmp_path / "test_dynamic.py"
    path.write_text("def test_batch(request): assert True\n", encoding="utf-8")
    head = _verify(tmp_path, "head.xml")
    path.write_text(
        "def test_batch(request):\n"
        "    with request.getfixturevalue('subtests').test(): assert True\n",
        encoding="utf-8",
    )
    base = verifier.targeted_base_run(
        workspace=tmp_path,
        python=sys.executable,
        junit_path=tmp_path / "base.xml",
        test_args=[],
        head_run=head,
        timeout_seconds=60,
    )
    assert len(verifier.compare_runs(base, head)["missing"]) == 1
