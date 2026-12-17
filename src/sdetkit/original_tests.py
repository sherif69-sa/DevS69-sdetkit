"""The test files a change edited, run as they were before it (part of `verify change`).

A change can alter what the code does and edit the expected values of its tests to fit. Every
test then passes on the change, and the edited tests fail on the code before it, so they even
read as proof of the change. The test files the change edited are therefore run once more as
they were before it, against the changed code:

- a test that passed before the change, fails on the changed code as it was and passes as the
  change edited it pinned behaviour the change altered (`original_tests_fail_on_change`)
- a test that failed before the change too (an expected failure, `xfail`, included), still
  fails on the changed code as it was and passes only as edited was made to pass by the
  edit to the test (`failing_tests_edited_to_pass`)

Both need a person: the new behaviour or the new expectation may be what was wanted. Only a
test that ran and failed counts. A file that does not load on the changed code, a test that
stops at a name the changed code does not have (a function renamed), a fixture that fails, a
run that times out: those could not be checked and are reported as such, with the reason,
never as a finding. Tests that fail as the change left them too are the run on the
change's to report, and tests the change removed are the `tests_removed` finding's.

Nothing here runs a command: `verify change` puts the files in place in its clone and runs
them. Here are the reading of those runs, the comparison, and the report's lines.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

JsonObject = dict[str, Any]

# The three runs of the edited test files. ORIGINAL: as they were before the change, on the
# changed code. EDITED: as the change left them, on the changed code. BASE: as they were, on
# the code before the change. The last two only tell why a test failed in the first.
ORIGINAL, EDITED, BASE = "original", "edited", "base"
JUNIT_FILES = {
    ORIGINAL: "tests-original.xml",
    EDITED: "tests-edited.xml",
    BASE: "tests-original-base.xml",
}

ALTERED = "original_tests_fail_on_change"
EDITED_TO_PASS = "failing_tests_edited_to_pass"
# (the finding's code, the report's list of its tests, its message, what to do about it)
FINDINGS: tuple[tuple[str, str, str, str], ...] = (
    (
        ALTERED,
        "altered",
        "The tests as they were before this change fail on the changed code: the change "
        "altered behaviour the old tests pinned, and the tests were edited to match.",
        "For the tests that fail as they were before the change "
        f"({ALTERED}): confirm the new behaviour is intended, or restore the old expectation.",
    ),
    (
        EDITED_TO_PASS,
        "edited_to_pass",
        "Tests that failed before this change pass now only as the change edited them: as "
        "they were, they fail on the changed code too.",
        "For the tests that failed before the change and pass only as edited "
        f"({EDITED_TO_PASS}): confirm the edited expectation is right, or restore it and fix "
        "the code.",
    ),
)

PASSED, FAILED, ERROR, SKIPPED, XPASSED = "passed", "failed", "error", "skipped", "xpassed"
# A test marked as an expected failure (`xfail`) that ran and failed: a failing test all the
# same, which an edit can turn green as it can any other.
XFAILED = "xfailed"
# When a report names a test twice (its call, then its teardown), the outcome that says most.
_WEIGHT = {FAILED: 5, ERROR: 4, XFAILED: 3, XPASSED: 2, SKIPPED: 1, PASSED: 0}
# pytest's words for an expected failure marked not to run (`xfail(run=False)`).
_NOT_RUN = "[NOTRUN]"
# A failure whose first line says a name the test uses is not there (Python's words for a
# module's, a class's or the test's own scope, and unittest.mock's and pytest monkeypatch's
# for a name they replace): the test stopped before it checked anything, as when its module
# does not load. An attribute a returned value lacks is not one: that is what the code does.
_NAME_GONE = re.compile(
    r"AttributeError: (?:module|type object) '[^']+' has no attribute '[^']+'"
    r"|AttributeError: <(?:module|class) '[^']+'[^>]*> (?:has no|does not have the) attribute "
    r"'[^']+'"
    r"|AttributeError: '(?:module|type)' object at \S+ has no attribute '[^']+'"
    r"|NameError: name '[^']+' is not defined"
    r"|ImportError: cannot import name '[^']+'"
    r"|ModuleNotFoundError: No module named '[^']+'"
)
# How a test that stopped at such a name ended in the run of the files as they were.
NAME_GONE = "name_gone"
# pytest's text for a test marked as a strict expected failure that passed: its checks hold.
_STRICT_XPASS = "[XPASS(strict)]"
MESSAGE_CHARS = 200
SHOWN_NOT_TESTED = 3


@dataclass(frozen=True)
class Result:
    """How one test ended in a run: its outcome, and the one line that says why."""

    outcome: str
    message: str = ""


def _clone_prefixes(clone: Path | None) -> list[str]:
    """Every way a message can spell the clone's folder, longest first: with either slash,
    and with the backslashes doubled as a quoted string shows them."""

    if clone is None:
        return []
    spelled: set[str] = set()
    for folder in (clone, clone.resolve()):
        for slash in ("/", "\\", "\\\\"):
            spelled.add(folder.as_posix().replace("/", slash) + slash)
    return sorted(spelled, key=len, reverse=True)


def _one_line(text: str, prefixes: Sequence[str]) -> str:
    """The first line of a message, as it would read in the repository and inside a code
    span: the clone's folder dropped from its paths, no backtick, not too long."""

    line = next((part.strip() for part in text.splitlines() if part.strip()), "")
    for prefix in prefixes:
        line = line.replace(prefix, "")
    line = line.replace("`", "'")
    return line if len(line) <= MESSAGE_CHARS else line[: MESSAGE_CHARS - 3] + "..."


