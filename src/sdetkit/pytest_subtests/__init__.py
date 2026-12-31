"""Pytest plugin for JUnit output with separate parent and subtest results.

Pass -p sdetkit.pytest_subtests to pytest when SDETKit is installed. Doctor
and the change verifier also support projects with pytest in a separate
environment. Put only the directory containing the standalone plugin on
their import path, never SDETKit's own site-packages.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

from ._sdetkit_subtests import SUBTEST_COLLECTION as SUBTEST_COLLECTION
from ._sdetkit_subtests import pytest_configure as pytest_configure

PLUGIN = "_sdetkit_subtests"
_CHILD = re.compile(r"\[subtest-[0-9a-f]{32}-[1-9][0-9]*\]\Z")


def plugin_path(existing: str) -> str:
    directory = str(Path(__file__).resolve().parent)
    return os.pathsep.join([directory, existing]) if existing else directory


def parent_id(test: str) -> str:
    """Subtests are reported separately but pytest selects their parent."""
    return _CHILD.sub("", test)
