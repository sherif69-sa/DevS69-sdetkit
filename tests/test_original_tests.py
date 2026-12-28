"""`sdetkit.original_tests`: reading the runs of the edited test files as they were.

`verify change` runs them (tests/test_verify_change_original_tests.py goes through it); here are
the parts that need no run: which outcome a report means, which file a test id names, what the
three runs together show, and what the report says about it.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any
from xml.sax.saxutils import quoteattr

import pytest

from sdetkit import original_tests
from sdetkit.original_tests import BASE, EDITED, ORIGINAL, Result

MODULE = "tests/test_calc.py"
ADD = "tests.test_calc::test_add"
ZERO = "tests.test_calc::test_zero"
PASS = "<testcase classname='tests.test_calc' name='{name}'/>"
FAIL = (
    "<testcase classname='tests.test_calc' name='{name}'>"
    "<failure message='assert 6 == 5'>def test_add(): ...</failure></testcase>"
)
SKIP = (
    "<testcase classname='tests.test_calc' name='{name}'>"
    "<skipped type='pytest.skip' message='not here'/></testcase>"
)
SETUP_ERROR = (
    "<testcase classname='tests.test_calc' name='{name}'>"
    "<error message='failed on setup with &quot;AttributeError: boom&quot;'>trace</error>"
    "</testcase>"
)
# pytest's report of an expected failure (`xfail`) that failed.
XFAIL = (
    "<testcase classname='tests.test_calc' name='{name}'>"
    "<skipped type='pytest.xfail' message='{reason}'/></testcase>"
)


def _junit(path: Path, *cases: str) -> Path:
    path.write_text(f"<testsuites><testsuite>{''.join(cases)}</testsuite></testsuites>", "utf-8")
    return path


class Runs:
    """The three runs, played from the JUnit cases each stage is given; `ran` records which
    stages were asked for, in order."""

    def __init__(self, junit_dir: Path, stages: Mapping[str, Any]) -> None:
        self.junit_dir = junit_dir
        self.stages = stages
        self.ran: list[str] = []

    def __call__(self, stage: str) -> dict[str, Any]:
        self.ran.append(stage)
        played = self.stages[stage]
        if isinstance(played, Exception):
            raise played
        run = {"exit_code": 1, "timed_out": False, "output_tail": ""}
        if isinstance(played, dict):
            return {**run, **played}
        _junit(self.junit_dir / original_tests.JUNIT_FILES[stage], *played)
        return run


def _check(tmp_path: Path, stages: Mapping[str, Any], **kwargs: Any) -> tuple[dict, list[str]]:
    runs = Runs(tmp_path, stages)
    result = original_tests.check_original_tests(
        modules=[MODULE], run=runs, junit_dir=tmp_path, **kwargs
    )
    return result, runs.ran


# --- reading a run -----------------------------------------------------------------------------


def test_a_test_that_failed_is_told_from_one_that_did_not_get_to_run(tmp_path: Path) -> None:
    clone = Path("/work/sdetkit-change-1/clone")
    junit = _junit(
        tmp_path / "junit.xml",
        PASS.format(name="test_passes"),
        "<testcase classname='tests.test_calc' name='test_add'>"
        "<failure message='assert 6 == 5&#10; +  where 6 = add(2, 3)'>long text</failure>"
        "</testcase>",
        "<testcase classname='' name='tests.test_calc'><error message='collection failure'>"
        "ImportError while importing test module '/work/sdetkit-change-1/clone/tests/x.py'.\n"
        "Traceback:\n"
        "tests/test_calc.py:1: in &lt;module&gt;\n"
        "    from calc import add\n"
        "E   ImportError: cannot import name 'add' from 'calc' "
        "(/work/sdetkit-change-1/clone/src/calc/__init__.py)\n"
        "</error></testcase>",
        SETUP_ERROR.format(name="test_fixture"),
        SKIP.format(name="test_skipped"),
        "<testcase classname='tests.test_calc' name='test_marked'>"
        "<failure message='[XPASS(strict)] add subtracts'>[XPASS(strict)] add subtracts"
        "</failure></testcase>",
    )

    results = original_tests.read_results(junit, clone)

    assert results == {
        "tests.test_calc::test_passes": Result("passed"),
        # It ran and failed: the first line of what its assertion said.
        "tests.test_calc::test_add": Result("failed", "assert 6 == 5"),
        # Its module did not load: pytest's last error line, the clone's folder left out.
        "::tests.test_calc": Result(
            "error", "ImportError: cannot import name 'add' from 'calc' (src/calc/__init__.py)"
        ),
        "tests.test_calc::test_fixture": Result(
            "error", 'failed on setup with "AttributeError: boom"'
        ),
        "tests.test_calc::test_skipped": Result("skipped"),
        # Marked as a strict expected failure and passing: its checks hold.
        "tests.test_calc::test_marked": Result("xpassed", "[XPASS(strict)] add subtracts"),
    }


def test_an_expected_failure_ran_and_failed_and_one_not_run_did_not_run(tmp_path: Path) -> None:
    junit = _junit(
        tmp_path / "junit.xml",
        XFAIL.format(name="test_add", reason="add subtracts"),
        XFAIL.format(name="test_bare", reason=""),
        # `xfail(run=False)`: reported as an expected failure, never run.
        XFAIL.format(name="test_hangs", reason="[NOTRUN] hangs"),
        SKIP.format(name="test_skipped"),
    )

    results = original_tests.read_results(junit)

    assert results == {
        "tests.test_calc::test_add": Result("xfailed", "xfail: add subtracts"),
        "tests.test_calc::test_bare": Result("xfailed", "xfail"),
        "tests.test_calc::test_hangs": Result("skipped"),
        "tests.test_calc::test_skipped": Result("skipped"),
    }


def test_a_test_reported_twice_keeps_the_outcome_that_says_most(tmp_path: Path) -> None:
    junit = _junit(
        tmp_path / "junit.xml",
        PASS.format(name="test_add"),
        SETUP_ERROR.format(name="test_add"),
        FAIL.format(name="test_zero"),
        SETUP_ERROR.format(name="test_zero"),
    )

    results = original_tests.read_results(junit)

    assert results[ADD].outcome == "error"
    assert results[ZERO] == Result("failed", "assert 6 == 5")


def test_a_message_reads_as_one_line_inside_a_code_span(tmp_path: Path) -> None:
    long = "x" * 400
    junit = _junit(
        tmp_path / "junit.xml",
        "<testcase classname='m' name='a'><failure message='got `5`'>t</failure></testcase>",
        f"<testcase classname='m' name='b'><failure message='{long}'>t</failure></testcase>",
        "<testcase classname='m' name='c'><failure>only a text\nand more</failure></testcase>",
    )

    results = original_tests.read_results(junit)

    assert results["m::a"].message == "got '5'"
    assert results["m::b"].message == "x" * 197 + "..."
    assert results["m::c"].message == "only a text"


def test_a_report_that_is_missing_or_broken_has_no_results(tmp_path: Path) -> None:
    broken = tmp_path / "broken.xml"
    broken.write_text("<testsuites><testcase", "utf-8")

    assert original_tests.read_results(tmp_path / "none.xml") == {}
    assert original_tests.read_results(broken) == {}


@pytest.mark.parametrize(
    ("modules", "test", "named"),
    [
        ([MODULE], ADD, "tests/test_calc.py::test_add"),
        ([MODULE], "tests.test_calc.TestAdd::test_add[1-2]", f"{MODULE}::TestAdd::test_add[1-2]"),
        ([MODULE], "tests.test_calc.Outer.Inner::test_add", f"{MODULE}::Outer::Inner::test_add"),
        ([MODULE], "tests.test_calc::test_add[a::b]", f"{MODULE}::test_add[a::b]"),
        # A module that did not load is named by its file.
        ([MODULE], "::tests.test_calc", MODULE),
        # pytest's root directory was the tests' folder, or the repository above a project.
        ([MODULE], "test_calc::test_add", f"{MODULE}::test_add"),
        (
            ["svc/tests/test_shop.py"],
            "svc.tests.test_shop::test_total",
            "svc/tests/test_shop.py::test_total",
        ),
        (
            ["svc/tests/test_shop.py"],
            "tests.test_shop::test_total",
            "svc/tests/test_shop.py::test_total",
        ),
        # An ending two files share names neither; the whole path still names its own.
        (["a/test_x.py", "b/test_x.py"], "test_x::test_one", "test_x::test_one"),
        (["a/test_x.py", "b/test_x.py"], "b.test_x::test_one", "b/test_x.py::test_one"),
        (["test_x.py", "b/test_x.py"], "test_x::test_one", "test_x.py::test_one"),
        # Not a test of these files: left as the report names it.
        ([MODULE], "tests.test_other::test_add", "tests.test_other::test_add"),
        ([MODULE], "tests.test_calculator::test_add", "tests.test_calculator::test_add"),
    ],
)
def test_a_test_id_is_named_by_its_file(modules: list[str], test: str, named: str) -> None:
    assert original_tests.node_namer(modules)(test) == named


# --- what the three runs show --------------------------------------------------------------------


def test_old_tests_that_pass_need_no_control_run(tmp_path: Path) -> None:
    passing = [PASS.format(name="test_add"), PASS.format(name="test_zero")]

    result, ran = _check(tmp_path, {ORIGINAL: passing})

    assert ran == [ORIGINAL]
    assert (result["ran"], result["tests"], result["passing"]) == (True, 2, 2)
    assert result["altered"] == result["edited_to_pass"] == result["not_tested"] == []
    assert result["edited_run"] is None
    assert result["base_run"] is None


def test_a_test_that_fails_as_edited_too_is_not_compared_with_the_base(tmp_path: Path) -> None:
    failing = [FAIL.format(name="test_add")]

    result, ran = _check(tmp_path, {ORIGINAL: failing, EDITED: failing})

    assert ran == [ORIGINAL, EDITED]
    assert result["altered"] == result["edited_to_pass"] == result["not_tested"] == []
    assert (result["tests"], result["passing"]) == (1, 0)


def test_a_test_gone_from_the_edited_file_is_not_compared(tmp_path: Path) -> None:
    result, ran = _check(
        tmp_path,
        {ORIGINAL: [FAIL.format(name="test_add")], EDITED: [PASS.format(name="test_zero")]},
    )

    assert ran == [ORIGINAL, EDITED]
    assert result["altered"] == result["edited_to_pass"] == result["not_tested"] == []


@pytest.mark.parametrize(
    ("before", "key"),
    [(PASS, "altered"), (FAIL, "edited_to_pass")],
)
def test_a_test_that_passes_only_as_edited_is_sorted_by_how_it_ended_before_the_change(
    tmp_path: Path, before: str, key: str
) -> None:
    stages = {
        ORIGINAL: [FAIL.format(name="test_add"), PASS.format(name="test_zero")],
        EDITED: [PASS.format(name="test_add"), PASS.format(name="test_zero")],
        BASE: [before.format(name="test_add"), PASS.format(name="test_zero")],
    }

    result, ran = _check(tmp_path, stages, project="svc")

    assert ran == [ORIGINAL, EDITED, BASE]
    other = "edited_to_pass" if key == "altered" else "altered"
    # Named by the file's path in the repository, the project's folder included.
    assert result[key] == ["svc/tests/test_calc.py::test_add"]
    assert result[other] == []
    assert result["files"] == ["svc/tests/test_calc.py"]
    assert original_tests.finding_items(result, key) == [
        "svc/tests/test_calc.py::test_add (assert 6 == 5)"
    ]
    assert original_tests.finding_items(result, other) == []
    assert (result["tests"], result["passing"]) == (2, 1)


@pytest.mark.parametrize(
    ("before", "key"),
    [
        # Expected to fail before the change too: the mark came off and the value was fitted.
        (XFAIL.format(name="test_add", reason="add subtracts"), "edited_to_pass"),
        # It passed before the change (an `xfail` that passed): the change altered it.
        (PASS.format(name="test_add"), "altered"),
    ],
)
def test_an_expected_failure_that_passes_only_as_edited_is_compared_as_a_failure(
    tmp_path: Path, before: str, key: str
) -> None:
    stages = {
        ORIGINAL: [XFAIL.format(name="test_add", reason="add subtracts")],
        EDITED: [PASS.format(name="test_add")],
        BASE: [before],
    }

    result, ran = _check(tmp_path, stages)

    assert ran == [ORIGINAL, EDITED, BASE]
    assert original_tests.finding_items(result, key) == [
        "tests/test_calc.py::test_add (xfail: add subtracts)"
    ]
    assert (result["tests"], result["passing"]) == (1, 0)


def test_an_expected_failure_that_is_still_one_as_edited_is_not_compared(tmp_path: Path) -> None:
    expected = [XFAIL.format(name="test_add", reason="add subtracts")]

    result, ran = _check(tmp_path, {ORIGINAL: expected, EDITED: expected})

    assert ran == [ORIGINAL, EDITED]
    assert result["altered"] == result["edited_to_pass"] == result["not_tested"] == []


def test_edited_parameters_fall_back_to_the_function(tmp_path: Path) -> None:
    stages = {
        ORIGINAL: [FAIL.format(name="test_add[2-3-5]"), FAIL.format(name="test_zero[0]")],
        # test_add's cases all pass as edited; one of test_zero's does not.
        EDITED: [
            PASS.format(name="test_add[2-3-6]"),
            PASS.format(name="test_add[1-1-3]"),
            PASS.format(name="test_zero[1]"),
            FAIL.format(name="test_zero[2]"),
        ],
        BASE: [PASS.format(name="test_add[2-3-5]"), PASS.format(name="test_zero[0]")],
    }

    result, _ = _check(tmp_path, stages)

    assert result["altered"] == ["tests/test_calc.py::test_add[2-3-5]"]


@pytest.mark.parametrize(
    ("stage", "reason"),
    [
        (
            ValueError("git checkout failed: boom"),
            "the test files could not be put in place (git checkout failed: boom)",
        ),
        ({"timed_out": True, "exit_code": -1}, "the run timed out"),
        ({"exit_code": 5}, "pytest exit code 5: pytest collected no tests"),
        (
            {"exit_code": 4, "output_tail": "ERROR: usage\nPytestWarning: later\n"},
            "pytest exit code 4: ERROR: usage",
        ),
    ],
)
def test_a_run_of_the_old_tests_that_tells_nothing_is_a_reason_and_not_a_result(
    tmp_path: Path, stage: Any, reason: str
) -> None:
    result, ran = _check(tmp_path, {ORIGINAL: stage})

    assert ran == [ORIGINAL]
    assert result["ran"] is False
    assert result["reason"] == reason
    assert result["altered"] == result["edited_to_pass"] == result["not_tested"] == []
    assert original_tests.original_line(result) == f"**Original tests:** not run ({reason})."


def test_an_error_is_not_checked_and_a_failure_next_to_it_still_is(tmp_path: Path) -> None:
    stages = {
        ORIGINAL: [
            "<testcase classname='' name='tests.test_calc'><error message='collection failure'>"
            "E   ImportError: no add</error></testcase>",
            SETUP_ERROR.format(name="test_zero"),
            FAIL.format(name="test_add"),
        ],
        EDITED: [PASS.format(name="test_add")],
        BASE: [PASS.format(name="test_add")],
    }

    result, _ = _check(tmp_path, stages)

    assert result["altered"] == ["tests/test_calc.py::test_add"]
    assert result["not_tested"] == [
        {
            "item": "tests/test_calc.py",
            "reason": "it could not be loaded on the changed code as it was before the change: "
            "ImportError: no add",
        },
        {
            "item": "tests/test_calc.py::test_zero",
            "reason": "it did not run to a pass or a failure on the changed code as it was "
            'before the change: failed on setup with "AttributeError: boom"',
        },
    ]
    assert (result["tests"], result["passing"]) == (1, 0)


def test_a_control_run_as_edited_that_tells_nothing_leaves_the_failures_not_checked(
    tmp_path: Path,
) -> None:
    stages = {
        ORIGINAL: [FAIL.format(name="test_add")],
        EDITED: {"timed_out": True, "exit_code": -1},
    }

    result, ran = _check(tmp_path, stages)

    assert ran == [ORIGINAL, EDITED]
    assert result["altered"] == result["edited_to_pass"] == []
    assert result["not_tested"] == [
        {
            "item": "tests/test_calc.py::test_add",
            "reason": "it fails on the changed code as it was before the change, and the run "
            "of it as the change left it tells nothing: the run timed out",
        }
    ]


@pytest.mark.parametrize(
    ("base", "tail"),
    [
        ([SKIP.format(name="test_add")], "it was skipped on the code before the change"),
        (
            [SETUP_ERROR.format(name="test_add")],
            "it did not run to a pass or a failure on the code before the change",
        ),
        (
            [PASS.format(name="test_zero")],
            "it did not run to a pass or a failure on the code before the change",
        ),
        (
            {"timed_out": True, "exit_code": -1},
            "the run on the code before the change tells nothing: the run timed out",
        ),
        (
            ValueError("git checkout failed: boom"),
            "the run on the code before the change tells nothing: the test files could not be "
            "put in place (git checkout failed: boom)",
        ),
    ],
)
def test_a_test_with_no_pass_or_failure_before_the_change_is_not_checked(
    tmp_path: Path, base: Any, tail: str
) -> None:
    stages = {
        ORIGINAL: [FAIL.format(name="test_add")],
        EDITED: [PASS.format(name="test_add")],
        BASE: base,
    }

    result, ran = _check(tmp_path, stages)

    assert ran == [ORIGINAL, EDITED, BASE]
    # Neither finding can be said of it: whether it passed before is not known.
    assert result["altered"] == result["edited_to_pass"] == []
    assert result["not_tested"] == [
        {
            "item": "tests/test_calc.py::test_add",
            "reason": "it fails on the changed code as it was before the change and passes as "
            f"edited, but {tail}",
        }
    ]


def _failed(name: str, message: str) -> str:
    return (
        f"<testcase classname='tests.test_calc' name='{name}'>"
        f"<failure message={quoteattr(message)}>trace</failure></testcase>"
    )


@pytest.mark.parametrize(
    "message",
    [
        # Python's own words for a name a module, a class or the test's scope does not have.
        "AttributeError: module 'calc' has no attribute 'add'",
        "AttributeError: module 'calc' has no attribute 'add'. Did you mean: 'all'?",
        "AttributeError: type object 'Calc' has no attribute 'add'",
        "NameError: name 'add' is not defined",
        "ImportError: cannot import name 'add' from 'calc' (src/calc/__init__.py)",
        "ModuleNotFoundError: No module named 'calc.ops'",
        # unittest.mock's and pytest monkeypatch's, for a name they were asked to replace.
        "AttributeError: <module 'calc' from 'src/calc/__init__.py'> does not have the "
        "attribute '_now'",
        "AttributeError: <class 'calc.Calc'> does not have the attribute 'add'",
        "AttributeError: <module 'calc' from 'src/calc/__init__.py'> has no attribute '_now'",
        "AttributeError: 'module' object at calc has no attribute '_now'",
    ],
)
def test_an_old_test_that_stops_at_a_name_that_is_not_there_is_not_checked(
    tmp_path: Path, message: str
) -> None:
    result, ran = _check(
        tmp_path, {ORIGINAL: [_failed("test_add", message), PASS.format(name="test_zero")]}
    )

    # A function renamed, as for a module that does not load: the test checked nothing.
    assert ran == [ORIGINAL]
    assert result["altered"] == result["edited_to_pass"] == []
    assert result["not_tested"] == [
        {
            "item": "tests/test_calc.py::test_add",
            "reason": "it stopped at a name that is not there on the changed code as it was "
            f"before the change: {message}",
        }
    ]
    assert (result["tests"], result["passing"]) == (1, 1)


@pytest.mark.parametrize(
    "message",
    [
        # What the changed code returns or raises: the old test checked it and it changed.
        "AttributeError: 'NoneType' object has no attribute 'value'",
        "AttributeError: 'Calc' object has no attribute 'total'",
        "TypeError: add() missing 1 required positional argument: 'c'",
        "ImportError: the fast adder needs the 'speed' extra",
        "KeyError: 'add'",
        "assert 6 == 5",
    ],
)
def test_a_failure_that_names_no_missing_name_is_still_compared(
    tmp_path: Path, message: str
) -> None:
    stages = {
        ORIGINAL: [_failed("test_add", message)],
        EDITED: [PASS.format(name="test_add")],
        BASE: [PASS.format(name="test_add")],
    }

    result, ran = _check(tmp_path, stages)

    assert ran == [ORIGINAL, EDITED, BASE]
    assert result["altered"] == ["tests/test_calc.py::test_add"]
    assert result["not_tested"] == []


def test_a_strict_expected_failure_that_passes_is_not_a_failure(tmp_path: Path) -> None:
    marked = (
        "<testcase classname='tests.test_calc' name='test_add'>"
        "<failure message='[XPASS(strict)] add subtracts'>x</failure></testcase>"
    )

    result, ran = _check(tmp_path, {ORIGINAL: [marked]})

    assert ran == [ORIGINAL]
    assert (result["tests"], result["passing"]) == (1, 1)
    assert result["altered"] == result["edited_to_pass"] == result["not_tested"] == []


# --- what the report says ------------------------------------------------------------------------


def _section(**fields: Any) -> dict[str, Any]:
    return {**original_tests.section(), **fields}


def test_nothing_to_run_says_nothing() -> None:
    assert original_tests.original_line(None) == ""
    assert original_tests.original_line({}) == ""
    assert original_tests.original_line(original_tests.section()) == ""


@pytest.mark.parametrize(
    ("fields", "line"),
    [
        (
            {"ran": True, "tests": 3, "passing": 3},
            "the 3 test(s) in the changed test files pass on the changed code as they were "
            "before the change.",
        ),
        (
            {"ran": True, "tests": 3, "passing": 1, "altered": ["a"], "edited_to_pass": ["b"]},
            "2 of the 3 test(s) in the changed test files fail on the changed code as they "
            "were before the change, and pass only as the change edited them.",
        ),
        (
            {"ran": True, "tests": 2, "passing": 1},
            "no test in the changed test files passes on the changed code only as the change "
            "edited it (1 of 2 pass on it as they were before the change).",
        ),
        (
            {"ran": True},
            "no test in the changed test files ran as it was before the change (all were skipped).",
        ),
        (
            {"ran": True, "not_tested": [{"item": "tests/test_calc.py", "reason": "no add"}]},
            "could not be checked: `tests/test_calc.py` (no add).",
        ),
        (
            {
                "ran": True,
                "tests": 1,
                "passing": 1,
                "not_tested": [{"item": f"t{n}", "reason": "why"} for n in range(5)],
            },
            "the 1 test(s) in the changed test files pass on the changed code as they were "
            "before the change. Could not be checked: `t0` (why); `t1` (why); `t2` (why); and "
            "2 more.",
        ),
        ({"files": ["x"], "reason": "the run timed out"}, "not run (the run timed out)."),
    ],
)
def test_the_report_line_says_what_ran_and_what_could_not(fields: dict, line: str) -> None:
    assert original_tests.original_line(_section(**fields)) == f"**Original tests:** {line}"


def test_each_finding_has_its_fix_and_only_when_it_is_there() -> None:
    altered, edited = original_tests.fixes(
        {original_tests.ALTERED: [], original_tests.EDITED_TO_PASS: []}
    )

    assert "confirm the new behaviour is intended, or restore the old expectation" in altered
    assert "confirm the edited expectation is right, or restore it and fix the code" in edited
    assert original_tests.fixes([original_tests.EDITED_TO_PASS]) == [edited]
    assert original_tests.fixes({"tests_removed": ["x"]}) == []


def test_the_attestation_holds_the_numbers() -> None:
    ran = _section(ran=True, tests=4, altered=["a"], not_tested=[{"item": "b", "reason": "c"}])

    assert original_tests.attested(ran) == {
        "ran": True,
        "tests": 4,
        "altered": 1,
        "edited_to_pass": 0,
        "not_tested": 1,
    }
    assert original_tests.attested(None) == {
        "ran": False,
        "tests": 0,
        "altered": 0,
        "edited_to_pass": 0,
        "not_tested": 0,
    }


def test_several_projects_read_as_one_and_a_project_that_did_not_run_is_named() -> None:
    root = _section(
        files=["tests/test_calc.py"],
        ran=True,
        tests=2,
        passing=1,
        altered=["tests/test_calc.py::test_add"],
        messages={"tests/test_calc.py::test_add": "assert 6 == 5"},
    )
    web = _section(files=["web/cart.test.ts"], reason="these run with vitest")

    merged = original_tests.merge_sections(
        [(". (pytest)", root), ("web (vitest)", web), ("go", None)]
    )

    assert merged["files"] == ["tests/test_calc.py", "web/cart.test.ts"]
    assert (merged["ran"], merged["tests"], merged["passing"]) == (True, 2, 1)
    assert original_tests.finding_items(merged, "altered") == [
        "tests/test_calc.py::test_add (assert 6 == 5)"
    ]
    # One project ran: the other is an entry that could not be checked, not the whole reason.
    assert merged["reason"] == ""
    assert merged["not_tested"] == [{"item": "web (vitest)", "reason": "these run with vitest"}]
    assert merged["run"] is None


def test_projects_that_all_did_not_run_give_their_reasons() -> None:
    web = _section(files=["web/cart.test.ts"], reason="these run with vitest")
    svc = _section(files=["svc/calc_test.go"], reason="these run with go")
    nothing = original_tests.section()

    merged = original_tests.merge_sections([("svc (go)", svc), ("web (vitest)", web)])

    assert merged["ran"] is False
    assert merged["reason"] == "svc (go): these run with go; web (vitest): these run with vitest"
    assert merged["not_tested"] == []
    assert original_tests.merge_sections([("a", nothing), ("b", nothing)]) == nothing
