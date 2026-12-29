"""Controls for replay identity, regressions and planned defect detection."""

from __future__ import annotations

import hashlib
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from unittest import TestCase

from sdetkit.audit_replay import mutations, replay

REV = "a" * 40


class AuditReplayTests(TestCase):
    def setUp(self) -> None:
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.report("base", before="", fixed="failure")
        self.report("head", before="", fixed="", added="")
        self.report("broken", before="failure", fixed="", added="")
        for name in ("env", "tests", "selection", "patch", "other"):
            self.path(name).write_text(name, encoding="utf-8")
        self.first: dict[str, Any] = {
            "id": "first",
            "role": "candidate",
            "revision": REV,
            "xml": "head",
            "exit": 0,
            "patch": "patch",
            "environment": "env",
            "tests": "tests",
            "selection": "selection",
        }
        self.data: dict[str, Any] = {
            "baseline": {"xml": "base", "exit": 1},
            "attempts": [self.first],
        }
        self.plan = {"mutants": [{"id": "drop", "tests": ["suite::before"]}]}
        self.run_data: dict[str, Any] = {"id": "drop", "xml": "broken", "exit": 1}
        self.control = {"suite::" + k: "passed" for k in ("before", "fixed", "added")}

    def path(self, name: str) -> Path:
        return self.root / name

    def report(self, file: str, **tests: str) -> None:
        cases = "".join(
            f'<testcase classname="suite" name="{key}">'
            + (f"<{tag}/>" if tag else "")
            + "</testcase>"
            for key, tag in tests.items()
        )
        self.path(file).write_text("<testsuite>" + cases + "</testsuite>", encoding="utf-8")

    def review(self) -> dict[str, Any]:
        return replay(self.data, self.path, REV)[0]

    def mutate(self) -> dict[str, Any]:
        return mutations(self.plan, {"runs": [self.run_data]}, self.path, self.control)

    def test_additions_are_distinct_from_recovered_tests(self) -> None:
        result, control = replay(self.data, self.path, REV)
        self.assertEqual(result["status"], "VERIFIED")
        self.assertEqual(
            result["base_sha256"], hashlib.sha256(self.path("base").read_bytes()).hexdigest()
        )
        self.assertEqual(
            result["head_sha256"], hashlib.sha256(self.path("head").read_bytes()).hexdigest()
        )
        self.assertEqual(result["attempts"][0]["gains"], ["suite::fixed"])
        self.assertEqual(result["attempts"][0]["added"], ["suite::added"])
        self.assertEqual(control, self.control)

    def test_retries_match_by_content_and_distinct_candidates_count_once(self) -> None:
        self.path("copy").write_bytes(self.path("patch").read_bytes())
        self.report("second", before="", fixed="", added="")
        retry = self.first | {"id": "again", "role": "retry", "patch": "copy", "xml": "second"}
        self.data["attempts"].append(retry)
        self.assertEqual(self.review()["status"], "VERIFIED")
        self.assertEqual(self.review()["independent_changes"], 1)
        retry["role"] = "candidate"
        self.assertEqual(self.review()["status"], "INCOMPLETE")
        retry["patch"] = "other"
        self.assertEqual(self.review()["independent_changes"], 2)
        self.assertEqual(self.review()["status"], "VERIFIED")
        retry["role"] = "retry"
        self.assertEqual(self.review()["status"], "INCOMPLETE")

    def test_repeat_failures_and_repairs_preserve_primary(self) -> None:
        repair = self.first | {"id": "fix", "role": "repair"}
        self.first.update(xml="broken", exit=1)
        self.report("again", before="failure", fixed="", added="")
        self.data["attempts"].extend(
            [self.first | {"id": "two", "xml": "again", "role": "retry"}, repair]
        )
        result, control = replay(self.data, self.path, REV)
        self.assertEqual(result["status"], "BLOCKED")
        self.assertEqual(result["repairs"], ["fix"])
        self.assertEqual(result["repeated_failures"], {"suite::before": 2})
        self.assertEqual(result["attempts"][0]["losses"], ["suite::before"])
        self.assertEqual(control["suite::before"], "failed")
        repair["xml"] = "missing"
        self.assertEqual(self.review()["status"], "BLOCKED")

    def test_missing_baseline_cases_and_invalid_exits(self) -> None:
        self.report("head", fixed="", added="")
        self.assertEqual(self.review()["status"], "INCOMPLETE")
        self.report("head", before="", fixed="", added="")
        for field, value in (
            ("revision", "f" * 40),
            ("exit", 1),
            ("exit", False),
            ("role", "repair"),
        ):
            with self.subTest(field=field):
                self.data["attempts"] = [self.first | {field: value}]
                self.assertEqual(self.review()["status"], "INCOMPLETE")
        self.data["attempts"] = [self.first]
        self.data["baseline"]["exit"] = 0
        self.assertEqual(self.review()["status"], "INCOMPLETE")

    def test_changed_selection_and_missing_replay_case(self) -> None:
        retry = self.first | {"id": "two", "role": "retry", "xml": "second"}
        self.data["attempts"].append(retry)
        self.report("second", before="", fixed="")
        self.assertEqual(self.review()["status"], "INCOMPLETE")
        self.report("second", before="", fixed="", added="")
        retry["selection"] = "other"
        self.assertEqual(self.review()["status"], "INCOMPLETE")

    def test_ineligible_or_skipped_results_do_not_verify(self) -> None:
        self.report("head", before="skipped", fixed="", added="")
        self.assertNotEqual(self.review()["status"], "VERIFIED")
        self.report("head", before="error", fixed="", added="")
        self.first["exit"] = 1
        self.assertEqual(self.review()["status"], "INCOMPLETE")
        self.report("base", before="skipped", fixed="skipped")
        self.data["baseline"]["exit"] = 0
        self.report("head", before="", fixed="", added="")
        self.first["exit"] = 0
        self.assertEqual(self.review()["status"], "INCOMPLETE")

    def test_only_planned_failure_on_passing_control_counts(self) -> None:
        result = self.mutate()
        self.assertEqual(result["status"], "VERIFIED")
        self.assertEqual(result["caught"], 1)
        self.assertEqual(result["dispositions"][0]["detected_by"], ["suite::before"])
        self.control["suite::before"] = "failed"
        self.assertEqual(self.mutate()["caught"], 0)
        self.control["suite::before"] = "passed"
        self.run_data.update(xml="head", exit=0)
        self.assertEqual(self.mutate()["status"], "BLOCKED")

    def test_unrelated_failure_error_skip_and_exit_mismatch_are_inconclusive(self) -> None:
        for tag, other, code in (
            ("", "failure", 1),
            ("error", "", 1),
            ("skipped", "", 0),
            ("failure", "", 0),
        ):
            with self.subTest(tag=tag, other=other):
                self.report("broken", before=tag, fixed=other, added="")
                self.run_data["exit"] = code
                self.assertEqual(self.mutate()["caught"], 0)
                self.assertNotEqual(self.mutate()["status"], "VERIFIED")

    def test_missing_extra_and_duplicate_runs_cannot_clear_the_plan(self) -> None:
        for runs in ([], [self.run_data | {"id": "extra"}], [self.run_data, self.run_data]):
            with self.subTest(runs=runs):
                result = mutations(self.plan, {"runs": runs}, self.path, self.control)
                self.assertEqual(result["status"], "INCOMPLETE")
                self.assertEqual(result["caught"], 0)
