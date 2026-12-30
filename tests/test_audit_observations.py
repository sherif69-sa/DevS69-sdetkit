"""A complete review needs matching observations, real overlap and resolved findings."""

from __future__ import annotations

import copy
import tempfile
import unittest
from pathlib import Path
from typing import Any

from sdetkit.audit_observations import history, runtime, scenarios

CASES = {"cart::discount": "passed", "cart::rounding": "passed"}


def _matrix() -> tuple[dict[str, Any], dict[str, Any]]:
    expected = []
    observed = []
    for channel in ("app", "web"):
        for mode in ("member", "guest"):
            when = {"channel": channel, "mode": mode}
            output = {"amount": 90 if mode == "member" else 100, "flags": [True, None, {"seen": 1}]}
            expected.append({"when": when, "output": output, "test": "cart::discount"})
            observed.append({"requirement": "pricing", "when": when, "output": output})
    rule = {
        "id": "pricing",
        "axes": {"mode": ["member", "guest"], "channel": ["web", "app"]},
        "expected": expected,
    }
    return {"requirements": [rule]}, {"rows": copy.deepcopy(observed[::-1])}


class ScenarioTests(unittest.TestCase):
    def test_cells_compare_by_requirement_and_axis_assignment(self) -> None:
        contract, observed = _matrix()
        report = scenarios(contract, observed, CASES)
        self.assertEqual(report["status"], "VERIFIED")
        self.assertEqual(report["checked"], 4)
        observed["rows"].pop()
        self.assertEqual(scenarios(contract, observed, CASES)["status"], "INCOMPLETE")

    def test_exact_nested_types_and_values_matter(self) -> None:
        for value in (
            [1, None, {"seen": 1}],
            [True, None, {"seen": 1.0}],
            [None, True, {"seen": 1}],
            [],
        ):
            contract, observed = _matrix()
            observed["rows"][0]["output"]["flags"] = value
            self.assertEqual(scenarios(contract, observed, CASES)["status"], "BLOCKED")

    def test_missing_or_bad_test_is_not_passing_evidence(self) -> None:
        contract, observed = _matrix()
        for case in ({}, {"cart::discount": "skipped"}):
            self.assertEqual(scenarios(contract, observed, case)["status"], "INCOMPLETE")
        failed = {"cart::discount": "failed"}
        self.assertEqual(scenarios(contract, observed, failed)["status"], "BLOCKED")
        observed["rows"].pop()
        self.assertEqual(scenarios(contract, observed, failed)["status"], "BLOCKED")

    def test_incomplete_product_or_duplicate_expectations_are_invalid(self) -> None:
        for change in (
            "omitted",
            "duplicate",
            "wrong_axis",
            "wrong_value",
            "repeated_value",
            "empty",
            "unknown",
            "duplicate_id",
        ):
            contract, observed = _matrix()
            rule = contract["requirements"][0]
            cell = rule["expected"][0]
            if change == "omitted":
                rule["expected"].pop()
            elif change == "duplicate":
                rule["expected"][-1] = cell
            elif change == "wrong_axis":
                cell["when"]["typo"] = "unexpected"
            elif change == "wrong_value":
                cell["when"]["mode"] = "unknown"
            elif change == "repeated_value":
                rule["axes"]["mode"].append("guest")
            elif change == "empty":
                rule["axes"] = {}
            elif change == "unknown":
                rule["unexpected"] = 1
            else:
                contract["requirements"].append(rule)
            with self.subTest(change=change), self.assertRaises(ValueError):
                scenarios(contract, observed, CASES)

    def test_extra_or_malformed_observations_never_pass(self) -> None:
        for change in ("duplicate", "extra", "missing_output", "nan", "other", "typed_axis"):
            contract, observed = _matrix()
            cell = observed["rows"][0]
            if change == "duplicate":
                observed["rows"].append(cell)
            elif change == "extra":
                cell["other"] = {}
            elif change == "missing_output":
                del cell["output"]
            elif change == "nan":
                cell["output"] = {"nested": [float("nan")]}
            elif change == "other":
                cell["requirement"] = "missing"
            else:
                cell["when"]["channel"] = True
            with self.subTest(change=change), self.assertRaises(ValueError):
                scenarios(contract, observed, CASES)


