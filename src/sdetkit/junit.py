"""Read a JUnit report once, preserving test identity and checking suite totals."""

from __future__ import annotations

import hashlib
import xml.etree.ElementTree as ET
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path


def failure_exit_code(run: Mapping[str, object]) -> int:
    """Expected process exit for a completed run with failing test cases."""
    if run.get("runner") == "cargo":
        return 101
    # The Maven adapter lets Surefire finish so other modules and JaCoCo
    # can run. In this mode the XML carries the individual test failures.
    command = run.get("command")
    if run.get("runner") == "maven" and isinstance(command, str):
        flags = [arg for arg in command.split() if arg.startswith("-Dmaven.test.failure.ignore=")]
        if flags == ["-Dmaven.test.failure.ignore=true"]:
            return 0
    return 1


class ReportError(ValueError):
    """A report whose results cannot be used as evidence."""


class _JUnitBuilder(ET.TreeBuilder):
    def doctype(self, name: str, pubid: str | None, system: str | None) -> None:
        raise ReportError("document type declarations are unsupported")


@dataclass
class Report:
    sha256: str
    cases: list[ET.Element] = field(default_factory=list)
    outcomes: dict[str, str] = field(default_factory=dict)
    failures: dict[str, str] = field(default_factory=dict)
    errors: set[str] = field(default_factory=set)
    # Only IDs with more than one possible "::" split need disambiguation.
    ambiguous_owners: dict[str, str] = field(default_factory=dict)


def _execution_error(problem: ET.Element) -> bool:
    # Pytest often supplies just a message. Do not classify an assertion
    # that merely mentions an exception as an infrastructure failure.
    kind = problem.get("type", "").strip()
    labels = [kind]
    if kind.rsplit(".", 1)[-1].lower() in {"", "exception", "failure", "error"}:
        labels.append(problem.get("message") or problem.text or "")
    for label in labels:
        if label.startswith("Failed: Timeout (") and "from pytest-timeout" in label:
            return True
        name = label.strip().partition(":")[0]
        if not all(part.isidentifier() for part in name.split(".")):
            continue
        if name.rsplit(".", 1)[-1] in {
            "TimeoutError",
            "TimeoutException",
            "TestTimedOutException",
            "ModuleNotFoundError",
            "ImportError",
        }:
            return True
    return False


def _check_pass(element: ET.Element, key: str) -> None:
    """A producer may omit ordinary pass markers, but cannot contradict them."""
    if (
        element.get("status", "").lower() not in {"", "run", "passed", "success"}
        or element.get("result", "").lower() not in {"", "completed", "passed", "success"}
        or element.get("executed", "true").lower() not in {"true", "1"}
        or any(
            element.get(attr, "0").lower() not in {"0", "false"}
            for attr in ("failure", "failed", "error")
        )
    ):
        raise ReportError(f"unrecognised pass status: {key}")


def _case(case: ET.Element, report: Report, *, pytest: bool) -> Counter[str]:
    name = case.get("name", "")
    if not name.strip():
        raise ReportError("testcase without a name")
    # Pytest collection errors have an empty classname, even in xunit1 with a file.
    owner = case.get("classname", "") or ("" if pytest else case.get("file", ""))
    key = f"{owner}::{name}"
    if key.find("::") != key.rfind("::"):
        if report.ambiguous_owners.setdefault(key, owner) != owner:
            raise ReportError(f"ambiguous test ID: {key}")
    problems = [child for child in case if child.tag in ("failure", "error")]
    tags = {child.tag for child in case}
    # GoogleTest reports disabled tests separately from runtime skips.
    suppressed = case.get("status") == "notrun" and case.get("result") == "suppressed"
    skipped = "skipped" in tags or suppressed
    if skipped and problems:
        raise ReportError(f"both skipped and failed: {key}")
    if tags - {"failure", "error", "skipped", "system-out", "system-err", "properties"}:
        raise ReportError(f"unsupported testcase result: {key}")
    outcome = "failed" if problems else "skipped" if skipped else "passed"
    if not skipped and (
        case.get("executed", "true").lower() not in {"true", "1"}
        or any(
            case.get(attr, "0").lower() not in {"0", "false"} for attr in ("disabled", "skipped")
        )
        or any(
            case.get(attr, "").lower() in {"notrun", "suppressed", "skipped", "disabled"}
            for attr in ("status", "result")
        )
    ):
        raise ReportError(f"result for unexecuted test: {key}")
    if outcome == "passed":
        _check_pass(case, key)
    if suppressed and "skipped" not in tags:
        # Legacy readers inspect child elements. Keep suite totals based on the
        # producer's original tags while normalizing this in-memory case.
        ET.SubElement(case, "skipped")

    counts = Counter(tests=1, disabled=int(suppressed))
    if key in report.outcomes:
        # Pytest can emit two elements for one test whose assertion and teardown
        # both failed. Depending on the pytest version the total counts the
        # logical test once or the two separate result elements.
        teardown = any(
            item.tag == "error" and item.get("message", "").startswith("failed on teardown")
            for item in problems
        )
        if not (teardown and report.outcomes[key] == "failed" and key not in report.errors):
            raise ReportError(f"duplicate test ID: {key}")
        counts["teardowns"] = 1
    report.cases.append(case)
    report.outcomes[key] = outcome
    for field_name, tag in (("failures", "failure"), ("errors", "error"), ("skipped", "skipped")):
        counts[field_name] = int(tag in tags)
    # Some producers label runner failures as <failure>. Keep the failed
    # outcome but do not count those records as a detected control defect.
    if "error" in tags or any(_execution_error(item) for item in problems):
        report.errors.add(key)
    for problem in problems:
        detail = (problem.text or problem.get("message") or "").strip()
        if detail:
            report.failures[key] = "\n".join(filter(None, [report.failures.get(key), detail]))
    return counts


