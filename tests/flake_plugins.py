"""Stand-ins for pytest plugins that reorder or rerun tests, installed the way pip installs them.

Each one is a module plus a `*.dist-info` folder whose `entry_points.txt` registers it under
`pytest11`, so pytest loads it on its own (autoload), as it loads the real plugin. The folder goes
on PYTHONPATH. They behave like the real ones where flake-hunter's runs meet them:

- `randomly` (pytest-randomly): shuffles the collected tests in every run, with a seed of its
  own unless `--randomly-seed` names one;
- `rerunfailures` (pytest-rerunfailures): runs a failing test again, up to `--reruns N` times or
  the `reruns` of its `flaky` marker, and logs each failed attempt with the outcome `rerun`.

sdetkit's test environment has neither plugin, so the guards that need them run everywhere.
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
