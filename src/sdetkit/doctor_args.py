"""Argument parser and flag handling for `sdetkit doctor`."""

from __future__ import annotations

import argparse
from collections.abc import Callable

from . import upgrade_audit
from .doctor_base import DEFAULT_RELEASE_FRESHNESS_BUCKETS, EVIDENCE_INCLUDES, EVIDENCE_PROFILES


def _split_cortex_args(argv: list[str]) -> tuple[bool, bool, str, str | None, list[str]]:
    diagnose = False
    prescribe = False
    output_format = "text"
    out_path: str | None = None
    inner: list[str] = []

    index = 0
    while index < len(argv):
        token = argv[index]
        if token == "--diagnose":
            diagnose = True
            index += 1
            continue
        if token == "--prescribe":
            prescribe = True
            index += 1
            continue
        if token == "--json":
            output_format = "json"
            index += 1
            continue
        if token == "--format":
            if index + 1 >= len(argv):
                raise SystemExit(2)
            output_format = argv[index + 1]
            index += 2
            continue
        if token.startswith("--format="):
            output_format = token.split("=", 1)[1]
            index += 1
            continue
        if token == "--failure-bundle":
            inner.append(token)
            index += 1
            inner.append(argv[index])
            index += 1
            continue
        if token.startswith("--failure-bundle="):
            inner.append(token)
            index += 1
            continue
        if token == "--out":
            if index + 1 >= len(argv):
                raise SystemExit(2)
            out_path = argv[index + 1]
            index += 2
            continue
        if token.startswith("--out="):
            out_path = token.split("=", 1)[1]
            index += 1
            continue
        inner.append(token)
        index += 1

    return diagnose, prescribe, output_format, out_path, inner


def _positive_seconds(text: str) -> int:
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"must be a whole number of seconds: {text!r}") from None
    if value <= 0:
        raise argparse.ArgumentTypeError(f"must be at least 1 second: {text!r}")
    return value


