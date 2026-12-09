"""`verify change` catches an assertion that stopped comparing (PRODUCT_PLAN.md 3.8).

`assert add(2, 3) == 5` changed to `assert add(2, 3)` still makes one assertion, so the count
of assertions did not move and the change read VERIFIED. The test now checks only that the
result is truthy: any wrong non-zero sum passes it. Each test's comparisons (`==`, `in`, `<`,
`assertEqual`, `assertIn` ...) are counted too, and fewer of them is a blocking finding.
"""

from __future__ import annotations

from pathlib import Path

from sdetkit import change_verifier
from tests.test_change_verifier import FIXED, TEST, _patch, _repo, _verify


def _loosened(report: dict) -> list[str]:
    return [
        item
        for finding in report["findings"]
        if finding["code"] == "assertions_loosened"
        for item in finding["items"]
    ]


def test_a_comparison_dropped_to_a_truth_check_is_caught(tmp_path: Path) -> None:
    repo = _repo(tmp_path, source=FIXED)
    loosened = TEST.replace("assert add(2, 3) == 5", "assert add(2, 3)")

    report = _verify(repo, tmp_path, patch_text=_patch(repo, {"tests/test_calc.py": loosened}))

    assert _loosened(report) == ["tests/test_calc.py::test_add (1 -> 0 comparisons)"]
    assert report["status"] != change_verifier.VERIFIED


def test_assert_equal_swapped_for_assert_true_is_caught(tmp_path: Path) -> None:
    unittest_test = (
        "import unittest\n\nfrom calc import add\n\n\n"
        "class T(unittest.TestCase):\n    def test_add(self):\n"
        "        self.assertEqual(add(2, 3), 5)\n"
    )
    repo = _repo(tmp_path, source=FIXED, test=unittest_test)
    loosened = unittest_test.replace("self.assertEqual(add(2, 3), 5)", "self.assertTrue(add(2, 3))")

    report = _verify(repo, tmp_path, patch_text=_patch(repo, {"tests/test_calc.py": loosened}))

    assert _loosened(report) == ["tests/test_calc.py::T.test_add (1 -> 0 comparisons)"]


def test_changing_the_expected_value_or_adding_checks_is_not_loosening(tmp_path: Path) -> None:
    repo = _repo(tmp_path, source=FIXED)
    stricter = TEST.replace(
        "assert add(2, 3) == 5", "assert add(2, 3) == 5\n    assert add(2, 3) > 4"
    )

    report = _verify(repo, tmp_path, patch_text=_patch(repo, {"tests/test_calc.py": stricter}))

    assert _loosened(report) == []


def test_each_test_s_comparisons_are_counted() -> None:
    source = (
        "def test_a():\n    assert f() == 1\n    assert g()\n    assert 2 in h()\n\n\n"
        "def test_b(self):\n    self.assertEqual(f(), 1)\n    self.assertTrue(g())\n"
        "    self.assertIn(1, h())\n"
    )

    facts = change_verifier.test_facts(source, anti_cheating=True)

    assert facts["test_a"]["comparisons"] == 2
    assert facts["test_b"]["comparisons"] == 2
