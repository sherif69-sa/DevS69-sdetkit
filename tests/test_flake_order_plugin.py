"""The options flake-hunter's runs leave out, and the ones they keep (planned PR 2 of Q13).

flake-hunter keeps the project's pytest options, so its runs select what the project's own run
selects. It leaves out only what would schedule the tests otherwise, stop a run early, rerun a
failing test until it passes, shuffle the tests or drop the summary that names the failing
ones: with any of those, the runs would not be in the orders the report names, a flaky test
would read as a pass, or the finding could not name it.
"""

from __future__ import annotations

import pytest

from sdetkit.flake_hunter.order_plugin import filter_args


def test_the_projects_selection_and_plugins_are_kept() -> None:
    args = [
        "-m", "not stress", "-k", "fast or slow", "--import-mode=importlib", "-p", "pytester",
        "-p", "no:cacheprovider", "--doctest-modules", "--strict-markers", "--strict-config",
        "-rA", "-ra", "-W", "error::DeprecationWarning", "--deselect", "tests/test_x.py::test_y",
        "-o", "xfail_strict=true", "--timeout=30", "--count", "3", "-p", "no:xdist", "tests",
    ]  # fmt: skip

    assert filter_args(args) == (args, [])


@pytest.mark.parametrize(
    ("options", "removed"),
    [
        # pytest-xdist: the tests run in worker processes, not in the order flake-hunter sets.
        (["-n", "auto"], ["-n", "auto"]),
        (["-n4"], ["-n4"]),
        (["--numprocesses=4", "--maxprocesses", "2"], ["--numprocesses=4", "--maxprocesses", "2"]),
        (["--dist", "loadscope", "--tx", "2*popen", "-d"], ["--dist", "loadscope", "--tx", "2*popen", "-d"]),
        (["-f"], ["-f"]),
        (["--looponfail"], ["--looponfail"]),
        # Stop a run at the first failures: the tests after them never run.
        (["-x"], ["-x"]),
        (["--exitfirst", "--maxfail=2", "--maxfail", "3"], ["--exitfirst", "--maxfail=2", "--maxfail", "3"]),
        (["--sw", "--stepwise-skip", "--sw-reset"], ["--sw", "--stepwise-skip", "--sw-reset"]),
        # Pick or reorder the tests from the last run.
        (["--lf", "--last-failed", "--lfnf", "all"], ["--lf", "--last-failed", "--lfnf", "all"]),
        (["--ff", "--failed-first", "--nf", "--new-first"], ["--ff", "--failed-first", "--nf", "--new-first"]),
        # Rerun a failing test until it passes: pytest-rerunfailures, pytest-retry and flaky.
        (["--reruns", "3", "--reruns-delay=1"], ["--reruns", "3", "--reruns-delay=1"]),
        (["--only-rerun", "OSError", "--rerun-except=AssertionError"], ["--only-rerun", "OSError", "--rerun-except=AssertionError"]),
        (["--retries", "2", "--retry-delay", "1"], ["--retries", "2", "--retry-delay", "1"]),
        (["--force-flaky", "--max-runs=3", "--min-passes", "1"], ["--force-flaky", "--max-runs=3", "--min-passes", "1"]),
        # Shuffle the tests: pytest-randomly and pytest-random-order.
        (["-p", "randomly", "--randomly-seed=1"], ["-p", "randomly", "--randomly-seed=1"]),
        (["-ppytest_randomly", "--randomly-dont-reorganize"], ["-ppytest_randomly", "--randomly-dont-reorganize"]),
        (["--random-order", "--random-order-bucket=module", "--random-order-seed", "4"], ["--random-order", "--random-order-bucket=module", "--random-order-seed", "4"]),
        # Leave the summary, which names the failing tests, out of the output.
        (["--no-summary"], ["--no-summary"]),
    ],
)  # fmt: skip
def test_what_would_hide_a_flaky_test_is_left_out(options: list[str], removed: list[str]) -> None:
    assert filter_args(["-q", *options, "tests"]) == (["-q", "tests"], removed)


def test_a_flag_inside_a_group_of_short_options_is_left_out_alone() -> None:
    assert filter_args(["-xvs", "-qx", "-vn4", "-vrA"]) == (
        ["-vs", "-q", "-v", "-vrA"],
        ["-x", "-x", "-n4"],
    )
    assert filter_args(["-vn", "2", "tests"]) == (["-v", "tests"], ["-n", "2"])


def test_an_option_it_does_not_know_is_kept_with_its_value() -> None:
    # `-Dxfoo` is no pytest option: its letters are not split up, `x` included. A value is not
    # read as an option either.
    args = ["-Dxfoo", "--cov=src", "--cov-report", "term", "-k", "not x", "-o", "x=-x"]

    assert filter_args(args) == (args, [])


def test_nothing_after_a_double_dash_is_an_option() -> None:
    assert filter_args(["-x", "--", "-x"]) == (["--", "-x"], ["-x"])
