"""Standalone pytest plugin. The project interpreter may not have SDETKit."""

from __future__ import annotations

import hashlib
import json
import os
from collections import Counter
from copy import copy
from typing import Any

_NAME = "sdetkit-junit-subtests"


def _identity(report: Any) -> str:
    # Use pytest's own context. Avoid copying potentially sensitive parameter
    # values into shareable test names. Sort keyword names for reproducibility.
    context = report.context
    label = json.dumps([context.msg, dict(context.kwargs)], sort_keys=True, default=repr)
    return hashlib.sha256(label.encode()).hexdigest()[:32]


SUBTEST_COLLECTION = "SDETKIT_COLLECTED_SUBTEST_PARENTS"


class _Collection:
    def pytest_collection_finish(self, session: Any) -> None:
        from unittest import TestCase

        # Children are created at runtime. Even an inherited unittest method
        # or an indirect fixture may open a subtest on the base revision.
        for item in session.items:
            cls = getattr(item, "cls", None)
            # A test taking request can look up subtests dynamically. Many
            # unrelated autouse fixtures take request too, so check direct args.
            fixtures = getattr(item, "_fixtureinfo", None)
            if (
                "subtests" in getattr(item, "fixturenames", ())
                or "request" in getattr(fixtures, "argnames", ())
                or (isinstance(cls, type) and issubclass(cls, TestCase))
            ):
                print(SUBTEST_COLLECTION)
                return


def pytest_configure(config: Any) -> None:
    if config.option.collectonly and os.environ.get("SDETKIT_CHECK_SUBTEST_PARENTS") == "1":
        if not config.pluginmanager.hasplugin(_NAME):
            config.pluginmanager.register(_Collection(), _NAME)
        return
    worker = hasattr(config, "workerinput")
    if not getattr(config.option, "xmlpath", None) or config.pluginmanager.hasplugin(_NAME):
        return

    import pytest

    class SubtestCases:
        @pytest.hookimpl(tryfirst=True)
        def pytest_runtest_logreport(self, report: Any) -> None:
            if worker and _is_subtest(report):
                # Leave the collection ID unchanged for xdist. Carry the key
                # before xdist quotes context values during deserialization.
                report.sdetkit_subtest_key = _identity(report)

        def pytest_sessionstart(self, session: Any) -> None:
            if worker:
                return
            # Only the XML writer should see synthetic case IDs. Changing the
            # shared report breaks terminal progress and other pytest plugins.
            from _pytest.junitxml import LogXML

            manager = session.config.pluginmanager
            for writer in manager.get_plugins():
                if isinstance(writer, LogXML):
                    _wrap_writer(manager, writer)

    config.pluginmanager.register(SubtestCases(), _NAME)


def _is_subtest(report: Any) -> bool:
    return type(report).__name__ in {"SubtestReport", "SubTestReport"} and hasattr(
        report, "context"
    )


def _wrap_writer(manager: Any, writer: Any) -> None:
    # pytest groups reports by nodeid but counts each subtest. Give the
    # session's XML plugin a copy with a distinct ID before it groups them.
    # No global patch, postprocessing or changes to declared totals.
    import pytest

    emit = writer.pytest_runtest_logreport
    occurrences: Counter[tuple[str, str]] = Counter()

    # Pytest finalizes the parent outcome after processing its children.
    @pytest.hookimpl(trylast=True)
    def record(report: Any) -> None:
        if _is_subtest(report):
            parent = report.nodeid
            key = getattr(report, "sdetkit_subtest_key", None) or _identity(report)
            occurrences[parent, key] += 1
            report = copy(report)
            report.nodeid = f"{parent}[subtest-{key}-{occurrences[parent, key]}]"
        emit(report)

    # Pluggy binds hooks at registration. Keep the same writer, configuration
    # and session lifecycle while replacing this one bound callback.
    name = manager.get_name(writer)
    manager.unregister(writer)
    writer.pytest_runtest_logreport = record
    manager.register(writer, name)
