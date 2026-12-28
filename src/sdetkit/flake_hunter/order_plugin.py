"""The pytest plugin in every run of `sdetkit flake-hunter` (`-p _sdetkit_flake_order`).

flake-hunter copies this file into a temporary folder on PYTHONPATH, so it loads in the
project's own interpreter, where sdetkit may not be installed: it imports nothing of sdetkit,
and needs only Python 3.7 and pytest 5 (`pytest.ExitCode`). In each run it:

- leaves out of the run's arguments (the project's addopts, PYTEST_ADDOPTS and the command line)
  only the options that would run the tests in another schedule (pytest-xdist), stop the run
  early (-x, --maxfail, --sw), pick or reorder the tests from the last run (--lf, --ff, --nf),
  rerun a failing test until it passes (pytest-rerunfailures, pytest-retry, flaky), shuffle
  them (pytest-randomly, pytest-random-order) or leave out which tests failed (--no-summary).
  The project's selection (-m, -k, --deselect), import mode, plugins and every other option
  stay, so the run selects what the project's own run selects;
- runs the tests in the order SDETKIT_FLAKE_ORDER names: `reversed`, `shuffled:<seed>`, or as
  collected (empty). A string seed is hashed, so the order does not follow from the run seeds;
- counts a test that failed in the run and that the run then reported as passed, as a rerun
  plugin does when the test passes the next time, as failed: it says so in the summary
  (`FAILED <id> - ...`) and the run exits 1. Wherever the rerun plugin loaded, the exception the
  attempt raised shows it. A failure the run reports as an expected failure or a skip, as
  pytest's xfail or a hook of the project's does, is not counted;
- writes to the file SDETKIT_FLAKE_RECORD names the order the tests were collected, selected,
  set and run in, how many were deselected, the options it left out and which tests failed.
"""

from __future__ import annotations

import json
import os
import random
from collections.abc import Generator, Sequence
from typing import Any

import pytest

ORDER_ENV = "SDETKIT_FLAKE_ORDER"
RECORD_ENV = "SDETKIT_FLAKE_RECORD"
HIDDEN = "failed, then the run reported it as passed (a rerun plugin or hook hid the failure)"

# The options left out, as `--name` or `--name=value`: those that take no value, then those that
# take one.
_FLAGS = frozenset(
    {
        "--exitfirst",
        "--lf",
        "--last-failed",
        "--ff",
        "--failed-first",
        "--nf",
        "--new-first",
        "--sw",
        "--stepwise",
        "--sw-skip",
        "--stepwise-skip",
        "--sw-reset",
        "--stepwise-reset",
        "--looponfail",
        "--force-flaky",
        "--random-order",
        "--randomly-dont-reorganize",
        "--randomly-dont-reset-seed",
        "--no-summary",
    }
)
_VALUED = frozenset(
    {
        "--numprocesses",
        "--maxprocesses",
        "--dist",
        "--tx",
        "--maxfail",
        "--lfnf",
        "--last-failed-no-failures",
        "--reruns",
        "--reruns-delay",
        "--only-rerun",
        "--rerun-except",
        "--retries",
        "--retry-delay",
        "--max-runs",
        "--min-passes",
        "--randomly-seed",
        "--random-order-bucket",
        "--random-order-seed",
    }
)
# The short options pytest and pytest-xdist define: those that take a value, and the flags. A
# group of short options (`-xvs`) is split only when every letter is one of them.
_SHORT_VALUED = frozenset("kmpcoWrn")
_SHORT_FLAGS = frozenset("xqvslhVfd")
_SHORT_LEFT_OUT = frozenset("xfd")
# `-p NAME` loads a plugin: these shuffle the tests.
_SHUFFLERS = frozenset({"randomly", "pytest_randomly", "random_order", "random_order.plugin"})


def _short_group(token: str) -> tuple[str, str, str] | None:
    """(the flags, the option that takes a value or "", its attached value) of `-xvs`, `-vn4`;
    None when a letter is no short option pytest or pytest-xdist defines."""

    letters = token[1:]
    for index, letter in enumerate(letters):
        if letter in _SHORT_VALUED:
            return letters[:index], letter, letters[index + 1 :]
        if letter not in _SHORT_FLAGS:
            return None
    return letters, "", ""


