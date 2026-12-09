from __future__ import annotations

import re
import subprocess
import sys


def test_root_help_lists_every_command_and_nothing_removed() -> None:
    from sdetkit.cli import COMMANDS, DEPRECATED_ALIASES, EXPERIMENTAL

    r = subprocess.run(
        [sys.executable, "-m", "sdetkit", "--help"],
        text=True,
        capture_output=True,
    )
    assert r.returncode == 0
    # A command's line starts with four spaces; a wrapped help line starts with more.
    listed = {m[1] for line in r.stdout.splitlines() if (m := re.match(r"^    (\S+)", line))}
    # Experimental commands are listed by `sdetkit experimental --help` (plan item 1.8).
    assert set(COMMANDS) - EXPERIMENTAL - set(DEPRECATED_ALIASES) <= listed
    assert listed & EXPERIMENTAL == set()
    for removed in ("playbooks", "legacy", "agent", "weekly-review", "kpi-audit"):
        assert removed not in listed


def test_unknown_command_is_a_usage_error() -> None:
    r = subprocess.run(
        [sys.executable, "-m", "sdetkit", "playbooks"],
        text=True,
        capture_output=True,
    )
    assert r.returncode == 2
    assert "invalid choice: 'playbooks'" in r.stderr
