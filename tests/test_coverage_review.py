"""Offline controls for changed statement and branch evidence."""

from __future__ import annotations

import json
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from unittest import TestCase

from sdetkit.coverage_review import assess

DIFF = """\
diff --git a/src/old.py b/src/price.py
similarity index 80%
rename from src/old.py
rename to src/price.py
--- a/src/old.py
+++ b/src/price.py
@@ -1,3 +1,4 @@
 def price(amount):
-    if amount > 100:
+    # Apply exactly at the boundary.
+    if amount >= 100:
         return 90
@@ -6 +7 @@ def ceiling():
-    return 200
+    return 250
"""
NEW = """\
--- /dev/null
+++ b/src/extra.py
@@ -0,0 +1 @@
+value = 3
"""


class CoverageReview(TestCase):
    def setUp(self) -> None:
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.diff = Path(folder.name) / "change.patch"
        self.report = self.diff.with_name("coverage.json")
        self.diff.write_text(DIFF, encoding="utf-8")
        self.values: dict[str, Any] = {
            "executed_lines": [1, 3, 4, 7, 10],
            "missing_lines": [11],
            "executed_branches": [[3, 4], [3, -1], [10, -9]],
            "missing_branches": [[10, 11]],
        }
        self.data: dict[str, Any] = {
            "meta": {"branch_coverage": True},
            "files": {"src/price.py": self.values},
        }

    def result(self) -> dict[str, Any]:
        self.report.write_text(json.dumps(self.data), encoding="utf-8")
        return assess(self.diff, self.report)

    def test_only_changed_sources_count_after_rename(self) -> None:
        record = self.result()
        self.assertEqual(record["status"], "VERIFIED")
        self.assertEqual(record["changed_lines"], 2)
        self.assertEqual(record["files"][0]["path"], "src/price.py")
        self.assertEqual(record["files"][0]["covered_lines"], [3, 7])
        self.assertEqual(record["files"][0]["missing_branches"], [])

    def test_a_changed_condition_can_pass_line_coverage_but_miss_an_exit(self) -> None:
        arc = self.values["executed_branches"].pop(1)
        self.values["missing_branches"].append(arc)
        record = self.result()
        self.assertEqual(record["status"], "BLOCKED")
        self.assertEqual(record["files"][0]["missing_branches"], [[3, -1]])
        self.assertTrue(record["reasons"])

    def test_failure_preserved_with_another_file_unmeasured(self) -> None:
        self.diff.write_text(DIFF + NEW, encoding="utf-8")
        self.assertEqual(self.result()["status"], "INCOMPLETE")
        self.values["executed_lines"].remove(7)
        self.values["missing_lines"].append(7)
        record = self.result()
        self.assertEqual(record["status"], "BLOCKED")
        self.assertEqual(record["unmeasured"], ["src/extra.py"])
        self.assertEqual(record["files"][-1]["missing_lines"], [7])

    def test_no_matching_changed_line_cannot_pass(self) -> None:
        self.diff.write_text(NEW, encoding="utf-8")
        self.data["files"]["src/extra.py"] = {
            "executed_lines": [30],
            "missing_lines": [],
            "executed_branches": [],
            "missing_branches": [],
        }
        self.assertEqual(self.result()["status"], "INCOMPLETE")

    def test_unclassified_change_requires_review(self) -> None:
        self.values["executed_lines"].remove(7)
        result = self.result()
        self.assertEqual(result["status"], "REVIEW")
        self.assertEqual(result["files"][0]["unclassified_lines"], [7])

    def test_nonstandard_json_numbers_are_rejected(self) -> None:
        self.data["unexpected"] = float("nan")
        self.assertEqual(self.result()["status"], "INCOMPLETE")

    def test_absent_branch_recording_is_visible(self) -> None:
        self.data["meta"]["branch_coverage"] = False
        del self.values["executed_branches"], self.values["missing_branches"]
        record = self.result()
        self.assertEqual(record["status"], "REVIEW")
        self.assertFalse(record["branch_coverage"])

    def test_excluded_line_cannot_pass(self) -> None:
        self.values["executed_lines"].remove(7)
        self.values["excluded_lines"] = [7]
        self.assertEqual(self.result()["status"], "REVIEW")

    def test_incomplete_and_contradictory_reports(self) -> None:
        for key, value in (
            ("executed_lines", [True, 3, 7]),
            ("missing_lines", [3]),
            ("missing_lines", [11, 11]),
            ("missing_lines", [-1]),
            ("excluded_lines", [7]),
            ("missing_branches", [[3, 4]]),
            ("missing_branches", [[3, 0]]),
            ("missing_branches", [[3]]),
            ("missing_branches", None),
            ("executed_branches", [[11, 12]]),
            ("summary", {"num_statements": 120}),
        ):
            with self.subTest(key=key, value=value):
                old = self.values.copy()
                self.values[key] = value
                self.assertEqual(self.result()["status"], "INCOMPLETE")
                self.values.clear()
                self.values.update(old)
        self.values.pop("missing_branches")
        self.assertEqual(self.result()["status"], "INCOMPLETE")

    def test_unreadable_inputs_and_ambiguous_paths(self) -> None:
        self.assertEqual(assess(self.diff, self.report)["status"], "INCOMPLETE")
        for payload in ("{", "null", '{"files": {}, "files": {}}', '{"files": []}'):
            self.report.write_text(payload, encoding="utf-8")
            self.assertEqual(assess(self.diff, self.report)["status"], "INCOMPLETE")
        for name in ("../src/price.py", "/src/price.py", "src/./price.py", "C:/src/price.py"):
            with self.subTest(name=name):
                self.data["files"][name] = self.values
                self.assertEqual(self.result()["status"], "INCOMPLETE")
                del self.data["files"][name]

    def test_malformed_hunks_and_duplicate_files(self) -> None:
        for text in (
            DIFF + DIFF,
            DIFF.replace("+1,4", "+1,5"),
            DIFF.replace("+1,4", "+1,3"),
            DIFF.replace("+7 @@", "+3 @@"),
            DIFF.replace("+++ b/src/price.py", "+++ b/../price.py"),
            DIFF.replace("@@ -6", "@@ invalid -6"),
            DIFF + "+unexpected line\n",
            "",
        ):
            with self.subTest(text=text):
                self.diff.write_text(text, encoding="utf-8")
                self.assertEqual(self.result()["status"], "INCOMPLETE")