def filter_args(args: Sequence[str]) -> tuple[list[str], list[str]]:
    """``args`` without the options that would hide a flaky test, and the ones left out."""

    kept: list[str] = []
    removed: list[str] = []
    index = 0
    while index < len(args):
        token = args[index]
        index += 1
        if token == "--":
            kept.extend(args[index - 1 :])
            break
        if token.startswith("--"):
            name, has_value, _ = token.partition("=")
            if name in _FLAGS:
                removed.append(token)
            elif name in _VALUED:
                removed.append(token)
                if not has_value and index < len(args):
                    removed.append(args[index])
                    index += 1
            else:
                kept.append(token)
            continue
        group = _short_group(token) if token.startswith("-") and len(token) > 1 else None
        if group is None:
            kept.append(token)
            continue
        flags, option, attached = group
        left_out = "".join(letter for letter in flags if letter in _SHORT_LEFT_OUT)
        flags = "".join(letter for letter in flags if letter not in _SHORT_LEFT_OUT)
        removed.extend(f"-{letter}" for letter in left_out)
        value: list[str] = []
        if option and not attached and index < len(args):
            value = [args[index]]
            index += 1
        plugin = (attached or "".join(value)).strip()
        if option == "n" or (option == "p" and plugin in _SHUFFLERS):
            removed.extend([f"-{option}{attached}", *value])
            option, attached, value = "", "", []
        if flags or option:
            kept.extend([f"-{flags}{option}{attached}", *value])
    return kept, removed


class _Run:
    """What one run collected, selected, set and ran, and which tests failed."""

    def __init__(self) -> None:
        self.removed: list[str] = []
        self.collected: list[str] = []
        self.selected: list[str] = []
        self.planned: list[str] = []
        self.executed: list[str] = []
        self.seen: set[str] = set()
        self.deselected = 0
        self.passed: set[str] = set()
        self.failed: set[str] = set()
        self.attempts_failed: set[str] = set()

    def hidden(self) -> list[str]:
        """The tests that failed in this run, while the run reported them as passed: a rerun
        plugin logged the failure as `rerun`, never logged it, or made its report a pass. One the
        run reports as an expected failure or a skip is none."""

        return sorted((self.attempts_failed - self.failed) & self.passed)

    def as_dict(self) -> dict[str, Any]:
        return {
            "removed": self.removed,
            "collected": self.collected,
            "selected": self.selected,
            "planned": self.planned,
            "executed": self.executed,
            "deselected": self.deselected,
            "passed": sorted(self.passed - self.attempts_failed),
            "failed": sorted(self.failed),
            "hidden": self.hidden(),
        }


_RUN = _Run()


def pytest_load_initial_conftests(early_config: Any, parser: Any, args: list[str]) -> None:
    # pytest's documented way to change the arguments before it parses them: by now they hold
    # the project's addopts and PYTEST_ADDOPTS, ahead of the command line.
    kept, _RUN.removed = filter_args(args)
    args[:] = kept


def pytest_itemcollected(item: pytest.Item) -> None:
    _RUN.collected.append(item.nodeid)


def pytest_deselected(items: Sequence[pytest.Item]) -> None:
    _RUN.deselected += len(items)


@pytest.hookimpl(trylast=True)
def pytest_collection_modifyitems(
    session: pytest.Session, config: pytest.Config, items: list[pytest.Item]
) -> None:
    _RUN.selected = [item.nodeid for item in items]
    order = os.environ.get(ORDER_ENV, "")
    if order == "reversed":
        items.reverse()
    elif order.startswith("shuffled:"):
        random.Random("sdetkit-order-" + order.split(":", 1)[1]).shuffle(items)
    _RUN.planned = [item.nodeid for item in items]


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item: pytest.Item, call: Any) -> Generator[None, Any, None]:
    # Every report made, logged or not: a rerun plugin may log a failure as `rerun`, or not at
    # all. One loaded ahead of this plugin (-p in addopts) wraps inside this wrapper and may turn
    # the failed report into a pass before it gets here, but the exception the attempt raised
    # stays in `call`. An expected failure raises too: `_Run.hidden` leaves out a test the run
    # does not report as passed.
    outcome = yield
    report = outcome.get_result()
    raised = call.excinfo is not None and not call.excinfo.errisinstance(pytest.skip.Exception)
    if report.failed or raised:
        _RUN.attempts_failed.add(item.nodeid)


def pytest_runtest_logreport(report: pytest.TestReport) -> None:
    if report.nodeid not in _RUN.seen:
        _RUN.seen.add(report.nodeid)
        _RUN.executed.append(report.nodeid)
    # pytest-rerunfailures logs each failed attempt with the outcome `rerun`, which is none of
    # pytest's own three.
    outcome: str = report.outcome
    if outcome == "rerun":
        _RUN.attempts_failed.add(report.nodeid)
    elif report.failed:
        _RUN.failed.add(report.nodeid)
        _RUN.attempts_failed.add(report.nodeid)
    elif report.passed and report.when == "call":
        _RUN.passed.add(report.nodeid)


def pytest_terminal_summary(terminalreporter: Any) -> None:
    for nodeid in _RUN.hidden():
        terminalreporter.write_line(f"FAILED {nodeid} - {HIDDEN}")


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    if _RUN.hidden() and session.exitstatus == pytest.ExitCode.OK:
        session.exitstatus = pytest.ExitCode.TESTS_FAILED
    record = os.environ.get(RECORD_ENV, "")
    if not record or hasattr(session.config, "workerinput"):
        # No record asked for, or a pytest-xdist worker: the controller writes it.
        return
    with open(record, "w", encoding="utf-8") as handle:
        json.dump(_RUN.as_dict(), handle)