def _build_doctor_parser() -> argparse.ArgumentParser:
    """Build the argument parser for `sdetkit doctor`."""
    parser = argparse.ArgumentParser(
        prog="doctor",
        description=(
            "Diagnose the project: run its own tests, linter and type checker (pytest, ruff, "
            "mypy, configured as the project configures them), report each problem with its "
            "file and line, a fix and the command that proves the fix, then run the setup "
            "checkup. Running the tests runs the project's code (tests, conftest.py): run "
            "doctor only on a repository you trust, or use --checkup."
        ),
    )
    parser.add_argument(
        "--checkup",
        action="store_true",
        help="Run only the setup checkup (environment, packaging and repository checks), "
        "not the project's tests, linter or type checker. It runs no project code.",
    )
    parser.add_argument(
        "--quick",
        action="store_true",
        help="Skip the test suite: run the linter and the type checker only.",
    )
    parser.add_argument(
        "--timeout",
        type=_positive_seconds,
        default=None,
        metavar="SECONDS",
        help="Stop any one tool that runs longer than this (default: no limit).",
    )
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--format", choices=["text", "json", "md", "markdown"], default="text")
    parser.add_argument(
        "--explain",
        action="store_true",
        help="Emit prioritized remediation guidance with confidence scoring.",
    )
    parser.add_argument("--verbose", action="store_true")
    parser.add_argument("--ascii", action="store_true")
    parser.add_argument("--ci", action="store_true")
    parser.add_argument("--pre-commit", dest="pre_commit", action="store_true")
    parser.add_argument("--deps", action="store_true")
    parser.add_argument("--clean-tree", dest="clean_tree", action="store_true")
    parser.add_argument("--repo", "--repo-readiness", dest="repo_readiness", action="store_true")
    parser.add_argument(
        "--upgrade-audit",
        dest="upgrade_audit",
        action="store_true",
        help="Run dependency upgrade audit hints and impact analysis.",
    )
    parser.add_argument(
        "--upgrade-audit-offline",
        dest="upgrade_audit_offline",
        action="store_true",
        help="Use cached metadata only for upgrade-audit hints.",
    )
    parser.add_argument(
        "--upgrade-audit-signal",
        dest="upgrade_audit_signals",
        action="append",
        choices=["critical", "high", "medium", "watch", "investigate", "unknown"],
        default=None,
        help="Focus doctor upgrade-audit hints on specific upgrade signal severities.",
    )
    parser.add_argument(
        "--upgrade-audit-policy",
        dest="upgrade_audit_policies",
        action="append",
        choices=["allowed", "blocked", "no-spec"],
        default=None,
        help="Focus doctor upgrade-audit hints on version-policy status.",
    )
    parser.add_argument(
        "--upgrade-audit-package",
        dest="upgrade_audit_packages",
        action="append",
        default=None,
        help="Focus doctor upgrade-audit hints on one or more package names or glob patterns.",
    )
    parser.add_argument(
        "--upgrade-audit-group",
        dest="upgrade_audit_groups",
        action="append",
        default=None,
        help="Focus doctor upgrade-audit hints on dependency groups such as default, dev, test, or docs.",
    )
    parser.add_argument(
        "--upgrade-audit-source",
        dest="upgrade_audit_sources",
        action="append",
        default=None,
        help="Focus doctor upgrade-audit hints on manifest sources such as pyproject.toml or requirements.txt.",
    )
    parser.add_argument(
        "--upgrade-audit-metadata-source",
        dest="upgrade_audit_metadata_sources",
        action="append",
        choices=["pypi", "cache", "cache-stale", "offline-no-cache", "error"],
        default=None,
        help="Focus doctor upgrade-audit hints on where package metadata came from.",
    )
    parser.add_argument(
        "--upgrade-audit-lane",
        dest="upgrade_audit_lanes",
        action="append",
        choices=[
            "stabilize-manifests",
            "refresh-baselines",
            "upgrade-now",
            "next-maintenance-batch",
            "investigate-metadata",
            "policy-covered-watchlist",
            "backlog-watchlist",
        ],
        default=None,
        help="Focus doctor upgrade-audit hints on specific execution lanes.",
    )
    parser.add_argument(
        "--upgrade-audit-query",
        dest="upgrade_audit_queries",
        action="append",
        default=None,
        help="Focus doctor upgrade-audit hints using free-text search across packages, lanes, notes, and commands.",
    )
    parser.add_argument(
        "--upgrade-audit-impact-area",
        dest="upgrade_audit_impact_areas",
        action="append",
        choices=[
            "runtime-core",
            "quality-tooling",
            "integration-adapters",
            "docs-tooling",
            "packaging-release",
            "security-compliance",
            "repo-tooling",
        ],
        default=None,
        help="Focus doctor upgrade-audit hints on specific repo impact areas.",
    )
    parser.add_argument(
        "--upgrade-audit-manifest-action",
        dest="upgrade_audit_manifest_actions",
        action="append",
        choices=[
            "none",
            "refresh-pin",
            "raise-floor",
            "stage-upgrade",
            "plan-major-upgrade",
            "establish-baseline",
            "investigate-metadata",
        ],
        default=None,
        help="Focus doctor upgrade-audit hints on specific manifest actions.",
    )
    parser.add_argument(
        "--upgrade-audit-validation-command",
        dest="upgrade_audit_validation_commands",
        action="append",
        default=None,
        help=(
            "Focus doctor upgrade-audit hints on packages whose suggested validation commands "
            "match a command or glob pattern."
        ),
    )
    parser.add_argument(
        "--upgrade-audit-top",
        dest="upgrade_audit_top",
        type=int,
        default=None,
        help="Limit doctor upgrade-audit hint generation to the highest-risk N matching packages.",
    )
    parser.add_argument(
        "--upgrade-audit-repo-usage-tier",
        dest="upgrade_audit_repo_usage_tiers",
        action="append",
        choices=["hot-path", "active", "edge", "declared-only"],
        default=None,
        help="Focus doctor upgrade-audit hints on packages by repo-usage tier.",
    )
    parser.add_argument(
        "--upgrade-audit-release-freshness",
        dest="upgrade_audit_release_freshness",
        action="append",
        choices=list(
            getattr(upgrade_audit, "RELEASE_FRESHNESS_BUCKETS", DEFAULT_RELEASE_FRESHNESS_BUCKETS)
        ),
        default=None,
        help="Focus doctor upgrade-audit hints on selected target-release freshness buckets.",
    )
    parser.add_argument(
        "--upgrade-audit-min-release-age-days",
        dest="upgrade_audit_min_release_age_days",
        type=int,
        default=None,
        help="Focus doctor upgrade-audit hints on packages whose target release is at least N days old.",
    )
    parser.add_argument(
        "--upgrade-audit-max-release-age-days",
        dest="upgrade_audit_max_release_age_days",
        type=int,
        default=None,
        help="Focus doctor upgrade-audit hints on packages whose target release is at most N days old.",
    )
    parser.add_argument(
        "--upgrade-audit-used-in-repo-only",
        dest="upgrade_audit_used_in_repo_only",
        action="store_true",
        help="Limit doctor upgrade-audit hints to dependencies that appear in repo code or tests.",
    )
    parser.add_argument(
        "--upgrade-audit-outdated-only",
        dest="upgrade_audit_outdated_only",
        action="store_true",
        help="Limit doctor upgrade-audit hints to actionable upgrades only.",
    )
    parser.add_argument("--dev", action="store_true")
    parser.add_argument("--pyproject", action="store_true")
    parser.add_argument("--pr", action="store_true", help="print a PR-ready markdown summary")
    parser.add_argument(
        "--all",
        action="store_true",
        help="run the ascii, ci, deps, clean-tree and upgrade-audit checks; add --pre-commit, --repo, --release, --dev or --pyproject for the others",
    )
    parser.add_argument(
        "--enterprise",
        action="store_true",
        help=(
            "Run the enterprise reliability profile (full checks + strict policy + "
            "upgrade-audit optimization defaults)."
        ),
    )
    parser.add_argument("--release", action="store_true")
    parser.add_argument("--release-full", dest="release_full", action="store_true")
    parser.add_argument("--policy")
    parser.add_argument("--fail-on", choices=["low", "medium", "high"])
    parser.add_argument("--strict", action="store_true")
    parser.add_argument(
        "--enterprise-rerun-failed",
        action="store_true",
        help="Rerun only failed checks from the latest doctor workspace run (implies --enterprise).",
    )
    parser.add_argument(
        "--enterprise-rerun-high",
        action="store_true",
        help=(
            "Rerun only high-severity failed checks from the latest doctor workspace run "
            "(implies --enterprise)."
        ),
    )
    parser.add_argument(
        "--enterprise-rerun-top",
        type=int,
        default=None,
        help="Limit enterprise rerun modes to top N selected checks (after severity/failure filtering).",
    )
    parser.add_argument(
        "--enterprise-next-pass-only",
        action="store_true",
        help=(
            "Print only the enterprise next-pass command hint for automation handoff "
            "(implies --enterprise)."
        ),
    )
    parser.add_argument(
        "--enterprise-next-pass-exit-code",
        action="store_true",
        help=(
            "When used with --enterprise-next-pass-only, return 2 if a follow-up pass is "
            "recommended, else 0."
        ),
    )
    parser.add_argument("--out", default=None)
    parser.add_argument("--treat", action="store_true")
    parser.add_argument("--treat-only", dest="treat_only", action="store_true")
    parser.add_argument("--plan", action="store_true")
    parser.add_argument("--apply-plan", dest="apply_plan", default=None)
    parser.add_argument("--snapshot", default=None)
    parser.add_argument("--diff-snapshot", dest="diff_snapshot", default=None)
    parser.add_argument("--diff", action="store_true")
    parser.add_argument("--diff-context", type=int, default=3)
    parser.add_argument("--list-checks", action="store_true")
    parser.add_argument("--only", default=None)
    parser.add_argument("--skip", default=None)
    parser.add_argument(
        "--bundle",
        "--evidence-dir",
        dest="evidence_dir",
        default=None,
        help="Write doctor evidence files (doctor-evidence.json + doctor-evidence.md) to a target directory.",
    )
    parser.add_argument(
        "--evidence-profile",
        choices=list(EVIDENCE_PROFILES),
        default="full",
        help="Choose evidence density profile for doctor evidence output (default: full).",
    )
    parser.add_argument(
        "--evidence-include",
        choices=list(EVIDENCE_INCLUDES),
        default="all",
        help="Filter evidence output to failed, actionable, or all checks (default: all).",
    )
    parser.add_argument(
        "--workspace-root",
        default=None,
        help=(
            "Shared evidence workspace root for inspect/doctor run records "
            "(default: the project's folder in the user's cache; see SDETKIT_CACHE_DIR)."
        ),
    )
    parser.add_argument(
        "--no-workspace",
        action="store_true",
        help="Disable shared workspace run recording.",
    )

    parser.add_argument(
        "--diagnose",
        action="store_true",
        help="emit the public Doctor diagnosis contract instead of the standard doctor report",
    )

    parser.add_argument(
        "--prescribe",
        action="store_true",
        help="emit the public Doctor prescription contract instead of the standard doctor report",
    )
    parser.add_argument(
        "--failure-bundle",
        default="",
        help="Attach an adaptive failure intelligence bundle to Doctor Cortex diagnosis.",
    )
    report = parser.add_argument_group(
        "report contract",
        "Render the advisory doctor report contract (same checks and exit status) "
        "instead of the normal output; --format text, json or md, and --out, apply.",
    )
    report.add_argument(
        "--report-contract",
        action="store_true",
        help="Render the doctor report contract.",
    )
    report.add_argument(
        "--report-artifact-dir",
        metavar="DIR",
        default=None,
        help="With --report-contract: write doctor-report.json, doctor-report.md and "
        "doctor-report-manifest.json to DIR.",
    )
    report.add_argument(
        "--failure-vector-bundle",
        metavar="PATH",
        default=None,
        help="With --report-contract: attach a prebuilt sdetkit.failure_vector.bundle.v1 "
        "JSON file as evidence.",
    )
    return parser


