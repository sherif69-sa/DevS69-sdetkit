"""Read a command's stderr without the experimental stamp (PRODUCT_PLAN.md 1.8 and 1.11).

An experimental command prints one `experimental: ...` line on stderr before its own output.
Tests of what the command itself writes read stderr without that line; the stamp has its own
tests (tests/test_experimental_list.py, tests/test_main_help_list.py).
"""

from __future__ import annotations


def without_stamp(stderr: str) -> str:
    """`stderr` without the experimental stamp line."""

    return "".join(
        line for line in stderr.splitlines(keepends=True) if not line.startswith("experimental: ")
    )
