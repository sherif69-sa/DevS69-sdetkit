from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Protocol

from .dependency_map.blast_radius import evaluate_blast_radius
from .verdict import (
    NO_SHIP,
    NOT_RUN,
    REVIEW,
    SHIP,
    build_verdict,
    combine_verdicts,
    normalize_decision,
    verdict_from_output,
)

SCHEMA_VERSION = "sdetkit.safety_gate.v1"

FALSE_AUTHORITY_FIELDS = (
    "automation_allowed",
    "patch_application_allowed",
    "security_dismissal_allowed",
    "merge_authorized",
    "semantic_equivalence_claim",
)


class FailureVectorLike(Protocol):
    @property
    def failure_class(self) -> str:
        raise NotImplementedError

    @property
    def risk(self) -> str:
        raise NotImplementedError

    @property
    def scope(self) -> str:
        raise NotImplementedError

    @property
    def safe_fix_candidate(self) -> bool:
        raise NotImplementedError

    @property
    def affected_files(self) -> tuple[str, ...]:
        raise NotImplementedError

    @property
    def local_repro_command(self) -> str | None:
        raise NotImplementedError


SAFE_FIX_CLASSES = frozenset({"formatter_only", "lint"})

GENERAL_BLOCKED_ACTIONS = (
    "delete or " + "weaken tests",
    "skip CI or " + "verifier checks",
    "edit workflow gates " + "to hide the failure",
    "modify files outside allowed_files",
)


@dataclass(frozen=True)
class SafetyGateDecision:
    failure_class: str
    risk: str
    scope: str
    failure_kind: str
    affected_surface: str
    ownership_area: str
    retryability: str
    security_relevance: bool
    recommended_next_human_action: str
    reporting_only: bool
    automation_allowed: bool
    patch_application_allowed: bool
    security_dismissal_allowed: bool
    merge_authorized: bool
    semantic_equivalence_claim: bool
    safe_fix_allowed: bool
    review_first: bool
    reason: str
    allowed_files: tuple[str, ...]
    blocked_actions: tuple[str, ...]
    proof_commands: tuple[str, ...]
    schema_version: str = SCHEMA_VERSION

    def to_dict(self) -> dict[str, object]:
        payload = asdict(self)
        payload["allowed_files"] = list(self.allowed_files)
        payload["blocked_actions"] = list(self.blocked_actions)
        payload["proof_commands"] = list(self.proof_commands)
        return payload


def evaluate_failure_vector(vector: FailureVectorLike) -> SafetyGateDecision:
    contract = _normalized_contract(vector)
    safe_fix_allowed = _safe_fix_allowed(vector, contract)

    return SafetyGateDecision(
        failure_class=vector.failure_class,
        risk=vector.risk,
        scope=vector.scope,
        failure_kind=str(contract["failure_kind"]),
        affected_surface=str(contract["affected_surface"]),
        ownership_area=str(contract["ownership_area"]),
        retryability=str(contract["retryability"]),
        security_relevance=bool(contract["security_relevance"]),
        recommended_next_human_action=str(contract["recommended_next_human_action"]),
        reporting_only=bool(contract["reporting_only"]),
        automation_allowed=bool(contract["automation_allowed"]),
        patch_application_allowed=bool(contract["patch_application_allowed"]),
        security_dismissal_allowed=bool(contract["security_dismissal_allowed"]),
        merge_authorized=bool(contract["merge_authorized"]),
        semantic_equivalence_claim=bool(contract["semantic_equivalence_claim"]),
        safe_fix_allowed=safe_fix_allowed,
        review_first=not safe_fix_allowed,
        reason=_decision_reason(vector, contract, safe_fix_allowed),
        allowed_files=vector.affected_files if safe_fix_allowed else (),
        blocked_actions=GENERAL_BLOCKED_ACTIONS,
        proof_commands=_proof_commands(vector),
    )


