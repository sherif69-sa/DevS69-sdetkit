"""The main help lists the commands of PRODUCT_PLAN.md 3.6, and nothing else (plan item 1.11).

Shiko approved the list on 2026-12-09: the front door (`attack`, since plan item 2.3),
`gate fast` and `gate release`, `doctor`, `verify change`, `investigate`, `flake-hunter`,
`security`, `mcp` and `experimental`. Every other command moved under `sdetkit experimental`:
it still runs under its old name, with the experimental stamp on stderr.
"""

from __future__ import annotations

import contextlib
import io
import re
import subprocess
import sys

import pytest

from sdetkit import cli

MAIN_HELP = ["attack", "gate", "doctor", "verify", "investigate", "flake-hunter", "security", "mcp",
             "experimental"]  # fmt: skip
MOVED_IN_1_11 = {
    "chaos", "diagnose", "auto-fix", "adoption-surface", "repo", "init", "maintenance", "apiget",
    "cassette-get", "quarantine", "test-impact", "blast-radius", "shard", "genome", "polyglot",
    "perf", "provenance", "context", "bisect", "cluster", "replay", "prune", "verify-mocks",
    "mocks", "patch", "inspect", "policy", "ops", "workflow-governance-report",
}  # fmt: skip
VERIFY_OWN = {"patch", "score", "benchmark", "merge", "isolated", "network", "inventory",
              "mutation"}  # fmt: skip


def _listed(text: str) -> list[str]:
    # A command's line starts with four spaces; a wrapped help line starts with more.
    return [m[1] for line in text.splitlines() if (m := re.match(r"^    (\S+)", line))]


def test_the_main_help_lists_exactly_the_approved_commands() -> None:
    proc = subprocess.run(
        [sys.executable, "-m", "sdetkit", "--help"], capture_output=True, text=True, timeout=120
    )

    assert proc.returncode == 0
    assert sorted(_listed(proc.stdout)) == sorted(MAIN_HELP)


def test_every_other_command_is_experimental_or_an_old_name() -> None:
    hidden = set(cli.COMMANDS) - set(MAIN_HELP)

    assert hidden == {
        n for n in cli.COMMANDS if n in cli.EXPERIMENTAL or n in cli.DEPRECATED_ALIASES
    }
    assert MOVED_IN_1_11 <= set(cli.EXPERIMENTAL)


def test_verify_s_help_lists_only_change() -> None:
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        cli.main(["verify", "--help"])

    listed = {line.split()[0] for line in out.getvalue().splitlines()[3:] if line[:2] == "  "}
    assert listed == {"change"}
    assert {f"verify {sub}" for sub in VERIFY_OWN} <= set(cli.EXPERIMENTAL)


@pytest.mark.parametrize("name", sorted(MOVED_IN_1_11))
def test_a_moved_command_still_runs_under_its_old_name_with_the_stamp(
    name: str,
) -> None:
    # `--help` runs every command's own parser without touching the repository.
    sub = [next(iter(cli.SUBCOMMANDS[name]))] if name in cli.SUBCOMMANDS else []
    out, err = io.StringIO(), io.StringIO()

    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            rc = cli.main([name, *sub, "--help"])
        except SystemExit as exc:
            rc = exc.code

    assert rc in (0, None)
    assert "usage:" in out.getvalue()
    assert err.getvalue().startswith(f"experimental: `sdetkit {name}`")