def _error_reason(element: ET.Element) -> str:
    """Why a test did not get to run. A module that does not load has no message of its own:
    the reason is the last error line of pytest's traceback (`E   ImportError: ...`)."""

    message = (element.get("message") or "").strip()
    if message and message != "collection failure":
        return message
    text = element.text or ""
    errors = [line[1:].strip() for line in text.splitlines() if line.startswith("E ")]
    return errors[-1] if errors else text


def read_results(path: Path, clone: Path | None = None) -> dict[str, Result]:
    """{test id: how it ended} from a pytest JUnit file, an error (the test did not get to
    run: its module did not load, a fixture failed) kept apart from a failure (it ran and
    failed). Ids are `read_junit`'s; `clone` is dropped from the paths in the messages."""

    try:
        root = ET.parse(path).getroot()
    except (OSError, ET.ParseError):
        return {}
    prefixes = _clone_prefixes(clone)
    results: dict[str, Result] = {}
    for case in root.iter("testcase"):
        test = f"{case.get('classname', '')}::{case.get('name', '')}"
        failure, error = case.find("failure"), case.find("error")
        skipped = case.find("skipped")
        if failure is not None:
            message = failure.get("message") or failure.text or ""
            outcome = XPASSED if message.lstrip().startswith(_STRICT_XPASS) else FAILED
        elif error is not None:
            outcome, message = ERROR, _error_reason(error)
        elif skipped is not None:
            reason = (skipped.get("message") or "").strip()
            expected = skipped.get("type") == "pytest.xfail" and not reason.startswith(_NOT_RUN)
            outcome = XFAILED if expected else SKIPPED
            message = (f"xfail: {reason}" if reason else "xfail") if expected else ""
        else:
            outcome, message = PASSED, ""
        known = results.get(test)
        if known is None or _WEIGHT[outcome] > _WEIGHT[known.outcome]:
            results[test] = Result(outcome, _one_line(message, prefixes))
    return results


def node_namer(modules: Sequence[str]) -> Callable[[str], str]:
    """A function from a JUnit test id to the pytest node id that names its file
    (`tests.test_calc.TestAdd::test_add[1]` -> `tests/test_calc.py::TestAdd::test_add[1]`),
    for the tests of `modules` (their paths in the repository); an id of no known module
    stays as it is.

    pytest names a test's module by its path from the root directory it chose: the
    repository's, a project's folder in it, or a folder nearer the test file. So each module
    is known by its dotted path and by that path's endings, as long as an ending means one
    module only.
    """

    whole: dict[str, str] = {}
    endings: dict[str, set[str]] = {}
    for module in modules:
        parts = PurePosixPath(module).with_suffix("").parts
        whole[".".join(parts)] = module
        for start in range(1, len(parts)):
            endings.setdefault(".".join(parts[start:]), set()).add(module)
    names = {
        **{name: next(iter(found)) for name, found in endings.items() if len(found) == 1},
        **whole,
    }

    def name(test: str) -> str:
        classname, _, case = test.partition("::")
        if not classname:
            # A module that did not load: `::tests.test_calc`.
            return names.get(case, test)
        owner = max(
            (known for known in names if classname == known or classname.startswith(f"{known}.")),
            key=len,
            default="",
        )
        if not owner:
            return test
        classes = [part for part in classname[len(owner) :].split(".") if part]
        return "::".join([names[owner], *classes, case])

    return name


def _function(test: str) -> str:
    """A test id without its parameters: `mod::test_add[2-3]` -> `mod::test_add`."""

    return test.split("[", 1)[0]