def _runtime() -> tuple[dict[str, Any], dict[str, Any]]:
    policy = {
        "max_argument_bytes": 12,
        "max_peak_bytes": 900,
        "max_duration": 3,
        "min_parallel": 2,
        "state_after": {"locked": False},
    }
    workers = [
        {
            "id": str(i),
            "start": i,
            "finish": i + 3,
            "workspace": f"work/{i}",
            "argument_bytes": 12,
            "peak_bytes": 900,
            "remaining": 0,
            "state_after": {"locked": False},
        }
        for i in (1, 2)
    ]
    return policy, {"workers": workers}


class RuntimeTests(unittest.TestCase):
    def test_checkpoint_requires_overlap_at_that_instant(self) -> None:
        policy, data = _runtime()
        self.assertNotIn("checkpoint_parallel", runtime(policy, data))
        for time, count in ((0, 0), (1.5, 1), (2, 2), (3.99, 2), (4, 1), (5, 0)):
            with self.subTest(time=time):
                report = runtime({**policy, "checkpoint": time}, data)
                self.assertEqual(report["peak_parallel"], 2)
                self.assertEqual(report["checkpoint_parallel"], count)
                self.assertEqual(report["status"], "VERIFIED" if count == 2 else "INCOMPLETE")
        data["workers"][1]["remaining"] = 1
        self.assertEqual(runtime({**policy, "checkpoint": 4}, data)["status"], "BLOCKED")

    def test_invalid_checkpoint_is_not_an_omission(self) -> None:
        policy, data = _runtime()
        for checkpoint in (None, False, -1, "2", float("nan"), float("inf")):
            with self.subTest(checkpoint=checkpoint), self.assertRaises(ValueError):
                runtime({**policy, "checkpoint": checkpoint}, data)

    def test_overlap_is_simultaneous_and_excludes_touching_endpoints(self) -> None:
        policy, data = _runtime()
        self.assertEqual(runtime(policy, data)["status"], "VERIFIED")
        workers = data["workers"]
        workers.append({**workers[0], "id": "3", "workspace": "work/3", "start": 4, "finish": 7})
        policy["min_parallel"] = 3
        result = runtime(policy, data)
        self.assertNotEqual(result["status"], "VERIFIED")
        self.assertEqual(result["peak_parallel"], 2)

    def test_worker_violations_cannot_be_averaged_away(self) -> None:
        for name, value in (
            ("workspace", "work/2"),
            ("remaining", 1),
            ("finish", 4.01),
            ("argument_bytes", 13),
            ("peak_bytes", 901),
            ("state_after", {"locked": 0}),
        ):
            policy, data = _runtime()
            data["workers"][0][name] = value
            with self.subTest(name=name):
                self.assertEqual(runtime(policy, data)["status"], "BLOCKED")

    def test_malformed_measurements_and_policies_are_rejected(self) -> None:
        for name, value in (
            ("id", "2"),
            ("start", True),
            ("finish", 1),
            ("start", 10),
            ("remaining", False),
            ("peak_bytes", -1),
            ("argument_bytes", 2.0),
            ("finish", float("inf")),
            ("extra", 3),
            ("workspace", ""),
        ):
            policy, data = _runtime()
            data["workers"][0][name] = value
            with self.subTest(name=name), self.assertRaises(ValueError):
                runtime(policy, data)
        policy, data = _runtime()
        for name, value in (
            ("min_parallel", 0),
            ("max_duration", float("nan")),
            ("max_argument_bytes", True),
        ):
            with self.subTest(name=name), self.assertRaises(ValueError):
                runtime({**policy, name: value}, data)

    def test_empty_runtime_is_incomplete(self) -> None:
        policy, _ = _runtime()
        self.assertEqual(runtime(policy, {"workers": []})["status"], "INCOMPLETE")


class HistoryTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        (self.root / "proof.txt").write_text("verified rounding", encoding="utf-8")
        self.previous = {"findings": [{"id": "F1", "status": "open"}]}
        self.current = {
            "findings": [
                {"id": "F1", "status": "fixed", "test": "cart::rounding", "evidence": "proof.txt"}
            ]
        }

    def test_fix_requires_readable_evidence_and_the_named_passing_test(self) -> None:
        for status, cases in (
            ("VERIFIED", CASES),
            ("BLOCKED", {"cart::rounding": "failed"}),
            ("INCOMPLETE", {}),
            ("INCOMPLETE", {"cart::rounding": "skipped"}),
        ):
            result = history(self.previous, self.current, cases, self.root.joinpath)
            self.assertEqual(result["status"], status)
        (self.root / "proof.txt").write_bytes(b"")
        with self.assertRaises(ValueError):
            history(self.previous, self.current, CASES, self.root.joinpath)
        del self.current["findings"][0]["evidence"]
        with self.assertRaises(ValueError):
            history(self.previous, self.current, CASES, self.root.joinpath)

    def test_disappearance_reopening_and_open_work_remain_visible(self) -> None:
        dropped = history(self.previous, {"findings": []}, CASES, self.root.joinpath)
        self.assertEqual(dropped["status"], "BLOCKED")
        self.assertEqual(dropped["dropped"], ["F1"])
        pending = history(self.previous, self.previous, CASES, self.root.joinpath)
        self.assertEqual(pending["status"], "REVIEW")
        self.current["findings"][0] = {"id": "F1", "status": "fixed"}
        result = history(self.current, self.previous, CASES, self.root.joinpath)
        self.assertEqual(result["status"], "BLOCKED")
        self.assertEqual(result["reopened"], ["F1"])

    def test_duplicate_labels_and_extra_fields_are_invalid(self) -> None:
        for item in (
            {"id": "F1", "status": "open"},
            {"id": "F2", "status": "unverified"},
            {"id": "F3", "status": "open", "unknown": True},
        ):
            current = {"findings": [*self.current["findings"], item]}
            with self.assertRaises(ValueError):
                history(self.previous, current, CASES, self.root.joinpath)


class ExpectationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.required = {
            "id": "D1",
            "decision": "required",
            "test": "cart::discount",
            "reason": "The advertised price must include the member discount.",
        }
        self.rejected = {
            "id": "D2",
            "decision": "rejected",
            "test": "cart::legacy",
            "reason": "The internal discount table is outside the public contract.",
        }
        self.previous: dict[str, Any] = {
            "findings": [],
            "expectations": [self.required, self.rejected],
        }

    def test_decisions_track_the_current_execution(self) -> None:
        for required, rejected, status in (
            ("passed", None, "VERIFIED"),
            ("passed", "skipped", "VERIFIED"),
            ("passed", "passed", "BLOCKED"),
            ("passed", "failed", "BLOCKED"),
            ("failed", None, "BLOCKED"),
            ("skipped", "passed", "BLOCKED"),
            ("skipped", None, "INCOMPLETE"),
            (None, None, "INCOMPLETE"),
        ):
            cases = {}
            if required:
                cases["cart::discount"] = required
            if rejected:
                cases["cart::legacy"] = rejected
            with self.subTest(required=required, rejected=rejected):
                result = history(self.previous, self.previous, cases, Path)
                self.assertEqual(result["status"], status)
                self.assertEqual(result["expectations"]["checked"], 2)

    def test_prior_decisions_cannot_disappear_or_reverse_silently(self) -> None:
        for decisions, status in (
            ([self.required], "BLOCKED"),
            ([self.rejected, self.required], "VERIFIED"),
            ([self.required, {**self.rejected, "test": "cart::obsolete"}], "REVIEW"),
            ([self.required, {**self.rejected, "decision": "required"}], "INCOMPLETE"),
            ([self.rejected, {**self.required, "decision": "rejected"}], "BLOCKED"),
        ):
            current = {"findings": [], "expectations": decisions}
            with self.subTest(decisions=decisions):
                self.assertEqual(history(self.previous, current, CASES, Path)["status"], status)
        current = {
            "findings": [],
            "expectations": [self.required, {**self.rejected, "decision": "required"}],
        }
        result = history(self.previous, current, {**CASES, "cart::legacy": "passed"}, Path)
        self.assertEqual(result["status"], "REVIEW")
        self.assertEqual(result["expectations"]["reversed"], ["D2"])

    def test_decisions_require_a_pair_of_well_formed_lists(self) -> None:
        for item in (
            None,
            {},
            [self.required, self.required],
            [{**self.required, "extra": True}],
            [{**self.required, "reason": " "}],
            [{**self.required, "test": None}],
            [{**self.required, "decision": "optional"}],
        ):
            with self.subTest(item=item), self.assertRaises(ValueError):
                history(self.previous, {"findings": [], "expectations": item}, CASES, Path)
        with self.assertRaises(ValueError):
            history(self.previous, {"findings": []}, CASES, Path)
        with self.assertRaises(ValueError):
            history({"findings": []}, self.previous, CASES, Path)