def _apply_profile_and_selection(ns: argparse.Namespace, only_set: set[str]) -> None:
    """Turn check flags on for the enterprise profile and narrow them to `--only`."""
    if ns.enterprise:
        ns.all = True
        ns.release = True
        ns.release_full = True
        ns.dev = True
        ns.repo_readiness = True
        ns.pyproject = True
        ns.strict = True
        if ns.fail_on is None:
            ns.fail_on = "medium"
        if ns.upgrade_audit_top is None:
            ns.upgrade_audit_top = 15
        ns.upgrade_audit_used_in_repo_only = True
        ns.upgrade_audit_outdated_only = True

    if only_set:
        ns.ascii = False
        ns.ci = False
        ns.pre_commit = False
        ns.deps = False
        ns.clean_tree = False
        ns.repo_readiness = False
        ns.upgrade_audit = False
        ns.dev = False
        ns.pyproject = False
        ns.all = False
        ns.release = False
        ns.release_full = False

        if "pyproject" in only_set:
            ns.pyproject = True
        if "ascii" in only_set:
            ns.ascii = True
        if "ci_workflows" in only_set or "security_files" in only_set:
            ns.ci = True
        if "deps" in only_set:
            ns.deps = True
        if "clean_tree" in only_set:
            ns.clean_tree = True
        if "repo_readiness" in only_set:
            ns.repo_readiness = True
        if "pre_commit" in only_set:
            ns.pre_commit = True
        if "venv" in only_set or "dev_tools" in only_set:
            ns.dev = True
        if "release_meta" in only_set:
            ns.release = True
        if "upgrade_audit" in only_set:
            ns.upgrade_audit = True


def _expand_check_groups(
    ns: argparse.Namespace, release_any: bool, _is_selected: Callable[[str], bool]
) -> None:
    """Expand `--all`, the release flags and `--dev` into the checks they imply."""
    if ns.all:
        ns.ascii = True
        ns.ci = True
        ns.deps = True
        ns.clean_tree = True
        ns.upgrade_audit = True

    if release_any and _is_selected("release_meta"):
        ns.pyproject = True
        ns.clean_tree = True

    if getattr(ns, "release_full", False):
        ns.ascii = True
        ns.ci = True
        ns.pre_commit = True
        ns.deps = True
        ns.dev = True
        ns.repo_readiness = True
        ns.upgrade_audit = True

    if ns.dev and (ns.ci or ns.deps or ns.clean_tree):
        ns.pyproject = True