def _suite(suite: ET.Element, report: Report, *, pytest: bool, depth: int = 0) -> Counter[str]:
    if depth > 64:
        raise ReportError("suite nesting exceeds 64 levels")
    counts: Counter[str] = Counter()
    for child in suite:
        if child.tag == "testcase":
            counts.update(_case(child, report, pytest=pytest))
        elif child.tag in {"testsuites", "testsuite"}:
            counts.update(_suite(child, report, pytest=pytest, depth=depth + 1))
        elif child.tag not in {"properties", "system-out", "system-err"}:
            raise ReportError(f"unsupported suite element: {child.tag}")
    if not (counts["failures"] or counts["errors"] or counts["skipped"] or counts["disabled"]):
        _check_pass(suite, suite.get("name") or suite.tag)
    for key in ("tests", "failures", "errors", "skipped", "disabled"):
        value = suite.get(key)
        if value is not None and (
            not value.isascii()
            or not value.isdecimal()
            or len(value) > 18
            or (
                int(value) != counts[key]
                and not (key == "tests" and int(value) == counts[key] - counts["teardowns"])
            )
        ):
            detail = f"inconsistent {key} count: declared {value!r}, found {counts[key]}"
            if key == "tests" and suite.get("name") == "pytest":
                detail += (
                    ". Regenerate a complete report. For pytest subtests, install SDETKit "
                    "in the test environment and rerun pytest with -p sdetkit.pytest_subtests"
                )
            raise ReportError(detail)
    return counts


def read_report(path: Path, *, pytest: bool = False) -> Report:
    try:
        data = path.read_bytes()
        root = ET.fromstring(data, parser=ET.XMLParser(target=_JUnitBuilder()))
    except OSError as exc:
        raise ReportError(exc.strerror or "cannot read report") from exc
    except (ET.ParseError, LookupError, ValueError) as exc:
        raise ReportError(f"invalid XML: {exc}") from exc
    for element in root.iter():
        element.tag = element.tag.rsplit("}", 1)[-1]
    for element in root.iter():
        if element.tag in {"testsuite", "testsuites", "testcase"}:
            continue
        if any(
            child.tag in {"testsuite", "testsuites", "testcase", "error", "failure", "skipped"}
            for child in element
        ):
            raise ReportError("misplaced test result inside metadata")
    if root.tag not in {"testsuites", "testsuite"}:
        raise ReportError("expected a testsuite or testsuites root")
    report = Report(hashlib.sha256(data).hexdigest())
    _suite(root, report, pytest=pytest)
    if not report.outcomes:
        raise ReportError("no test cases in report")
    return report


def write_junit(
    outcomes: Mapping[str, str],
    path: Path,
    *,
    errors: set[str] | None = None,
) -> None:
    """The outcomes as a JUnit file, so every runner leaves the same kind of evidence."""

    suite = ET.Element("testsuite", name="sdetkit", tests=str(len(outcomes)))
    for test_id, outcome in sorted(outcomes.items()):
        file, _, name = test_id.partition("::")
        case = ET.SubElement(suite, "testcase", classname=file, name=name)
        if outcome == "failed":
            ET.SubElement(case, "error" if errors and test_id in errors else "failure")
        elif outcome == "skipped":
            ET.SubElement(case, "skipped")
    ET.ElementTree(suite).write(path, encoding="utf-8", xml_declaration=True)