def write_safety_gate_decision(decision: SafetyGateDecision, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(decision.to_dict(), indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def render_safety_gate_decision_report(decision: SafetyGateDecision) -> str:
    allowed = "yes" if decision.safe_fix_allowed else "no"
    review_first = "yes" if decision.review_first else "no"
    security_relevance = "yes" if decision.security_relevance else "no"
    reporting_only = "yes" if decision.reporting_only else "no"
    allowed_files = ", ".join(decision.allowed_files) if decision.allowed_files else "none"
    proof_commands = ", ".join(decision.proof_commands) if decision.proof_commands else "none"

    return "\n".join(
        [
            "# Safety Gate Decision",
            "",
            f"- schema_version: `{decision.schema_version}`",
            f"- failure_class: `{decision.failure_class}`",
            f"- risk: `{decision.risk}`",
            f"- scope: `{decision.scope}`",
            f"- failure_kind: `{decision.failure_kind}`",
            f"- affected_surface: `{decision.affected_surface}`",
            f"- ownership_area: `{decision.ownership_area}`",
            f"- retryability: `{decision.retryability}`",
            f"- security_relevance: `{security_relevance}`",
            (f"- recommended_next_human_action: `{decision.recommended_next_human_action}`"),
            f"- reporting_only: `{reporting_only}`",
            f"- safe_fix_allowed: `{allowed}`",
            f"- review_first: `{review_first}`",
            f"- reason: `{decision.reason}`",
            f"- allowed_files: `{allowed_files}`",
            f"- proof_commands: `{proof_commands}`",
            "- automation_allowed: `false`",
            "- patch_application_allowed: `false`",
            "- security_dismissal_allowed: `false`",
            "- merge_authorized: `false`",
            "- semantic_equivalence_claim: `false`",
            "",
        ]
    )


def _safe_fix_allowed(
    vector: FailureVectorLike,
    contract: Mapping[str, object],
) -> bool:
    return (
        _contract_preserves_authority_boundary(contract)
        and not bool(contract["security_relevance"])
        and str(contract["failure_kind"]) in SAFE_FIX_CLASSES
        and str(contract["retryability"]) != "human_review_required"
        and vector.safe_fix_candidate
        and vector.failure_class in SAFE_FIX_CLASSES
        and vector.risk == "low"
        and vector.scope == "pr_owned_only"
        and bool(vector.affected_files)
        and bool(vector.local_repro_command)
    )


def _decision_reason(
    vector: FailureVectorLike,
    contract: Mapping[str, object],
    safe_fix_allowed: bool,
) -> str:
    if safe_fix_allowed:
        return (
            "normalized failure-vector contract is low-risk, PR-owned, "
            "mechanically eligible, and has required proof"
        )
    if not _contract_preserves_authority_boundary(contract):
        return "normalized failure-vector contract does not preserve authority boundary"
    if bool(contract["security_relevance"]):
        return "normalized failure-vector contract marks this security-relevant"
    if str(contract["retryability"]) == "human_review_required":
        return (
            f"failure_class {vector.failure_class!r} requires human review "
            "by normalized failure-vector contract"
        )
    if not vector.safe_fix_candidate:
        return (
            f"failure_class {vector.failure_class!r} is review-first or not mechanically eligible"
        )
    if not vector.affected_files:
        return "safe candidate lacks affected files, so patch scope cannot be verified"
    if not vector.local_repro_command:
        return "safe candidate lacks local repro command, so required proof cannot be selected"
    if vector.scope != "pr_owned_only":
        return f"scope {vector.scope!r} is not eligible for mechanical remediation"
    if vector.risk != "low":
        return f"risk {vector.risk!r} requires human review"
    return "failure vector does not satisfy SafetyGate eligibility"


def _proof_commands(vector: FailureVectorLike) -> tuple[str, ...]:
    commands: list[str] = []
    if vector.local_repro_command:
        commands.append(vector.local_repro_command)
    commands.append("make proof-after-format")
    return tuple(commands)


def _normalized_contract(vector: FailureVectorLike) -> dict[str, object]:
    raw = _contract_from_vector(vector)
    return {
        "failure_kind": _contract_text(raw, "failure_kind", vector.failure_class),
        "affected_surface": _contract_text(
            raw,
            "affected_surface",
            _affected_surface(vector.affected_files),
        ),
        "ownership_area": _contract_text(
            raw,
            "ownership_area",
            _ownership_area(vector),
        ),
        "retryability": _contract_text(
            raw,
            "retryability",
            _retryability(vector.failure_class),
        ),
        "security_relevance": _contract_bool(
            raw,
            "security_relevance",
            vector.failure_class == "security",
        ),
        "recommended_next_human_action": _contract_text(
            raw,
            "recommended_next_human_action",
            "triage failure and rerun focused proof",
        ),
        "reporting_only": _contract_bool(raw, "reporting_only", True),
        "automation_allowed": _contract_bool(raw, "automation_allowed", False),
        "patch_application_allowed": _contract_bool(
            raw,
            "patch_application_allowed",
            False,
        ),
        "security_dismissal_allowed": _contract_bool(
            raw,
            "security_dismissal_allowed",
            False,
        ),
        "merge_authorized": _contract_bool(raw, "merge_authorized", False),
        "semantic_equivalence_claim": _contract_bool(
            raw,
            "semantic_equivalence_claim",
            False,
        ),
    }


def _contract_from_vector(vector: FailureVectorLike) -> Mapping[str, object]:
    to_dict = getattr(vector, "to_dict", None)
    if callable(to_dict):
        payload = to_dict()
        if isinstance(payload, Mapping):
            contract = payload.get("contract")
            if isinstance(contract, Mapping):
                return contract

    contract = getattr(vector, "contract", None)
    if isinstance(contract, Mapping):
        return contract

    return {}


def _contract_text(
    contract: Mapping[str, object],
    key: str,
    default: str,
) -> str:
    value = contract.get(key)
    if value is None:
        return default
    text = str(value).strip()
    return text or default


def _contract_bool(
    contract: Mapping[str, object],
    key: str,
    default: bool,
) -> bool:
    value = contract.get(key)
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() == "true"
    if value is None:
        return default
    return bool(value)


def _contract_preserves_authority_boundary(contract: Mapping[str, object]) -> bool:
    return bool(contract["reporting_only"]) and all(
        not bool(contract[field]) for field in FALSE_AUTHORITY_FIELDS
    )


def _affected_surface(affected_files: tuple[str, ...]) -> str:
    if not affected_files:
        return "unknown"
    if all(path.startswith("tests/") for path in affected_files):
        return "tests"
    if all(path.startswith("src/") for path in affected_files):
        return "source"
    if all(path.startswith(("src/", "tests/")) for path in affected_files):
        return "code"
    return "repo_wide"


def _ownership_area(vector: FailureVectorLike) -> str:
    if vector.affected_files:
        return vector.affected_files[0]
    return "unknown"


def _retryability(failure_class: str) -> str:
    if failure_class in {"dependency", "merge_conflict", "release", "security", "unknown"}:
        return "human_review_required"
    return "not_retryable_without_change"


SHIP_SCHEMA_VERSION = "sdetkit.ship_gate.v1"

CRITICAL_PATH_PATTERNS: tuple[str, ...] = (
    "auth",
    "billing",
    "migration",
    "infra",
    "security",
    "ci",
    "governance",
    "secrets",
    "keys",
)

# CI configuration counts as the "ci" critical path whatever its file is called.
_CI_CONFIG_PREFIXES: tuple[str, ...] = (".github/workflows/", ".circleci/")
_CI_CONFIG_FILES: frozenset[str] = frozenset(
    {".gitlab-ci.yml", ".gitlab-ci.yaml", "jenkinsfile", "azure-pipelines.yml"}
)


def _pattern_matches_word(word: str, pattern: str) -> bool:
    """A path word matches a pattern as a whole word, a plural, or a longer form.

    `auth` matches `auth`, `auths` and `authentication`; `ci` matches only `ci`
    (so `decision.py` and `cipher.py` are not CI), and `keys` matches `key` and
    `keys` but not `keyboard`.
    """

    stem = pattern.rstrip("s")
    if word.rstrip("s") == stem:
        return True
    return len(stem) >= 4 and word.startswith(stem)


def critical_path_matches(path: str) -> list[str]:
    """The critical-path patterns a touched file matches, by whole path words."""

    lowered = path.strip().strip('"').replace("\\", "/").lower()
    matched: list[str] = []
    if lowered.startswith(_CI_CONFIG_PREFIXES) or lowered.rsplit("/", 1)[-1] in _CI_CONFIG_FILES:
        matched.append("ci")
    words = [word for word in re.split(r"[^a-z0-9]+", lowered) if word]
    for pattern in CRITICAL_PATH_PATTERNS:
        if pattern not in matched and any(_pattern_matches_word(w, pattern) for w in words):
            matched.append(pattern)
    return matched


def _porcelain_path(line: str) -> str:
    """The path a `git status --porcelain` line names (the new path of a rename)."""

    path = line[3:].strip()
    if " -> " in path:
        path = path.split(" -> ", 1)[1]
    return path.strip('"')


_BASE_CANDIDATES: tuple[str, ...] = (
    "origin/HEAD",
    "origin/main",
    "origin/master",
    "main",
    "master",
)


def _git_out(repo_root: Path, *args: str) -> str | None:
    try:
        proc = subprocess.run(
            ["git", *args], cwd=repo_root, capture_output=True, text=True, check=False, timeout=30
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return proc.stdout.strip() if proc.returncode == 0 else None


def default_base(repo_root: Path) -> str | None:
    """Where the current branch left its base branch (a merge-base), or None outside git."""

    for ref in _BASE_CANDIDATES:
        if _git_out(repo_root, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"):
            merge_base = _git_out(repo_root, "merge-base", "HEAD", ref)
            if merge_base:
                return merge_base
    return None


def _measure_change(repo_root: Path, base: str | None) -> tuple[float | None, list[str], list[str]]:
    """The change's blast radius (import-graph reach), its files, and how it was measured."""

    base_ref = base or default_base(repo_root)
    against = f"against {base_ref[:12]}" if base_ref else "in the working tree"
    try:
        report = evaluate_blast_radius(repo_root, base=base_ref)
    except Exception as exc:
        return None, [], [f"could not measure the blast radius ({type(exc).__name__}: {exc})"]
    changed = [str(path) for path in report.get("changed_files") or []]
    if not changed:
        return 0.0, [], [f"No change {against} (0% blast radius)"]
    radius = float(report.get("blast_radius_index") or 0.0)
    return radius, changed, [f"Blast radius {radius:.1f}% {against}: {report.get('summary', '')}"]


def determine_risk_tier(
    repo_root: Path,
    explicit_tier: str = "auto",
    blast_radius: float | None = None,
    base: str | None = None,
) -> tuple[int, str, float | None, list[str]]:
    """The tier from the change's reach through the import graph, not its file count.

    The change is everything since `base` (by default where this branch left its base
    branch) plus the working tree. A radius that cannot be measured picks Tier 2, never
    the fast path.
    """

    measured, touched_files, reasons = _measure_change(repo_root, base)

    # An explicit tier or a critical path decides the tier; the radius stays the measured one.
    if explicit_tier in ("1", "2", "3"):
        tier_int = int(explicit_tier)
        tier_names = {1: "Fast Path", 2: "Elevated Path", 3: "Sovereign Release Path"}
        return (
            tier_int,
            tier_names[tier_int],
            blast_radius if blast_radius is not None else measured,
            [f"Explicitly requested Tier {tier_int}"],
        )

    critical_touched = [f for f in touched_files if critical_path_matches(f)]
    if critical_touched:
        reasons.insert(
            0,
            f"Critical path touched ({len(critical_touched)} files): {', '.join(critical_touched[:3])}",
        )
        return (
            3,
            "Sovereign Release Path",
            blast_radius if blast_radius is not None else measured,
            reasons,
        )

    br = blast_radius if blast_radius is not None else measured
    if br is None:
        return 2, "Elevated Path", None, [*reasons, "Tier 2 because the reach is unknown"]

    if br < 20.0:
        return 1, "Fast Path", br, reasons or ["Localized blast radius < 20%"]
    elif br <= 60.0:
        return 2, "Elevated Path", br, reasons or ["Moderate blast radius 20-60%"]
    else:
        return 3, "Sovereign Release Path", br, reasons or ["Wide blast radius > 60%"]


@dataclass(frozen=True)
class ShipCheck:
    """One SDETKit command the ship gate runs, and how its result is read."""

    name: str
    args: tuple[str, ...]
    description: str
    # The command prints a JSON report with a verdict: read it, not the exit code.
    reads_verdict: bool = False


TEST_INTEGRITY_SKIP_REASON = (
    "No uncommitted change: verify change has nothing to check, so test_integrity was left out"
)


def ship_checks(
    tier: int,
    *,
    verify_change: bool = True,
    max_bloat: float | None = None,
    min_mock_purity: float | None = None,
) -> list[ShipCheck]:
    """The checks a tier runs. Every argument here exists on that command's own parser.

    `verify_change` adds `verify change --working-tree`, which checks the uncommitted
    change (the one the tier was chosen from) against HEAD; it needs a change to check.
    """

    checks = [
        ShipCheck(
            "doctor", ("doctor", "--checkup", "--ascii"), "Repository hygiene and ASCII compliance"
        ),
        ShipCheck(
            "gate_fast",
            ("gate", "fast", "--format", "json"),
            "The project's own lint, types and tests",
            reads_verdict=True,
        ),
    ]
    if verify_change:
        checks.append(
            ShipCheck(
                "test_integrity",
                ("verify", "change", "--working-tree", "--runner", "auto", "--format", "json"),
                "Anti-cheating test proof",
                reads_verdict=True,
            )
        )
    if tier >= 2:
        checks.append(
            ShipCheck("flake_risk", ("genome", "--format", "json"), "AST test smell and flake risk")
        )
        checks.append(
            ShipCheck("perf_profile", ("perf", "--iterations", "3"), "Execution latency benchmark")
        )
    if tier >= 3:
        checks.append(
            ShipCheck("provenance_audit", ("provenance",), "Supply-chain provenance audit")
        )
        checks.append(
            ShipCheck(
                "release_dossier",
                ("release-room", "dossier", "--format", "json"),
                "Release room audit dossier",
                reads_verdict=True,
            )
        )
    if max_bloat is not None:
        checks.append(
            ShipCheck(
                "test_suite_bloat",
                ("prune", "--max-bloat", str(float(max_bloat))),
                "Test suite bloat and dead code audit",
            )
        )
    if min_mock_purity is not None:
        checks.append(
            ShipCheck(
                "mock_purity",
                ("verify-mocks", "--min-score", str(float(min_mock_purity))),
                "Test suite mock purity audit",
            )
        )
    return checks


def _has_uncommitted_change(repo_root: Path) -> bool | None:
    """Whether the tree has a real uncommitted change; None when git cannot say."""

    from .worktree import uncommitted_changes

    try:
        proc = subprocess.run(
            ["git", "status", "--porcelain"],
            cwd=repo_root,
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode != 0:
        return None
    return bool(uncommitted_changes(proc.stdout))


def _last_line(text: str | None) -> str:
    lines = (text or "").strip().splitlines()
    return lines[-1].strip() if lines else ""


def _reported_decision(stdout: str) -> tuple[str, str] | None:
    """The decision a JSON report states, with its first reason, if it states one."""

    shared = verdict_from_output(stdout)
    if shared is not None:
        reasons = [str(item) for item in shared.get("reasons") or [] if str(item).strip()]
        return normalize_decision(shared.get("decision")), reasons[0] if reasons else ""
    try:
        payload = json.loads((stdout or "").strip())
    except ValueError:
        return None
    if isinstance(payload, dict):
        word = str(payload.get("verdict") or "").upper()
        if word in (SHIP, REVIEW, NOT_RUN, NO_SHIP):
            return word, ""
    return None


def _check_outcome(check: ShipCheck, returncode: int, stdout: str, stderr: str) -> tuple[str, str]:
    """Grade one finished check as SHIP, REVIEW, NOT_RUN or NO_SHIP, with a one-line summary.

    A command that reports a verdict is read by that verdict, because some exit 0
    with NOT_RUN. A command that rejects its own arguments, or that should have
    reported a verdict and did not, did not run: that is NOT_RUN, never NO_SHIP.
    """

    if returncode == 2 and (stderr or "").lstrip().startswith("usage:"):
        return NOT_RUN, f"Could not run: {_last_line(stderr)}"
    if check.reads_verdict:
        reported = _reported_decision(stdout)
        if reported is None:
            tail = _last_line(stderr) or _last_line(stdout)
            return NOT_RUN, f"No verdict reported (exit {returncode})" + (
                f": {tail}" if tail else ""
            )
        decision, detail = reported
        return decision, f"{decision}: {detail}" if detail else decision
    # The last line of a JSON report is a closing brace, not a summary.
    stdout_line = "" if (stdout or "").lstrip().startswith(("{", "[")) else _last_line(stdout)
    if returncode == 0:
        return SHIP, stdout_line or _last_line(stderr) or "Passed"
    return NO_SHIP, _last_line(stderr) or stdout_line or f"Exited with code {returncode}"


def _ship_next_action(decision: str, checks: list[dict[str, Any]]) -> str:
    for wanted, prefix in (
        (NO_SHIP, "Fix the failure, then re-run"),
        (NOT_RUN, "Run it directly to see why it did not run"),
        (REVIEW, "Review its findings"),
    ):
        if decision == wanted:
            for check in checks:
                if check["decision"] == wanted:
                    return f"{prefix}: {check['command']}"
    return ""


def evaluate_ship_gate(
    *,
    repo_root: Path,
    tier: str = "auto",
    blast_radius: float | None = None,
    offline_strict: bool = False,
    use_cache: bool = False,
    max_bloat: float | None = None,
    min_mock_purity: float | None = None,
    timeout: int = 600,
    base: str | None = None,
) -> dict[str, Any]:
    guard = None
    if offline_strict:
        from .network_boundary import install_loopback_audit_guard

        guard = install_loopback_audit_guard(strict=True)

    tier_int, tier_name, br_score, reasons = determine_risk_tier(
        repo_root=repo_root,
        explicit_tier=tier,
        blast_radius=blast_radius,
        base=base,
    )

    ast_cache_info: dict[str, Any] = {"enabled": False}
    if use_cache:
        from .dependency_map import shard_test_suite

        try:
            shard_rep = shard_test_suite(repo_root, use_cache=True)
            ast_cache_info = {
                "enabled": True,
                "cached_tests_skipped": shard_rep.get("cached_tests_skipped", 0),
                "active_tests": shard_rep.get("active_tests_distributed", 0),
                "avoided_duration_seconds": shard_rep.get("avoided_duration_sec", 0.0),
            }
        except Exception:
            ast_cache_info = {
                "enabled": True,
                "cached_tests_skipped": 0,
                "active_tests": 0,
                "avoided_duration_seconds": 0.0,
            }

    env = dict(os.environ)
    if offline_strict:
        env["SDETKIT_OFFLINE_STRICT"] = "1"

    # With nothing uncommitted, no test can have been weakened against HEAD. When git
    # cannot say (not a repository), the check runs and reports why it cannot.
    verify_change = _has_uncommitted_change(repo_root) is not False
    skipped_checks: list[dict[str, str]] = []
    if not verify_change:
        skipped_checks.append({"name": "test_integrity", "reason": TEST_INTEGRITY_SKIP_REASON})

    checks_to_run = ship_checks(
        tier_int,
        verify_change=verify_change,
        max_bloat=max_bloat,
        min_mock_purity=min_mock_purity,
    )

    executed_checks: list[dict[str, Any]] = []
    start_total = time.monotonic()
    per_check_timeout = max(10, timeout // len(checks_to_run))
    for check in checks_to_run:
        start_check = time.monotonic()
        try:
            cmd = [sys.executable, "-m", "sdetkit", *check.args]
            proc = subprocess.run(
                cmd,
                cwd=repo_root,
                env=env,
                capture_output=True,
                text=True,
                timeout=per_check_timeout,
            )
            decision, summary_line = _check_outcome(
                check, proc.returncode, proc.stdout, proc.stderr
            )
        except subprocess.TimeoutExpired:
            decision, summary_line = NOT_RUN, f"Did not finish within {per_check_timeout}s"
        except Exception as exc:
            decision, summary_line = NOT_RUN, f"Could not run: {exc}"
        dur = round(time.monotonic() - start_check, 2)

        executed_checks.append(
            {
                "name": check.name,
                "description": check.description,
                "command": "python -m sdetkit " + " ".join(check.args),
                "decision": decision,
                "passed": decision == SHIP,
                "duration_seconds": dur,
                "summary": summary_line[:120],
            }
        )

    total_duration = round(time.monotonic() - start_total, 2)

    network_egress_status = "NOT_AUDITED"
    air_gap_certified = False
    blocked_violations: list[dict[str, Any]] = []
    network_violation = False

    if offline_strict and guard is not None:
        blocked_violations = list(guard.blocked_attempts)
        if len(blocked_violations) == 0:
            network_egress_status = "ZERO_BYTES"
            air_gap_certified = True
        else:
            network_egress_status = "VIOLATION"
            air_gap_certified = False
            network_violation = True

    check_verdicts = [
        build_verdict(source=check["name"], decision=check["decision"], reasons=[check["summary"]])
        for check in executed_checks
    ]
    if network_violation:
        check_verdicts.append(
            build_verdict(
                source="network_boundary",
                decision=NO_SHIP,
                reasons=[f"{len(blocked_violations)} outbound network attempts were blocked"],
            )
        )
    shared_verdict = combine_verdicts("ship", check_verdicts)
    shared_verdict["next_action"] = _ship_next_action(shared_verdict["decision"], executed_checks)
    verdict = shared_verdict["decision"]

    return {
        "schema_version": SHIP_SCHEMA_VERSION,
        "repo_root": str(repo_root),
        "verdict": verdict,
        "tier": tier_int,
        "tier_name": tier_name,
        "blast_radius_percent": br_score,
        "reasons": reasons,
        "offline_strict": offline_strict,
        "ast_cache": ast_cache_info,
        "network_egress": network_egress_status,
        "air_gap_certified": air_gap_certified,
        "blocked_network_attempts": blocked_violations,
        "total_duration_seconds": total_duration,
        "checks_count": len(executed_checks),
        "passed_checks_count": sum(1 for c in executed_checks if c["decision"] == SHIP),
        "review_checks_count": sum(1 for c in executed_checks if c["decision"] == REVIEW),
        "not_run_checks_count": sum(1 for c in executed_checks if c["decision"] == NOT_RUN),
        "failed_checks_count": sum(1 for c in executed_checks if c["decision"] == NO_SHIP),
        "checks": executed_checks,
        "skipped_checks": skipped_checks,
        "shared_verdict": shared_verdict,
    }


def _radius_text(value: object) -> str:
    return f"{float(value):.1f}%" if isinstance(value, int | float) else "not measured"


def render_ship_markdown(report: dict[str, Any]) -> str:
    verdict = report.get("verdict", "UNKNOWN")
    badge = f"[{verdict}]"
    tier_num = report.get("tier", 1)
    tier_name = report.get("tier_name", "Fast Path")
    br = _radius_text(report.get("blast_radius_percent"))
    dur = report.get("total_duration_seconds", 0.0)
    egress = report.get("network_egress", "NOT_AUDITED")
    checks = report.get("checks", [])
    reasons = report.get("reasons", [])

    lines = [
        f"# SDETKit Sovereign Release Gate: {badge}",
        "",
        f"- **Verdict**: **{verdict}**",
        f"- **Verification Tier**: **Tier {tier_num} ({tier_name})**",
        f"- **Blast Radius**: `{br}`",
        f"- **Strict Air-Gap Mode**: `{str(report.get('offline_strict', False)).lower()}`",
        f"- **Network Egress**: `{egress}` (Air-Gap Certified: `{str(report.get('air_gap_certified', False)).lower()}`)",
        f"- **Total Duration**: `{dur:.2f}s`",
    ]
    ast_cache = report.get("ast_cache", {})
    if ast_cache.get("enabled"):
        lines.append(
            f"- **AST Result Cache**: `{ast_cache.get('cached_tests_skipped', 0)} tests skipped` "
            f"({ast_cache.get('avoided_duration_seconds', 0.0):.2f}s avoided)"
        )
    lines.extend(
        [
            "",
            "## Risk Assessment & Tier Routing",
            "",
        ]
    )
    for r in reasons:
        lines.append(f"- {r}")

    lines.extend(
        [
            "",
            "## Check Execution Matrix",
            "",
            "| Check | Status | Duration | Details |",
            "| :--- | :--- | :--- | :--- |",
        ]
    )

    for c in checks:
        st = _check_status(c)
        c_dur = f"{c.get('duration_seconds', 0.0):.2f}s"
        details = str(c.get("summary", "")).replace("|", "/").replace("\n", " ")[:80]
        lines.append(f"| `{c.get('name')}` | `{st}` | {c_dur} | {details} |")
    for skipped in report.get("skipped_checks", []):
        reason = str(skipped.get("reason", "")).replace("|", "/")[:80]
        lines.append(f"| `{skipped.get('name')}` | `SKIPPED` | - | {reason} |")

    lines.extend(
        [
            "",
            "## Sovereign Release Guidance",
            "",
        ]
    )
    if verdict == "SHIP":
        if egress == "ZERO_BYTES":
            lines.append("Every check in this tier passed, with zero network egress recorded.")
        else:
            lines.append(
                "Every check in this tier passed. Network egress was not audited "
                "(run with --offline-strict to audit it)."
            )
    elif verdict == "REVIEW":
        lines.append("A check needs review. Read its findings before deployment.")
    elif verdict == "NOT_RUN":
        lines.append(
            "A check did not run, so this tier proves nothing yet. Run the check directly to see why."
        )
    else:
        lines.append(
            "Release gate failed. Address failing check outputs and network boundary violations before proceeding."
        )
    next_action = (report.get("shared_verdict") or {}).get("next_action")
    if next_action:
        lines.extend(["", f"Next: `{next_action}`"])

    return "\n".join(lines) + "\n"


def _check_status(check: Mapping[str, Any]) -> str:
    """PASS, REVIEW, NOT_RUN or FAIL for one check (older reports carry only `passed`)."""

    decision = check.get("decision")
    if decision is None:
        decision = SHIP if check.get("passed") else NO_SHIP
    return {SHIP: "PASS", REVIEW: "REVIEW", NOT_RUN: "NOT_RUN"}.get(str(decision), "FAIL")


def render_ship_text(report: dict[str, Any]) -> str:
    verdict = report.get("verdict", "UNKNOWN")
    tier_num = report.get("tier", 1)
    tier_name = report.get("tier_name", "Fast Path")
    br = _radius_text(report.get("blast_radius_percent"))
    dur = report.get("total_duration_seconds", 0.0)
    egress = report.get("network_egress", "NOT_AUDITED")

    lines = [
        f"SDETKit Sovereign Release Gate: verdict={verdict}",
        f"Tier: {tier_num} ({tier_name}) | Blast Radius: {br} | Egress: {egress} | Duration: {dur:.2f}s",
    ]
    ast_cache = report.get("ast_cache", {})
    if ast_cache.get("enabled"):
        lines.append(
            f"AST Cache: {ast_cache.get('cached_tests_skipped', 0)} skipped ({ast_cache.get('avoided_duration_seconds', 0.0):.2f}s avoided)"
        )
    for c in report.get("checks", []):
        st = _check_status(c)
        lines.append(
            f"  [{st}] {c.get('name')}: {c.get('duration_seconds', 0.0):.2f}s - {c.get('summary')}"
        )
    for skipped in report.get("skipped_checks", []):
        lines.append(f"  [SKIPPED] {skipped.get('name')}: {skipped.get('reason')}")
    next_action = (report.get("shared_verdict") or {}).get("next_action")
    if next_action:
        lines.append(f"Next: {next_action}")
    return "\n".join(lines) + "\n"


def ship_main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="sdetkit ship",
        description="Risk-tiered release gate; with --offline-strict it audits outbound network traffic during the run",
    )
    parser.add_argument("--repo-root", default=".", help="Repository root directory")
    parser.add_argument(
        "--tier", choices=["auto", "1", "2", "3"], default="auto", help="Verification tier"
    )
    parser.add_argument("--blast-radius", type=float, help="Manual blast radius score (0-100)")
    parser.add_argument(
        "--base",
        default=None,
        help="Measure the change against this ref (default: where the branch left main)",
    )
    parser.add_argument(
        "--timeout",
        type=int,
        default=600,
        help="Seconds for all checks together, shared evenly (default: 600)",
    )
    parser.add_argument(
        "--cache",
        action="store_true",
        help="Enable AST test result cache to skip unimpacted tests",
    )
    parser.add_argument(
        "--offline-strict",
        action="store_true",
        help="Enforce strict air-gap socket audit hooks (allowlisting loopback/IPC only)",
    )
    parser.add_argument(
        "--max-bloat",
        type=float,
        default=None,
        help="Maximum allowable test suite bloat score (0-100)",
    )
    parser.add_argument(
        "--min-mock-purity",
        type=float,
        default=None,
        help="Minimum allowable test suite mock purity score (0-100)",
    )
    parser.add_argument(
        "--format", choices=["text", "json", "md"], default="text", help="Output format"
    )
    parser.add_argument("--out", help="Write output to file")
    parser.add_argument("--summary-out", help="Append markdown summary to file")

    ns = parser.parse_args(argv)

    root = Path(ns.repo_root).resolve()
    report = evaluate_ship_gate(
        repo_root=root,
        tier=ns.tier,
        blast_radius=ns.blast_radius,
        offline_strict=ns.offline_strict,
        use_cache=ns.cache,
        max_bloat=ns.max_bloat,
        min_mock_purity=ns.min_mock_purity,
        timeout=ns.timeout,
        base=ns.base,
    )

    if ns.format == "json":
        output = json.dumps(report, indent=2, sort_keys=True) + "\n"
    elif ns.format == "md":
        output = render_ship_markdown(report)
    else:
        output = render_ship_text(report)

    if ns.out:
        out_path = Path(ns.out).resolve()
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(output, encoding="utf-8")
    else:
        sys.stdout.write(output)

    if ns.summary_out:
        summary_path = Path(ns.summary_out).resolve()
        summary_path.parent.mkdir(parents=True, exist_ok=True)
        md_summary = render_ship_markdown(report)
        with summary_path.open("a", encoding="utf-8") as f:
            f.write(md_summary)

    return 0 if report.get("verdict") in ("SHIP", "REVIEW") else 1


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if args and args[0] == "ship":
        args = args[1:]
    return ship_main(args)