def _outcome(results: Mapping[str, Result], test: str) -> str:
    """How `test` ended in `results`: its own outcome, or, when the run has no test of that
    exact id (its parameters were edited), its function's: passed when every case of it
    passed, failed when one failed. Empty when the run has no such test."""

    if test in results:
        return results[test].outcome
    outcomes = {
        result.outcome for name, result in results.items() if _function(name) == _function(test)
    }
    if not outcomes:
        return ""
    if outcomes == {PASSED}:
        return PASSED
    for outcome in (FAILED, ERROR, XFAILED):
        if outcome in outcomes:
            return outcome
    return SKIPPED


def _no_tests(run: Mapping[str, Any]) -> str:
    """Why a run has no test to read."""

    if run.get("timed_out"):
        return "the run timed out"
    lines = [
        line.strip()
        for line in str(run.get("output_tail") or "").splitlines()
        if line.strip() and "warn" not in line.lower()
    ]
    last = "pytest collected no tests" if run.get("exit_code") == 5 else "".join(lines[-1:])
    return f"pytest exit code {run.get('exit_code')}" + (f": {last}" if last else "")


def section(
    *, files: Sequence[str] = (), reason: str = "", not_tested: Sequence[Mapping[str, str]] = ()
) -> JsonObject:
    """The report's `tests.original` for a check that ran nothing: there was nothing to run
    (no `reason`), or it could not run (`reason` says why)."""

    return {
        "files": list(files),
        "ran": False,
        "reason": reason,
        "tests": 0,
        "passing": 0,
        "altered": [],
        "edited_to_pass": [],
        "messages": {},
        "not_tested": [dict(entry) for entry in not_tested],
        "run": None,
        "edited_run": None,
        "base_run": None,
    }


def check_original_tests(
    *,
    modules: Sequence[str],
    run: Callable[[str], Mapping[str, Any]],
    junit_dir: Path,
    clone: Path | None = None,
    project: str = "",
) -> JsonObject:
    """Run the edited test files as they were before the change and say what that shows.

    `run(stage)` puts the clone in place for ORIGINAL, EDITED or BASE, runs `modules` there
    with pytest writing `junit_dir / JUNIT_FILES[stage]`, and returns the run; it raises
    ValueError when the files cannot be put in place. EDITED runs only when a test failed in
    ORIGINAL, and BASE only when one of those passes as edited: a test that fails either way
    is not what this check is about. `project`: the folder of the repository `modules` are
    in; the result names files and tests by their paths in the repository.
    """

    def stage(name: str) -> tuple[JsonObject | None, dict[str, Result], str]:
        """(the run, its tests, why there are none)."""

        try:
            done = dict(run(name))
        except ValueError as exc:
            return None, {}, f"the test files could not be put in place ({exc})"
        results = (
            {} if done.get("timed_out") else read_results(junit_dir / JUNIT_FILES[name], clone)
        )
        return done, results, "" if results else _no_tests(done)

    files = [f"{project}/{module}" if project else module for module in modules]
    named = node_namer(files)
    result = section(files=files)
    result["run"], original, why = stage(ORIGINAL)
    if not original:
        return {**result, "reason": why}
    original = {
        test: Result(NAME_GONE, item.message)
        if item.outcome == FAILED and _NAME_GONE.match(item.message)
        else item
        for test, item in original.items()
    }
    outcomes = [item.outcome for item in original.values()]
    result["ran"] = True
    result["passing"] = outcomes.count(PASSED) + outcomes.count(XPASSED)
    result["tests"] = result["passing"] + outcomes.count(FAILED) + outcomes.count(XFAILED)
    not_tested: list[JsonObject] = []
    for test, item in sorted(original.items()):
        if item.outcome not in {ERROR, NAME_GONE}:
            continue
        loads = (
            "stopped at a name that is not there"
            if item.outcome == NAME_GONE
            else "could not be loaded"
            if test.startswith("::")
            else "did not run to a pass or a failure"
        )
        not_tested.append(
            {
                "item": named(test),
                "reason": f"it {loads} on the changed code as it was before the change"
                + (f": {item.message}" if item.message else ""),
            }
        )
    # An expected failure fails as well: as edited, a fitted value can make it pass.
    candidates = sorted(
        test for test, item in original.items() if item.outcome in {FAILED, XFAILED}
    )
    fails = "it fails on the changed code as it was before the change"
    if candidates:
        result["edited_run"], edited, why = stage(EDITED)
        if not edited:
            not_tested += [
                {
                    "item": named(test),
                    "reason": f"{fails}, and the run of it as the change left it tells "
                    f"nothing: {why}",
                }
                for test in candidates
            ]
            candidates = []
        # Failing as the change left it too: a failing test, which the run on the change
        # reports. No test of that name any more: removed or renamed, which the test files'
        # facts report.
        candidates = [test for test in candidates if _outcome(edited, test) == PASSED]
    if candidates:
        result["base_run"], base, why = stage(BASE)
        for test in candidates:
            before = _outcome(base, test)
            node = named(test)
            if before in {PASSED, FAILED, XFAILED}:
                result["altered" if before == PASSED else "edited_to_pass"].append(node)
                result["messages"][node] = original[test].message
                continue
            unknown = (
                f"the run on the code before the change tells nothing: {why}"
                if not base
                else "it was skipped on the code before the change"
                if before == SKIPPED
                else "it did not run to a pass or a failure on the code before the change"
            )
            not_tested.append(
                {"item": node, "reason": f"{fails} and passes as edited, but {unknown}"}
            )
    result["not_tested"] = not_tested
    return result


