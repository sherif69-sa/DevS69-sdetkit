"""Require one passing pytest result per declared case in this CI selection.

Run only after pytest exits zero, with a fresh JUnit path in the same job.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from sdetkit.junit import ReportError, read_report
from tests.planted_proof import PROJECTS

_CATCH = "test_each_planted_defect_is_caught_by_its_lane"
# The same network job exercises these integrations. Keep requiring them even
# if a changed marker silently deselects one of them.
_INTEGRATIONS = (
    "tests.test_verify_change_java::test_a_maven_fix_is_verified_with_the_tests_that_prove_it",
    "tests.test_verify_change_java::test_a_maven_regression_fails_and_a_removed_test_is_caught",
    "tests.test_verify_change_java::test_maven_mutants_find_the_line_no_test_checks",
    "tests.test_verify_change_java::test_a_gradle_fix_is_verified_and_a_regression_fails",
    "tests.test_verify_change_java::test_coverage_is_measured_when_the_pom_sets_its_own_arg_line",
    "tests.test_osv::test_the_real_osv_knows_lodash_4_17_20",
)


def required(mode: str) -> set[str]:
    network = mode == "network"
    cases = list(_INTEGRATIONS) if network else []
    for project in PROJECTS:
        language = project.name.lower()
        suffix = {"python": "", "javascript": "_js"}.get(language, "_langs")
        module = f"tests.test_planted_matrix{suffix}::"
        prefix = f"{language}-" if suffix == "_langs" else ""
        for defect in project.defects:
            source = project.source(defect)
            if source == "gap":
                continue
            if not network and defect.network:
                cases.append(
                    f"tests.test_planted_evidence::test_lookup_limit_offline[{language}-{defect.id}]"
                )
            if (source != "default") == network:
                cases.append(f"{module}{_CATCH}[{prefix}{defect.id}]")
        # Exercise the clean base and both whole-project controls too.
        if bool(project.downloads) == network:
            param = f"[{language}]" if prefix else ""
            clean = {"python": "", "javascript": "_that_reads_javascript"}.get(
                language, "_that_reads_the_language"
            )
            verdict = "ships" if language == "python" else "never_refuses"
            cases.extend(
                [
                    f"{module}test_the_clean_project_passes_every_lane{clean}{param}",
                    f"{module}test_the_whole_front_door_{verdict}_the_clean_project_for_a_release{param}",
                    f"{module}test_the_whole_front_door_refuses_a_planted_project_for_a_release{param}",
                ]
            )
    if not cases or len(set(cases)) != len(cases):
        raise ValueError("empty or duplicate planted proof selection")
    return set(cases)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("default", "network"))
    parser.add_argument("report", type=Path)
    args = parser.parse_args(argv)
    expected = required(args.mode)
    try:
        outcomes = read_report(args.report, pytest=True).outcomes
    except (ReportError, OSError) as exc:
        print(f"Cannot verify planted proof: {exc}", file=sys.stderr)
        return 1
    problems = {}
    for case in sorted(expected | outcomes.keys()):
        result = outcomes.get(case, "missing")
        if case in expected:
            if result != "passed":
                problems[case] = result
        elif args.mode == "network" or f"::{_CATCH}[" in case:
            problems[case] = "unexpected"
        elif result == "failed" or (result == "skipped" and case.startswith("tests.test_planted_")):
            problems[case] = result
    for case, problem in problems.items():
        print(f"{case}: {problem}", file=sys.stderr)
    if problems:
        return 1
    catches = sum(f"::{_CATCH}[" in case for case in expected)
    print(f"{args.mode}: {catches} planted cases and {len(expected) - catches} controls passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
