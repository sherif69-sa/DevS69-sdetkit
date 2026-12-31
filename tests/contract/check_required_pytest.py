"""Run named module-level CI tests and require a passing JUnit record for each one."""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

from sdetkit.junit import ReportError, read_report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--junitxml", type=Path, required=True)
    parser.add_argument("-m", choices=["network"])
    parser.add_argument("cases", nargs="+")
    args = parser.parse_args()
    if args.junitxml.exists() or args.junitxml.is_symlink():
        parser.error(f"expected a fresh report path: {args.junitxml}")
    expected = {case.replace("/", ".").replace(".py::", "::") for case in args.cases}
    if len(expected) != len(args.cases):
        parser.error("duplicate required test")

    command = [sys.executable, "-m", "pytest", "-v", "-rs", "-p", "no:cacheprovider"]
    if args.m:
        command.extend(["-m", args.m])
    result = subprocess.run([*command, f"--junitxml={args.junitxml}", *args.cases], check=False)
    if result.returncode:
        return result.returncode

    # Pytest can exit zero with skipped cases, or when -m selected only some of them.
    try:
        outcomes = read_report(args.junitxml, pytest=True).outcomes
    except ReportError as exc:
        print(f"Cannot verify required tests: {exc}", file=sys.stderr)
        return 1
    if outcomes != dict.fromkeys(expected, "passed"):
        for case in sorted(expected | outcomes.keys()):
            status = outcomes.get(case, "missing")
            if case not in expected or status != "passed":
                print(f"{case}: {status if case in expected else 'unexpected'}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