def finding_items(original: Mapping[str, Any] | None, key: str) -> list[str]:
    """The tests of one finding, each with what its old assertion said on the changed code:
    `tests/test_calc.py::test_add (assert 6 == 5)`."""

    original = original or {}
    messages = original.get("messages") or {}
    return [
        f"{test} ({messages[test]})" if messages.get(test) else str(test)
        for test in original.get(key) or []
    ]


def fixes(codes: Mapping[str, Sequence[str]] | Sequence[str]) -> list[str]:
    """What to do about each of this check's findings among `codes`."""

    return [fix for code, _, _, fix in FINDINGS if code in codes]


def original_line(original: Mapping[str, Any] | None) -> str:
    """What the run of the edited test files as they were showed, in a sentence or two; empty
    when the change edited no test file that existed before it."""

    if not original:
        return ""
    if original.get("reason"):
        return f"**Original tests:** not run ({original['reason']})."
    parts: list[str] = []
    ran, passing = int(original.get("tests") or 0), int(original.get("passing") or 0)
    flagged = len(original.get("altered") or []) + len(original.get("edited_to_pass") or [])
    where = "in the changed test files"
    if flagged:
        parts.append(
            f"{flagged} of the {ran} test(s) {where} fail on the changed code as they were "
            "before the change, and pass only as the change edited them."
        )
    elif ran and passing == ran:
        parts.append(
            f"the {ran} test(s) {where} pass on the changed code as they were before the change."
        )
    elif ran:
        parts.append(
            f"no test {where} passes on the changed code only as the change edited it "
            f"({passing} of {ran} pass on it as they were before the change)."
        )
    elif original.get("ran") and not original.get("not_tested"):
        parts.append(f"no test {where} ran as it was before the change (all were skipped).")
    not_tested = list(original.get("not_tested") or [])
    if not_tested:
        shown = "; ".join(
            f"`{entry['item']}` ({entry['reason']})" for entry in not_tested[:SHOWN_NOT_TESTED]
        )
        more = len(not_tested) - SHOWN_NOT_TESTED
        parts.append(
            f"could not be checked: {shown}" + (f"; and {more} more" if more > 0 else "") + "."
        )
    if not parts:
        return ""
    later = [part[0].upper() + part[1:] for part in parts[1:]]
    return "**Original tests:** " + " ".join([parts[0], *later])


def attested(original: Mapping[str, Any] | None) -> JsonObject:
    """The check's numbers, for the attestation."""

    original = original or {}
    return {
        "ran": bool(original.get("ran")),
        "tests": int(original.get("tests") or 0),
        "altered": len(original.get("altered") or []),
        "edited_to_pass": len(original.get("edited_to_pass") or []),
        "not_tested": len(original.get("not_tested") or []),
    }


def merge_sections(parts: Sequence[tuple[str, Mapping[str, Any] | None]]) -> JsonObject:
    """One `tests.original` for several projects' (label, section): their files and tests
    together. A project whose check did not run is one more entry that could not be checked,
    unless none ran: then the reasons are the reason."""

    present = [(label, part) for label, part in parts if part]
    merged = section(files=[path for _, part in present for path in part.get("files") or []])
    merged["ran"] = any(part.get("ran") for _, part in present)
    for key in ("tests", "passing"):
        merged[key] = sum(int(part.get(key) or 0) for _, part in present)
    for key in ("altered", "edited_to_pass"):
        merged[key] = sorted(test for _, part in present for test in part.get(key) or [])
    for _, part in present:
        merged["messages"].update(part.get("messages") or {})
        merged["not_tested"] += [dict(entry) for entry in part.get("not_tested") or []]
    reasons = [(label, str(part["reason"])) for label, part in present if part.get("reason")]
    if merged["ran"] or merged["not_tested"]:
        merged["not_tested"] += [{"item": label, "reason": reason} for label, reason in reasons]
    else:
        merged["reason"] = "; ".join(f"{label}: {reason}" for label, reason in reasons)
    return merged
