"""Stand-ins for pytest plugins that reorder or rerun tests, installed the way pip installs them.

Each one is a module plus a `*.dist-info` folder whose `entry_points.txt` registers it under
`pytest11`, so pytest loads it on its own (autoload), as it loads the real plugin. The folder goes
on PYTHONPATH. They behave like the real ones where flake-hunter's runs meet them:

- `randomly` (pytest-randomly): shuffles the collected tests in every run, with a seed of its
  own unless `--randomly-seed` names one;
- `rerunfailures` (pytest-rerunfailures): runs a failing test again, up to `--reruns N` times or
  the `reruns` of its `flaky` marker, and logs each failed attempt with the outcome `rerun`;
- `retry` (pytest-retry's way of rerunning): runs a failing test again inside its own
  `pytest_runtest_makereport` hookwrapper, up to the `retries` of its `flaky` marker, and turns
  the report it got into the last attempt's, without logging the failed one. Named with `-p`
  ahead of flake-hunter's plugin, its wrapper runs inside flake-hunter's;
- `custom_exit_code` (pytest-custom_exit_code): `--suppress-tests-failed-exit-code` makes pytest
  exit 0 when tests failed.

sdetkit's test environment has none of these plugins, so the guards that need them run
everywhere.
"""

from __future__ import annotations

from pathlib import Path

RANDOMLY = '''"""A stand-in for pytest-randomly: shuffle the collected tests in every run."""

import os
import random

import pytest


def pytest_addoption(parser):
    group = parser.getgroup("randomly")
    group.addoption("--randomly-seed", default=None)
    group.addoption("--randomly-dont-reorganize", action="store_true", default=False)


@pytest.hookimpl(tryfirst=True)
def pytest_collection_modifyitems(config, items):
    if config.getoption("randomly_dont_reorganize"):
        return
    seed = config.getoption("randomly_seed")
    random.Random(seed if seed is not None else os.urandom(16)).shuffle(items)
'''

RERUNFAILURES = '''"""A stand-in for pytest-rerunfailures: run a failing test again, log each failure as `rerun`."""

from _pytest.runner import runtestprotocol


def pytest_addoption(parser):
    group = parser.getgroup("rerunfailures")
    group.addoption("--reruns", type=int, default=0)
    group.addoption("--reruns-delay", type=float, default=0)
    group.addoption("--only-rerun", action="append", default=None)
    group.addoption("--rerun-except", action="append", default=None)


def pytest_configure(config):
    config.addinivalue_line("markers", "flaky(reruns=1): run the test again when it fails")


def _reruns(item):
    marker = item.get_closest_marker("flaky")
    if marker is not None:
        return int(marker.kwargs.get("reruns", 1))
    return int(item.config.getoption("reruns") or 0)


def pytest_runtest_protocol(item, nextitem):
    reruns = _reruns(item)
    if not reruns:
        return None
    item.ihook.pytest_runtest_logstart(nodeid=item.nodeid, location=item.location)
    for attempt in range(reruns + 1):
        reports = runtestprotocol(item, nextitem=nextitem, log=False)
        again = attempt < reruns and any(report.failed for report in reports)
        for report in reports:
            if again and report.failed:
                report.outcome = "rerun"
            item.ihook.pytest_runtest_logreport(report=report)
        if not again:
            break
    item.ihook.pytest_runtest_logfinish(nodeid=item.nodeid, location=item.location)
    return True


def pytest_report_teststatus(report):
    if report.outcome == "rerun":
        return "rerun", "R", ("RERUN", {"yellow": True})
    return None
'''


RETRY = '''"""A stand-in for a plugin that reruns a failing test inside its makereport hookwrapper."""

import pytest


def pytest_configure(config):
    config.addinivalue_line("markers", "flaky(retries=1): run the test again when it fails")


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    outcome = yield
    report = outcome.get_result()
    marker = item.get_closest_marker("flaky")
    if call.when != "call" or not report.failed or marker is None:
        return
    for _ in range(int(marker.kwargs.get("retries", 1))):
        again = pytest.CallInfo.from_call(
            lambda: item.ihook.pytest_runtest_call(item=item), when="call"
        )
        retry = pytest.TestReport.from_item_and_call(item, again)
        report.outcome, report.longrepr = retry.outcome, retry.longrepr
        if retry.passed:
            break
'''

CUSTOM_EXIT_CODE = '''"""A stand-in for pytest-custom_exit_code: exit 0 when tests failed, if asked."""

import pytest


def pytest_addoption(parser):
    group = parser.getgroup("custom-exit-code")
    group.addoption("--suppress-tests-failed-exit-code", action="store_true", default=False)


@pytest.hookimpl(trylast=True)
def pytest_sessionfinish(session, exitstatus):
    failed = exitstatus == pytest.ExitCode.TESTS_FAILED
    if failed and session.config.getoption("suppress_tests_failed_exit_code"):
        session.exitstatus = pytest.ExitCode.OK
'''


def install(site: Path, entry_point: str, module: str, source: str) -> Path:
    """Write ``module`` into ``site`` with a dist-info that registers it as ``entry_point``."""

    site.mkdir(parents=True, exist_ok=True)
    (site / f"{module}.py").write_text(source, encoding="utf-8")
    info = site / f"fake_{entry_point}-1.0.dist-info"
    info.mkdir()
    (info / "METADATA").write_text(
        f"Metadata-Version: 2.1\nName: fake-{entry_point}\nVersion: 1.0\n", encoding="utf-8"
    )
    (info / "entry_points.txt").write_text(
        f"[pytest11]\n{entry_point} = {module}\n", encoding="utf-8"
    )
    return site


def install_randomly(site: Path) -> Path:
    return install(site, "randomly", "pytest_randomly", RANDOMLY)


def install_rerunfailures(site: Path) -> Path:
    return install(site, "rerunfailures", "pytest_rerunfailures", RERUNFAILURES)


def install_retry(site: Path) -> Path:
    return install(site, "retry", "pytest_retry", RETRY)


def install_custom_exit_code(site: Path) -> Path:
    return install(site, "custom_exit_code", "pytest_custom_exit_code", CUSTOM_EXIT_CODE)
